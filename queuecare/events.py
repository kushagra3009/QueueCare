"""In-process thread-safe Server-Sent Events (SSE) broker per clinic."""

from __future__ import annotations

import queue
import threading
import time


class ClinicEventBroker:
    """Publishes clinic queue/settings change ticks to connected SSE clients."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: dict[str, set[queue.Queue[str]]] = {}
        self.shutdown_event = threading.Event()

    def subscribe(self, slug: str) -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=16)
        with self._lock:
            self._subscribers.setdefault(slug, set()).add(q)
        return q

    def unsubscribe(self, slug: str, q: queue.Queue[str]) -> None:
        with self._lock:
            subs = self._subscribers.get(slug)
            if subs is not None:
                subs.discard(q)
                if not subs:
                    self._subscribers.pop(slug, None)

    def publish(self, slug: str, reason: str = "state_changed") -> None:
        payload = f'{{"reason":"{reason}","at":{int(time.time())}}}'
        with self._lock:
            subs = list(self._subscribers.get(slug, ()))
        for q in subs:
            try:
                q.put_nowait(payload)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except queue.Empty:
                    pass

    def close_all(self) -> None:
        self.shutdown_event.set()
        with self._lock:
            for subs in self._subscribers.values():
                for q in subs:
                    try:
                        q.put_nowait("")
                    except queue.Full:
                        pass
            self._subscribers.clear()
