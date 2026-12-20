# Christmas quiz

A small self-hosted web app for an office Christmas quiz. The host steps through the questions,
pictures and sound clips on the big screen, teams enter answers on their own devices, clear answers
are marked automatically, and a scoreboard shows the published standings. The questions can also stay
in a slideshow, with the site used for answers and scores only.

**Try it: [mubar.uk/quiz-demo](https://mubar.uk/quiz-demo/)**. You run a short quiz as the host and play it as one of the
teams, with the host's phone, the big screen and the team's phone side by side.

It was built for one office quiz, run from a Raspberry Pi 5 behind nginx and Cloudflare Tunnel, and
runs anywhere Python 3.11 does. Teams sign in on their own phones or laptops, so it works for a room
or for a quiz over Teams or Zoom with the slides shared.

## Architecture

- **Python 3.11, FastAPI and uvicorn**, one process on `127.0.0.1:8991`. No build step: plain HTML
  templates (Jinja2), one stylesheet and a few ES modules.
- **SQLite** in WAL mode (`/var/lib/christmasquiz/quiz.sqlite3`). Every state change runs in a
  `BEGIN IMMEDIATE` transaction. Schema in `migrations/`, applied on start.
- **Live updates**: a WebSocket per page, with automatic fallback to HTTPS long-polling when a network
  blocks WebSockets. Events only say what changed; pages then fetch state over ordinary requests, so
  a missed event or a restart just means a reload of state (`quiz/live.py`).
- **Roles**: team, host, scorer and display, each signing in with a numeric PIN. Server-side sessions in
  SQLite (the cookie holds a random token; the database holds its HMAC), one cookie per role, CSRF
  token on every write, role checked on every request. Team requests never name a team: the team
  always comes from the session.
- **Scores**: marks are drafts until the host publishes a round. Publishing writes a snapshot (each
  team's marks and the leaderboard); teams and the display read only snapshots.
- **Running it**: one button on the host page always does the next thing, and says what that is: show a
  round, open it with its first question, step through, lock it, step through the answers, show the
  leaderboard, then start the next round, up to the final reveal (and the tie-breaker, if teams are level).
  Answers that need marking appear beside it and hold the leaderboard back until they are done. The host can
  go to any round at any time and carry on from there, from a phone and a laptop at once.
- **Join links**: each team has its own link under Teams and content. One press on the page it opens signs
  the device in, so link previews don't. PINs still work too. A link is worked out from `QUIZ_SECRET_KEY`,
  is never stored, and stops working when the host makes a new one or the key changes.
- **Big screen**: the host page moves the display through a round's title, its questions, all of them
  together, and, once the round is locked for everyone, its answers (`quiz/slides.py`). Clips play on the
  display when the host presses **Play clip**. Browsers stay silent until the page has been clicked once, so
  the display has a button for that. Publishing scores replaces the slide with the standings.
- **Pictures and clips** are uploaded per question under Teams and content: JPEG, PNG, WebP or GIF up to
  10 MB, and MP3, M4A, OGG or WAV up to 20 MB, checked by content. They are kept in `<data dir>/media`,
  never in the repository, and only the host and the display can fetch them.
- **Automatic marking**: when a round locks, typed answers that clearly match are marked, allowing for
  small misspellings, articles, accents and figures (`quiz/matching.py`). Everything doubtful goes to the
  scorer's **To check** list, where one mark covers every team that gave the same answer. Any mark can be
  changed. **Copy for Claude or ChatGPT** copies the list, without team names, for a second opinion; the
  app itself contacts no outside service.
- **Podium**: each team has a character (Father Christmas, an elf or John McClane, chosen per team
  under Teams and content). After every published round the display shows the table beside a podium,
  and the standings fade in one team at a time from last place up, each team's row and character
  together. The first published round introduces the characters in turn. Team pages hold back their
  position until the reveal has played, and the host page can replay it.
- **Final reveal**: publishing the last round (and the tie-breaker, when teams are level on points)
  switches the display to the final standings by itself. The podium fills from third place up, then the
  trophy turns gold with the winner's name. Team pages hold back positions until it ends, and the host
  page can replay it.

```
quiz/app.py         app factory, headers, health        quiz/game.py     rounds, answers, marking, publishing
quiz/routes/*.py    pages and the JSON API per role     quiz/content.py  JSON format, import/export, editing rules
quiz/live.py        WebSocket / long-poll event log     quiz/ranking.py  1, 2, 2, 4 ranking and tie-breaker
quiz/security.py    hashing, sessions, login limits     quiz/cli.py      setup, PINs, backups, restore
quiz/slides.py      what the display shows           quiz/media.py    pictures and sound clips
quiz/matching.py    lenient matching of typed answers
quiz/demo.py        the public demo: a quiz per visitor
```

## Local setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
cp .env.example .env
.venv/bin/python -m quiz.cli init-secrets --env .env     # prints host, scorer and display PINs once
set -a; . ./.env; set +a
.venv/bin/python -m quiz.cli import sample/sample-quiz.json   # prints the sample teams' PINs
.venv/bin/python -m quiz
```

Then open `http://127.0.0.1:8991/quiz/host`, sign in and enable the event.

## Environment variables

| Variable | Meaning |
|----------|---------|
| `QUIZ_DATA_DIR` | Folder for `quiz.sqlite3`, `backups/` and `media/`. Outside the repository in production. |
| `QUIZ_HOST`, `QUIZ_PORT` | Where uvicorn listens (`127.0.0.1:8991`). |
| `QUIZ_BASE_PATH` | Public path prefix, `/quiz`. |
| `QUIZ_PUBLIC_ORIGIN` | The site's origin, such as `https://quiz.example.com`. Writes and WebSockets from other origins are refused. |
| `QUIZ_COOKIE_SECURE` | `1` behind HTTPS. |
| `QUIZ_TRUSTED_PROXIES` | Addresses allowed to set `X-Real-IP` (nginx on the same machine). |
| `QUIZ_BACKUP_KEEP` | How many backups to keep (60). |
| `QUIZ_SECRET_KEY` | Random, 32+ characters; keys the session token hashes. |
| `QUIZ_HOST_PASSWORD_HASH`, `QUIZ_SCORER_PASSWORD_HASH`, `QUIZ_DISPLAY_CODE_HASH` | scrypt hashes of the role PINs, never the PINs. |

## Running the demo

`python -m quiz.demo` serves the demo page, by default at `http://127.0.0.1:8992/quiz-demo/`. It needs no setup and is separate from a real
quiz. Every visitor gets a copy of the quiz in `sample/demo` under an address that can't be guessed, deleted half an
hour after they last use it. The other two teams are played by the demo. Settings, uploads, exports, backups and
sign-in are switched off.

| Variable | Meaning |
|----------|---------|
| `QUIZ_DEMO_QUIZ` | Another folder like `sample/demo`: a `quiz.json` with its pictures, clips and the other teams' answers. |
| `QUIZ_DEMO_HOME` | Where the page's **More projects** link goes. Left out, there is no link. |

The copies are kept in `seed` and `visits` under `QUIZ_DATA_DIR`, both emptied on every start. `QUIZ_PUBLIC_ORIGIN`, `QUIZ_HOST`,
`QUIZ_PORT` and `QUIZ_BASE_PATH` work as above. A reverse proxy has to let this site frame the pages
(`frame-ancestors 'self'`). The sample pictures were drawn for the demo, and its tunes are public-domain melodies.

## Testing

```bash
.venv/bin/python -m pytest
```

Covers round states, role permissions, team isolation, locking, emergency reopening, Fact or Fiction
marking, half points, ranking and ties, snapshots, the tie-breaker, import/export, CSV, backups and
the WebSocket and long-poll paths. `deploy/install.sh` runs the same tests on the server before installing.

## `/quiz` base path

Every URL the app produces starts with `QUIZ_BASE_PATH`: pages, `/quiz/static/...` (versioned with
`?v=`, cached for a year), `/quiz/api/...` (never cached), `/quiz/api/live/ws`, `/quiz/api/live/poll`
and `/quiz/health`. Cookies are scoped to `Path=/quiz`. nginx passes the path through unchanged.

| Page | Who |
|------|-----|
| `/quiz` | everyone: team buttons, or "The quiz is not currently open" |
| `/quiz/join/<token>` | a team's own link: signs in without a PIN |
| `/quiz/team/<slug>` | a team, after its PIN or link |
| `/quiz/host` | host dashboard |
| `/quiz/admin` | host: settings, teams, PINs, rounds, questions, import/export |
| `/quiz/scorer` | scorer (or host) |
| `/quiz/display` | questions, answers and scoreboard for the big screen, display code |

## Production service

| | |
|---|---|
| Service | `christmasquiz.service` (user `christmasquiz`, sandboxed, restarts on failure, starts at boot) |
| Code | `/opt/christmasquiz` (root-owned) with its venv |
| Settings | `/etc/christmasquiz/env` (root:christmasquiz 0640) |
| Database | `/var/lib/christmasquiz/quiz.sqlite3` |
| Backups | `/var/lib/christmasquiz/backups/` |
| Logs | `journalctl -u christmasquiz`, plus nginx's access log |
| Admin command | `sudo christmasquiz-admin --help` |

Install or update from a checkout on the server (Debian or Raspberry Pi OS, with systemd):

```bash
sudo deploy/install.sh --activate
```

The first run creates `/etc/christmasquiz/env` and prints the host, scorer and display PINs
(6 digits) once. To replace one later: `sudo christmasquiz-admin set-password host` (generates one)
or `sudo christmasquiz-admin set-password host --pin 4821` (4 to 8 digits), then
`sudo systemctl restart christmasquiz`.

## Reverse proxy

The app listens on `127.0.0.1` only; put nginx (or another proxy) in front for HTTPS. The site needs a
`/quiz` location proxying to `127.0.0.1:8991`, a WebSocket location for `/quiz/api/live/ws`, a 21 MB
body limit for `/quiz/api/admin/media/`, and its own rate limits, roomy enough for colleagues who share
one office address. `deploy/nginx-quiz.conf` is the configuration to use. Cloudflare Tunnel in front of nginx needs nothing
quiz-specific.

## Backup and restore

A backup is written automatically when a round is locked, before an import, before a reset, before
deleting a team, round or question, and before a restore. The newest 60 are kept. The host page also has
**Back up now** and **Download database backup**.

```bash
sudo christmasquiz-admin list-backups
sudo systemctl stop christmasquiz
sudo christmasquiz-admin restore /var/lib/christmasquiz/backups/quiz-....sqlite3
sudo systemctl start christmasquiz
```

To restore a downloaded file, copy it into `/var/lib/christmasquiz/backups/` first
(`sudo install -o christmasquiz -g christmasquiz -m 0600 FILE /var/lib/christmasquiz/backups/`).
Restore checks the file's integrity and saves the current database before replacing it.

Pictures and clips are files beside the database, not inside its backups, and are never deleted by the app:
copy `/var/lib/christmasquiz/media/` as well when moving to another server.

Git holds the code and the configuration format only. Answers, scores and PINs live only in the
database and its backups.

## Quiz import and export

The quiz is a JSON file: see `sample/sample-quiz.json` (clearly marked placeholder content) and
`docs/quiz-config.schema.json`. Question types:

| `type` | Fields | Marking |
|--------|--------|---------|
| `text` | one | automatic when it clearly matches, otherwise the scorer, in steps of `step` (0.5 on a 1-point field = 0, 0.5 or 1) |
| `multi_text` | two or more, each with its own `label`, `points` and `step` | the same, field by field |
| `fact_fiction` | FACT / FICTION buttons; `answer` is `FACT` or `FICTION` | automatic |
| `tiebreaker` | one number; `points` must be 0; its round has `counts_in_total: false` | closest wins |

Each field can list `accepted` variants, which are matched the same way as the answer. Teams are optional in the file; leave `pin`
out to keep a team's PIN (matched by `slug`) or have one generated, which the import shows once.

In the app: **Teams and content › Import and export**: export, edit, **Validate**, then **Import**.
From the command line: `sudo christmasquiz-admin validate FILE` and `sudo christmasquiz-admin import FILE`.
Importing replaces rounds and questions; if there are already answers it refuses unless you confirm
clearing them. Exports never contain PINs. They
name each question's picture and clip but don't contain the files; an import leaves out any the server doesn't have.

## Updating and rollback

Update the server's checkout (`git pull`, or push to it), then run the installer again:

```bash
sudo deploy/install.sh --activate
```

Restarting keeps all state: rounds, answers, marks and sessions are in the database, and open pages
reconnect by themselves, reloading if the code has changed. To roll back, check out the previous tag or commit and run the installer
again (`git checkout v1.0.0 && sudo deploy/install.sh --activate`). Migrations only ever add, so an older
version runs against a newer database only if no migration was added in between; restore the backup
from before the upgrade if one was.

## Licence

MIT: see `LICENSE`.
