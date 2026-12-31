# -*- coding: utf-8 -*-
"""
Pure-asyncio UI EventBus for pushing incremental diffs from FlowCue-Core to React (/ws/ui).
Thread-safe: background threads (FFmpeg, AGY CLI, file watchers) can call `publish_threadsafe`.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from fastapi import WebSocket


class UIEventBus:
    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._clients: set[WebSocket] = set()
        self._seq: int = 0

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    @property
    def client_count(self) -> int:
        return len(self._clients)

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    async def publish(self, event_type: str, data: dict[str, Any] | None = None) -> None:
        if not self._clients:
            return
        self._seq += 1
        payload = json.dumps(
            {
                "type": str(event_type),
                "seq": self._seq,
                "ts": time.time(),
                "data": data or {},
            },
            ensure_ascii=False,
        )
        dead: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_text(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)

    def publish_threadsafe(self, event_type: str, data: dict[str, Any] | None = None) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(self.publish(event_type, data), loop)
        except Exception:
            pass
