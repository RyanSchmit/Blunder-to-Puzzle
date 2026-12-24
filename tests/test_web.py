"""Phase 4 tests, using Flask's test client. The board itself runs in the browser."""

import time

import chess
import pytest

from blunder_trainer import db
from blunder_trainer.analyze import AnalysisError, Line
from blunder_trainer.web.app import create_app, is_correct, my_mate, previous_move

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
        "previous": None,  # the test game has no moves
        "themes": ["missed_capture"],
        "game_url": "https://www.chess.com/game/live/1?move=8",  # opens at the puzzle's ply
    }
    assert b"e3d5" not in client.get(f"/puzzle/{puzzle_id}").data


@pytest.mark.parametrize("move, correct, box", [("e3d5", True, 2), ("e1f2", False, 1)])
def test_attempt_is_graded_logged_and_scheduled(client, conn, move, correct, box):
    puzzle_id = add_puzzle(conn)
    response = client.post(f"/api/puzzle/{puzzle_id}/attempt", json={"move": move})

    assert response.json == {
        "correct": correct,
        "done": True,
        "best_move": "e3d5",
        "played_move": "e1f2",
        "line": ["e3d5"],
        "mate_in": None,
    }
    logged = conn.execute("SELECT puzzle_id, correct, move_tried FROM attempts").fetchall()
    assert [tuple(row) for row in logged] == [(puzzle_id, int(correct), move)]
    row = conn.execute("SELECT box, due_at FROM srs").fetchone()
    assert row["box"] == box
    assert row["due_at"] > time.time()


@pytest.mark.parametrize(
    "mate, best_move, mate_in",
    [
        (7, "e3d5", 7),
        (-3, "e3d5", None),  # the opponent's mate, not mine
        (None, "e3d5", None),
        (7, "e3f5", None),  # the saved mate starts with some other move
    ],
)
def test_forced_mate_length_is_shown_after_the_answer(client, conn, mate, best_move, mate_in):
    puzzle_id = add_puzzle(conn)
    db.save_eval(conn, "g1", 8, 900, mate, best_move)
    assert "mate_in" not in client.get(f"/api/puzzle/{puzzle_id}").json
    result = client.post(f"/api/puzzle/{puzzle_id}/attempt", json={"move": "e1f2"}).json
    assert result["mate_in"] == mate_in


ROOK_MATE = "7k/8/5K2/8/8/8/8/R7 w - - 0 1"  # Kf7 Kh7 Rh1#, or Kg6 Kg8 Ra8#


class FakeEngine:
    """Knows a few positions, keyed by the moves played from ROOK_MATE."""

    LINES = {
        "f6f7": (1, "h8h7"),
        "f6g6": (1, "h8g8"),
        "f6f7 h8h7": (1, "a1h1"),
        "a1a2": (None, "h8g8"),
    }

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        pass

    def top_lines(self, board, count):
        mate, move = self.LINES[" ".join(m.uci() for m in board.move_stack)]
        return [Line(1000, mate, (chess.Move.from_uci(move),))]


@pytest.fixture
def mate_url(conn):
    """A mate in 2 whose stored line is only its first move."""
    puzzle_id = add_puzzle(conn, themes="missed_mate")
    with conn:
        conn.execute("UPDATE puzzles SET fen = ?, best_move = 'f6f7', played_move = 'a1a2'", (ROOK_MATE,))
    db.save_eval(conn, "g1", 8, 1000, 2, "f6f7")
    return f"/api/puzzle/{puzzle_id}/attempt"


@pytest.mark.parametrize(
    "first, reply, last", [("f6f7", "h8h7", "a1h1"), ("f6g6", "h8g8", "a1a8")]
)
def test_any_way_to_mate_is_played_out_to_checkmate(path, conn, mate_url, first, reply, last):
    client = create_app(path, FakeEngine).test_client()
    result = client.post(mate_url, json={"move": first, "earlier": []}).json
    assert result == {"correct": True, "done": False, "reply": reply}
    assert conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 0

    result = client.post(mate_url, json={"move": last, "earlier": [first, reply]}).json
    assert (result["correct"], result["done"]) == (True, True)
    assert result["line"] == [first, reply, last]
    assert [row["correct"] for row in conn.execute("SELECT correct FROM attempts")] == [1]


def test_losing_the_mate_shows_the_whole_mating_line(path, conn, mate_url):
    client = create_app(path, FakeEngine).test_client()
    result = client.post(mate_url, json={"move": "a1a2", "earlier": []}).json
    assert (result["correct"], result["best_move"]) == (False, "f6f7")
    assert result["line"] == ["f6f7", "h8h7", "a1h1"]


@pytest.mark.parametrize("earlier", ["junk", ["f6f7"], ["f6f7", "a1a2"], [1, 2]])
def test_mate_puzzles_reject_impossible_earlier_moves(path, conn, mate_url, earlier):
    client = create_app(path, FakeEngine).test_client()
    assert client.post(mate_url, json={"move": "a1h1", "earlier": earlier}).status_code == 400


def test_mate_puzzles_still_work_without_an_engine(path, conn, mate_url):
    def broken():
        raise AnalysisError("no Stockfish")

    client = create_app(path, broken).test_client()
    result = client.post(mate_url, json={"move": "f6f7", "earlier": []}).json
    assert (result["correct"], result["done"], result["line"]) == (True, True, ["f6f7"])


def test_mate_length_counts_from_my_side():
    assert my_mate(-1, "black") == 1
    assert my_mate(2, "black") is None


