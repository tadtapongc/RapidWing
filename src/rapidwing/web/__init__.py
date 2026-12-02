"""RapidWing Web Studio — standalone FastAPI web UI matching RapidFOAM Studio."""

from __future__ import annotations

__all__ = ["create_app"]


def __getattr__(name: str):
    if name == "create_app":
        from rapidwing.web.app import create_app

        return create_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
