# ClickHouse MCP Server

<!-- mcp-name: io.github.ClickHouse/mcp-clickhouse -->

[![PyPI - Version](https://img.shields.io/pypi/v/mcp-clickhouse)](https://pypi.org/project/mcp-clickhouse)

An MCP server for ClickHouse.

<a href="https://glama.ai/mcp/servers/yvjy4csvo1"><img width="380" height="200" src="https://glama.ai/mcp/servers/yvjy4csvo1/badge" alt="mcp-clickhouse MCP server" /></a>

The server implements MCP `2026-07-28` and supports legacy initialize handshakes from
`2024-11-05` through `2025-11-25`. Modern clients use sessionless requests and
`server/discover`. Existing clients can continue to negotiate the legacy protocol.

> [!NOTE]
> HTTP requests without `MCP-Protocol-Version` are routed through legacy handling so
> clients from before `2025-06-18` can continue to connect. MCP `2026-07-28` permits
> this behavior on servers that support those clients. Modern clients should send the
> header on every POST request.

## Features

### ClickHouse Tools

ClickHouse tool responses are JSON-encoded strings. Integers outside
`[-9007199254740991, 9007199254740991]` are returned as decimal strings to preserve exact
values in JavaScript clients. This applies to query rows and integer table metadata. Safe-range
integers and booleans keep their JSON types.

MCP clients see `list_databases` and `list_tables` marked read-only. `run_query` also
advertises read-only access unless `CLICKHOUSE_ALLOW_WRITE_ACCESS=true` at startup.
With writes enabled, it advertises possible destructive changes even when
`CLICKHOUSE_ALLOW_DROP` is false. These hints describe the tools. ClickHouse settings and grants enforce access.

* `run_query`
  * Execute SQL queries on your ClickHouse cluster.
  * Input: `query` (string): The SQL query to execute.
  * Optional input: `params` (object): Named values for ClickHouse `{name:Type}` placeholders. See [Query parameters](#query-parameters).
  * Queries run in read-only mode by default (`CLICKHOUSE_ALLOW_WRITE_ACCESS=false`), but writes can be enabled explicitly if needed.
  * Do not end a query with a `FORMAT` clause. The tool appends `FORMAT Native`, so a second one is a syntax error. With `readonly=1`, the default, a `SETTINGS` clause fails with code 164 (`Cannot modify '<setting>' setting in readonly mode`) or, in a subquery, has no effect.
  * `DESCRIBE (<query>)` and `EXPLAIN ESTIMATE <query>` run here too and are optional ways to inspect a query's result schema or its estimated reads. See [Checking a query before running it](#checking-a-query-before-running-it).
  * Set `CLICKHOUSE_MCP_MAX_RESULT_BYTES` to cap the size of the returned JSON. See [Query result byte limits](#query-result-byte-limits).

* `list_databases`
  * List all databases on your ClickHouse cluster.

* `list_tables`
  * List tables in a database with pagination.
  * Required input: `database` (string).
  * Optional inputs:
    * `like` / `not_like` (string): Apply `LIKE` or `NOT LIKE` filters to table names.
    * `page_token` (string): Single-use token returned by a previous call. It is retained for up to one hour.
    * `page_size` (int, default `50`): Number of tables returned per page; must be greater than `0`.
    * `include_detailed_columns` (bool, default `true`): When `false`, omits column metadata for lighter responses. `create_table_query` still contains the column definitions unless `include_create_table_query` is also `false`.
    * `include_create_table_query` (bool, default `true`): When `false`, returns `create_table_query` as `null`. Use it on schemas with long `DEFAULT` or `MATERIALIZED` expressions, where the DDL is often the largest part of the response, and fetch the DDL of specific tables with `SHOW CREATE TABLE` through `run_query`.
  * Response shape:
    * `tables`: Array of table objects for the current page.
    * `next_page_token`: Pass this single-use value back before it expires to fetch the next page, or `null` when there are no more tables.
    * `total_tables`: Total count of tables that match the supplied filters.

#### Query result byte limits

`CLICKHOUSE_MCP_MAX_RESULT_BYTES=1048576` caps the JSON string that `run_query`
returns at 1 MiB of UTF-8, including column names and the truncation fields. It is
a budget on that string, not on bytes sent over the wire. The default `0` means
no limit.

A result within the limit keeps the usual `columns`/`rows` shape. A larger result
returns the leading complete rows plus `"truncated": true` and
`"max_result_bytes": <limit>`. If the first row alone is too big, `rows` is empty.
If the column names and truncation fields do not fit, the call fails with an
error. A truncated result does not show whether the rest of the query would have
failed.

On truncation the MCP server sends `KILL QUERY` to stop the rest of the transfer.
This is best effort. If the KILL fails, or the server or a proxy has already
buffered the data, the rest of the response is still read and discarded.

`KILL QUERY` needs `SELECT ON system.processes`. Without that grant ClickHouse
denies the KILL, and reading the rest of a large result can run past
`CLICKHOUSE_MCP_QUERY_TIMEOUT`, so the call times out instead of returning rows.

Peak memory is not bounded by the limit. The driver decodes a full block at a
time, and one large value can need several times its size while it is decoded
and encoded. Commands such as `CREATE` or `SET` are not limited. When ClickHouse
tools are enabled, the server refuses to start unless the value is `0` or at
least `27`, the size of an empty result.

#### Agents Schema discovery

The server instructions suggest reading [Agents Schema](https://github.com/dbt-labs/agents_schema)'s
canonical `AGENTS.ROOT` through `run_query` when `list_databases` reveals an `AGENTS`
database, before writing analytical SQL. This is guidance for the agent: no metadata
is fetched automatically, tool results are unchanged, and existing ClickHouse
permissions still apply. If `AGENTS.ROOT` is missing or inaccessible, normal discovery
and queries remain available.

#### Query parameters

Pass values separately from SQL through the optional `params` object:

```json
{
  "query": "SELECT {id:UInt32} AS id, {name:String} AS name",
  "params": {"id": 13, "name": "O'Reilly"}
}
```

Use ClickHouse's `{name:Type}` placeholders without quoting them. Keep the opening
brace, name, and colon adjacent, as in `{id:UInt32}`. Spaces after the colon and
within the type are supported, as in `{id: UInt32}` and `{amount:Decimal(18, 4)}`.
For compatibility across supported driver versions, start names with a letter or
underscore and use only letters, digits, and underscores.
Python-style `%s` or `%(name)s` formatting and the driver's `$name$` raw binary
parameters are not supported. Calls with only `query` still work. Omitting `params`,
passing `null`, or passing an empty object leaves the query unbound.

Parameter values can be JSON strings, numbers, booleans, `null`, or arrays, provided
they match the declared ClickHouse type:

- Use `null` with a `Nullable(...)` type.
- Pass exact integers outside JavaScript's safe range as decimal strings, for
  example `"18446744073709551615"` with `{id:UInt64}`. Dates, timestamps, and exact
  decimals can also be passed as strings with the corresponding ClickHouse type.
- Bind vectors as one array, for example `{vector:Array(Float32)}` with
  `"params": {"vector": [0.25, 0.5, 0.75]}`.
- Arrays can contain `null` when the element type is nullable, for example `Array(Nullable(UInt32))`.
- JSON lists and objects cannot bind to ClickHouse `Tuple` and `Map` types.

Missing values and incompatible types return query errors. With non-empty `params`,
a query carrying many unterminated `{name:` placeholder starts is rejected, including
placeholder-like text in comments or string literals.
Parameterized queries use the same write protection, timeouts, cancellation, and
JSON result encoding as other queries.

Parameter values stay out of the MCP server's normal SQL log messages, but remain
in MCP tool arguments and may appear in backend errors. ClickHouse 26.3.20.7
substitutes values into the query text in `system.query_log`, `system.processes`,
and `system.text_log`. Parameter binding is not a privacy feature and does not
reduce the number of vector values sent in a tool call.

#### Checking a query before running it

`run_query` also runs `DESCRIBE` and `EXPLAIN ESTIMATE`. Both are optional checks: reach for `DESCRIBE` when you need a query's output columns and types, and for `EXPLAIN ESTIMATE` before a `SELECT` that could be expensive.

`DESCRIBE (<query>)` inspects the result schema and returns the same output-column metadata as `DESCRIBE TABLE`:

```sql
DESCRIBE (SELECT user, sum(amt) FROM events WHERE ts > now() - INTERVAL 30 DAY GROUP BY user)
```

```text
user      String
sum(amt)  Decimal(38, 2)
```

ClickHouse has to analyze the query to answer, so analysis errors surface here, with ClickHouse's own message, instead of part way through execution:

```text
DESCRIBE (SELECT usr FROM events)  -> Code: 47. Unknown expression identifier `usr` ... Maybe you meant: ['user']
DESCRIBE (SELECT * FROM nosuch)    -> Code: 60. Unknown table expression identifier 'nosuch'
```

A query that describes cleanly can still fail when it runs, on a memory limit or a remote server error, and it says nothing about cost.

`EXPLAIN ESTIMATE <query>` returns the parts, rows and marks the query would read, one row per table, which is what separates a primary key lookup from a full scan:

```sql
EXPLAIN ESTIMATE SELECT count() FROM events WHERE id = 42
```

```text
database  table   parts  rows   marks
default   events  1      8192   1
```

Those are estimated reads from [MergeTree](https://clickhouse.com/docs/engines/table-engines/mergetree-family/mergetree) family tables, after primary key and partition pruning. They are not run time and not result size, and other table engines are not covered.

Neither statement runs the query body, but analysis is not always free: `DESCRIBE (SELECT (SELECT sleep(1)))` executes the scalar subquery while analyzing. Both are read-only and work under the default `CLICKHOUSE_ALLOW_WRITE_ACCESS=false`. See the ClickHouse documentation for [EXPLAIN ESTIMATE](https://clickhouse.com/docs/sql-reference/statements/explain#explain-estimate) and [DESCRIBE](https://clickhouse.com/docs/sql-reference/statements/describe-table).

### chDB Tools

* `run_chdb_select_query`
  * Execute SQL queries using [chDB](https://github.com/chdb-io/chdb)'s embedded ClickHouse engine.
  * This tool accepts writes and advertises possible destructive changes regardless of the ClickHouse write and DROP flags.
  * Input: `query` (string): The SQL query to execute.
  * Integers outside `[-9007199254740991, 9007199254740991]` are returned as decimal strings.
  * Query data directly from various sources (files, URLs, databases) without ETL processes.
  * Requires the optional `chdb` extra: `pip install 'mcp-clickhouse[chdb]'`

### Health Check Endpoint

When running with HTTP or SSE transport, a health check endpoint is available at `/health`. This endpoint:
- Returns `200 OK` (body: `OK`) if the server is healthy and can connect to ClickHouse
- Returns `503 Service Unavailable` with a generic error message if the server cannot connect to ClickHouse
- Returns `503` if a ClickHouse probe does not finish within two seconds. Concurrent requests share one in-flight probe
- Reuses a completed probe result for one second, so probes that arrive in quick succession do not each connect to ClickHouse. A failure or a recovery can therefore be reported up to a second late

GET and HEAD requests to the endpoint are intentionally unauthenticated and exempt from Host and Origin validation so orchestrator probes (e.g. Kubernetes liveness/readiness, load balancers) can use runtime-assigned pod or target IPs without extra configuration. `/health` is reserved and cannot be used as the MCP transport path. The response body is deliberately minimal to avoid leaking backend version strings or error details; debug failures via the server logs.

Example:
```bash
curl http://localhost:8000/health
# Response: OK
```

## Security

### ClickHouse tool errors

By default, ClickHouse SQL errors keep the code, message, and symbolic name, such as
`UNKNOWN_DATABASE`. The driver omits the backend URL and the trailing server version.
The message itself can still contain query values, user names, or endpoints.

Connection failures such as a refused connection or a TLS handshake failure return
`Error executing HTTP request`. The cause and any connection hints are in the MCP server log.
Server-side connection logs include the host, port, user, and server version.

Trusted middleware can restore full SQL error text for a request by setting
`{"show_clickhouse_errors": True}` in `CLIENT_CONFIG_OVERRIDES_KEY`. A forwarded DSN
with `show_clickhouse_errors=true` in its query string also restores full text.

### Authentication for HTTP/SSE Transports

When using HTTP or SSE transport, authentication is **required by default**. The `stdio` transport (default) does not require authentication as it only communicates via standard input/output.

Three authentication modes are supported. Pick one:

| Mode                       | When to use                               | Env var                                                                                        |
|----------------------------|-------------------------------------------|------------------------------------------------------------------------------------------------|
| Static bearer token        | Simple deployments, internal services     | `CLICKHOUSE_MCP_AUTH_TOKEN`                                                                    |
| OAuth / OIDC (via FastMCP) | Azure Entra, Google, GitHub, WorkOS, etc. | `FASTMCP_SERVER_AUTH=<provider-class-path>` (+ provider-specific `FASTMCP_SERVER_AUTH_*` vars) |
| Disabled                   | Local development only                    | `CLICKHOUSE_MCP_AUTH_DISABLED=true`                                                            |

Startup fails if none of these are configured for HTTP/SSE transports.

#### Setting Up Authentication

1. Generate a secure token (can be any random string):
   ```bash
   # Using uuidgen (macOS/Linux)
   uuidgen

   # Using openssl
   openssl rand -hex 32
   ```

2. Configure the server with the token:
   ```bash
   export CLICKHOUSE_MCP_AUTH_TOKEN="your-generated-token"
   ```

3. Configure your MCP client to include the token in requests:

   For Claude Desktop with HTTP/SSE transport:
   ```json
   {
     "mcpServers": {
       "mcp-clickhouse": {
         "url": "http://127.0.0.1:8000",
         "headers": {
           "Authorization": "Bearer your-generated-token"
         }
       }
     }
   }
   ```

   Note: the `/health` endpoint is intentionally unauthenticated (see [Health Check Endpoint](#health-check-endpoint) above). To verify that bearer-token auth is actually rejecting unauthenticated requests, hit the MCP endpoint itself e.g. with the MCP Inspector, or by POSTing a JSON-RPC request to `/mcp` with and without the `Authorization` header and confirming the unauthenticated call returns `401`.

#### OAuth / OIDC via FastMCP

For production deployments with identity providers (Azure Entra, Google, GitHub, WorkOS, etc.), delegate authentication to [FastMCP's built-in auth providers](https://gofastmcp.com/servers/auth) instead of using a static token. Set `FASTMCP_SERVER_AUTH` to the **full class path** of a FastMCP auth provider, along with the provider-specific `FASTMCP_SERVER_AUTH_*` variables, and leave `CLICKHOUSE_MCP_AUTH_TOKEN` unset.

FastMCP 4.2 requires Python 3.11 or later. On Python 3.11 and later, mcp-clickhouse
requires FastMCP 4.2.4 or later, which has the OAuth proxy fix. Python 3.10 installs stay
on FastMCP 4.1.x, which lacks it. If your HTTP or SSE server uses an OAuth proxy
provider (`AzureProvider`, `GoogleProvider`, `GitHubProvider`, `DiscordProvider`,
`WorkOSProvider`, `Auth0Provider`, `AWSCognitoProvider`, or `OCIProvider`), use Python
3.11 or later. See [GHSA-78c8-3jhx-5mg7](https://github.com/PrefectHQ/fastmcp/security/advisories/GHSA-78c8-3jhx-5mg7).

Example (Azure Entra):

```bash
export FASTMCP_SERVER_AUTH=fastmcp.server.auth.providers.azure.AzureProvider
export FASTMCP_SERVER_AUTH_AZURE_TENANT_ID="<tenant-id>"
export FASTMCP_SERVER_AUTH_AZURE_CLIENT_ID="<client-id>"
export FASTMCP_SERVER_AUTH_AZURE_CLIENT_SECRET="<client-secret>"
export FASTMCP_SERVER_AUTH_AZURE_BASE_URL="https://mcp.example.com"
export FASTMCP_SERVER_AUTH_AZURE_REQUIRED_SCOPES="read access_as_user"
```

mcp-clickhouse retains these FastMCP 2.14.7 environment prefixes for the FastMCP 4.0.0
built-in providers:

| Provider class path | Provider variable prefix |
|---------------------|--------------------------|
| `fastmcp.server.auth.providers.auth0.Auth0Provider` | `FASTMCP_SERVER_AUTH_AUTH0_` |
| `fastmcp.server.auth.providers.aws.AWSCognitoProvider` | `FASTMCP_SERVER_AUTH_AWS_COGNITO_` |
| `fastmcp.server.auth.providers.azure.AzureProvider` | `FASTMCP_SERVER_AUTH_AZURE_` |
| `fastmcp.server.auth.providers.descope.DescopeProvider` | `FASTMCP_SERVER_AUTH_DESCOPEPROVIDER_` |
| `fastmcp.server.auth.providers.discord.DiscordProvider` | `FASTMCP_SERVER_AUTH_DISCORD_` |
| `fastmcp.server.auth.providers.github.GitHubProvider` | `FASTMCP_SERVER_AUTH_GITHUB_` |
| `fastmcp.server.auth.providers.google.GoogleProvider` | `FASTMCP_SERVER_AUTH_GOOGLE_` |
| `fastmcp.server.auth.providers.introspection.IntrospectionTokenVerifier` | `FASTMCP_SERVER_AUTH_INTROSPECTION_` |
| `fastmcp.server.auth.providers.jwt.JWTVerifier` | `FASTMCP_SERVER_AUTH_JWT_` |
| `fastmcp.server.auth.providers.oci.OCIProvider` | `FASTMCP_SERVER_AUTH_OCI_` |
| `fastmcp.server.auth.providers.scalekit.ScalekitProvider` | `FASTMCP_SERVER_AUTH_SCALEKITPROVIDER_` |
| `fastmcp.server.auth.providers.supabase.SupabaseProvider` | `FASTMCP_SERVER_AUTH_SUPABASE_` |
| `fastmcp.server.auth.providers.workos.WorkOSProvider` | `FASTMCP_SERVER_AUTH_WORKOS_` |
| `fastmcp.server.auth.providers.workos.AuthKitProvider` | `FASTMCP_SERVER_AUTH_AUTHKITPROVIDER_` |

mcp-clickhouse also configures `fastmcp.server.auth.providers.azure.AzureJWTVerifier`
from the `FASTMCP_SERVER_AUTH_AZUREJWT_` prefix. FastMCP 2 had no environment contract
for this verifier. A `TENANT_ID` of `common`, `organizations`, or `consumers` skips the
issuer check, so tokens issued for the app by any Entra tenant are accepted.
In FastMCP 4.2.5 and later, `AzureProvider` also skips the issuer check when
`FASTMCP_SERVER_AUTH_AZURE_TENANT_ID` is `common`, `organizations`, or `consumers`.
It still checks the signing key, app audience, and required scopes. Use a concrete
tenant ID to restrict tokens to one tenant.

mcp-clickhouse also configures `fastmcp.server.auth.providers.keycloak.KeycloakAuthProvider`
from the `FASTMCP_SERVER_AUTH_KEYCLOAK_` prefix. FastMCP 2 had no Keycloak provider.
`REALM_URL`, `BASE_URL`, and `AUDIENCE` are required. `AUDIENCE` takes one value or a JSON
list. `REQUIRED_SCOPES` defaults to `openid`, also when it is set to an empty value.

```bash
export FASTMCP_SERVER_AUTH=fastmcp.server.auth.providers.keycloak.KeycloakAuthProvider
export FASTMCP_SERVER_AUTH_KEYCLOAK_REALM_URL="https://keycloak.example.com/realms/<realm>"
export FASTMCP_SERVER_AUTH_KEYCLOAK_BASE_URL="https://mcp.example.com"
export FASTMCP_SERVER_AUTH_KEYCLOAK_AUDIENCE="https://mcp.example.com"
```

The provider checks access tokens against the realm's signing keys and publishes
protected resource metadata that names the realm as the authorization server, so MCP
clients can start the login on their own. It does not proxy the OAuth flow: clients
register with Keycloak through dynamic client registration or use a pre-registered
client. FastMCP requires Keycloak 26.6.0 or later for dynamic client registration with
MCP clients. Access tokens must carry one of the `AUDIENCE` values in `aud`. Keycloak does
not add this server to `aud` by default. Set `AUDIENCE` to a fixed value that names this
server, for example its `BASE_URL`, and add an Audience protocol mapper with that value as
included custom audience to a client scope that the MCP clients get. For clients that
register dynamically, make it a realm default client scope before they register. Do not
use `account`, because Keycloak puts it in `aud` by default. Tokens must also carry every
required scope, so if your access tokens do not carry `openid` in their `scope` claim, set
`REQUIRED_SCOPES` to scopes they do carry.

Append the uppercase provider field name to the prefix. See the
[FastMCP docs](https://gofastmcp.com/servers/auth) for each provider's configuration
requirements.

##### Accepting tokens from more than one source

Some deployments serve two kinds of callers from one endpoint, for example interactive
MCP clients that sign in through an OAuth proxy and a backend that sends access tokens
it obtained itself. Set `FASTMCP_SERVER_AUTH_VERIFIERS` to a comma-separated list of
token verifier class paths to accept their tokens in addition to the
`FASTMCP_SERVER_AUTH` provider. mcp-clickhouse combines them with FastMCP's
[`MultiAuth`](https://gofastmcp.com/servers/auth/multi-auth).

Example (Entra OAuth proxy for MCP clients, plus Entra access tokens such as
On-Behalf-Of tokens from a backend, both for one app registration):

```bash
export FASTMCP_SERVER_AUTH=fastmcp.server.auth.providers.azure.AzureProvider
export FASTMCP_SERVER_AUTH_AZURE_TENANT_ID="<tenant-id>"
export FASTMCP_SERVER_AUTH_AZURE_CLIENT_ID="<client-id>"
export FASTMCP_SERVER_AUTH_AZURE_CLIENT_SECRET="<client-secret>"
export FASTMCP_SERVER_AUTH_AZURE_BASE_URL="https://mcp.example.com"
export FASTMCP_SERVER_AUTH_AZURE_REQUIRED_SCOPES="mcp.read"

export FASTMCP_SERVER_AUTH_VERIFIERS=fastmcp.server.auth.providers.azure.AzureJWTVerifier
export FASTMCP_SERVER_AUTH_AZUREJWT_TENANT_ID="<tenant-id>"
export FASTMCP_SERVER_AUTH_AZUREJWT_CLIENT_ID="<client-id>"
export FASTMCP_SERVER_AUTH_AZUREJWT_REQUIRED_SCOPES="mcp.read"
```

- The `FASTMCP_SERVER_AUTH` provider is tried first, then each verifier in the listed
  order. The first one that accepts the token wins, so every entry is a trust source:
  a token valid for any of them reaches the tools.
- The `FASTMCP_SERVER_AUTH` provider's required scopes apply to tokens from every
  source, whether the primary provider is an OAuth provider or a token verifier.
  An OAuth primary keeps its routes and discovery metadata. A token-verifier primary
  serves no OAuth routes.
- Each entry must be a `TokenVerifier` subclass and is configured from its own prefix,
  exactly as it would be under `FASTMCP_SERVER_AUTH`. A class can therefore appear only
  once across `FASTMCP_SERVER_AUTH` and `FASTMCP_SERVER_AUTH_VERIFIERS`.
- `FASTMCP_SERVER_AUTH_VERIFIERS` extends the FastMCP provider mode only. It is rejected
  together with `CLICKHOUSE_MCP_AUTH_TOKEN` or `CLICKHOUSE_MCP_AUTH_DISABLED=true`.

Auth values set directly in the process environment take precedence case-insensitively.
The default `.env` load starts at the installed `mcp_clickhouse` package directory,
resolves symlinks first, and walks upward to the filesystem root. It loads the first
`.env` it finds and loads nothing if there is none. It never reads the working
directory, regardless of how the server is launched. A source checkout normally finds
the repository root `.env`. That file may also provide `FASTMCP_SERVER_AUTH` and its
provider fields. Its values take precedence over the explicit or compatibility auth
file.
For FastMCP 2 compatibility, mcp-clickhouse reads missing provider fields from `.env`
in the working directory, but that compatibility fallback cannot select
`FASTMCP_SERVER_AUTH` or `FASTMCP_SERVER_AUTH_VERIFIERS`. A process-set `FASTMCP_ENV_FILE` replaces that compatibility
fallback and may provide both the selector and provider fields. Set it before startup.
The mcp-clickhouse compatibility loader reads only `FASTMCP_SERVER_AUTH` and
`FASTMCP_SERVER_AUTH_*` from that file, so it cannot inject `CLICKHOUSE_*` settings.
FastMCP 4 may use the same file for its own broader settings. A custom provider receives
no environment-derived constructor arguments and must support no-argument construction.

Treat both discovered and working-directory `.env` files as trusted authentication
configuration. Anyone who can create or write a `.env` in any directory from the package
directory up to the filesystem root can control which file is discovered, select the
provider, and set its fields. Anyone who can write the working-directory file controls every provider
field absent from the process and discovered configuration, including signing keys,
issuers and endpoints, and client secrets. A process-set `FASTMCP_ENV_FILE` that points
to an operator-owned file disables the working-directory fallback.

FastMCP 4 changed the default OAuth proxy client store. Deployments that relied on
FastMCP 2's default OAuth proxy storage must have clients register and authorize again.
Compatible custom storage, static bearer tokens, and JWT verification are unaffected.

#### Development Mode (Disabling Authentication)

For local development and testing only, you can disable authentication by setting:
```bash
export CLICKHOUSE_MCP_AUTH_DISABLED=true
export CLICKHOUSE_MCP_ALLOWED_HOSTS=127.0.0.1:8000,localhost:8000
```

**WARNING:** Only use this for local development. Do not disable authentication when the server is exposed to any network.

## Configuration

This MCP server supports both ClickHouse and chDB. You can enable either or both depending on your needs.
Python 3.10 through 3.15 are supported. Python 3.12 is recommended for local launches.
chDB supports Python 3.10 through 3.14. On Python 3.15, the `chdb` extra skips
installing chDB through a dependency marker. Python 3.15 installs currently build
`lz4` and `PyYAML` from source, with or without the `chdb` extra. A C compiler is
required for `lz4`.

1. Open the Claude Desktop configuration file located at:
   * On macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
   * On Windows: `%APPDATA%/Claude/claude_desktop_config.json`

2. Add the following:

```json
{
  "mcpServers": {
    "mcp-clickhouse": {
      "command": "uv",
      "args": [
        "run",
        "--with",
        "mcp-clickhouse",
        "--python",
        "3.12",
        "mcp-clickhouse"
      ],
      "env": {
        "CLICKHOUSE_HOST": "<clickhouse-host>",
        "CLICKHOUSE_PORT": "<clickhouse-port>",
        "CLICKHOUSE_USER": "<clickhouse-user>",
        "CLICKHOUSE_PASSWORD": "<clickhouse-password>",
        "CLICKHOUSE_ROLE": "<clickhouse-role>",
        "CLICKHOUSE_SECURE": "true",
        "CLICKHOUSE_VERIFY": "true",
        "CLICKHOUSE_CONNECT_TIMEOUT": "30"
      }
    }
  }
}
```

Update the environment variables to point to your own ClickHouse service.

Or, if you'd like to try it out with the [ClickHouse SQL Playground](https://sql.clickhouse.com/), you can use the following config:

```json
{
  "mcpServers": {
    "mcp-clickhouse": {
      "command": "uv",
      "args": [
        "run",
        "--with",
        "mcp-clickhouse",
        "--python",
        "3.12",
        "mcp-clickhouse"
      ],
      "env": {
        "CLICKHOUSE_HOST": "sql-clickhouse.clickhouse.com",
        "CLICKHOUSE_PORT": "8443",
        "CLICKHOUSE_USER": "demo",
        "CLICKHOUSE_PASSWORD": "",
        "CLICKHOUSE_SECURE": "true",
        "CLICKHOUSE_VERIFY": "true",
        "CLICKHOUSE_CONNECT_TIMEOUT": "30"
      }
    }
  }
}
```

For chDB (embedded ClickHouse engine), add the following configuration:

```json
{
  "mcpServers": {
    "mcp-clickhouse": {
      "command": "uv",
      "args": [
        "run",
        "--with",
        "mcp-clickhouse[chdb]",
        "--python",
        "3.12",
        "mcp-clickhouse"
      ],
      "env": {
        "CHDB_ENABLED": "true",
        "CLICKHOUSE_ENABLED": "false",
        "CHDB_DATA_PATH": "/path/to/chdb/data"
      }
    }
  }
}
```

You can also enable both ClickHouse and chDB simultaneously:

```json
{
  "mcpServers": {
    "mcp-clickhouse": {
      "command": "uv",
      "args": [
        "run",
        "--with",
        "mcp-clickhouse[chdb]",
        "--python",
        "3.12",
        "mcp-clickhouse"
      ],
      "env": {
        "CLICKHOUSE_HOST": "<clickhouse-host>",
        "CLICKHOUSE_PORT": "<clickhouse-port>",
        "CLICKHOUSE_USER": "<clickhouse-user>",
        "CLICKHOUSE_PASSWORD": "<clickhouse-password>",
        "CLICKHOUSE_SECURE": "true",
        "CLICKHOUSE_VERIFY": "true",
        "CLICKHOUSE_CONNECT_TIMEOUT": "30",
        "CHDB_ENABLED": "true",
        "CHDB_DATA_PATH": "/path/to/chdb/data"
      }
    }
  }
}
```

3. Locate the command entry for `uv` and replace it with the absolute path to the `uv` executable. This ensures that the correct version of `uv` is used when starting the server. On a mac, you can find this path using `which uv`.

4. Restart Claude Desktop to apply the changes.

### Optional Write Access

By default, this MCP enforces read-only queries so that accidental mutations cannot happen during exploration. To allow DDL or INSERT statements, set the `CLICKHOUSE_ALLOW_WRITE_ACCESS` environment variable to `true`. The server keeps enforcing read-only mode if the ClickHouse instance itself disallows writes.

Read-only mode still permits the ClickHouse user to cancel its own queries, including queries from other connections using the same user. Use a dedicated ClickHouse user even in read-only mode. Use separate ClickHouse users for workloads that must not cancel each other's queries.

### Destructive Operation Protection

Even when write access is enabled (`CLICKHOUSE_ALLOW_WRITE_ACCESS=true`), destructive operations require an additional opt-in flag for safety. The check covers any `DROP` statement (including the `ALTER TABLE ... DROP PARTITION` / `DROP PART` / `DROP COLUMN` clauses), any `TRUNCATE`, `DELETE` and `UPDATE` (both the lightweight statements and the `ALTER TABLE ... DELETE` / `ALTER TABLE ... UPDATE` mutations), `REPLACE TABLE`, `CREATE OR REPLACE`, `ALTER TABLE ... REPLACE PARTITION`, `ALTER TABLE ... CLEAR COLUMN` / `CLEAR INDEX` / `CLEAR PROJECTION`, `OPTIMIZE ... DEDUPLICATE`, `ALTER TABLE ... MODIFY TTL` / `MATERIALIZE TTL`, `MODIFY/ALTER COLUMN` with `TTL`, and `DETACH ... PERMANENTLY`. This also blocks `MODIFY COLUMN c REMOVE TTL`. Keywords inside string literals, quoted identifiers, SQL comments, and `{name:Type}` parameter names are ignored, so they neither trigger the check nor hide a statement from it.

This check runs in the MCP server and is a best-effort guard against accidents. It is not a security boundary. The security boundary is the ClickHouse user's grants. Read-only mode (the default) is enforced server-side via `readonly=1`. The destructive-operation gate is not server-enforced.

For write mode, give the MCP server a dedicated ClickHouse user with only the privileges it needs:

```sql
CREATE USER mcp_agent IDENTIFIED BY '...';
GRANT SELECT, INSERT, CREATE TABLE, ALTER ADD COLUMN ON mydb.* TO mcp_agent;
GRANT SELECT ON system.processes TO mcp_agent;
```

The `system.processes` grant lets the server cancel the user's queries on timeout and on result truncation.

Data-changing operations that require privileges outside these grants fail server-side with `ACCESS_DENIED`, regardless of MCP flags. The server settings `max_table_size_to_drop` and `max_partition_size_to_drop` can also cap blast radius if pinned with settings constraints.

To enable destructive operations, set both flags:
```json
"env": {
  "CLICKHOUSE_ALLOW_WRITE_ACCESS": "true",
  "CLICKHOUSE_ALLOW_DROP": "true"
}
```

This two-tier approach makes accidental deletion difficult:
- **Write operations** (INSERT, CREATE, ALTER ADD COLUMN) require `CLICKHOUSE_ALLOW_WRITE_ACCESS=true`
- **Destructive operations** (DROP, TRUNCATE, DELETE, UPDATE, and the rest of the list above) additionally require `CLICKHOUSE_ALLOW_DROP=true`

### Running Without uv (Using System Python)

If you prefer to use the system Python installation instead of uv, you can install the package from PyPI and run it directly:

1. Install the package using pip:
   ```bash
   python3 -m pip install mcp-clickhouse
   ```

   To install chDB support as well:
   ```bash
   python3 -m pip install 'mcp-clickhouse[chdb]'
   ```

   To upgrade to the latest version:
   ```bash
   python3 -m pip install --upgrade mcp-clickhouse
   ```

2. Update your Claude Desktop configuration to use Python directly:

```json
{
  "mcpServers": {
    "mcp-clickhouse": {
      "command": "python3",
      "args": [
        "-m",
        "mcp_clickhouse.main"
      ],
      "env": {
        "CLICKHOUSE_HOST": "<clickhouse-host>",
        "CLICKHOUSE_PORT": "<clickhouse-port>",
        "CLICKHOUSE_USER": "<clickhouse-user>",
        "CLICKHOUSE_PASSWORD": "<clickhouse-password>",
        "CLICKHOUSE_SECURE": "true",
        "CLICKHOUSE_VERIFY": "true",
        "CLICKHOUSE_CONNECT_TIMEOUT": "30"
      }
    }
  }
}
```

Alternatively, you can use the installed script directly:

```json
{
  "mcpServers": {
    "mcp-clickhouse": {
      "command": "mcp-clickhouse",
      "env": {
        "CLICKHOUSE_HOST": "<clickhouse-host>",
        "CLICKHOUSE_PORT": "<clickhouse-port>",
        "CLICKHOUSE_USER": "<clickhouse-user>",
        "CLICKHOUSE_PASSWORD": "<clickhouse-password>",
        "CLICKHOUSE_SECURE": "true",
        "CLICKHOUSE_VERIFY": "true",
        "CLICKHOUSE_CONNECT_TIMEOUT": "30"
      }
    }
  }
}
```

Note: Make sure to use the full path to the Python executable or the `mcp-clickhouse` script if they are not in your system PATH. You can find the paths using:
- `which python3` for the Python executable
- `which mcp-clickhouse` for the installed script

## Persistent memory with Loom

This server keeps nothing between sessions. An agent that works out how a metric is
computed, which table holds a flag, or that a column stores cents has to work it out
again in its next session. [Loom](https://github.com/ClickHouse/loom) is an MCP memory
server: connect it next to this one and the agent can save what it learned about a
database, then recall it in a later session or from another agent. The two servers
do not talk to each other, and this server needs no configuration change.

Memory is for what agents find out while they work and nobody has written down. A rule
that is already known, such as a metric definition the team agrees on, belongs in
[`AGENTS.ROOT`](#agents-schema-discovery): agents read it there for less than recalling
it from Loom costs, and answer just as well.

### Connect both servers

In Claude Code, for example, a project's `.mcp.json` lists both:

```json
{
  "mcpServers": {
    "mcp-clickhouse": {
      "command": "uv",
      "args": ["run", "--with", "mcp-clickhouse", "--python", "3.12", "mcp-clickhouse"],
      "env": {
        "CLICKHOUSE_HOST": "<clickhouse-host>",
        "CLICKHOUSE_USER": "<clickhouse-user>",
        "CLICKHOUSE_PASSWORD": "<clickhouse-password>"
      }
    },
    "loom": {
      "type": "http",
      "url": "https://<loom-host>/mcp",
      "headers": { "Authorization": "Bearer ${LOOM_API_KEY}" }
    }
  }
}
```

Loom's [MCP client guide](https://github.com/ClickHouse/loom/blob/main/docs/features/integrations/mcp-clients.md)
covers other clients, including stdio-only ones. Agents share what they save when their
Loom tokens grant the same namespace, for example tokens minted with
`loom mint-token --subject <agent> --org <org> --namespaces <namespace> --roles writer`.

### Tell the agent when to recall and save

Add these lines to the agent's instructions (`AGENTS.md`, `CLAUDE.md` or the system
prompt). The first paragraph helps any agent that uses this server, with or without
Loom: it replaces a listing of every table with a lookup of the ones the task needs.
The second tells the agent when to recall, how to check what it recalled and when to
save.

```text
Look up only the tables the task needs, with one query on `system.columns` (database,
table, name, type, comment) rather than listing every table, and write each table as
`<database>.<table>`.

You also have Loom, a memory shared with other agents that holds what earlier sessions
learned about the database: metric definitions, join paths, gotchas such as units, and
queries that worked. Loom's server instructions carry the memories it recalled at
session start; if they do not cover the task, search Loom before you explore the
database, and read every memory it returns that bears on the task. Treat a recalled
fact as a lead, not as truth: before
you rely on it, include the tables it names in your schema lookup. In the same message
as the query that answers the task, save what a future session would need and could
not read from the schema itself, one fact per memory, under a key such as
`clickhouse/<database>/<topic>`, and update every memory that repeats a fact that
turned out wrong. Never save query results, row values or personal data.
```

### What memory does not do

- **It does not check ClickHouse grants.** Anyone who can read the Loom namespace can
  read what was saved there, including a description of a table they cannot query.
  ClickHouse still refuses the query itself. Pick a namespace whose readers may see the
  schema it describes, and keep query results, row values and personal data out of it.
- **It does not follow schema changes.** A memory says what was true when it was saved.
  The instructions above tell the agent to check a recalled fact against the live schema
  and to correct every memory that repeats it. That check reads the columns' comments
  from `system.columns`, so when a column changes meaning without changing its name, say
  so in a column comment (`ALTER TABLE ... COMMENT COLUMN`): the comment is what reaches
  the agent.
- **It does not make a session cheaper.** Loom's tool descriptions travel with every
  request, and the agent writes what it saves. A session that is handed the same context
  in its prompt or in `AGENTS.ROOT` costs less and finishes sooner. Against a session
  with no context, a Loom session costs about a tenth more and finishes about as fast,
  and it is the one that gets the answer right. Memory pays off when nobody restates or
  curates that context. The largest saving in discovery comes from the first paragraph
  above, with or without memory.
- **It does not tell a rule from a guess.** An agent that was never told a rule may guess
  it and save the guess, and the next agent reads that memory as fact. `AGENTS.ROOT`
  holds what a team publishes and reviews, such as dbt or LookML metadata, and agents
  read it without writing it, so a rule the schema does not show belongs there.

## Custom Middleware

You can add custom middleware to the MCP server without modifying the source code. FastMCP provides a middleware system that allows you to intercept and process MCP protocol messages (tool calls, resource reads, prompts, etc.).

### How to Use

1. Create a Python module with middleware classes extending `Middleware` and a `setup_middleware(mcp)` function:

```python
# my_middleware.py
import logging
from fastmcp.server.middleware import Middleware, MiddlewareContext, CallNext

logger = logging.getLogger("my-middleware")

class LoggingMiddleware(Middleware):
    """Log all tool calls."""
    
    async def on_call_tool(self, context: MiddlewareContext, call_next: CallNext):
        tool_name = context.message.name if hasattr(context.message, 'name') else 'unknown'
        logger.info(f"Calling tool: {tool_name}")
        result = await call_next(context)
        logger.info(f"Tool {tool_name} completed")
        return result

def setup_middleware(mcp):
    """Register middleware with the MCP server."""
    mcp.add_middleware(LoggingMiddleware())
```

2. Set the `MCP_MIDDLEWARE_MODULE` environment variable to the module name (without `.py` extension):

```json
{
  "mcpServers": {
    "mcp-clickhouse": {
      "command": "uv",
      "args": ["run", "--with", "mcp-clickhouse", "--python", "3.12", "mcp-clickhouse"],
      "env": {
        "CLICKHOUSE_HOST": "<clickhouse-host>",
        "CLICKHOUSE_USER": "<clickhouse-user>",
        "CLICKHOUSE_PASSWORD": "<clickhouse-password>",
        "MCP_MIDDLEWARE_MODULE": "my_middleware"
      }
    }
  }
}
```

3. Ensure your middleware module is in Python's import path (e.g., in the same directory where the MCP server runs, or installed as a package).

### Example Middleware

An example middleware module is provided in `example_middleware.py` showing common patterns:
- Logging all MCP requests
- Logging tool calls specifically
- Measuring request processing time

To use the example:
```json
"env": {
  "MCP_MIDDLEWARE_MODULE": "example_middleware"
}
```

### Middleware Capabilities

The `Middleware` base class provides hooks for different MCP operations:

- `on_message(context, call_next)` - Called for all messages
- `on_request(context, call_next)` - Called for all requests
- `on_notification(context, call_next)` - Called for all notifications
- `on_call_tool(context, call_next)` - Called when a tool is executed
- `on_read_resource(context, call_next)` - Called when a resource is read
- `on_get_prompt(context, call_next)` - Called when a prompt is retrieved
- `on_list_tools(context, call_next)` - Called when listing tools
- `on_list_resources(context, call_next)` - Called when listing resources
- `on_list_resource_templates(context, call_next)` - Called when listing resource templates
- `on_list_prompts(context, call_next)` - Called when listing prompts

Each hook receives a `MiddlewareContext` object containing the message and metadata, and a `call_next` function to continue the pipeline.

### Dynamic Client Configuration via Context State

Middleware can override ClickHouse client configuration on a per-request basis using the `CLIENT_CONFIG_OVERRIDES_KEY` context state key. The server merges these overrides with the base configuration from environment variables.

```python
from fastmcp.server.dependencies import get_context
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from mcp_clickhouse.mcp_server import CLIENT_CONFIG_OVERRIDES_KEY


class ClientConfigMiddleware(Middleware):
    async def on_call_tool(self, context: MiddlewareContext, call_next: CallNext):
        ctx = get_context()
        await ctx.set_state(
            CLIENT_CONFIG_OVERRIDES_KEY,
            {
                "connect_timeout": 60,
                "send_receive_timeout": 120,
            },
            serializable=False,
        )
        return await call_next(context)
```

This enables advanced use cases like dynamic timeout adjustments, tenant-specific routing, or per-user connection settings.

The state value must be a dictionary. Nested `settings` and `generic_args` values must be
mappings and are merged with the base configuration. Invalid values fail the tool call before
a ClickHouse client is created. `CLICKHOUSE_ROLE` remains active unless the override explicitly
supplies `settings.role`. Top-level `role` and `ch_role` keys, plus the same keys under
`generic_args`, are rejected.

Set `verify`, `ca_cert`, `client_cert`, `client_cert_key`, `tls_mode`, `server_host_name`,
and `pool_mgr` only as top-level overrides. They cannot be nested under `generic_args`. A
custom `pool_mgr` cannot be combined with managed CA or client certificate settings. DSN query
parameters cannot set these keys, and a DSN cannot select the chdb backend. Use explicit
top-level `host`, `port`, `username`, `password`, `database`, and `secure` overrides to change
the connection. A forwarded DSN does not replace populated base connection fields or select
TLS. It can fill empty fields and supply supported query parameters such as `query_limit`.
`secure` and `verify` overrides accept booleans or the same true and false spellings as
`CLICKHOUSE_SECURE` and `CLICKHOUSE_VERIFY`. Strings are trimmed and case-insensitive.
`verify` also accepts `proxy`, which keeps certificate verification enabled and selects
`tls_mode: proxy` when `tls_mode` is unset. A `secure` override selects the matching
`https` or `http` interface and does not change the port. An explicit `interface` override
must be `http` or `https` and agree with `secure`. After merging overrides, mutual TLS mode
with a client certificate omits the password. `proxy` and `strict` modes use Basic
authentication with the environment password unless the override supplies its own credentials.

Treat these overrides as trusted middleware input. Middleware must authenticate and authorize
request-derived values before setting them. Use `serializable=False` so FastMCP keeps the
value in request-local state. The default `serializable=True` stores session state and is
rejected by the server. The server snapshots the value before dispatching blocking database
work. Do not store tenant data in session-scoped Context state. A rejected session-scoped
override remains attached to a legacy MCP session and causes later tool calls in that session
to fail until the client reconnects. A per-request ClickHouse role is connection configuration,
not a tenant authorization boundary. Enforce tenant isolation with ClickHouse users, roles,
and grants.

## Development

1. In `test-services` directory run `docker compose up -d` to start the ClickHouse cluster.

2. Add the following variables to a `.env` file in the root of the repository.

*Note: The use of the `default` user in this context is intended solely for local development purposes.*

```bash
CLICKHOUSE_HOST=localhost
CLICKHOUSE_PORT=8123
CLICKHOUSE_USER=default
CLICKHOUSE_PASSWORD=clickhouse
```

3. Run `uv sync --locked --extra dev` to install the dependencies. On Python 3.10 through 3.14, add `--extra chdb` for chDB development. To install `uv` follow the instructions [here](https://docs.astral.sh/uv/). Then do `source .venv/bin/activate`.

4. For easy testing with the MCP Inspector, run `uv run fastmcp dev inspector mcp_clickhouse/mcp_server.py:mcp` to start the MCP server.

5. To test with HTTP transport and the health check endpoint:
   ```bash
   # For development, disable authentication
   CLICKHOUSE_MCP_SERVER_TRANSPORT=http CLICKHOUSE_MCP_AUTH_DISABLED=true CLICKHOUSE_MCP_ALLOWED_HOSTS=127.0.0.1:8000,localhost:8000 python -m mcp_clickhouse.main

   # Or with authentication (generate a token first)
   CLICKHOUSE_MCP_SERVER_TRANSPORT=http CLICKHOUSE_MCP_AUTH_TOKEN="your-token" python -m mcp_clickhouse.main

   # Then in another terminal:
   curl http://localhost:8000/health
   ```

### Code layout

The package uses a flat module layout. Start with [mcp_server.py](mcp_clickhouse/mcp_server.py)
for server assembly and registration, then follow the implementation into its owning module.

| Module | Responsibility |
|--------|----------------|
| [mcp_server.py](mcp_clickhouse/mcp_server.py), [main.py](mcp_clickhouse/main.py) | Startup assembly, tool and prompt registration, shutdown coordination, and CLI startup |
| [clients.py](mcp_clickhouse/clients.py) | Request configuration, cached ClickHouse connections, and client leases |
| [queries.py](mcp_clickhouse/queries.py) | Query execution, cancellation, and destructive-operation guards |
| [metadata.py](mcp_clickhouse/metadata.py) | Database and table discovery, metadata models, and pagination |
| [chdb_backend.py](mcp_clickhouse/chdb_backend.py), [chdb_prompt.py](mcp_clickhouse/chdb_prompt.py) | Optional chDB initialization, query execution, and prompt content |
| [health.py](mcp_clickhouse/health.py), [executors.py](mcp_clickhouse/executors.py) | Health probes and caching, and the worker pools used by server operations |
| [auth.py](mcp_clickhouse/auth.py), [transport.py](mcp_clickhouse/transport.py), [http_security.py](mcp_clickhouse/http_security.py) | Dotenv loading, authentication, HTTP/SSE app construction, and Host/Origin validation |
| [mcp_env.py](mcp_clickhouse/mcp_env.py), [serialization.py](mcp_clickhouse/serialization.py) | Environment configuration and JSON result encoding |
| [mcp_middleware_hook.py](mcp_clickhouse/mcp_middleware_hook.py), [skills_advisor.py](mcp_clickhouse/skills_advisor.py) | Custom middleware loading and server instructions |

Each server assembly owns its worker pools, client cache, active queries, pagination cache,
health state, and chDB backend. Worker and client cleanup runs at process exit. Package imports
initialize the default server, including when first importing an extracted module.

In tests, patch the module or owner instance where the code reads a dependency. For example,
patch `mcp_clickhouse.clients.clickhouse_connect.get_client` for client creation. Compatibility
imports in `mcp_server.py` can be separate bindings from the ones an implementation uses.

### Environment Variables

Configuration is split into **independent** groups. Mixing them up is a common cause of hard-to-debug connection failures:

| Group | Variables | Controls |
|-------|-----------|----------|
| **ClickHouse database connection** | `CLICKHOUSE_HOST`, `CLICKHOUSE_PORT`, `CLICKHOUSE_SECURE`, `CLICKHOUSE_VERIFY`, certificate variables | How **this MCP server** connects to your ClickHouse cluster over the **HTTP interface** |
| **MCP server / transport** | `CLICKHOUSE_MCP_*`, `FASTMCP_SERVER_AUTH`, `FASTMCP_SERVER_AUTH_*`, `FASTMCP_ENV_FILE` | MCP transport, authentication, and query-tool execution limits |
| **Middleware / chDB** | `MCP_MIDDLEWARE_MODULE`, `CHDB_*` | Optional extensions |

> [!IMPORTANT]
> `CLICKHOUSE_SECURE`, `CLICKHOUSE_VERIFY`, `CLICKHOUSE_CA_CERT`, `CLICKHOUSE_CLIENT_CERT`, `CLICKHOUSE_CLIENT_CERT_KEY`, `CLICKHOUSE_TLS_MODE`, and `CLICKHOUSE_PORT` apply to the outbound **ClickHouse database** connection only. They do **not** configure TLS, client certificates, ports, or authentication for the inbound MCP HTTP/SSE endpoint.
>
> Example: if the MCP server runs in Kubernetes behind an ingress that terminates TLS, that is an **MCP transport** concern. Keep `CLICKHOUSE_SECURE` aligned with how the pod reaches ClickHouse itself (HTTPS → `true`, plain HTTP → `false`). Setting `CLICKHOUSE_SECURE=false` because the MCP server is behind an ingress will make the server dial ClickHouse over HTTP—often against an HTTPS-only port—and produce opaque HTTP/TLS errors in the server logs.

#### ClickHouse database connection

These variables configure the [clickhouse-connect](https://clickhouse.com/docs/en/integrations/python) HTTP client and the behavior of ClickHouse-backed tools such as `run_query`, `list_databases`, and `list_tables`.
mcp-clickhouse requires clickhouse-connect 1.x, starting with 1.7.0.

##### Required Variables

* `CLICKHOUSE_HOST`: The hostname of your ClickHouse server (database endpoint, not the MCP server bind address)
* `CLICKHOUSE_USER`: The username for **ClickHouse** authentication
* `CLICKHOUSE_PASSWORD`: The password for **ClickHouse** authentication
  * Required unless `CLICKHOUSE_CLIENT_CERT` uses `"mutual"` TLS mode. Mutual mode uses certificate authentication and omits the password.

> [!CAUTION]
> It is important to treat your MCP database user as you would any external client connecting to your database, granting only the minimum necessary privileges required for its operation. The use of default or administrative users should be strictly avoided at all times.

##### Optional Variables

`CLICKHOUSE_SECURE` and `CLICKHOUSE_VERIFY` both accept `1`, `on`, `true`, `y`, and `yes` for true, and `0`, `off`, `false`, `n`, and `no` for false. Values are trimmed and case-insensitive. Blank values are treated as unset. `CLICKHOUSE_VERIFY` also accepts `proxy`. Invalid values cause a startup error when ClickHouse is enabled.

* `CLICKHOUSE_PORT`: HTTP interface port of your ClickHouse server
  * Default: `8443` if `CLICKHOUSE_SECURE=true`, `8123` if `CLICKHOUSE_SECURE=false`
  * Usually doesn't need to be set unless using a non-standard port
  * **Must be an HTTP interface port**, not the native TCP protocol port used by `clickhouse-client`
  * Common values:
    * HTTP: `8123` (plain) / `8443` (TLS) — used by this server and ClickHouse Cloud HTTPS
    * Native TCP (not supported here): `9000` (plain) / `9440` (TLS) — used by `clickhouse-client`
  * If the server responds with `Port 9000 is for clickhouse-client program`, you are pointed at the native protocol; switch to the HTTP port (`8123`/`8443` or your deployment's HTTP mapping)
* `CLICKHOUSE_ROLE`: The ClickHouse role to use for authentication
  * Default: None
  * Set this if your user requires a specific role
* `CLICKHOUSE_SECURE`: Enable HTTPS **for the ClickHouse database connection** (not for MCP clients)
  * Default: `"true"`
  * Set to `"false"` only when the MCP server reaches ClickHouse over plain HTTP (typical for local Docker Compose on port `8123`)
  * Leave `"true"` for ClickHouse Cloud and any HTTPS database endpoint—even if the MCP server itself is exposed via HTTP, stdio, or an ingress that terminates TLS separately
  * Mismatching this flag with the database port (e.g. `CLICKHOUSE_SECURE=false` against port `8443`) is a frequent setup mistake and usually surfaces as confusing HTTP client errors rather than a clear "wrong scheme" message
* `CLICKHOUSE_VERIFY`: Enable/disable SSL certificate verification for the **ClickHouse** HTTPS connection
  * Default: `"true"`
  * Set to `"false"` to disable certificate verification (not recommended for production)
  * Set to `"proxy"` to keep certificate verification enabled and select proxy TLS mode when `CLICKHOUSE_TLS_MODE` is unset.
  * TLS certificates: The package uses your operating system trust store via `truststore.inject_into_ssl()` at startup. Python's default SSL handling is used if injection is disabled with `MCP_CLICKHOUSE_TRUSTSTORE_DISABLE=1` or fails.
* `MCP_CLICKHOUSE_TRUSTSTORE_DISABLE`: Disable the process-wide operating system trust store integration for TLS
  * Default: unset (trust store integration is enabled)
  * Set to exactly `"1"` before startup to skip `truststore.inject_into_ssl()` and use Python's default SSL certificate handling. Other values do not disable the integration.
  * This does not disable certificate verification. `CLICKHOUSE_VERIFY` still controls verification for the ClickHouse HTTPS connection.
* `CLICKHOUSE_CA_CERT`: Path to a PEM CA certificate bundle for the **ClickHouse** HTTPS connection
  * Default: None (uses the operating system trust store unless truststore injection is disabled or fails)
  * Use this by itself when a ClickHouse server or private proxy presents a certificate signed by a private CA. This changes server certificate verification and does not enable client certificate authentication.
  * Requires `CLICKHOUSE_SECURE=true` and either `CLICKHOUSE_VERIFY=true` or `CLICKHOUSE_VERIFY=proxy`.
* `CLICKHOUSE_CLIENT_CERT`: Path to a PEM client certificate for the **ClickHouse** HTTPS connection
  * Default: None
  * The file may also contain the private key. Otherwise set `CLICKHOUSE_CLIENT_CERT_KEY`.
  * The ClickHouse user still comes from `CLICKHOUSE_USER`.
* `CLICKHOUSE_CLIENT_CERT_KEY`: Path to the PEM private key for `CLICKHOUSE_CLIENT_CERT`
  * Default: None
  * Optional when the private key is included in the client certificate file
  * Cannot be used without `CLICKHOUSE_CLIENT_CERT`
* `CLICKHOUSE_TLS_MODE`: How clickhouse-connect uses `CLICKHOUSE_CLIENT_CERT`
  * If unset with a client certificate, the mode defaults to `"mutual"`, or to `"proxy"` with `CLICKHOUSE_VERIFY=proxy`.
  * `"mutual"`: Use the client certificate for ClickHouse X.509 user authentication. `CLICKHOUSE_PASSWORD` is optional and is not sent.
  * `"proxy"`: Present the client certificate to a TLS-terminating proxy, then use ClickHouse Basic authentication. `CLICKHOUSE_PASSWORD` is required.
  * `"strict"`: Present the client certificate because the ClickHouse server requires one at the TLS layer, then use ClickHouse Basic authentication. `CLICKHOUSE_PASSWORD` is required. This mode does not strengthen server certificate verification. `CLICKHOUSE_VERIFY` controls that verification.
  * clickhouse-connect treats `"proxy"` and `"strict"` identically. The two names document intent.
  * Values are trimmed and case-insensitive. A blank value is treated as unset. Other values are rejected before a ClickHouse client is created, on the first ClickHouse tool call or `/health` probe.
  * Setting `CLICKHOUSE_TLS_MODE` explicitly requires `CLICKHOUSE_CLIENT_CERT`. All client certificate options require `CLICKHOUSE_SECURE=true`.
* `CLICKHOUSE_SERVER_HOST_NAME`: Server hostname for SNI override and certificate validation on the **ClickHouse** connection
  * Default: None (uses the connection hostname)
  * This is useful when connecting through proxies or load balancers where the certificate hostname differs from the connection hostname. When set, this hostname will be used for both SNI (Server Name Indication) during the TLS handshake and for certificate hostname validation.
* `CLICKHOUSE_PROXY_PATH`: URL path prefix for the ClickHouse HTTP endpoint
  * Default: None
  * Set this when the ClickHouse HTTP interface is exposed behind a reverse proxy under a path prefix (for example, `/clickhouse`)
* `CLICKHOUSE_CONNECT_TIMEOUT`: Connection timeout in seconds for the **ClickHouse** client
  * Default: `"30"`
  * Increase this value if you experience connection timeouts
* `CLICKHOUSE_SEND_RECEIVE_TIMEOUT`: Send/receive timeout in seconds for the **ClickHouse** client
  * Default: the lower of `300` or `CLICKHOUSE_MCP_QUERY_TIMEOUT + 5`, so worker threads unblock shortly after a query timeout
  * If explicitly set, the value is used as-is (e.g. `"300"` for long-running queries)
* `CLICKHOUSE_DATABASE`: Default ClickHouse database to use
  * Default: None (uses server default)
  * Set this to automatically connect to a specific database
* `CLICKHOUSE_ENABLED`: Enable/disable ClickHouse database tools
  * Default: `"true"`
  * Set to `"false"` to disable ClickHouse tools when using chDB only
* `CLICKHOUSE_ALLOW_WRITE_ACCESS`: Allow write operations (DDL and DML) against ClickHouse
  * Default: `"false"`
  * Set to `"true"` to allow non-destructive DDL and DML (CREATE, INSERT, ALTER ADD COLUMN). Destructive statements additionally need `CLICKHOUSE_ALLOW_DROP=true`
  * When disabled (default), queries run with `readonly=1` setting to prevent data modifications
* `CLICKHOUSE_ALLOW_DROP`: Allow destructive operations (any `DROP` or `TRUNCATE`, `DELETE` and `UPDATE` including the `ALTER TABLE` variants, `REPLACE TABLE` / `REPLACE PARTITION` / `CREATE OR REPLACE`, `CLEAR COLUMN` / `CLEAR INDEX` / `CLEAR PROJECTION`, `OPTIMIZE ... DEDUPLICATE`, `MODIFY TTL` / `MATERIALIZE TTL`, `MODIFY/ALTER COLUMN` with `TTL` including `MODIFY COLUMN c REMOVE TTL`, and `DETACH ... PERMANENTLY`)
  * Default: `"false"`
  * Only takes effect when `CLICKHOUSE_ALLOW_WRITE_ACCESS=true` is also set
  * This gate is a best-effort accident guard in the MCP server, not a security boundary. Restrict the ClickHouse user's grants for real enforcement (see [Destructive Operation Protection](#destructive-operation-protection))

##### ClickHouse TLS certificate files

The certificate variables contain file paths, not PEM contents. mcp-clickhouse passes these
paths to clickhouse-connect. For Docker or Kubernetes, mount the certificate and private key
as read-only files and use their paths inside the container. Do not bake a private key into an
image, commit it to source control, or put its contents in an environment variable.

In `mutual` mode, the configured client certificate identifies this mcp-clickhouse process as
`CLICKHOUSE_USER`. It does not authenticate inbound MCP clients or pass their identities to
ClickHouse. Configure MCP transport authentication separately.

Restart mcp-clickhouse after replacing a certificate or key at the same path when immediate
rotation or revocation is required. Cached clients can retain existing TLS connections, and
the cache does not track file contents or modification times.

ClickHouse Cloud does not support X.509 client certificate authentication for database users.
Use `CLICKHOUSE_USER` and `CLICKHOUSE_PASSWORD` for ClickHouse Cloud. A CA certificate can
still be useful when a private proxy in front of an endpoint presents a certificate signed by
a private CA.

#### MCP server and transport

These variables control the MCP process itself, including transport, authentication, and query-tool execution limits. They are independent of the ClickHouse database settings above. See also [Authentication for HTTP/SSE Transports](#authentication-for-httpsse-transports).

* `CLICKHOUSE_MCP_SERVER_TRANSPORT`: Sets the transport method for the MCP server
  * Default: `"stdio"`
  * Valid options: `"stdio"`, `"http"`, `"sse"`. This is useful for local development with tools like MCP Inspector.
  * `stdio` is typical for Claude Desktop; `http`/`sse` expose a network listener (bind host/port below)
  * `"sse"` selects the deprecated standalone HTTP+SSE transport and logs a warning. Use `"http"` for Streamable HTTP in new deployments.
* `CLICKHOUSE_MCP_BIND_HOST`: Host to bind the MCP server to when using HTTP or SSE transport
  * Default: `"127.0.0.1"`
  * Set to `"0.0.0.0"` to bind to all network interfaces (useful for Docker or remote access)
  * Only used when transport is `"http"` or `"sse"` — not related to `CLICKHOUSE_HOST`
* `CLICKHOUSE_MCP_BIND_PORT`: Port to bind the MCP server to when using HTTP or SSE transport
  * Default: `"8000"`
  * Only used when transport is `"http"` or `"sse"` — not related to `CLICKHOUSE_PORT`
* `CLICKHOUSE_MCP_QUERY_TIMEOUT`: Timeout in seconds for query tool calls
  * Default: `"30"`
  * Increase this if you see `Query timed out after ...` errors for heavy queries
  * When a query times out, the server attempts to cancel it with `KILL QUERY`, which needs `SELECT ON system.processes`
  * Unless `CLICKHOUSE_SEND_RECEIVE_TIMEOUT` is explicitly set, the HTTP read timeout is capped at this value plus five seconds
* `CLICKHOUSE_MCP_MAX_WORKERS`: Maximum number of concurrent query worker threads
  * Default: `"10"`
  * Increase if your workload requires many concurrent tool calls
  * Metadata tools use a separate pool with `min(4, CLICKHOUSE_MCP_MAX_WORKERS)` threads so schema discovery cannot delay queries
* `CLICKHOUSE_MCP_MAX_RESULT_BYTES`: Maximum UTF-8 bytes of JSON returned by `run_query`
  * Default: `"0"` (no limit)
  * Larger results return leading complete rows with `"truncated": true`. See [Query result byte limits](#query-result-byte-limits)
* `CLICKHOUSE_MCP_AUTH_TOKEN`: Static bearer token for HTTP/SSE transports
  * Default: None
  * One of `CLICKHOUSE_MCP_AUTH_TOKEN`, `FASTMCP_SERVER_AUTH`, or `CLICKHOUSE_MCP_AUTH_DISABLED=true` is **required** for HTTP/SSE transports
  * Generate using `uuidgen` or `openssl rand -hex 32`
  * Clients must send this token in the `Authorization: Bearer <token>` header
* `FASTMCP_SERVER_AUTH`: Delegate authentication to a [FastMCP auth provider](https://gofastmcp.com/servers/auth)
  * Default: None
  * Value is the **full class path** of an AuthProvider subclass, e.g. `fastmcp.server.auth.providers.azure.AzureProvider` or `fastmcp.server.auth.providers.google.GoogleProvider`
  * When set, mcp-clickhouse loads the provider from the existing `FASTMCP_SERVER_AUTH_*` environment variables; leave `CLICKHOUSE_MCP_AUTH_TOKEN` unset in this mode
  * Custom providers receive no environment-derived constructor arguments and must support no-argument construction
  * FastMCP 4 no longer supports Supabase HS256 verification. Supabase deployments must use RS256 or ES256.
* `FASTMCP_SERVER_AUTH_VERIFIERS`: Additional token verifiers accepted alongside the `FASTMCP_SERVER_AUTH` provider
  * Default: None
  * Value is a comma-separated list of **full class paths** of TokenVerifier subclasses, e.g. `fastmcp.server.auth.providers.azure.AzureJWTVerifier` or `fastmcp.server.auth.providers.jwt.JWTVerifier`
  * Requires `FASTMCP_SERVER_AUTH`. The provider and the verifiers are combined with FastMCP's `MultiAuth`: the provider is tried first, then each verifier in order
  * Each verifier loads from its own `FASTMCP_SERVER_AUTH_*` prefix, so a class can appear only once across both variables
  * Like `FASTMCP_SERVER_AUTH`, it is not read from the working-directory `.env` fallback
* `FASTMCP_ENV_FILE`: Optional file containing `FASTMCP_SERVER_AUTH` and provider-specific environment variables
  * Default: None. When unset, the compatibility loader reads missing provider fields from `.env` in the working directory. It does not read `FASTMCP_SERVER_AUTH` from that fallback
  * Set it in the process environment before startup. A value loaded from the default `.env` cannot redirect the compatibility loader
  * If process-set, this file may provide both `FASTMCP_SERVER_AUTH` and provider fields and replaces the working-directory fallback
  * Process environment values take precedence case-insensitively
  * The mcp-clickhouse compatibility loader reads this file only when building HTTP/SSE authentication and reads only `FASTMCP_SERVER_AUTH` and `FASTMCP_SERVER_AUTH_*` entries. FastMCP 4 may read the same file for its broader settings
  * The default `.env` load is separate. It starts at the installed `mcp_clickhouse` package directory, resolves symlinks, walks upward to the filesystem root, and loads the first `.env` found or nothing. It never reads the working directory, regardless of launch method. That file may provide `FASTMCP_SERVER_AUTH` and provider fields along with other server settings. A source checkout normally finds the repository root `.env`
* `CLICKHOUSE_MCP_AUTH_DISABLED`: Disable authentication for HTTP/SSE transports
  * Default: `"false"` (authentication is enabled)
  * Set to `"true"` to disable authentication for local development/testing only
  * **WARNING:** Only use for local development. Do not disable when exposed to networks
* `CLICKHOUSE_MCP_ALLOWED_HOSTS`: Comma separated `Host` header values the HTTP/SSE server answers for
  * Default for a loopback bind: bare and any-port forms of `127.0.0.1`, `localhost`, and `[::1]`
  * If set, the value must contain at least one Host entry.
  * A concrete non-loopback bind address defaults to that address and the configured port. A wildcard bind such as `0.0.0.0` or `::` requires an explicit non-empty value because the public Host cannot be inferred.
  * Host validation is a defense in depth against DNS rebinding. Origin validation below is required separately by MCP.
  * Entries are exact (`localhost:8000`) or accept any port (`localhost:*`). Example: `CLICKHOUSE_MCP_ALLOWED_HOSTS=127.0.0.1:8000,localhost:8000`
  * The `host:*` form matches only values that carry a port. A port-less Host (a standard-port deployment where the client omits `:80`/`:443`) must be listed as a bare exact entry (`example.com`) as well.
  * Requests with a non-matching or missing `Host` header get `421 Misdirected Request`. GET and HEAD requests to `/health` are exempt from Host and Origin validation so orchestrator probes keep working.
  * Behind a reverse proxy, prefer preserving the original `Host` header. You can instead list the upstream `Host` value the proxy sends. Set an explicit list when a launcher such as `fastmcp run` overrides the bind address for remote access.
  * mcp-clickhouse forces FastMCP's separate Host and Origin guard off. `FASTMCP_HTTP_HOST_ORIGIN_PROTECTION`, `FASTMCP_HTTP_ALLOWED_HOSTS`, and `FASTMCP_HTTP_ALLOWED_ORIGINS` do not apply. `CLICKHOUSE_MCP_ALLOWED_HOSTS` and `CLICKHOUSE_MCP_ALLOWED_ORIGINS` are authoritative.
* `CLICKHOUSE_MCP_TRUSTED_PROXIES`: Proxy IP addresses or CIDR networks whose `X-Forwarded-*` headers are trusted
  * Default: None. `X-Forwarded-Host` is ignored. Existing Uvicorn handling of `X-Forwarded-For` and `X-Forwarded-Proto` is unchanged.
  * Entries must be IP addresses or CIDR networks, such as `127.0.0.1,10.20.0.0/24,2001:db8::1`. CIDRs must use their network address, so `10.20.0.1/24` is rejected. Host names, scoped IPv6 addresses, `*`, `0.0.0.0/0`, and `::/0` are also rejected.
  * Trust is based on the immediate raw socket peer. A request from any other peer, or a request without a client address, ignores `X-Forwarded-Host` and validates `Host`.
  * A trusted peer may send exactly one `X-Forwarded-Host` header containing one non-empty value. Duplicate fields, empty values, and comma separated lists get `421 Misdirected Request`. If the header is absent, `Host` is validated.
  * Use the narrowest possible address or network. The MCP server must only be reachable through proxies in the configured ranges. Every trusted proxy must strip and overwrite client supplied `X-Forwarded-Host` and `X-Forwarded-Proto` values, and construct `X-Forwarded-For` from the verified connection peer.
  * The built-in server and `fastmcp run` disable Uvicorn's outer proxy-header handling, validate Host from the raw peer, then apply `X-Forwarded-For` and `X-Forwarded-Proto`. Explicitly enabling `uvicorn_config["proxy_headers"]` fails startup in this mode.
  * Direct ASGI embedding must disable proxy-header handling in the outer ASGI server and call `mcp.http_app(raw_client_address_preserved=True)`. Without that explicit assertion, app construction fails when trusted proxies are configured.
* `CLICKHOUSE_MCP_ALLOWED_ORIGINS`: Comma separated `Origin` header values accepted on HTTP/SSE
  * Default: None, which rejects every request that carries an `Origin` header
  * MCP requires Origin validation for HTTP/SSE transport connections. Requests without an Origin are accepted because non-browser MCP clients normally omit it. A non-matching Origin gets `403 Forbidden`. The `/health` endpoint is exempt as described above.
  * Entries are exact (`http://localhost:3000`) or accept any port (`http://localhost:*`). As with hosts, the any-port form matches only origins that carry a port; a standard-port origin (`https://app.example.com`) must be listed exactly.

##### Reverse proxy Host handling

Preserve `Host` when possible. This keeps forwarded Host trust disabled:

```nginx
location / {
    proxy_pass http://mcp-clickhouse:8000;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Host "";
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

Sanitize `X-Forwarded-For` and `X-Forwarded-Proto` independently of `X-Forwarded-Host` trust. Uvicorn may trust those headers based on the proxy peer even when `CLICKHOUSE_MCP_TRUSTED_PROXIES` is unset.

```env
CLICKHOUSE_MCP_ALLOWED_HOSTS=mcp.example.com
```

Stock nginx changes `Host` to the upstream name for proxied requests. It does not create or overwrite `X-Forwarded-Host`. If preserving `Host` is not possible, overwrite the forwarded header at the trusted edge:

```nginx
location / {
    proxy_pass http://mcp-clickhouse:8000;
    proxy_set_header X-Forwarded-Host $http_host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

```env
CLICKHOUSE_MCP_ALLOWED_HOSTS=mcp.example.com
CLICKHOUSE_MCP_TRUSTED_PROXIES=10.20.0.8
```

The second configuration is safe only when `10.20.0.8` is the proxy's immediate source address, the server port is isolated from other clients, and nginx overwrites the incoming forwarding headers as shown. For a proxy chain, each trusted hop must discard unverified incoming values before constructing the new forwarding headers.

On an IPv6 or dual-stack bind, IPv4 proxies may appear as IPv4-mapped addresses such as `::ffff:10.20.0.8`; these are matched against IPv4 entries automatically. Envoy's `append_x_forwarded_host` appends to an existing `X-Forwarded-Host` rather than overwriting it, producing a comma separated list that is rejected, so configure the trusted hop to overwrite the header instead. On Kubernetes with source NAT (for example `externalTrafficPolicy: Cluster`) the observed peer may be a node IP rather than the proxy pod, so trust the pod or node CIDR as appropriate; ingress-nginx overwrites both `Host` and `X-Forwarded-Host` itself.

#### Middleware Variables

* `MCP_MIDDLEWARE_MODULE`: Python module name containing custom middleware to inject into the MCP server
  * Default: None (no middleware loaded)
  * Set to the module name (without `.py` extension) of your middleware module
  * The module must provide a `setup_middleware(mcp)` function
  * See [Custom Middleware](#custom-middleware) for details and examples

#### chDB Variables

* `CHDB_ENABLED`: Enable/disable chDB functionality
  * Default: `"false"`
  * Set to `"true"` to enable chDB tools
  * Requires installing the optional extra: `mcp-clickhouse[chdb]`
  * On Python 3.15, an independently installed chDB can terminate the process when `CHDB_ENABLED=true`.
* `CHDB_DATA_PATH`: The path to the chDB data directory
  * Default: `":memory:"` (in-memory database)
  * Use `:memory:` for in-memory database
  * Use a file path for persistent storage (e.g., `/path/to/chdb/data`)

#### Common configuration pitfalls

* **`CLICKHOUSE_SECURE` vs MCP / ingress TLS** — Turning off `CLICKHOUSE_SECURE` because the MCP server sits behind Kubernetes ingress, a reverse proxy, or is reached over plain HTTP does not disable database TLS; it only changes how this process connects to ClickHouse. Configure ingress TLS separately from the database client settings.
* **Native protocol ports** — `CLICKHOUSE_PORT` must target ClickHouse's HTTP interface (`8123`/`8443` by default). Ports `9000`/`9440` are for the native TCP protocol (`clickhouse-client`) and will not work with this server.
* **Host confusion** — `CLICKHOUSE_HOST` is the database hostname. `CLICKHOUSE_MCP_BIND_HOST` is only the address the MCP HTTP/SSE server listens on.

#### Example Configurations

For local development with Docker:

```env
# Required variables
CLICKHOUSE_HOST=localhost
CLICKHOUSE_USER=default
CLICKHOUSE_PASSWORD=clickhouse

# Optional: Override defaults for local development
CLICKHOUSE_SECURE=false  # Uses port 8123 automatically
CLICKHOUSE_VERIFY=false
```

For ClickHouse Cloud:

```env
# Required variables
CLICKHOUSE_HOST=your-instance.clickhouse.cloud
CLICKHOUSE_USER=default
CLICKHOUSE_PASSWORD=your-password

# Optional: These use secure defaults
# CLICKHOUSE_SECURE=true  # Uses port 8443 automatically
# CLICKHOUSE_DATABASE=your_database
```

For ClickHouse SQL Playground:

```env
CLICKHOUSE_HOST=sql-clickhouse.clickhouse.com
CLICKHOUSE_USER=demo
CLICKHOUSE_PASSWORD=
# Uses secure defaults (HTTPS on port 8443)
```

For a private server CA without client certificate authentication:

```env
CLICKHOUSE_HOST=your-secure-clickhouse.example.com
CLICKHOUSE_USER=your-user
CLICKHOUSE_PASSWORD=your-password
CLICKHOUSE_SECURE=true
CLICKHOUSE_VERIFY=true
CLICKHOUSE_CA_CERT=/run/secrets/clickhouse-ca.pem
```

For ClickHouse X.509 client certificate authentication:

```env
CLICKHOUSE_HOST=your-secure-clickhouse.example.com
CLICKHOUSE_USER=your-certificate-user
CLICKHOUSE_SECURE=true
CLICKHOUSE_CLIENT_CERT=/run/secrets/clickhouse-client.pem
CLICKHOUSE_CLIENT_CERT_KEY=/run/secrets/clickhouse-client-key.pem
# CLICKHOUSE_CA_CERT=/run/secrets/clickhouse-ca.pem  # Only for a private server CA
# CLICKHOUSE_TLS_MODE=mutual  # Default with a client certificate unless CLICKHOUSE_VERIFY=proxy.
```

For a client certificate required by a strict TLS server while ClickHouse uses Basic
authentication:

```env
CLICKHOUSE_HOST=your-secure-clickhouse.example.com
CLICKHOUSE_USER=your-user
CLICKHOUSE_PASSWORD=your-password
CLICKHOUSE_SECURE=true
CLICKHOUSE_CLIENT_CERT=/run/secrets/clickhouse-client.pem
CLICKHOUSE_CLIENT_CERT_KEY=/run/secrets/clickhouse-client-key.pem
CLICKHOUSE_TLS_MODE=strict
```

Use `CLICKHOUSE_TLS_MODE=proxy` instead when a TLS-terminating proxy requires the client
certificate and ClickHouse still uses Basic authentication.

For chDB only (in-memory):

```env
# chDB configuration
CHDB_ENABLED=true
CLICKHOUSE_ENABLED=false
# CHDB_DATA_PATH defaults to :memory:
```

For chDB with persistent storage:

```env
# chDB configuration
CHDB_ENABLED=true
CLICKHOUSE_ENABLED=false
CHDB_DATA_PATH=/path/to/chdb/data
```

For MCP Inspector or remote access with HTTP transport:

```env
CLICKHOUSE_HOST=localhost
CLICKHOUSE_USER=default
CLICKHOUSE_PASSWORD=clickhouse
CLICKHOUSE_MCP_SERVER_TRANSPORT=http
CLICKHOUSE_MCP_BIND_HOST=0.0.0.0  # Bind to all interfaces
CLICKHOUSE_MCP_BIND_PORT=4200  # Custom port (default: 8000)
CLICKHOUSE_MCP_AUTH_TOKEN=your-generated-token  # One auth mode required for HTTP/SSE (or FASTMCP_SERVER_AUTH, or CLICKHOUSE_MCP_AUTH_DISABLED=true)
CLICKHOUSE_MCP_ALLOWED_HOSTS=127.0.0.1:4200,localhost:4200,mcp.example.com:4200  # Include every Host value clients and proxies send
```

For local development with HTTP transport (authentication disabled):

```env
CLICKHOUSE_HOST=localhost
CLICKHOUSE_USER=default
CLICKHOUSE_PASSWORD=clickhouse
CLICKHOUSE_MCP_SERVER_TRANSPORT=http
CLICKHOUSE_MCP_AUTH_DISABLED=true  # Only for local development!
CLICKHOUSE_MCP_ALLOWED_HOSTS=127.0.0.1:8000,localhost:8000
```

When using HTTP transport, the server will run on the configured port (default 8000). For example, with the above configuration:
- MCP endpoint: `http://localhost:8000/mcp`
- Health check: `http://localhost:8000/health`

You can set these variables in your environment, in a `.env` file, or in the Claude Desktop configuration:

```json
{
  "mcpServers": {
    "mcp-clickhouse": {
      "command": "uv",
      "args": [
        "run",
        "--with",
        "mcp-clickhouse",
        "--python",
        "3.12",
        "mcp-clickhouse"
      ],
      "env": {
        "CLICKHOUSE_HOST": "<clickhouse-host>",
        "CLICKHOUSE_USER": "<clickhouse-user>",
        "CLICKHOUSE_PASSWORD": "<clickhouse-password>",
        "CLICKHOUSE_DATABASE": "<optional-database>",
        "CLICKHOUSE_MCP_SERVER_TRANSPORT": "stdio",
        "CLICKHOUSE_MCP_BIND_HOST": "127.0.0.1",
        "CLICKHOUSE_MCP_BIND_PORT": "8000"
      }
    }
  }
}
```

Note: The bind host and port settings are only used when transport is set to "http" or "sse".

### Running tests

```bash
uv sync --locked --extra dev # install dev dependencies
uv run ruff check . # run linting

docker compose -f test-services/docker-compose.yaml up -d # start ClickHouse
uv run pytest -v tests
uv run pytest -v tests/test_tool.py # ClickHouse only
# Python 3.10 through 3.14 only:
CHDB_ENABLED=true uv run --extra chdb pytest -v tests/test_chdb_tool.py # chDB only
```

## YouTube Overview

[![YouTube](http://i.ytimg.com/vi/y9biAm_Fkqw/hqdefault.jpg)](https://www.youtube.com/watch?v=y9biAm_Fkqw)
