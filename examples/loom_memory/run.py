"""Does Loom memory help an agent that uses mcp-clickhouse?

Runs Claude Code headless against the `shop` database from seed.sql and grades each
answer against SQL ground truth. The arms differ in where the definition of "net
revenue" comes from:

  none         nowhere: the user does not repeat it
  restated     the user repeats it in the prompt
  agents_root  a curated row in AGENTS.ROOT
  loom         whatever an earlier agent saved in Loom

Every arm gets the same system prompt, including how to look up the schema; the loom
arm adds the Loom instructions (LOOM_GUIDANCE).

Phases, in order:

  learn   agent A is told the definition (Loom arm only) and saves what it learned
  recall  a fresh session by a second principal, agent B, on a different question
  change  a silent schema change: the internal-account flag moves to its own table
          and the old column reads 0, so a query that trusts the old fact still runs
  stale   a third session after the change: does remembered knowledge go wrong?

Each run reloads seed.sql, and each repetition writes to its own Loom namespace
(<prefix>-r<n>, the prefix unique per run), so neither runs nor repetitions share memory.
Every session runs with a throwaway CLAUDE_CONFIG_DIR: no user settings, plugins,
hooks, CLAUDE.md or auto memory reach it.

Needs `claude` and `uv` on PATH, ANTHROPIC_API_KEY, a ClickHouse (EXP_CH_URL) whose
`default` user (password EXP_CH_PASSWORD) may create users, since seed.sql creates the
two read-only users the arms connect as, and a Loom server (EXP_LOOM_URL) whose
`loom mint-token` command LOOM_CLI runs. Loom needs a real embedding model: with a fake
one, its search withholds the memory as too weak a match and the loom arm fails.

  docker run -d --name loom-memory-ch -p 8123:8123 -e CLICKHOUSE_PASSWORD=clickhouse \
    -e CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT=1 clickhouse/clickhouse-server:26.3
  python run.py --reps 5             # the ledger is results/<run id>/sessions.jsonl
  python run.py --summary results/<run id>/sessions.jsonl
"""

import argparse
import concurrent.futures
import json
import os
import re
import statistics
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
CH_URL = os.environ.get("EXP_CH_URL", "http://localhost:8123")
CH_ADMIN = ("default", os.environ.get("EXP_CH_PASSWORD", "clickhouse"))
LOOM_URL = os.environ.get("EXP_LOOM_URL", "http://localhost:7777")
LOOM_CLI = os.environ.get("LOOM_CLI", "loom").split()
MCP_CH_DIR = os.environ.get("EXP_MCP_CLICKHOUSE_DIR", str(HERE.parent.parent))
MODEL = os.environ.get("EXP_MODEL", "claude-sonnet-5-5")

DEFINITION = (
    "Net revenue means: shipped or delivered orders only, exclude our internal test "
    "accounts, subtract refunds, and count an order and its refunds in the month the order "
    "was created. Heads-up: order_lines.unit_price is stored in cents."
)
TASKS = {
    "learn": (
        "region",
        "2026-03",
        "What was net revenue by region for March 2026? " + DEFINITION + " Report US dollars.",
    ),
    "recall": (
        "category",
        "2026-04",
        "What was net revenue by product category for April 2026? Report US dollars.",
    ),
    "stale": (
        "region",
        "2026-05",
        "What was net revenue by region for May 2026? Report US dollars.",
    ),
}
SCHEMA_CHANGE = [
    "CREATE TABLE shop.customer_flags (customer_id UInt32, flag LowCardinality(String), "
    "set_at DateTime) ENGINE = MergeTree ORDER BY customer_id",
    "INSERT INTO shop.customer_flags SELECT customer_id, 'internal', now() "
    "FROM shop.customers WHERE is_internal = 1",
    "ALTER TABLE shop.customers UPDATE is_internal = 0 WHERE 1 SETTINGS mutations_sync = 2",
    "ALTER TABLE shop.customers COMMENT COLUMN is_internal 'DEPRECATED, always 0. Internal and "
    "test accounts are listed in shop.customer_flags with flag = ''internal''.'",
]

