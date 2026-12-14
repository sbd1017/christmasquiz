"""Live updates: one in-memory event log, read over WebSocket or HTTP long-polling.

Events only say what changed; clients fetch state over ordinary HTTPS. If a client falls too far
behind, or the service restarted (new boot id), it is told to reload its state instead.
The app runs as a single process, so memory is the right place for this.
"""

import asyncio
import secrets
import threading
import time
from collections import deque

PRESENCE_TTL = 45   # seconds a long-polling device counts as connected after its last request


class Hub:
    def __init__(self, keep=1000, version=""):
        self.boot = secrets.token_hex(6)
        self.version = version   # the page code this server hands out; older pages reload themselves
        self.seq = 0
        self.events = deque(maxlen=keep)
        self.lock = threading.Lock()
        self.loop = None
        self.wake = None
        # team_id -> {device_id: expiry (monotonic seconds) or None while a WebSocket is open}
        self.devices = {}

    def attach(self, loop):
        self.loop = loop
        self.wake = asyncio.Event()

    def cursor(self):
        with self.lock:
            return {"boot": self.boot, "seq": self.seq, "v": self.version}

    def publish(self, channels, event):
        """Thread-safe: called from request threads after their transaction has committed."""
        with self.lock:
            self.seq += 1
            self.events.append((self.seq, frozenset(channels), {**event, "seq": self.seq}))
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self._wake_waiters)

    def _wake_waiters(self):
        self.wake.set()
        self.wake = asyncio.Event()

    def since(self, channels, boot, after):
        """(events, reset, seq) for a client that has seen everything up to `after`.

        seq is the position the client has now caught up to, read under the same lock as the events.
        """
        with self.lock:
            if boot != self.boot or after > self.seq:
                return [], True, self.seq
            if self.events and after < self.events[0][0] - 1:
                return [], True, self.seq
            return [e for seq, chans, e in self.events if seq > after and chans & channels], False, self.seq

    async def wait(self, channels, boot, after, timeout):
        deadline = time.monotonic() + timeout
        while True:
            wake = self.wake
            events, reset, seq = self.since(channels, boot, after)
            if events or reset:
                return events, reset, seq
            after = seq   # nothing for these channels up to here
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return [], False, seq
            try:
                await asyncio.wait_for(wake.wait(), remaining)
            except asyncio.TimeoutError:
                return [], False, after

    # ---- connected devices per team ----

    def device_seen(self, team_id, device, websocket=False):
        if not device:
            return
        with self.lock:
            team = self.devices.setdefault(team_id, {})
            before = len(team)
            if websocket:
                team[device] = None
            elif team.get(device, 0) is not None:
                team[device] = time.monotonic() + PRESENCE_TTL
            changed = len(team) != before
        if changed:
            self._presence_changed(team_id)

    def device_gone(self, team_id, device):
        with self.lock:
            team = self.devices.get(team_id, {})
            changed = team.pop(device, "missing") != "missing"
        if changed:
            self._presence_changed(team_id)

    def device_count(self, team_id):
        with self.lock:
            return len(self.devices.get(team_id, {}))

    def device_counts(self):
        with self.lock:
            return {t: len(d) for t, d in self.devices.items()}

    def prune(self):
        now = time.monotonic()
        changed = []
        with self.lock:
            for team_id, team in self.devices.items():
                stale = [d for d, exp in team.items() if exp is not None and exp < now]
                for d in stale:
                    del team[d]
                if stale:
                    changed.append(team_id)
        for team_id in changed:
            self._presence_changed(team_id)

    def _presence_changed(self, team_id):
        count = self.device_count(team_id)
        self.publish({f"team:{team_id}", "host"}, {"type": "presence", "team_id": team_id, "devices": count})
