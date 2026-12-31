"""Run the Blood cache against a disposable loopback Redis. Needs blood, redis-server and redis-cli."""
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
from urllib.parse import quote
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
A, B = str(uuid4()), str(uuid4())
QUERY = '{"query":{"kind":"TrendsQuery","event":"private-event"}}'
VALUE = '{"results":[["بله","é"]]}'
PASSWORD = secrets.token_hex(16) + ":@!"


def run(work):
    compiler = os.environ.get("BLOOD") or shutil.which("blood") or ROOT / ".reference/toolchain/blood"
    for src in (ROOT / "analytics").glob("redis*.blood"):
        shutil.copy(src, work)
    shutil.copy(ROOT / "analytics/package.blood", work)
    shutil.copy(ROOT / "verify/redis-probe.blood", work / "main.blood")
    probe = work / "probe"
    subprocess.run([compiler, "test"], cwd=work, check=True)
    subprocess.run([compiler, "build", "-o", probe], cwd=work, check=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = str(sock.getsockname()[1])
    url = f"redis://default:{quote(PASSWORD, safe='')}@127.0.0.1:{port}/3"

    def cli(*args, db="3"):
        return subprocess.check_output(
            ["redis-cli", "-h", "127.0.0.1", "-p", port, "-n", db, "--raw", *args],
            env={**os.environ, "REDISCLI_AUTH": PASSWORD}, timeout=2, text=True,
        ).strip()

    def call(action, team=A, query=QUERY, value=VALUE, endpoint=url):
        return subprocess.check_output(
            [probe, action, team, query], input=value, text=True,
            env={**os.environ, "DASHHOG_REDIS_URL": endpoint}, timeout=2,
        )

    server = subprocess.Popen(
        ["redis-server", "--bind", "127.0.0.1", "--port", port, "--save", "",
         "--appendonly", "no", "--dir", work, "--requirepass", PASSWORD],
        cwd=work, stdout=subprocess.DEVNULL,
    )
    try:
        for _ in range(100):
            if server.poll() is not None:
                raise RuntimeError("could not start isolated Redis")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                    break
            except OSError:
                time.sleep(0.02)
        assert cli("PING") == "PONG"
        assert call("lookup") == ""
        key = call("store")
        assert key and A in key and "private-event" not in key, key
        generation = f"dashhog:v1:{A}:generation"
        assert 0 < int(cli("TTL", generation)) <= 120
        assert 0 < int(cli("TTL", key)) <= 30
        assert cli("DBSIZE", db="0") == "0"
        assert call("lookup") == VALUE
        assert call("lookup", B) == ""
        assert call("lookup", query=QUERY.replace("private-event", "other")) == ""
        assert call("store", query='{"query":{},"refresh":"force_blocking"}') == ""
        other = call("store", B)
        assert other != key and call("lookup", B) == VALUE
        cli("SET", key, cli("GET", other))
        assert call("lookup") == ""  # copied across teams
        assert call("store") == key
        cli("DEL", generation)  # eviction must not revive an earlier generation
        assert call("lookup") == ""
        assert call("store") != key and call("lookup") == VALUE
        call("invalidate")
        assert call("lookup") == "" and call("lookup", B) == VALUE
        stale = call("late")
        assert cli("EXISTS", stale) == "1" and call("lookup") == ""
        large = json.dumps({"results": ["z" * 250000]})
        key = call("store", value=large)
        assert call("lookup") == large
        cli("PEXPIRE", key, "1")
        time.sleep(0.02)
        assert call("lookup") == ""
        for value in ("", '{"detail":"error"}', json.dumps({"results": ["z" * 270000]})):
            call("store", value=value)
            assert cli("EXISTS", key) == "0"
        for endpoint in ("", "rediss://localhost", url.replace("default:", "default:bad"), url + "999"):
            assert call("store", endpoint=endpoint) == ""
            call("invalidate", endpoint=endpoint)
        assert cli("DBSIZE", db="0") == "0"
    finally:
        server.terminate()
        server.wait(timeout=5)

    assert call("store") == ""  # connection refused
    call("invalidate")
    with socket.socket() as stalled:
        stalled.bind(("127.0.0.1", 0))
        stalled.listen()
        endpoint = f"redis://127.0.0.1:{stalled.getsockname()[1]}"
        assert call("store", endpoint=endpoint) == ""
        call("invalidate", endpoint=endpoint)
    print("Redis isolation, invalidation, TTL, size limits and fail-open behavior passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        run(Path(directory))
