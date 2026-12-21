from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any


class MatterEventBroker:
    """
    Lightweight in-process async pub/sub for live matter events (Task 01 revocation,
    and later Task 03 presence/sync updates).
    """

    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[str]]] = defaultdict(set)

    def subscribe(self, matter_id: str) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=64)
        self._subscribers[matter_id].add(queue)
        return queue

    def unsubscribe(self, matter_id: str, queue: asyncio.Queue[str]) -> None:
        subs = self._subscribers.get(matter_id)
        if not subs:
            return
        subs.discard(queue)
        if not subs:
            self._subscribers.pop(matter_id, None)

    def publish(self, matter_id: str, event_type: str, payload: dict[str, Any]) -> None:
        subs = list(self._subscribers.get(matter_id, ()))
        if not subs:
            return
        message = json.dumps(
            {
                "type": event_type,
                "matter_id": matter_id,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                **payload,
            }
        )
        for queue in subs:
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                # Drop oldest buffered event rather than blocking backend writes.
                try:
                    queue.get_nowait()
                    queue.put_nowait(message)
                except asyncio.QueueEmpty:
                    pass


event_broker = MatterEventBroker()
