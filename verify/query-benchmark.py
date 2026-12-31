"""Compare two local DashHog binaries against an isolated loopback ClickHouse.
See docs/query-benchmark.md for prerequisites and the original measurements.
"""

import argparse
import json
import os
import socket
import statistics
import subprocess
import threading
import time
import urllib.request as u
from http.server import BaseHTTPRequestHandler, HTTPServer
from tempfile import TemporaryDirectory

args = argparse.ArgumentParser(description=__doc__)
args.add_argument("baseline")
args.add_argument("candidate")
args.add_argument("--rows", type=int, choices=[2000, 20000], default=2000)
opts = args.parse_args()
db_port = int(os.environ.get("DASHHOG_CLICKHOUSE_PORT", "8123"))


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


seen = []


class Proxy(BaseHTTPRequestHandler):
    def do_POST(self):
        q = self.rfile.read(int(self.headers["content-length"]))
        headers = {
            k: v
            for k, v in self.headers.items()
            if k.lower().startswith("x-clickhouse-")
        }
        r = u.urlopen(
            u.Request(
                f"http://127.0.0.1:{db_port}" + self.path, data=q, headers=headers
            )
        )
        data = r.read()
        seen.append((q[:40], len(data)))
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


proxy = HTTPServer(("127.0.0.1", 0), Proxy)
threading.Thread(target=proxy.serve_forever, daemon=True).start()
p = port()
scratch = TemporaryDirectory()
env = dict(
    os.environ,
    DASHHOG_BIND="127.0.0.1",
    DASHHOG_DATA=scratch.name + "/workspace",
    DASHHOG_CLICKHOUSE_HOST="127.0.0.1",
    DASHHOG_CLICKHOUSE_PORT=str(proxy.server_port),
    DASHHOG_PORT=str(p),
    DASHHOG_ADMIN_TOKEN="measure",
    DASHHOG_TOKEN="phc_dashhog",
)
url = "http://127.0.0.1:" + str(p)


def post(path, body):
    return json.load(
        u.urlopen(
            u.Request(
                url + path,
                data=json.dumps(body).encode(),
                headers={
                    "authorization": "Bearer measure",
                    "content-type": "application/json",
                },
            )
        )
    )


responses = []
for exe in [opts.baseline, opts.candidate]:
    child = subprocess.Popen([exe, "start"], env=env)
    try:
        for _ in range(50):
            try:
                u.urlopen(url + "/_health", timeout=1)
                break
            except OSError:
                time.sleep(0.02)
        else:
            raise RuntimeError("server not ready")
        if not responses:
            post(
                "/batch/",
                {
                    "api_key": "phc_dashhog",
                    "batch": [
                        {
                            "event": "test",
                            "timestamp": "2020-01-0" + str(i % 7 + 1) + "T12:00:00Z",
                            "distinct_id": "actor-" + str(i % 100),
                            "properties": {"text": "x" * 64},
                        }
                        for i in range(opts.rows)
                    ],
                },
            )
        seen.clear()
        values = []
        for _ in range(11):
            t = time.monotonic()
            resp = post(
                "/api/projects/1/query/",
                {
                    "query": {
                        "kind": "TrendsQuery",
                        "dateRange": {
                            "date_from": "2020-01-01",
                            "date_to": "2020-01-07",
                        },
                        "series": [{"kind": "EventsNode", "event": "test"}],
                    }
                },
            )
            values.append((time.monotonic() - t) * 1000)
        assert resp["results"][0]["count"] == opts.rows
        responses.append(resp)
        print(exe, seen[-1], statistics.median(values[1:]), "ms")
    finally:
        child.terminate()
        child.wait()
assert responses[0] == responses[1]
scratch.cleanup()
