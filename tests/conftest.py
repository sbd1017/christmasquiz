import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from quiz import content, db
from quiz.app import create_app
from quiz.config import Settings
from quiz.security import hash_secret

ROOT = Path(__file__).resolve().parent.parent
ORIGIN = "http://testserver"
PASSWORDS = {"host": "host-password-123", "scorer": "scorer-password-123", "display": "display-code-123"}
PINS = {"sample-team-a": "1111", "sample-team-b": "2222", "sample-team-c": "3333", "sample-team-d": "4444"}

# Hashing is deliberately slow; work it out once for the whole run.
HASHES = {role: hash_secret(pw) for role, pw in PASSWORDS.items()}


def sample_config():
    data = json.loads((ROOT / "sample" / "sample-quiz.json").read_text())
    for team in data["teams"]:
        team["pin"] = PINS[team["slug"]]
    return data


class Quiz:
    """The app plus one browser (TestClient with its own cookies) per person."""

    def __init__(self, tmp_path):
        self.settings = Settings(
            data_dir=tmp_path, base_path="/quiz", public_origin=ORIGIN, secret_key="x" * 40,
            host_password_hash=HASHES["host"], scorer_password_hash=HASHES["scorer"],
            display_code_hash=HASHES["display"], cookie_secure=False, trusted_proxies=("127.0.0.1",),
            backup_keep=60)
        self.app = create_app(self.settings)
        conn = self.conn()
        with db.transaction(conn):
            content.import_config(conn, content.QuizConfig.model_validate(sample_config()))
            db.set_setting(conn, "event_enabled", 1)
        conn.close()
        self.clients = []

    def conn(self):
        return db.connect(self.settings.db_path)

    def browser(self):
        client = TestClient(self.app, base_url=ORIGIN)
        client.__enter__()
        self.clients.append(client)
        client.csrf = ""
        return client

    def close(self):
        for c in self.clients:
            c.__exit__(None, None, None)

    def _csrf(self, client, page):
        html = client.get(page).text
        match = re.search(r'name="csrf-token" content="([^"]+)"', html)
        client.csrf = match.group(1) if match else ""

    def team(self, slug="sample-team-a"):
        client = self.browser()
        r = client.post("/quiz/api/team/login", json={"slug": slug, "pin": PINS[slug]}, headers={"origin": ORIGIN})
        assert r.status_code == 200, r.text
        self._csrf(client, f"/quiz/team/{slug}")
        return client

    def role(self, role):
        client = self.browser()
        r = client.post(f"/quiz/api/login/{role}", json={"password": PASSWORDS[role]}, headers={"origin": ORIGIN})
        assert r.status_code == 200, r.text
        self._csrf(client, f"/quiz/{role}")
        return client

    @staticmethod
    def post(client, path, body=None):
        return client.post(path, json=body or {}, headers={"origin": ORIGIN, "x-csrf-token": client.csrf})

    # ---- shortcuts ----

    def round_id(self, title):
        conn = self.conn()
        try:
            return conn.execute("SELECT id FROM rounds WHERE title = ?", (title,)).fetchone()["id"]
        finally:
            conn.close()

    def components(self, title):
        conn = self.conn()
        try:
            return [dict(r) for r in conn.execute(
                "SELECT c.* FROM components c JOIN questions q ON q.id = c.question_id JOIN rounds r ON r.id = q.round_id "
                "WHERE r.title = ? ORDER BY q.position, c.position", (title,))]
        finally:
            conn.close()

    def team_id(self, slug):
        conn = self.conn()
        try:
            return conn.execute("SELECT id FROM teams WHERE slug = ?", (slug,)).fetchone()["id"]
        finally:
            conn.close()


@pytest.fixture
def quiz(tmp_path):
    q = Quiz(tmp_path)
    yield q
    q.close()
