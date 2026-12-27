"""HTTP API + demo server (stdlib only). Run: python3 app.py [port]
Endpoints: POST /api/add /api/search /api/delete /api/export /api/share
           POST /api/beliefs /api/contradictions /api/explain
           GET  /  (demo page from docs/index.html)
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from memory_proof import MemoryStore

STORE = MemoryStore("memory.db")
SEED = [
    "Customer asked for a refund after being charged twice for the Pro plan #billing",
    "Login fails when the session token expires during sign in #auth",
    "Search latency spiked; Postgres query scans the whole memories table #perf",
    "Acme Corp wants workspace privacy, safe sharing and export before signing",
    "Meeting notes: hybrid keyword and vector search, benchmarked, is the wedge",
    "Deleting a memory must purge it from search, links and exports #privacy",
]
if STORE.stats("demo")["memories"] == 0:
    for text in SEED:
        STORE.add("demo", text)


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            page = Path(__file__).parent / "docs" / "index.html"
            self._send(200, page.read_bytes(), "text/html; charset=utf-8")
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        try:
            args = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            ws = args.get("workspace", "demo")
            if self.path == "/api/add":
                out = STORE.add(ws, args["text"], args.get("title", ""))
            elif self.path == "/api/search":
                out = STORE.search(ws, args["query"], args.get("k", 5), args.get("mode", "hybrid"))
            elif self.path == "/api/delete":
                out = {"deleted": STORE.delete(ws, args["memory_id"], args.get("purge", False))}
            elif self.path == "/api/export":
                out = STORE.export(ws)
            elif self.path == "/api/beliefs":
                out = STORE.beliefs(ws)
            elif self.path == "/api/contradictions":
                out = STORE.contradictions(ws)
            elif self.path == "/api/explain":
                out = STORE.explain(ws, args["memory_id"])
            elif self.path == "/api/share":
                out = {"token": STORE.share(ws, args["memory_id"], args.get("ttl_seconds", 3600))}
            else:
                return self._send(404, {"error": "not found"})
            self._send(200, out)
        except Exception as e:
            self._send(400, {"error": str(e)})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    print(f"http://localhost:{port}")
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()
