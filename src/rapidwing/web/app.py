"""FastAPI application assembly & launcher for RapidWing Studio (port 8001)."""

from __future__ import annotations

import argparse
import socket
import threading
import time
import webbrowser
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from rapidwing import __version__
from rapidwing.web.routers import cfd as _cfd_router
from rapidwing.web.routers import cluster as _cluster_router
from rapidwing.web.routers import designer as _designer_router
from rapidwing.web.routers import runs as _runs_router


def create_app() -> FastAPI:
    """Assemble RapidWing Studio FastAPI app (CORS, API routers, static UI)."""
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
