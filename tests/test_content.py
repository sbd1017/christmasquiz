"""Quiz configuration, import/export, CSV and backups."""

import csv
import io
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

from conftest import ROOT, sample_config

from quiz import db
from quiz.cli import main as cli
from quiz.content import QuizConfig

FILMS = "Christmas Film Posters"


def test_sample_quiz_has_36_ordinary_points():
    cfg = QuizConfig.model_validate(sample_config())
    by_round = {r.title: sum(c.points for q in r.questions for c in q.components) for r in cfg.rounds}
    assert by_round == {FILMS: 8, "Christmas Music": 10, "Fact or Fiction": 10, "Christmas Connections": 8,
                        "Tie-breaker": 0}
    assert sum(p for t, p in by_round.items() if t != "Tie-breaker") == 36
    music = cfg.rounds[1].questions[0].components
    assert [c.label for c in music] == ["Song title", "Artist"]


def test_schema_file_matches_the_code():
    printed = subprocess.run([sys.executable, "-m", "quiz.cli", "schema"], capture_output=True, text=True,
                             cwd=ROOT, check=True).stdout
    assert json.loads(printed) == json.loads((ROOT / "docs" / "quiz-config.schema.json").read_text())


def test_validation_reports_problems(quiz):
    host = quiz.role("host")
    bad = sample_config()
    bad["rounds"][2]["questions"][0]["components"][0]["answer"] = "MAYBE"
    bad["rounds"][0]["questions"][0]["components"][0]["points"] = 1.25
    bad["rounds"][1]["questions"][0]["components"] = bad["rounds"][1]["questions"][0]["components"][:1]
    r = quiz.post(host, "/quiz/api/admin/import/validate", {"config": bad})
    errors = "\n".join(r.json()["errors"])
    assert r.json()["valid"] is False
    assert "FACT or FICTION" in errors and "whole number of steps" in errors and "at least two" in errors
    assert quiz.post(host, "/quiz/api/admin/import", {"config": bad}).status_code == 400


def test_export_edit_validate_and_reimport(quiz):
    host = quiz.role("host")
    exported = host.get("/quiz/api/admin/export.json").json()
    assert "pin" not in json.dumps(exported).lower()
    exported["title"] = "Edited quiz"
    exported["rounds"][0]["title"] = "Posters (edited)"
    exported["teams"].append({"name": "New Team", "active": True})
    r = quiz.post(host, "/quiz/api/admin/import/validate", {"config": exported})
    assert r.json()["valid"] is True and r.json()["summary"]["total_points"] == 36
    r = quiz.post(host, "/quiz/api/admin/import", {"config": exported})
    assert r.status_code == 200
    assert list(r.json()["new_pins"]) == ["new-team"]          # only the new team needed a PIN
    assert (quiz.settings.backup_dir / r.json()["backup"]).exists()
    again = host.get("/quiz/api/admin/export.json").json()
    assert again["title"] == "Edited quiz" and again["rounds"][0]["title"] == "Posters (edited)"
    # Existing teams kept their PINs.
    assert quiz.team("sample-team-a").get("/quiz/api/team/state").status_code == 200


def test_import_refuses_to_drop_answers_without_confirmation(quiz):
    host, team = quiz.role("host"), quiz.team()
    quiz.post(host, f"/quiz/api/host/rounds/{quiz.round_id(FILMS)}/open")
    quiz.post(team, "/quiz/api/team/answers", {"component_id": quiz.components(FILMS)[0]["id"], "value": "x"})
    cfg = host.get("/quiz/api/admin/export.json").json()
    assert quiz.post(host, "/quiz/api/admin/import", {"config": cfg}).status_code == 409
    assert quiz.post(host, "/quiz/api/admin/import", {"config": cfg, "clear_results": True}).status_code == 200


def test_started_rounds_only_allow_wording_changes(quiz):
    host = quiz.role("host")
    rid = quiz.round_id(FILMS)
    qid = quiz.conn().execute("SELECT id FROM questions WHERE round_id = ? ORDER BY position", (rid,)).fetchone()[0]
    question = {"type": "text", "prompt": "Fixed typo",
                "components": [{"label": "Film title", "points": 1, "step": 0.5, "answer": "Corrected", "accepted": []}]}
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/open")
    assert quiz.post(host, f"/quiz/api/admin/questions/{qid}", {"question": question}).status_code == 200
    question["components"][0]["points"] = 2
    question["components"][0]["step"] = 1
    assert quiz.post(host, f"/quiz/api/admin/questions/{qid}", {"question": question}).status_code == 409
    assert quiz.post(host, f"/quiz/api/admin/rounds/{rid}/questions", {"question": question}).status_code == 409
    assert quiz.post(host, f"/quiz/api/admin/rounds/{rid}/delete").status_code == 409


