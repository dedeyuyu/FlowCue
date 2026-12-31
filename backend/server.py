# -*- coding: utf-8 -*-
"""
FlowCue-Core v3.0 Standalone FastAPI + Uvicorn + Pure-Asyncio Plugin Gateway Entrypoint.
Run via:
    python -m backend.server --port 18190 --ws-port 18188
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path
import sys

# Tell shared Classic services to skip PyQt6 QThread/pyqtSignal imports in FlowCue-Core v3.0
os.environ.setdefault("FLOWCUE_HEADLESS", "1")

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

# Ensure repo root is on sys.path even when launched directly
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend import __version__ as CORE_VERSION
from backend.context import CoreContext
from backend.routers import auto_image, auto_image_ext, batch_ext, browsers, colab_ext, extras, hosted, project_media, projects, projects_ext, quick_review, reels, settings, story, story_ext, system, video_compare

logging.basicConfig(
    level=logging.INFO,
    format="[FlowCue-Core %(asctime)s] %(levelname)s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)


def create_app(
    *,
    data_dir: str | Path | None = None,
    ws_ports: tuple[int, ...] = (18188,),
    start_gateway: bool = True,
) -> FastAPI:
    ctx = CoreContext(data_dir=data_dir, ws_ports=ws_ports)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        loop = asyncio.get_running_loop()
        ctx.event_bus.bind_loop(loop)
        if start_gateway and ws_ports:
            await ctx.gateway.start()
            ctx.mcp_bridge.start()
        try:
            yield
        finally:
            ctx.mcp_bridge.stop()
            await ctx.gateway.stop()
            ctx.shutdown()

    app = FastAPI(
        title="FlowCue-Core v3.0",
        version=CORE_VERSION,
        lifespan=lifespan,
    )
    app.state.ctx = ctx

    # Strict local-only CORS (Electron renderer + Vite dev server)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:18190",
            "http://localhost:18190",
            "app://.",
            "file://",
            "null",
        ],
        allow_origin_regex=r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(system.router)
    app.include_router(settings.router)
    app.include_router(quick_review.router)
    app.include_router(auto_image.router)
    app.include_router(auto_image_ext.router)
    app.include_router(browsers.router)
    app.include_router(projects.router)
    app.include_router(projects_ext.router)
    app.include_router(project_media.router)
    app.include_router(video_compare.router)
    app.include_router(hosted.router)
    app.include_router(story.router)
    app.include_router(story_ext.router)
    app.include_router(reels.router)
    app.include_router(extras.router)
    app.include_router(batch_ext.router)
    app.include_router(colab_ext.router)

    # Optionally serve built v3_frontend/dist static UI at / (after all /api and /ws routes)
    dist_dir = _REPO_ROOT / "v3_frontend" / "dist"
    if (dist_dir / "index.html").is_file():
        from fastapi.staticfiles import StaticFiles
        app.mount("/", StaticFiles(directory=str(dist_dir), html=True), name="v3_frontend")

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="FlowCue-Core v3.0 Headless Backend")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (always keep 127.0.0.1)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("FLOWCUE_CORE_PORT", "18190")))
    parser.add_argument("--ws-port", type=int, default=int(os.environ.get("FLOWCUE_WS_PORT", "18188")))
    parser.add_argument("--no-gateway", action="store_true", help="Disable Chrome Extension WS gateway")
    parser.add_argument("--data-dir", default="", help="Override FlowCue data dir")
    args = parser.parse_args()

    # Security guardrail: force loopback only
    bind_host = "127.0.0.1" if args.host not in ("127.0.0.1", "localhost", "::1") else args.host
    ws_ports = () if args.no_gateway else (args.ws_port,)
    app = create_app(
        data_dir=args.data_dir or None,
        ws_ports=ws_ports,
        start_gateway=not args.no_gateway,
    )
    uvicorn.run(
        app,
        host=bind_host,
        port=args.port,
        log_level="info",
        access_log=False,
    )


if __name__ == "__main__":
    main()
