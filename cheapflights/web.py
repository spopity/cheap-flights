"""Home-network web server: the page and a small JSON API for it. There is no login; don't expose it to the internet."""
import json
import logging
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import routes, search, storage

log = logging.getLogger("cheapflights.web")
STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")
FILES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/app.css": ("app.css", "text/css"),
         "/airports.json": ("airports.json", "application/json")}
MAX_BODY = 20000


def make_server(host, port, db, home_changed=lambda: None):
    def state(c):
        s = storage.settings(c)
        return {"settings": s, "routes": routes.known(c, s["home"]), "learning": routes.unfinished(c, s["home"]),
                "searches": storage.searches(c), "max_dates": search.MAX_DATES}

    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "cheap-flights", ""
        timeout = 30

        def log_message(self, fmt, *args):
            log.debug(fmt, *args)

        def send(self, code, body, ctype="application/json"):
            body = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            for k, v in (("Content-Type", ctype + "; charset=utf-8"), ("Content-Length", len(body)),
                         ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                         ("X-Frame-Options", "SAMEORIGIN"), ("Referrer-Policy", "no-referrer"),
                         ("Content-Security-Policy", "default-src 'self'; img-src 'self' data:")):
                self.send_header(k, str(v))
            self.end_headers()
            self.wfile.write(body)

        def guarded(self, fn):
            try:
                fn()
            except search.Bad as e:
                self.send(400, {"error": str(e), "kind": "input"})
            except search.Upstream as e:
                log.warning("search failed (%s): %r", e.kind, e.__cause__)
                self.send(503, {"error": str(e), "kind": e.kind})
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass
            except Exception:
                log.exception("error serving %s", self.path)
                self.send(500, {"error": "Something went wrong here; see the service log", "kind": "internal"})

        def do_GET(self):
            self.guarded(self.get)

        def do_POST(self):
            self.guarded(self.post)

        def get(self):
            path = urlparse(self.path).path
            if path in FILES:
                name, ctype = FILES[path]
                with open(os.path.join(STATIC, name), "rb") as f:
                    return self.send(200, f.read(), ctype)
            if path not in ("/healthz", "/api/state"):
                return self.send(404, {"error": "not found"})
            with storage.connect(db) as c:
                data = state(c)
            self.send(200, data if path == "/api/state" else {"ok": True})

        def post(self):
            # A web page elsewhere can't send this content type here without permission, which is never given.
            if self.headers.get_content_type() != "application/json":
                return self.send(415, {"error": "JSON only"})
            try:
                size = int(self.headers.get("Content-Length") or 0)
                if not 0 < size <= MAX_BODY:
                    raise ValueError
                d = json.loads(self.rfile.read(size))
                if not isinstance(d, dict):
                    raise ValueError
            except ValueError:
                raise search.Bad("Bad request") from None
            if self.path == "/api/search":
                with storage.connect(db) as c:
                    origins = search.codes(d.get("origin"), "From", optional=True)
                    known, learning = routes.known(c, origins), routes.unfinished(c, origins)
                return self.send(200, search.run(d, bool(d.get("fresh")), known, learning))
            action = {"/api/settings": storage.save_settings, "/api/saved/save": storage.save_search,
                      "/api/saved/delete": storage.delete_search}.get(self.path)
            if not action:
                return self.send(404, {"error": "not found"})
            with storage.connect(db) as c:
                action(c, d)
                data = state(c)
            if action is storage.save_settings:
                home_changed()
            self.send(200, data)

    class Server(ThreadingHTTPServer):
        daemon_threads = True

    return Server((host, port), Handler)
