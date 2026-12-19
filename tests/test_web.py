"""Phase 4 tests, using Flask's test client. The board itself runs in the browser."""

import time

import pytest

from blunder_trainer import db
from blunder_trainer.web.app import create_app, is_correct

FREE_QUEEN = "4k3/8/8/3q4/8/4N3/8/4K3 w - - 0 1"


@pytest.fixture
def path(tmp_path):
    return tmp_path / "trainer.db"


@pytest.fixture
def conn(path):
    connection = db.connect(path)
    yield connection
    connection.close()


@pytest.fixture
def client(path):
    return create_app(path).test_client()


def add_puzzle(conn, game_id="g1", due_in=-60, themes="missed_capture"):
    """Store a game with one puzzle (best e3d5, played e1f2) and return the puzzle's id."""
    game = dict.fromkeys(("my_rating", "opp_rating", "result", "played_at"))
    game.update(id=game_id, source="chesscom", pgn="*", my_color="white", time_class="rapid")
    game["url"] = "https://www.chess.com/game/live/1"
    db.insert_game(conn, game)
    puzzle = {
        "ply": 8, "fen": FREE_QUEEN, "played_move": "e1f2", "best_move": "e3d5",
        "win_before": 80.0, "win_after": 5.0, "severity": "blunder", "themes": themes,
    }  # fmt: skip
    db.finish_game(conn, game_id, [puzzle])
    (puzzle_id,) = conn.execute("SELECT id FROM puzzles WHERE game_id = ?", (game_id,)).fetchone()
    with conn:
        due_at = int(time.time()) + due_in
        conn.execute("UPDATE srs SET due_at = ? WHERE puzzle_id = ?", (due_at, puzzle_id))
    return puzzle_id


def test_puzzle_json_does_not_give_away_the_answer(client, conn):
    puzzle_id = add_puzzle(conn)
    assert client.get(f"/api/puzzle/{puzzle_id}").json == {
        "fen": FREE_QUEEN,
        "my_color": "white",
        "themes": ["missed_capture"],
        "game_url": "https://www.chess.com/game/live/1",
    }
    assert b"e3d5" not in client.get(f"/puzzle/{puzzle_id}").data


@pytest.mark.parametrize("move, correct, box", [("e3d5", True, 2), ("e1f2", False, 1)])
def test_attempt_is_graded_logged_and_scheduled(client, conn, move, correct, box):
    puzzle_id = add_puzzle(conn)
    response = client.post(f"/api/puzzle/{puzzle_id}/attempt", json={"move": move})

    assert response.json == {"correct": correct, "best_move": "e3d5", "played_move": "e1f2"}
    logged = conn.execute("SELECT puzzle_id, correct, move_tried FROM attempts").fetchall()
    assert [tuple(row) for row in logged] == [(puzzle_id, int(correct), move)]
    row = conn.execute("SELECT box, due_at FROM srs").fetchone()
    assert row["box"] == box
    assert row["due_at"] > time.time()


def test_retry_is_graded_but_not_recorded(client, conn):
    puzzle_id = add_puzzle(conn)
    url = f"/api/puzzle/{puzzle_id}/attempt"
    client.post(url, json={"move": "e1f2"})
    before = tuple(conn.execute("SELECT box, due_at FROM srs").fetchone())

    assert client.post(url, json={"move": "e3d5", "retry": True}).json["correct"] is True
    assert client.post(url, json={"move": "e1f2", "retry": True}).json["correct"] is False
    assert conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 1
    assert tuple(conn.execute("SELECT box, due_at FROM srs").fetchone()) == before


@pytest.mark.parametrize("body", [{"move": "e3e8"}, {"move": "junk"}, {"move": ["e3d5"]}, {}, []])
def test_bad_moves_are_rejected_and_not_logged(client, conn, body):
    puzzle_id = add_puzzle(conn)
    assert client.post(f"/api/puzzle/{puzzle_id}/attempt", json=body).status_code == 400
    assert conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 0


def test_unknown_puzzles_are_404(client):
    assert client.get("/puzzle/99").status_code == 404
    assert client.get("/api/puzzle/99").status_code == 404
    assert client.post("/api/puzzle/99/attempt", json={"move": "e2e4"}).status_code == 404


def test_any_checkmate_counts_as_correct():
    two_mates = "6k1/5ppp/8/8/8/8/8/RR2K3 w - - 0 1"
    assert is_correct(two_mates, "a1a8", best_move="b1b8")
    assert not is_correct(two_mates, "a1a7", best_move="b1b8")


def test_next_puzzle_is_the_one_due_longest(client, conn):
    add_puzzle(conn, "recent", due_in=-60)
    oldest = add_puzzle(conn, "oldest", due_in=-600)
    add_puzzle(conn, "later", due_in=600)
    assert client.get("/puzzle/next").location == f"/puzzle/{oldest}"


def test_nothing_due_offers_practice(client, conn):
    first = add_puzzle(conn, "a", due_in=600)
    second = add_puzzle(conn, "b", due_in=600)
    assert b"Practice anyway" in client.get("/puzzle/next").data

    # Practice moves on to the puzzle I have gone longest without trying.
    client.post(f"/api/puzzle/{first}/attempt", json={"move": "e3d5"})
    assert client.get("/puzzle/next?practice=1").location == f"/puzzle/{second}?practice=1"


def test_dashboard_numbers(client, conn):
    assert b"No puzzles yet" in client.get("/").data

    puzzle_id = add_puzzle(conn, themes="missed_capture,hung_piece")
    add_puzzle(conn, "other")
    for move in ("e1f2", "e3d5"):
        client.post(f"/api/puzzle/{puzzle_id}/attempt", json={"move": move})

    stats = db.training_stats(conn, int(time.time()))
    assert (stats["due"], stats["total"], stats["solved"]) == (1, 2, 1)
    assert (stats["correct"], stats["attempts"]) == (1, 2)
    assert sorted(stats["themes"]) == [("hung_piece", 1, 2), ("missed_capture", 1, 2)]
    page = client.get("/").text
    assert "1 puzzle due" in page and "50%" in page and "Hung piece" in page