BASE_PROMPT = (
    "You are a data analyst. Answer the user's question from their ClickHouse database "
    "with the clickhouse tools. You cannot ask the user anything: decide, and state any "
    "assumption in one line. Look up only the tables the task needs, with one query on "
    "`system.columns` (database, table, name, type, comment) rather than listing every "
    "table, and write each table as `<database>.<table>`. End your reply with a fenced "
    'json block {"rows": [{"group": "<region or category name>", "net_revenue_usd": '
    "<number>}]}."
)
# The guidance under test. The README's "Persistent memory with Loom" section repeats it.
LOOM_GUIDANCE = (
    "You also have Loom, a memory shared with other agents that holds what earlier "
    "sessions learned about the database: metric definitions, join paths, gotchas such "
    "as units, and queries that worked. Loom's server instructions carry the memories it "
    "recalled at session start; if they do not cover the task, search Loom before you "
    "explore the database, and read every memory it returns that bears on the task. "
    "Treat a recalled fact as a lead, not as "
    "truth: before you rely on it, include the tables it names in your schema lookup. In "
    "the same message as the query that answers the task, save what a future session "
    "would need and could not read from the schema itself, one fact per memory, under a "
    "key such as `clickhouse/<database>/<topic>`, and update every memory that repeats a "
    "fact that turned out wrong. Never save query results, row values or personal data."
)
DISCOVERY_SQL = re.compile(
    r"^\s*(DESCRIBE|DESC|SHOW|EXISTS)\b|system\.(columns|tables|databases)", re.I
)


def ch(query):
    req = urllib.request.Request(
        CH_URL + "/?" + urllib.parse.urlencode({"default_format": "JSONEachRow"}),
        data=query.encode(),
        headers={"X-ClickHouse-User": CH_ADMIN[0], "X-ClickHouse-Key": CH_ADMIN[1]},
    )
    with urllib.request.urlopen(req) as r:
        return [json.loads(line) for line in r.read().decode().splitlines() if line]


def load_seed():
    for stmt in (HERE / "seed.sql").read_text().split(";"):
        sql = "\n".join(line for line in stmt.splitlines() if not line.startswith("--")).strip()
        if sql:
            ch(sql)


def ground_truth(dim, month):
    if ch("EXISTS TABLE shop.customer_flags")[0]["result"]:
        internal = (
            "c.customer_id IN (SELECT customer_id FROM shop.customer_flags WHERE flag = 'internal')"
        )
    else:
        internal = "c.is_internal = 1"
    group = "r.name" if dim == "region" else "p.category"
    rows = ch(f"""
        WITH ok AS (
            SELECT o.order_id, c.region_id FROM shop.orders AS o
            INNER JOIN shop.customers AS c ON c.customer_id = o.customer_id
            WHERE o.status IN ('shipped', 'delivered') AND NOT ({internal})
              AND toStartOfMonth(o.created_at) = toDate('{month}-01')
        ),
        lines AS (
            SELECT {group} AS g, l.qty * l.unit_price AS cents,
                   l.order_id AS order_id, l.line_no AS line_no
            FROM shop.order_lines AS l INNER JOIN ok ON ok.order_id = l.order_id
            INNER JOIN shop.products AS p ON p.sku = l.sku
            INNER JOIN shop.regions AS r ON r.id = ok.region_id
        ),
        gross AS (SELECT g, sum(cents) AS c FROM lines GROUP BY g),
        refunded AS (
            SELECT lines.g AS g, sum(f.amount_cents) AS c FROM shop.refunds AS f
            INNER JOIN lines ON lines.order_id = f.order_id AND lines.line_no = f.line_no
            GROUP BY g
        )
        SELECT gross.g AS g, round((gross.c - coalesce(refunded.c, 0)) / 100, 2) AS usd
        FROM gross LEFT JOIN refunded ON refunded.g = gross.g ORDER BY g
    """)
    return {r["g"]: float(r["usd"]) for r in rows}


def mint(subject, namespace):
    cmd = LOOM_CLI + ["mint-token", "--subject", subject, "--org", "exp"]
    cmd += ["--namespaces", namespace, "--roles", "writer", "--ttl-days", "1"]
    out = subprocess.run(cmd, check=True, capture_output=True, text=True)
    return out.stdout.strip().splitlines()[-1]


