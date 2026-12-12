"""Serve a local read-only board, taking a new guarded snapshot for every request."""

import contextlib
import json
import secrets
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from tabstop.cli import emit
from tabstop.cli.output import fail, show_json
from tabstop.core import board as board_model
from tabstop.core import readctx
from tabstop.core.readtypes import Rendered
from tabstop.render import board as render
from tabstop.store import connection
from tabstop.store.errors import Outdated, SchemaMismatch
from tabstop.store.paths import default_db_path

CSP = chr(59).join(("default-src 'none'", " style-src 'unsafe-inline'", " frame-ancestors 'none'"))


def snapshot(path: Path, with_all: bool) -> dict:
    """No migration or reader runs here. Data-version checks also catch note revocations."""
    try:
        db = connection.read_only(path)
    except SchemaMismatch:
        fail(
            "This store is from a newer Tabstop",
            "Run uv tool upgrade tabstop, or pipx upgrade tabstop.",
        )
    except Outdated:
        fail("This store needs an upgrade", "Run a plain tabstop command once to upgrade it.")
    if db is None:
        return board_model.empty()
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'gate_events'").fetchone():
            return board_model.empty()
        for _ in (1, 2):
            version = db.execute("PRAGMA data_version").fetchone()[0]

            def build(_ctx):
                model = board_model.model(db, datetime.now(timezone.utc), with_all)
                return Rendered(json.dumps(model))

            delivery = readctx.read_surface(db, build)
            if delivery is not None and version == db.execute("PRAGMA data_version").fetchone()[0]:
                return json.loads(delivery.text)
        fail("Something changed while this ran", "Nothing was shown. Run it again.")
    finally:
        db.close()


class LoopbackServer(HTTPServer):
    """HTTPServer's usual bind asks DNS for a name. A literal loopback needs no lookup."""

    def server_bind(self) -> None:
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()
        self.server_name = "127.0.0.1"
        self.server_port = self.server_address[1]


def make_server(port: int, token: str, read) -> HTTPServer:
    class Handler(BaseHTTPRequestHandler):
        timeout = 5  # an idle or slow client cannot hold the single-threaded server

        def log_message(self, _format, *args):
            pass  # neither the token nor any note goes to a request log

        def reply(self, status: int, body: str) -> None:
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html" + chr(59) + " charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def do_GET(self) -> None:
            assert isinstance(self.server, HTTPServer)
            port = self.server.server_port
            hosts = self.headers.get_all("Host", [])
            if len(hosts) != 1 or hosts[0] not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                self.reply(403, "This request was refused.")
                return
            path, _, query = self.path.partition("?")
            if not secrets.compare_digest(query.encode("utf-8"), ("t=" + token).encode("utf-8")):
                self.reply(403, "This request was refused.")
                return
            if path != "/":
                self.reply(404, "This page was not found.")
                return
            try:
                model = read()
            except (SystemExit, Exception):
                self.reply(503, "The board could not read its store. Try refreshing again.")
                return
            self.reply(200, render.page(model))

        def do_POST(self) -> None:
            self.reply(405, "This board accepts GET requests only.")

        do_HEAD = do_POST
        do_PUT = do_POST
        do_DELETE = do_POST
        do_PATCH = do_POST
        do_OPTIONS = do_POST

    return LoopbackServer(("127.0.0.1", port), Handler)


def board(options, as_json: bool) -> None:
    path = default_db_path()
    if as_json:
        show_json(snapshot(path, options.all_changes))
        return
    if not 0 <= options.port <= 65535:
        fail("That port is outside the allowed range", "Give --port a number from 0 to 65535.")
    snapshot(path, options.all_changes)  # refuse a newer schema before printing any address
    token = secrets.token_urlsafe(32)
    try:
        server = make_server(options.port, token, lambda: snapshot(path, options.all_changes))
    except OSError:
        fail("The board could not listen on that port", "Choose another port with --port.")
    with server:
        emit.line(f"http://127.0.0.1:{server.server_port}/?t={token}")
        emit.stdout().flush()
        with contextlib.suppress(KeyboardInterrupt):
            server.serve_forever()