def test_admin_builds_a_round_from_scratch(quiz):
    host = quiz.role("host")
    r = quiz.post(host, "/quiz/api/admin/rounds", {"title": "Bonus round"})
    rid = r.json()["id"]
    q = {"type": "multi_text", "components": [
        {"label": "Character", "points": 2, "step": 0.5, "answer": "Buddy"},
        {"label": "Actor", "points": 1, "answer": "Will Ferrell", "accepted": ["Ferrell"]}]}
    assert quiz.post(host, f"/quiz/api/admin/rounds/{rid}/questions", {"question": q}).status_code == 200
    bad = {"type": "tiebreaker", "components": [{"label": "Guess", "points": 0, "answer": "5"}]}
    assert quiz.post(host, f"/quiz/api/admin/rounds/{rid}/questions", {"question": bad}).status_code == 409
    content = host.get("/quiz/api/admin/content").json()
    bonus = next(r for r in content["rounds"] if r["id"] == rid)
    assert bonus["points"] == 3 and bonus["questions"][0]["components"][1]["accepted"] == ["Ferrell"]
    team = quiz.post(host, "/quiz/api/admin/teams", {"name": "The Elves", "pin": "5678"})
    assert team.json()["pin"] == "5678"
    assert "The Elves" in quiz.browser().get("/quiz").text


def test_csv_exports(quiz):
    host, team = quiz.role("host"), quiz.team()
    quiz.post(host, f"/quiz/api/host/rounds/{quiz.round_id(FILMS)}/open")
    quiz.post(team, "/quiz/api/team/answers", {"component_id": quiz.components(FILMS)[0]["id"], "value": "=1+1"})
    r = host.get("/quiz/api/host/answers.csv")
    assert r.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows[0][:5] == ["Round", "Question", "Field", "Team", "Answer"]
    answered = [row for row in rows if row[3] == "Sample Team A" and row[1] == "1" and row[0] == FILMS]
    assert answered[0][4] == "'=1+1"   # neutralised for spreadsheets
    scores = list(csv.reader(io.StringIO(host.get("/quiz/api/host/scores.csv").content.decode("utf-8-sig"))))
    assert scores[0][0] == "Team" and len(scores) == 5


def test_backup_download_and_restore(quiz, tmp_path, monkeypatch):
    host, team = quiz.role("host"), quiz.team()
    quiz.post(host, f"/quiz/api/host/rounds/{quiz.round_id(FILMS)}/open")
    cid = quiz.components(FILMS)[0]["id"]
    quiz.post(team, "/quiz/api/team/answers", {"component_id": cid, "value": "Before backup"})
    download = host.get("/quiz/api/host/backup.sqlite3")
    assert download.status_code == 200 and download.content.startswith(b"SQLite format 3")
    saved = tmp_path / "downloaded.sqlite3"
    saved.write_bytes(download.content)

    quiz.post(team, "/quiz/api/team/answers", {"component_id": cid, "value": "After backup"})
    monkeypatch.setenv("QUIZ_DATA_DIR", str(quiz.settings.data_dir))
    assert cli(["restore", str(saved)]) == 0
    value = sqlite3.connect(quiz.settings.db_path).execute(
        "SELECT value FROM answers WHERE component_id = ?", (cid,)).fetchone()[0]
    assert value == "Before backup"
    assert any("before-restore" in p.name for p in db.list_backups(quiz.settings.backup_dir))


def test_restore_refuses_a_broken_file(quiz, tmp_path, monkeypatch):
    junk = tmp_path / "junk.sqlite3"
    junk.write_bytes(b"not a database")
    monkeypatch.setenv("QUIZ_DATA_DIR", str(quiz.settings.data_dir))
    try:
        cli(["restore", str(junk)])
    except sqlite3.DatabaseError:
        pass
    else:
        raise AssertionError("restore accepted a broken file")


def test_backups_are_pruned(tmp_path):
    path = tmp_path / "quiz.sqlite3"
    db.migrate(path)
    for i in range(5):
        db.backup(path, tmp_path / "backups", f"test {i}", keep=3)
    assert len(db.list_backups(tmp_path / "backups")) == 3


def test_wal_mode_is_on(quiz):
    assert quiz.conn().execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert Path(quiz.settings.db_path).exists()


def test_role_pins_are_digits(tmp_path, capsys):
    env = tmp_path / "env"
    assert cli(["set-password", "host", "--env", str(env)]) == 0
    pin = capsys.readouterr().out.splitlines()[0].split(": ")[1]
    assert pin.isdigit() and len(pin) == 6
    assert cli(["set-password", "scorer", "--pin", "4821", "--env", str(env)]) == 0
    assert cli(["set-password", "display", "--pin", "abc123", "--env", str(env)]) == 1
    text = env.read_text()
    assert "QUIZ_HOST_PASSWORD_HASH=scrypt:" in text and "QUIZ_SCORER_PASSWORD_HASH=scrypt:" in text
    assert "QUIZ_DISPLAY_CODE_HASH" not in text
