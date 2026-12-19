"""Password/PIN hashing, server-side sessions and login rate limiting."""

import base64
import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

SESSION_HOURS = {"team": 12, "host": 12, "scorer": 12, "display": 48}
COOKIE_NAMES = {"team": "quiz_team", "host": "quiz_host", "scorer": "quiz_scorer", "display": "quiz_display"}

# scrypt cost: about 60 ms per check on a Pi 5, which also slows guessing.
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1


def hash_secret(secret: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(secret.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    # ':' rather than '$' so the value survives shell-style env files unquoted.
    return "scrypt:%d:%d:%d:%s:%s" % (SCRYPT_N, SCRYPT_R, SCRYPT_P,
                                       base64.b64encode(salt).decode(), base64.b64encode(digest).decode())


def verify_secret(secret: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split(":")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(secret.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                                dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def generate_pin() -> str:
    return "%06d" % secrets.randbelow(1_000_000)


def token_hash(secret_key: str, token: str) -> str:
    return hmac.new(secret_key.encode(), token.encode(), hashlib.sha256).hexdigest()


def join_token(secret_key: str, slug: str, nonce: str) -> str:
    """The secret part of a team's join link: worked out when needed, so it isn't stored anywhere."""
    digest = hmac.new(secret_key.encode(), f"join|{slug}|{nonce}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest[:18]).decode()


def create_session(conn, secret_key, role, team_id=None):
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(24)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(hours=SESSION_HOURS[role])
    conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now.isoformat(),))
    conn.execute("INSERT INTO sessions (token_hash, role, team_id, csrf, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?)",
                 (token_hash(secret_key, token), role, team_id, csrf, now.isoformat(), expires.isoformat()))
    return token, SESSION_HOURS[role] * 3600


def load_session(conn, secret_key, role, token):
    if not token or len(token) > 200:
        return None
    row = conn.execute("SELECT s.*, t.slug AS team_slug, t.name AS team_name, t.active AS team_active "
                       "FROM sessions s LEFT JOIN teams t ON t.id = s.team_id "
                       "WHERE s.token_hash = ? AND s.role = ? AND s.expires_at > ?",
                       (token_hash(secret_key, token), role, datetime.now(timezone.utc).isoformat())).fetchone()
    if row is None:
        return None
    if role == "team" and not row["team_active"]:
        return None
    return dict(row)


def delete_session(conn, secret_key, token):
    if token:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash(secret_key, token),))


class LoginLimiter:
    """Counts failed sign-ins in a sliding window, per IP and per IP + target.

    Colleagues on corporate laptops share one outgoing address, so the per-IP allowance is generous;
    the per-target limit is what stops someone working through one team's PINs.
    """

    def __init__(self, per_target=8, per_ip=40, window=600):
        self.per_target, self.per_ip, self.window = per_target, per_ip, window
        self.failures = defaultdict(deque)
        self.lock = threading.Lock()

    def _count(self, key, now):
        q = self.failures[key]
        while q and q[0] < now - self.window:
            q.popleft()
        return len(q)

    def blocked(self, ip, target) -> bool:
        now = time.monotonic()
        with self.lock:
            return self._count(("ip", ip), now) >= self.per_ip or self._count((ip, target), now) >= self.per_target

    def failed(self, ip, target) -> None:
        now = time.monotonic()
        with self.lock:
            self.failures[("ip", ip)].append(now)
            self.failures[(ip, target)].append(now)

    def reset(self) -> None:
        with self.lock:
            self.failures.clear()
