"""Live updates over WebSocket and long-polling, and connected-device counts."""

import asyncio

from conftest import ORIGIN

from quiz.live import Hub

FILMS = "Christmas Film Posters"


def test_hub_filters_by_channel_and_resets_stale_clients():
    hub = Hub(keep=3)
    boot = hub.boot
    hub.publish({"team:1"}, {"type": "answer"})
    hub.publish({"team:2"}, {"type": "answer"})
    events, reset, seq = hub.since({"team:1"}, boot, 0)
    assert [e["seq"] for e in events] == [1] and not reset and seq == 2
    assert hub.since({"team:1"}, "old-boot", 0)[1] is True      # the service restarted
    for _ in range(5):
        hub.publish({"team:1"}, {"type": "answer"})
    assert hub.since({"team:1"}, boot, 1)[1] is True            # fell too far behind


def test_long_poll_waits_for_an_event():
    async def scenario():
        hub = Hub()
        hub.attach(asyncio.get_running_loop())
        waiter = asyncio.create_task(hub.wait({"teams"}, hub.boot, 0, 5))
        await asyncio.sleep(0.05)
        assert not waiter.done()
        hub.publish({"teams"}, {"type": "state"})
        events, reset, seq = await asyncio.wait_for(waiter, 1)
        assert events[0]["type"] == "state" and seq == 1

    asyncio.run(scenario())


def test_two_devices_share_answers_over_websocket(quiz):
    host = quiz.role("host")
    phone, laptop = quiz.team("sample-team-a"), quiz.team("sample-team-a")
    rid = quiz.round_id(FILMS)
    cid = quiz.components(FILMS)[0]["id"]
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/open")
    cursor = laptop.get("/quiz/api/team/state").json()["live"]
    url = f"/quiz/api/live/ws?role=team&boot={cursor['boot']}&after={cursor['seq']}&device=laptop"
    with laptop.websocket_connect(url, headers={"origin": ORIGIN}) as ws:
        quiz.post(phone, "/quiz/api/team/answers", {"component_id": cid, "value": "The Grinch", "device": "phone"})
        message = ws.receive_json()
        while not any(e["type"] == "answer" for e in message["events"]):
            message = ws.receive_json()
        answer = next(e for e in message["events"] if e["type"] == "answer")
        assert answer["value"] == "The Grinch" and answer["component_id"] == cid and answer["device"] == "phone"
        assert quiz.app.state.hub.device_count(quiz.team_id("sample-team-a")) == 1


def test_websocket_from_another_site_is_refused(quiz):
    team = quiz.team()
    try:
        with team.websocket_connect("/quiz/api/live/ws?role=team", headers={"origin": "https://evil.example"}) as ws:
            ws.receive_json()
    except Exception:
        return
    raise AssertionError("cross-site WebSocket was accepted")


def test_long_polling_works_without_websockets(quiz):
    host = quiz.role("host")
    phone, laptop = quiz.team("sample-team-a"), quiz.team("sample-team-a")
    rid = quiz.round_id(FILMS)
    cid = quiz.components(FILMS)[0]["id"]
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/open")
    cursor = laptop.get("/quiz/api/team/state").json()["live"]
    quiz.post(phone, "/quiz/api/team/answers", {"component_id": cid, "value": "Elf", "device": "phone"})
    r = laptop.get(f"/quiz/api/live/poll?role=team&boot={cursor['boot']}&after={cursor['seq']}&device=laptop")
    data = r.json()
    assert r.status_code == 200 and not data["reset"]
    assert any(e["type"] == "answer" and e["value"] == "Elf" for e in data["events"])
    assert r.headers["cache-control"] == "no-store"
    # A polling device counts as connected.
    assert quiz.app.state.hub.device_count(quiz.team_id("sample-team-a")) == 1


def test_round_opening_reaches_every_team(quiz):
    host, a, b = quiz.role("host"), quiz.team("sample-team-a"), quiz.team("sample-team-b")
    cursors = [c.get("/quiz/api/team/state").json()["live"] for c in (a, b)]
    quiz.post(host, f"/quiz/api/host/rounds/{quiz.round_id(FILMS)}/open")
    for client, cur in zip((a, b), cursors):
        data = client.get(f"/quiz/api/live/poll?role=team&boot={cur['boot']}&after={cur['seq']}").json()
        assert any(e["type"] == "state" for e in data["events"])
        assert client.get("/quiz/api/team/state").json()["rounds"][0]["editable"] is True


def test_stale_cursor_after_restart_asks_for_a_reload(quiz):
    team = quiz.team()
    data = team.get("/quiz/api/live/poll?role=team&boot=previous-run&after=99").json()
    assert data["reset"] is True and data["boot"] == quiz.app.state.hub.boot


def test_pages_learn_when_the_server_has_newer_code(quiz):
    import re
    display = quiz.role("display")
    page_version = re.search(r'name="quiz-version" content="([^"]+)"', display.get("/quiz/display").text).group(1)
    cursor = display.get("/quiz/api/display/state").json()["live"]
    assert cursor["v"] == page_version
    data = display.get(f"/quiz/api/live/poll?role=display&boot=previous-run&after=0").json()
    assert data["v"] == page_version   # a page with another version reloads itself


def test_request_connection_works_across_worker_threads(quiz):
    # A request's dependencies and endpoint can run on different threadpool threads.
    import threading
    from quiz import db
    conn = db.connect(quiz.settings.db_path)
    result = {}
    worker = threading.Thread(target=lambda: result.update(n=conn.execute("SELECT COUNT(*) FROM teams").fetchone()[0]))
    worker.start(); worker.join()
    conn.close()
    assert result["n"] == 4


def test_simultaneous_state_requests_all_succeed(quiz):
    from concurrent.futures import ThreadPoolExecutor
    host, display = quiz.role("host"), quiz.role("display")
    teams = [quiz.team(s) for s in ("sample-team-a", "sample-team-b", "sample-team-c", "sample-team-d")]
    calls = [(host, "/quiz/api/host/state"), (display, "/quiz/api/display/state")] + \
            [(t, "/quiz/api/team/state") for t in teams]
    with ThreadPoolExecutor(12) as pool:
        codes = list(pool.map(lambda c: c[0].get(c[1]).status_code, calls * 10))
    assert set(codes) == {200}
