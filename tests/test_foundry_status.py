"""Exercise foundry-status against a local HTTP server without a Foundry license."""

# Standard Python Libraries
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
from threading import Thread

# Third-Party Libraries
import pytest

COMMAND = Path(__file__).resolve().parents[1] / "src" / "foundry-status.sh"
EMPTY = '{"active":true,"world":"demo","users":0}'
BUSY = '{"active":true,"world":"demo","users":3}'
SETUP = '{"active":false,"world":null,"users":0}'


def _query(
    tmp_path: Path, body: str, *args: str, http_status: int = 200
) -> subprocess.CompletedProcess[str]:
    """Serve one status response at the configured route and run the command."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            """Reply on the Foundry route only."""
            self.send_response(http_status if self.path == "/table/api/status" else 404)
            self.end_headers()
            self.wfile.write(body.encode())

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        config_dir = tmp_path / "Config"
        config_dir.mkdir()
        (config_dir / "options.json").write_text(
            json.dumps({"port": server.server_port, "routePrefix": "table"})
        )
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            env = {k: v for k, v in os.environ.items() if not k.startswith("FOUNDRY_")}
            return subprocess.run(
                ["bash", COMMAND.as_posix(), *args],
                env={**env, "DATA_DIR": tmp_path.as_posix(), "NO_PROXY": "*"},
                capture_output=True,
                text=True,
                timeout=15,
            )
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("body", [SETUP, EMPTY, BUSY])
def test_print_status(tmp_path: Path, body: str) -> None:
    """The default mode prints the entire status, including Setup."""
    result = _query(tmp_path, body)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == json.loads(body)


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (EMPTY, 0),
        (BUSY, 1),
        (SETUP, 2),
        ('{"active":true,"users":0}', 2),
        ('{"active":true,"world":"demo"}', 2),
        ('{"active":true,"world":"demo","users":"0"}', 2),
        ('{"active":true,"world":"demo","users":-1}', 2),
        ('{"active":true,"world":"demo","users":0.5}', 2),
    ],
)
def test_idle(tmp_path: Path, body: str, code: int) -> None:
    """Only an active world with a valid count can be classified."""
    result = _query(tmp_path, body, "--idle")
    assert result.returncode == code, result.stderr
    assert result.stdout == ""
    assert bool(result.stderr) == (code == 2)


@pytest.mark.parametrize("args", [(), ("--idle",)])
@pytest.mark.parametrize(
    ("body", "status"),
    [
        ("", 200),
        ("broken", 200),
        (EMPTY.replace("active", "act\0ive"), 200),
        ("[]", 200),
        (EMPTY * 2, 200),
        (EMPTY, 302),
        (EMPTY, 503),
    ],
)
def test_invalid_response(tmp_path: Path, args: tuple, body: str, status: int) -> None:
    """Failed requests and unexpected response bodies have no usable output."""
    result = _query(tmp_path, body, *args, http_status=status)
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr


@pytest.mark.parametrize(("args", "code"), [(("--help",), 0), (("--unknown",), 2)])
def test_usage(args: tuple, code: int) -> None:
    """Help and invalid arguments work without a running server."""
    result = subprocess.run(
        ["bash", COMMAND.as_posix(), *args], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == code
    assert "Usage:" in (result.stdout if code == 0 else result.stderr)
