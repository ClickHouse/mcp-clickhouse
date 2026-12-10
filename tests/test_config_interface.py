import os
import subprocess
import sys

import pytest

from mcp_clickhouse.mcp_env import ClickHouseConfig


@pytest.mark.parametrize(
    ("enabled", "flag", "value", "error_fragment"),
    [
        ("true", "CLICKHOUSE_SECURE", "private-typo", "true"),
        ("true", "CLICKHOUSE_VERIFY", "private-typo", "proxy"),
        ("false", "CLICKHOUSE_SECURE", "private-typo", None),
        ("true", "CLICKHOUSE_SECURE", "  On  ", None),
    ],
)
def test_tls_flags_at_package_startup(enabled, flag, value, error_fragment):
    env = {
        name: env_value
        for name, env_value in os.environ.items()
        if not name.casefold().startswith(("clickhouse_", "chdb_", "fastmcp_", "mcp_"))
    }
    env.update(
        CLICKHOUSE_ENABLED=enabled,
        # TLS mode validation is deferred until client configuration.
        CLICKHOUSE_TLS_MODE="invalid",
        CHDB_ENABLED="false",
        PYTHON_DOTENV_DISABLED="1",
    )
    env[flag] = value

    result = subprocess.run(
        [sys.executable, "-c", "import mcp_clickhouse"],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )

    if error_fragment is None:
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode != 0
        error = result.stderr.splitlines()[-1]
        assert error.startswith(f"ValueError: {flag} ")
        assert error_fragment in error
        assert value not in result.stderr


def test_interface_http_when_secure_false(monkeypatch: pytest.MonkeyPatch):
    """Test that interface is set to 'http' when CLICKHOUSE_SECURE=false."""
    monkeypatch.setenv("CLICKHOUSE_HOST", "localhost")
    monkeypatch.setenv("CLICKHOUSE_USER", "test")
    monkeypatch.setenv("CLICKHOUSE_PASSWORD", "test")
    monkeypatch.setenv("CLICKHOUSE_SECURE", "false")
    monkeypatch.setenv("CLICKHOUSE_PORT", "8123")

    config = ClickHouseConfig()
    client_config = config.get_client_config()

    assert client_config["interface"] == "http"
    assert client_config["secure"] is False
    assert client_config["port"] == 8123


def test_interface_https_when_secure_true(monkeypatch: pytest.MonkeyPatch):
    """Test that interface is set to 'https' when CLICKHOUSE_SECURE=true."""
    monkeypatch.setenv("CLICKHOUSE_HOST", "example.com")
    monkeypatch.setenv("CLICKHOUSE_USER", "test")
    monkeypatch.setenv("CLICKHOUSE_PASSWORD", "test")
    monkeypatch.setenv("CLICKHOUSE_SECURE", "true")
    monkeypatch.setenv("CLICKHOUSE_PORT", "8443")

    config = ClickHouseConfig()
    client_config = config.get_client_config()

    assert client_config["interface"] == "https"
    assert client_config["secure"] is True
    assert client_config["port"] == 8443


def test_interface_https_by_default(monkeypatch: pytest.MonkeyPatch):
    """Test that interface defaults to 'https' when CLICKHOUSE_SECURE is not set."""
    monkeypatch.setenv("CLICKHOUSE_HOST", "example.com")
    monkeypatch.setenv("CLICKHOUSE_USER", "test")
    monkeypatch.setenv("CLICKHOUSE_PASSWORD", "test")
    monkeypatch.delenv("CLICKHOUSE_SECURE", raising=False)
    monkeypatch.delenv("CLICKHOUSE_PORT", raising=False)

    config = ClickHouseConfig()
    client_config = config.get_client_config()

    assert client_config["interface"] == "https"
    assert client_config["secure"] is True
    assert client_config["port"] == 8443
    assert client_config["show_clickhouse_errors"] == "scrub"


def test_interface_http_with_custom_port(monkeypatch: pytest.MonkeyPatch):
    """Test that interface is 'http' with custom port when CLICKHOUSE_SECURE=false."""
    monkeypatch.setenv("CLICKHOUSE_HOST", "localhost")
    monkeypatch.setenv("CLICKHOUSE_USER", "test")
    monkeypatch.setenv("CLICKHOUSE_PASSWORD", "test")
    monkeypatch.setenv("CLICKHOUSE_SECURE", "false")
    monkeypatch.setenv("CLICKHOUSE_PORT", "9000")

    config = ClickHouseConfig()
    client_config = config.get_client_config()

    assert client_config["interface"] == "http"
    assert client_config["secure"] is False
    assert client_config["port"] == 9000


def test_interface_https_with_custom_port(monkeypatch: pytest.MonkeyPatch):
    """Test that interface is 'https' with custom port when CLICKHOUSE_SECURE=true."""
    monkeypatch.setenv("CLICKHOUSE_HOST", "example.com")
    monkeypatch.setenv("CLICKHOUSE_USER", "test")
    monkeypatch.setenv("CLICKHOUSE_PASSWORD", "test")
    monkeypatch.setenv("CLICKHOUSE_SECURE", "true")
    monkeypatch.setenv("CLICKHOUSE_PORT", "9443")

    config = ClickHouseConfig()
    client_config = config.get_client_config()

    assert client_config["interface"] == "https"
    assert client_config["secure"] is True
    assert client_config["port"] == 9443


def test_role_configuration(monkeypatch: pytest.MonkeyPatch):
    """Test that role is correctly configured when CLICKHOUSE_ROLE is set."""
    monkeypatch.setenv("CLICKHOUSE_HOST", "localhost")
    monkeypatch.setenv("CLICKHOUSE_USER", "test")
    monkeypatch.setenv("CLICKHOUSE_PASSWORD", "test")
    monkeypatch.setenv("CLICKHOUSE_ROLE", "analytics_reader")

    config = ClickHouseConfig()
    client_config = config.get_client_config()

    assert client_config["settings"]["role"] == "analytics_reader"


def test_server_host_name_configuration(monkeypatch: pytest.MonkeyPatch):
    """Test that server_host_name is included when CLICKHOUSE_SERVER_HOST_NAME is set."""
    monkeypatch.setenv("CLICKHOUSE_HOST", "load-balancer.example.com")
    monkeypatch.setenv("CLICKHOUSE_USER", "test")
    monkeypatch.setenv("CLICKHOUSE_PASSWORD", "test")
    monkeypatch.setenv("CLICKHOUSE_SERVER_HOST_NAME", "server.example.com")

    config = ClickHouseConfig()
    client_config = config.get_client_config()

    assert client_config["server_host_name"] == "server.example.com"


def test_server_host_name_omitted_when_unset(monkeypatch: pytest.MonkeyPatch):
    """Test that server_host_name is omitted when CLICKHOUSE_SERVER_HOST_NAME is not set."""
    monkeypatch.setenv("CLICKHOUSE_HOST", "load-balancer.example.com")
    monkeypatch.setenv("CLICKHOUSE_USER", "test")
    monkeypatch.setenv("CLICKHOUSE_PASSWORD", "test")
    monkeypatch.delenv("CLICKHOUSE_SERVER_HOST_NAME", raising=False)

    config = ClickHouseConfig()
    client_config = config.get_client_config()

    assert "server_host_name" not in client_config