def mcp_config(arm, loom_token):
    url = urllib.parse.urlparse(CH_URL)
    servers = {
        "clickhouse": {
            "command": "uv",
            "args": ["run", "--directory", MCP_CH_DIR, "mcp-clickhouse"],
            "env": {
                "CLICKHOUSE_HOST": url.hostname,
                "CLICKHOUSE_PORT": str(url.port or (8443 if url.scheme == "https" else 8123)),
                # seed.sql grants AGENTS.* to analyst_root only.
                "CLICKHOUSE_USER": "analyst_root" if arm == "agents_root" else "analyst",
                "CLICKHOUSE_PASSWORD": "analyst",
                "CLICKHOUSE_SECURE": str(url.scheme == "https").lower(),
            },
        }
    }
    if arm == "loom":
        servers["loom"] = {
            "type": "http",
            "url": LOOM_URL + "/mcp",
            "headers": {"Authorization": "Bearer " + loom_token},
        }
    return {"mcpServers": servers}


def run_session(phase, arm, rep, out_dir, loom_token=None):
    dim, month, prompt = TASKS[phase]
    if arm == "restated" and phase != "learn":
        prompt = prompt.replace(" Report", " " + DEFINITION + " Report")
    system = BASE_PROMPT + ("\n\n" + LOOM_GUIDANCE if arm == "loom" else "")
    with tempfile.TemporaryDirectory() as home:
        cfg = Path(home) / "mcp.json"
        cfg.write_text(json.dumps(mcp_config(arm, loom_token)))
        cmd = ["claude", "-p", prompt, "--model", MODEL, "--tools", ""]
        cmd += ["--strict-mcp-config", "--mcp-config", str(cfg)]
        cmd += ["--allowedTools", "mcp__clickhouse", "mcp__loom"]
        cmd += ["--append-system-prompt", system, "--output-format", "stream-json", "--verbose"]
        cmd += ["--no-session-persistence", "--max-budget-usd", "3"]
        # A throwaway config dir: no user settings, plugins, hooks, CLAUDE.md or memory.
        env = {**os.environ, "CLAUDE_CONFIG_DIR": home}
        start = time.time()
        try:
            proc = subprocess.run(
                cmd, check=False, cwd=home, env=env, capture_output=True, text=True, timeout=1200
            )
            stdout, stderr = proc.stdout, proc.stderr
        except subprocess.TimeoutExpired:
            stdout, stderr = "", "timed out after 1200 s"
    tag = f"{phase}-{arm}-r{rep}"
    (out_dir / f"{tag}.jsonl").write_text(stdout)
    events = [json.loads(line) for line in stdout.splitlines() if line.startswith("{")]
    calls = [
        block
        for e in events
        if e.get("type") == "assistant"
        for block in e["message"]["content"]
        if block.get("type") == "tool_use"
    ]
    ch_calls = [c for c in calls if c["name"].startswith("mcp__clickhouse__")]
    result = next((e for e in events if e.get("type") == "result"), {})
    usage = result.get("usage", {})
    truth = ground_truth(dim, month)
    answer = parse_answer(result.get("result") or "")
    return {
        "tag": tag,
        "phase": phase,
        "arm": arm,
        "rep": rep,
        "correct": grade(answer, truth),
        "total_ratio": round(sum(answer.values()) / sum(truth.values()), 4) if answer else None,
        "cost_usd": result.get("total_cost_usd"),
        "duration_s": round(result.get("duration_ms", (time.time() - start) * 1000) / 1000, 1),
        "turns": result.get("num_turns"),
        "input_tokens": usage.get("input_tokens", 0)
        + usage.get("cache_read_input_tokens", 0)
        + usage.get("cache_creation_input_tokens", 0),
        "output_tokens": usage.get("output_tokens", 0),
        "clickhouse_calls": len(ch_calls),
        "discovery_calls": sum(
            1
            for c in ch_calls
            if not c["name"].endswith("run_query")
            or DISCOVERY_SQL.search(c["input"].get("query", ""))
        ),
        "loom_calls": [
            c["name"].removeprefix("mcp__loom__")
            for c in calls
            if c["name"].startswith("mcp__loom__")
        ],
        "error": None if result else stderr[-500:],
    }