def test_retry_is_graded_but_not_recorded(client, conn):
    puzzle_id = add_puzzle(conn)
    url = f"/api/puzzle/{puzzle_id}/attempt"
    client.post(url, json={"move": "e1f2"})
    before = tuple(conn.execute("SELECT box, due_at FROM srs").fetchone())

    assert client.post(url, json={"move": "e3d5", "retry": True}).json["correct"] is True
    assert client.post(url, json={"move": "e1f2", "retry": True}).json["correct"] is False
    assert conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 1
    assert tuple(conn.execute("SELECT box, due_at FROM srs").fetchone()) == before


@pytest.mark.parametrize(
    "body",
    [
        {"move": "e3e8"},
        {"move": "junk"},
        {"move": ["e3d5"]},
        {"move": "e3d5", "step": 1},
        {"move": "e3d5", "step": -1},
        {"move": "e3d5", "step": "0"},
        {},
        [],
    ],
)
def test_bad_moves_are_rejected_and_not_logged(client, conn, body):
    puzzle_id = add_puzzle(conn)
    assert client.post(f"/api/puzzle/{puzzle_id}/attempt", json=body).status_code == 400
    assert conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 0


@pytest.fixture
def two_step(client, conn):
    """A puzzle that goes on after the queen is won: Nxd5 Kd7, then Nf6+."""
    puzzle_id = add_puzzle(conn)
    db.save_line(conn, puzzle_id, ["e3d5", "e8d7", "d5f6"])
    return f"/api/puzzle/{puzzle_id}/attempt"


def test_finding_the_whole_line_is_one_correct_attempt(client, conn, two_step):
    first = client.post(two_step, json={"move": "e3d5", "step": 0})
    assert first.json == {"correct": True, "done": False, "reply": "e8d7"}
    assert conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 0  # not over yet

    last = client.post(two_step, json={"move": "d5f6", "step": 1}).json
    assert (last["correct"], last["done"]) == (True, True)
    assert last["line"] == ["e3d5", "e8d7", "d5f6"]
    assert [row["correct"] for row in conn.execute("SELECT correct FROM attempts")] == [1]
    assert conn.execute("SELECT box FROM srs").fetchone()["box"] == 2


@pytest.mark.parametrize("move, step, best", [("e1f2", 0, "e3d5"), ("e1f2", 1, "d5f6")])
def test_a_miss_at_any_step_ends_the_puzzle(client, conn, two_step, move, step, best):
    result = client.post(two_step, json={"move": move, "step": step}).json
    assert (result["correct"], result["done"], result["best_move"]) == (False, True, best)
    assert [row["correct"] for row in conn.execute("SELECT correct FROM attempts")] == [0]
    assert conn.execute("SELECT box FROM srs").fetchone()["box"] == 1


def test_unknown_puzzles_are_404(client):
    assert client.get("/puzzle/99").status_code == 404
    assert client.get("/api/puzzle/99").status_code == 404
    assert client.post("/api/puzzle/99/attempt", json={"move": "e2e4"}).status_code == 404


def test_previous_move_is_the_opponents():
    pgn = "1. e4 e5 2. Nf3 *"
    after_e4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
    assert previous_move(pgn, 2) == {"fen": after_e4, "move": "e7e5"}
    assert previous_move(pgn, 0) is None  # nothing came before the first move


def test_any_checkmate_counts_as_correct():
    two_mates = chess.Board("6k1/5ppp/8/8/8/8/8/RR2K3 w - - 0 1")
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


def test_category_only_serves_its_own_puzzles(client, conn):
    add_puzzle(conn, "other", due_in=-900, themes="hung_piece")
    later = add_puzzle(conn, "later", due_in=600, themes="hung_piece,missed_mate")
    due = add_puzzle(conn, "due", due_in=-60, themes="missed_mate")

    # The due one comes first, although the other was due longer and `later` is untried.
    url = "/puzzle/next?theme=missed_mate"
    assert client.get(url).location == f"/puzzle/{due}?theme=missed_mate"
    client.post(f"/api/puzzle/{due}/attempt", json={"move": "e3d5"})
    # Then it goes on to puzzles that aren't due, without leaving the category.
    assert client.get(url).location == f"/puzzle/{later}?theme=missed_mate"

    page = client.get(f"/puzzle/{later}?theme=missed_mate").text
    assert f'data-next="{url}"' in page and "Category: Missed mate" in page
    assert f'href="{url}"' in client.get("/").text


@pytest.mark.parametrize("theme", ["nonsense", "missed", "missed-mate", "%"])
def test_unknown_category_is_404(client, conn, theme):
    add_puzzle(conn, themes="missed_mate")
    assert client.get("/puzzle/next", query_string={"theme": theme}).status_code == 404


def test_dashboard_numbers(client, conn):
    assert b"No puzzles yet" in client.get("/").data

    puzzle_id = add_puzzle(conn, themes="missed_capture,hung_piece")
    add_puzzle(conn, "other")
    for move in ("e1f2", "e3d5"):
        client.post(f"/api/puzzle/{puzzle_id}/attempt", json={"move": move})

    stats = db.training_stats(conn, int(time.time()))
    assert (stats["due"], stats["total"], stats["solved"]) == (1, 2, 1)
    assert (stats["correct"], stats["attempts"]) == (1, 2)
    assert stats["themes"] == [
        {"tag": "missed_capture", "total": 2, "due": 1, "right": 1, "tried": 2},
        {"tag": "hung_piece", "total": 1, "due": 0, "right": 1, "tried": 2},
    ]
    page = client.get("/").text
    assert "1 puzzle due" in page and "50%" in page and "Hung piece" in page
