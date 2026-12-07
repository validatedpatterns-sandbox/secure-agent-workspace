"""In-memory storage for kudos.

The app runs as a single replica with a single worker, so a list guarded by
a lock is enough for the demo. Data is lost on restart, which is fine here.
"""
import threading


class KudosStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._items = []

    def all(self):
        with self._lock:
            return [dict(item) for item in self._items]
