"""Phase 1 tests. All HTTP is faked, so these never touch the network.

tests/fixtures/chesscom_api.json maps each API URL to its response. It holds
three months: one game in October, two in November, and five in December, of
which three must be filtered out (a chess960 game, a daily game, one with no PGN).
"""

import json
from pathlib import Path

import pytest
import requests

from blunder_trainer import db
from blunder_trainer.cli import main
from blunder_trainer.config import Config, ConfigError, load_config
from blunder_trainer.fetch_chesscom import FetchError, fetch_games, get_json, map_result

API = json.loads((Path(__file__).parent / "fixtures" / "chesscom_api.json").read_text())


def make_response(status=200, body=None, headers=None):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode()
    response.headers.update(headers or {})
    return response


@pytest.fixture
def api(monkeypatch):
    """Serve the fixture instead of the network. Returns the list of (url, User-Agent) calls."""
    calls = []

    def fake_get(session, url, **kwargs):
        calls.append((url, session.headers["User-Agent"]))
        return make_response(body=API[url]) if url in API else make_response(404)

    monkeypatch.setattr(requests.Session, "get", fake_get)
    return calls


@pytest.fixture
def config(tmp_path):
    return Config(
        chesscom_username="testplayer",  # the fixture spells it "TestPlayer"
        time_classes=("rapid", "blitz", "bullet"),
        months_back=2,
        contact_email="me@test.invalid",
        db_path=tmp_path / "data" / "trainer.db",
    )


@pytest.fixture
def conn(config):
    connection = db.connect(config.db_path)
    yield connection
    connection.close()


@pytest.mark.parametrize(
    "my_code, opp_code, expected",
    [("win", code, "win") for code in ("checkmated", "resigned", "timeout", "abandoned")]
    + [(code, "win", "loss") for code in ("checkmated", "resigned", "timeout", "abandoned")]
    + [
        (code, code, "draw")
        for code in ("agreed", "stalemate", "repetition", "insufficient", "50move")
    ]
    + [("timevsinsufficient", "timevsinsufficient", "draw")],
)
def test_map_result(my_code, opp_code, expected):
    assert map_result(my_code, opp_code) == expected


def test_fetch_stores_games_from_my_point_of_view(api, config, conn):
    fetch_games(config, conn)
    rows = conn.execute(
        "SELECT id, time_class, my_color, my_rating, opp_rating, result FROM games ORDER BY id"
    )
    assert [tuple(row) for row in rows] == [
        ("game-2", "rapid", "white", 232, 332, "win"),
        ("game-3", "blitz", "black", 333, 233, "loss"),
        ("game-4", "bullet", "black", 334, 234, "draw"),
        ("game-5", "rapid", "white", 235, 335, "loss"),
    ]


def test_fetch_requests_only_the_newest_months(api, config, conn):
    fetch_games(config, conn)
    assert [url.split("/games/")[1] for url, _ in api] == ["archives", "2025/11", "2025/12"]
    assert all("me@test.invalid" in user_agent for _, user_agent in api)


def test_fetch_respects_time_classes(api, config, conn):
    only_blitz = Config(**{**vars(config), "time_classes": ("blitz",)})
    assert str(fetch_games(only_blitz, conn)) == "Fetched 1 games (blitz 1), 1 new."


def test_fetching_twice_adds_no_duplicates(api, config, conn):
    first = fetch_games(config, conn)
    conn.execute("UPDATE games SET analyzed = 1")
    second = fetch_games(config, conn)

    assert str(first) == "Fetched 4 games (rapid 2, blitz 1, bullet 1), 4 new."
    assert str(second) == "Fetched 4 games (rapid 2, blitz 1, bullet 1), 0 new."
    # Four rows, and the second run did not reset the analyzed flag.
    assert conn.execute("SELECT COUNT(*), SUM(analyzed) FROM games").fetchone()[:] == (4, 4)


def test_429_waits_then_retries(monkeypatch):
    responses = iter(
        [make_response(429), make_response(429, headers={"Retry-After": "7"}), make_response(body={"ok": 1})]
    )
    waits = []
    monkeypatch.setattr(requests.Session, "get", lambda *args, **kwargs: next(responses))
    monkeypatch.setattr("time.sleep", waits.append)

    assert get_json(requests.Session(), "https://x.test") == {"ok": 1}
    assert waits == [1, 7]


def test_429_gives_up_eventually(monkeypatch):
    waits = []
    monkeypatch.setattr(requests.Session, "get", lambda *args, **kwargs: make_response(429))
    monkeypatch.setattr("time.sleep", waits.append)

    with pytest.raises(FetchError, match="rate limiting"):
        get_json(requests.Session(), "https://x.test")
    assert waits == [1, 2, 4, 8]


def write_config(tmp_path, username="testplayer", months_back=6):
    path = tmp_path / "config.toml"
    path.write_text(
        f'[player]\nchesscom_username = "{username}"\n'
        f'[fetch]\nmonths_back = {months_back}\ncontact_email = "me@test.invalid"\n'
    )
    return path


def test_cli_fetch_prints_summary(api, tmp_path, capsys):
    assert main(["--config", str(write_config(tmp_path)), "fetch"]) == 0
    assert capsys.readouterr().out == "Fetched 5 games (rapid 3, blitz 1, bullet 1), 5 new.\n"


def test_cli_reports_unknown_player(api, tmp_path, capsys):
    assert main(["--config", str(write_config(tmp_path, username="nobody")), "fetch"]) == 1
    assert "Check chesscom_username" in capsys.readouterr().err


@pytest.mark.parametrize(
    "bad, message",
    [({"username": "YOUR_USERNAME"}, "chesscom_username"), ({"months_back": 0}, "months_back")],
)
def test_config_rejects_bad_values(tmp_path, bad, message):
    with pytest.raises(ConfigError, match=message):
        load_config(write_config(tmp_path, **bad))


def test_missing_config_explains_what_to_do(tmp_path):
    with pytest.raises(ConfigError, match="config.example.toml"):
        load_config(tmp_path / "config.toml")