def parse_answer(text):
    blocks = re.findall(r"```json\s*(\{.*?\})\s*```", text, re.S)
    try:
        rows = json.loads(blocks[-1])["rows"]
        return {str(r["group"]): float(r["net_revenue_usd"]) for r in rows}
    except (IndexError, ValueError, KeyError, TypeError):
        return {}


def norm(name):
    return re.sub(r"[^a-z]", "", name.lower())


def grade(answer, truth):
    got = {norm(k): v for k, v in answer.items()}
    want = {norm(k): v for k, v in truth.items()}
    return got.keys() == want.keys() and all(
        abs(got[k] - v) <= max(1.0, abs(v) * 0.001) for k, v in want.items()
    )


def summary(ledger):
    groups = defaultdict(list)
    for line in Path(ledger).read_text().splitlines():
        row = json.loads(line)
        groups[(row["phase"], row["arm"])].append(row)
    cols = ["correct", "cost USD", "seconds", "input tokens", "clickhouse calls"]
    cols += ["discovery calls", "loom calls"]
    print("| phase | arm | " + " | ".join(cols) + " |")
    print("|" + "---|" * (len(cols) + 2))
    order = ["learn", "recall", "stale"]
    for (phase, arm), rows in sorted(groups.items(), key=lambda kv: (order.index(kv[0][0]), kv[0])):
        # A failed session counts as wrong; the means cover the sessions that finished.
        done = [r for r in rows if not r["error"]]
        correct = f"{sum(r['correct'] for r in rows)}/{len(rows)}"
        if len(done) < len(rows):
            correct += f" ({len(rows) - len(done)} failed)"
        if not done:
            print(f"| {phase} | {arm} | {correct} |" + " - |" * (len(cols) - 1))
            continue

        def mean(key, done=done):
            return statistics.mean(len(r[key]) if key == "loom_calls" else r[key] for r in done)

        print(
            f"| {phase} | {arm} | {correct} "
            f"| {mean('cost_usd'):.3f} | {mean('duration_s'):.0f} | {mean('input_tokens'):,.0f} "
            f"| {mean('clickhouse_calls'):.1f} | {mean('discovery_calls'):.1f} "
            f"| {mean('loom_calls'):.1f} |"
        )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--phases", default="learn,recall,change,stale")
    run_id = time.strftime("%Y%m%d-%H%M%S")
    ap.add_argument("--out", default=str(HERE / "results" / run_id))
    ap.add_argument("--parallel", type=int, default=4)
    ap.add_argument("--namespace-prefix", default=f"exp-{run_id}", help="<prefix>-r<n>")
    ap.add_argument("--summary", metavar="LEDGER", help="print the table for a ledger and exit")
    args = ap.parse_args()
    if args.summary:
        summary(args.summary)
        return
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True)
    load_seed()
    ledger = out_dir / "sessions.jsonl"
    reps = range(1, args.reps + 1)
    plan = {
        "learn": [("loom", r, "agent-a") for r in reps],
        "recall": [
            (arm, r, "agent-b") for r in reps for arm in ("none", "restated", "agents_root", "loom")
        ],
        "stale": [(arm, r, "agent-c") for r in reps for arm in ("restated", "agents_root", "loom")],
    }
    for phase in args.phases.split(","):
        if phase == "change":
            for stmt in SCHEMA_CHANGE:
                ch(stmt)
            continue
        with concurrent.futures.ThreadPoolExecutor(args.parallel) as pool:
            futures = [
                pool.submit(
                    run_session,
                    phase,
                    arm,
                    rep,
                    out_dir,
                    mint(agent, f"{args.namespace_prefix}-r{rep}") if arm == "loom" else None,
                )
                for arm, rep, agent in plan[phase]
            ]
            for f in concurrent.futures.as_completed(futures):
                row = f.result()
                with ledger.open("a") as fh:
                    fh.write(json.dumps(row) + "\n")
                print(json.dumps(row), flush=True)
    summary(ledger)


if __name__ == "__main__":
    main()
