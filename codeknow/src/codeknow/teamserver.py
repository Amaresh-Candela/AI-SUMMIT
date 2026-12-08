"""codeknow team server: one shared knowledge base for every developer and agent.

No auth (by design for now): anyone with the link can read and write. The link contains a long
random secret path, so it can't be guessed. Keep it on your private network.

    codeknow-server --host 0.0.0.0 --port 8765

prints the link to give to clients as CODEKNOW_SERVER. Storage is SQLite on the server machine
(one process, so it is safe); embeddings are computed here with Ollama, so clients don't need it.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import secrets
import socket
import threading
import time
from collections import defaultdict

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

from . import __version__, config
from .backend import LocalBackend
from .embed import Embedder
from .store import Store

MAX_BODY = 512 * 1024          # bytes per request
MAX_NOTE_JSON = 64 * 1024      # bytes per saved note body
WRITE_LIMIT = 120              # write calls per client IP per minute
READ_METHODS = {"ensure_repo", "get_note", "related", "search", "stats", "missed", "served", "set_status"}
WRITE_METHODS = {"save_note", "flag"}
STATUS_ALLOWED = {"outdated"}


def load_secret() -> str:
    if os.environ.get("CODEKNOW_SERVER_SECRET"):
        return os.environ["CODEKNOW_SERVER_SECRET"]
    path = config.data_dir() / "server_secret"
    if path.exists():
        return path.read_text().strip()
    s = secrets.token_urlsafe(24)
    path.write_text(s)
    return s


class RateLimiter:
    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self.hits: dict[str, list[float]] = defaultdict(list)
        self.lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self.lock:
            recent = [t for t in self.hits[key] if now - t < 60]
            if len(recent) >= self.per_minute:
                self.hits[key] = recent
                return False
            recent.append(now)
            self.hits[key] = recent
            return True


def _validate(method: str, args: dict) -> str | None:
    if method == "save_note":
        note = args.get("note") or {}
        if note.get("kind") not in ("function", "fact", "error", "bug"):
            return "bad note kind"
        if len(json.dumps(note.get("body", {}))) > MAX_NOTE_JSON:
            return "note too large"
        if not isinstance(args.get("targets"), list) or not args["targets"]:
            return "note needs targets"
    if method == "set_status" and args.get("status") not in STATUS_ALLOWED:
        return "status not allowed"
    return None


def create_app(backend: LocalBackend | None = None, secret: str | None = None,
               write_limit: int = WRITE_LIMIT) -> Starlette:
    backend = backend or LocalBackend(Store(config.db_path()), Embedder())
    secret = secret or load_secret()
    limiter = RateLimiter(write_limit)
    db_lock = threading.Lock()

    def _secret_ok(request: Request) -> bool:
        return hmac.compare_digest(request.path_params.get("secret", ""), secret)

    async def rpc(request: Request):
        if not _secret_ok(request):
            return PlainTextResponse("not found", status_code=404)
        method = request.path_params["method"]
        if method not in READ_METHODS | WRITE_METHODS:
            return JSONResponse({"error": f"unknown method {method}"}, status_code=404)
        body = await request.body()
        if len(body) > MAX_BODY:
            return JSONResponse({"error": "request too large"}, status_code=413)
        if method in WRITE_METHODS:
            ip = request.client.host if request.client else "?"
            if not limiter.allow(ip):
                return JSONResponse({"error": "rate limit: too many writes, try again in a minute"}, status_code=429)
        try:
            args = json.loads(body or b"{}")
            assert isinstance(args, dict)
        except (ValueError, AssertionError):
            return JSONResponse({"error": "body must be a JSON object"}, status_code=400)
        err = _validate(method, args)
        if err:
            return JSONResponse({"error": err}, status_code=400)
        fn = getattr(backend, method)

        def call():
            with db_lock:  # one SQLite connection: serialize access
                return fn(**args)
        try:
            result = await run_in_threadpool(call)
        except TypeError as e:
            return JSONResponse({"error": f"bad arguments: {e}"}, status_code=400)
        return JSONResponse({"result": result})

    async def health(request: Request):
        if not _secret_ok(request):
            return PlainTextResponse("not found", status_code=404)
        emb_ok = backend.embedder.embed(["ping"]) is not None if backend.embedder else False
        return JSONResponse({"ok": True, "version": __version__, "embeddings": emb_ok,
                             "embed_model": getattr(backend.embedder, "model", None)})

    async def root(request: Request):
        return PlainTextResponse("codeknow team server. Use the full link (…/k/<secret>) as CODEKNOW_SERVER.")

    return Starlette(routes=[
        Route("/", root),
        Route("/k/{secret}/health", health),
        Route("/k/{secret}/rpc/{method}", rpc, methods=["POST"]),
    ])


def _lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def main(argv: list[str] | None = None) -> None:
    import uvicorn
    p = argparse.ArgumentParser(prog="codeknow-server")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8765)
    a = p.parse_args(argv)
    secret = load_secret()
    host = _lan_ip() if a.host in ("0.0.0.0", "::") else a.host
    print(f"codeknow team server {__version__}")
    print(f"  database:   {config.db_path()}")
    print(f"  embeddings: {config.ollama_url()} ({config.embed_model()})")
    print(f"  link (give this to developers as CODEKNOW_SERVER; anyone with it can read and write):")
    print(f"    http://{host}:{a.port}/k/{secret}", flush=True)
    uvicorn.run(create_app(secret=secret), host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
