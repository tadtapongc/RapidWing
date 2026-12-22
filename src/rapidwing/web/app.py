"""FastAPI application assembly & launcher for RapidWing Studio (port 8001)."""

from __future__ import annotations

import argparse
import re
import socket
import threading
import time
import webbrowser
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from rapidwing import __version__
from rapidwing.web.routers import cfd as _cfd_router
from rapidwing.web.routers import cluster as _cluster_router
from rapidwing.web.routers import designer as _designer_router
from rapidwing.web.routers import runs as _runs_router

_LOCAL_ORIGIN_RE = re.compile(r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$", re.IGNORECASE)
_LOCAL_HOST_RE = re.compile(r"^(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$", re.IGNORECASE)
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class LocalSecurityMiddleware:
    """Refuse requests that other websites make to the Studio through the user's browser.

    The API can submit cluster jobs and delete runs, and CORS only hides the *response* from a
    foreign page. So a non-local ``Host`` (DNS rebinding) and any cross-site change are rejected
    before they reach a router. Same policy as RapidFOAM Studio.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    @staticmethod
    def _refusal(scope: Scope) -> str | None:
        headers = {k.decode("latin-1").lower(): v.decode("latin-1").strip() for k, v in scope["headers"]}
        if not _LOCAL_HOST_RE.match(headers.get("host", "")):
            return "Blocked non-local Host header"
        if scope["method"].upper() in _MUTATING_METHODS:
            origin = headers.get("origin", "")
            if origin and not _LOCAL_ORIGIN_RE.match(origin):
                return "Blocked cross-origin request"
            if headers.get("sec-fetch-site", "").lower() == "cross-site":
                return "Blocked cross-site request"
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        reason = self._refusal(scope)
        if reason is not None:
            await JSONResponse({"detail": reason}, status_code=403)(scope, receive, send)
            return

        async def _send(message: Message) -> None:
            if message["type"] == "http.response.start":
                extra = [(b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer")]
                message = {**message, "headers": [*message.get("headers", ()), *extra]}
            await send(message)

        await self.app(scope, receive, _send)


def create_app() -> FastAPI:
    """Assemble RapidWing Studio FastAPI app (request guard, CORS, API routers, static UI)."""
    application = FastAPI(title="RapidWing Studio", version=__version__)
    application.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.include_router(_designer_router.router)
    application.include_router(_cfd_router.router)
    application.include_router(_cluster_router.router)
    application.include_router(_runs_router.router)

    @application.middleware("http")
    async def _no_stale_static_cache(request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path == "/" or path.endswith((".html", ".js", ".css")):
            response.headers["Cache-Control"] = "no-cache"
        return response

    application.add_middleware(LocalSecurityMiddleware)  # added last, so it runs first

    static_dir = Path(__file__).parent / "static"
    if static_dir.is_dir():
        application.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")
    return application


app = create_app()


def _is_port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def run_studio(
    *,
    host: str = "127.0.0.1",
    port: int = 8001,
    open_browser: bool = True,
) -> None:
    """Start uvicorn for RapidWing Studio (or open browser if already running on port)."""
    import uvicorn

    url = f"http://{host}:{port}"
    if _is_port_in_use(port, host):
        print(f"RapidWing Studio is already running at {url}")
        if open_browser:
            try:
                webbrowser.open(url)
            except Exception:
                pass
        return

    print(f"RapidWing Studio running at {url}")
    if open_browser:
        def _open() -> None:
            time.sleep(0.9)
            try:
                webbrowser.open(url)
            except Exception:
                pass

        threading.Thread(target=_open, daemon=True).start()

    uvicorn.run(app, host=host, port=port, log_level="info")


def main() -> None:
    parser = argparse.ArgumentParser(description="Launch RapidWing Studio (Rapidamente Formula Student).")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8001, help="Bind port (default: 8001)")
    parser.add_argument("--no-browser", action="store_true", help="Do not open browser automatically")
    args = parser.parse_args()
    run_studio(host=args.host, port=args.port, open_browser=not args.no_browser)


if __name__ == "__main__":
    main()
