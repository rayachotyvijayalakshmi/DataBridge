"""Production Streamlit launcher with genuine HTTP JSON /healthz and /?healthz=1 endpoints."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any

from starlette.responses import JSONResponse
from streamlit.web import bootstrap
from streamlit.web.server.starlette import starlette_app, starlette_server

from services.monitoring_service import evaluate_http_health_payload

_MIDDLEWARE_INSTALLED = False


class HealthCheckASGIMiddleware:
    """ASGI middleware intercepting GET /healthz and GET /?healthz=1 with JSON + 200/503 HTTP status."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http" and scope.get("method") == "GET":
            path = str(scope.get("path") or "")
            raw_qs = scope.get("query_string") or b""
            qs_parts = raw_qs.split(b"&") if raw_qs else []
            if path == "/healthz" or (path == "/" and b"healthz=1" in qs_parts):
                status_code, payload = evaluate_http_health_payload()
                resp = JSONResponse(
                    payload,
                    status_code=status_code,
                    headers={"Cache-Control": "no-store"},
                )
                await resp(scope, receive, send)
                return
        await self.app(scope, receive, send)


def install_healthcheck_middleware() -> None:
    """Wrap Streamlit's create_starlette_app factory once so HTTP health probes run before SPA HTML."""
    global _MIDDLEWARE_INSTALLED
    if _MIDDLEWARE_INSTALLED:
        return

    original_factory = starlette_app.create_starlette_app

    def _wrapped_create_starlette_app(*args: Any, **kwargs: Any) -> Any:
        app = original_factory(*args, **kwargs)
        app.add_middleware(HealthCheckASGIMiddleware)
        return app

    starlette_app.create_starlette_app = _wrapped_create_starlette_app
    starlette_server.create_starlette_app = _wrapped_create_starlette_app
    _MIDDLEWARE_INSTALLED = True


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Start DataBridge server with HTTP health endpoint.")
    parser.add_argument("--address", default=os.environ.get("DATABRIDGE_SERVER_ADDRESS", "0.0.0.0"))
    default_port = int(os.environ.get("PORT") or os.environ.get("DATABRIDGE_SERVER_PORT") or "8501")
    parser.add_argument("--port", type=int, default=default_port)
    args = parser.parse_args(argv)

    install_healthcheck_middleware()
    app_script = str(Path(__file__).resolve().parent.parent / "app" / "main.py")
    flag_options = {
        "server_address": args.address,
        "server_port": args.port,
        "server_headless": True,
    }
    bootstrap.load_config_options(flag_options)
    bootstrap.run(app_script, False, [], flag_options)


if __name__ == "__main__":
    main()
