"""Phase 3 tests: quality filters, theme tags and puzzle storage. No engine needed."""

import chess
import pytest

from blunder_trainer import db
from blunder_trainer.analyze import BadMove, Eval, Line
from blunder_trainer.cli import main
from blunder_trainer.config import Config
from blunder_trainer.puzzles import (
    build_puzzles,
    capture_gain,
    find_themes,
    has_one_clear_answer,
    worth_checking,
)


@pytest.fixture
def config(tmp_path):
    return Config("me", ("rapid",), 1, "me@test.invalid", tmp_path / "data" / "trainer.db")


@pytest.fixture
def conn(config):
    connection = db.connect(config.db_path)
    yield connection
    connection.close()


def line(*moves, cp=0, mate=None):
    return Line(cp, mate, tuple(chess.Move.from_uci(move) for move in moves))


# --- Quality filters ---


@pytest.mark.parametrize(
    "ply, win_before, expected",
    [(5, 50, False), (6, 50, True), (20, 91, False), (20, 90, True), (20, 10, True), (20, 9, False)],
)
def test_opening_and_decided_games_are_skipped(config, ply, win_before, expected):
    assert worth_checking(BadMove(ply, win_before, 0, "blunder"), config) == expected


PLAYED = chess.Move.from_uci("a2a3")


@pytest.mark.parametrize(
    "lines, color, expected",
    [
        ([line("e2e4", cp=300), line("d2d4", cp=0)], chess.WHITE, True),
        ([line("e2e4", cp=100), line("d2d4", cp=0)], chess.WHITE, False),  # only 9 points better
        ([line("e7e5", cp=-300), line("d7d5", cp=0)], chess.BLACK, True),  # Black wants low scores
        ([line("e2e4", cp=300)], chess.WHITE, False),  # only one legal move
        ([line("a2a3", cp=300), line("d2d4", cp=0)], chess.WHITE, False),  # I played the best move
    ],
)
def test_puzzle_needs_one_clear_answer(config, lines, color, expected):
    assert has_one_clear_answer(lines, PLAYED, color, config) == expected


# --- Theme tags ---


@pytest.mark.parametrize(
    "fen, move, gain",
    [
        ("4k3/8/8/3q4/8/4N3/8/4K3 w - - 0 1", "e3d5", 9),  # free queen
        ("4k3/8/4p3/3n4/8/8/3R4/3RK3 w - - 0 1", "d2d5", -1),  # rook for knight and pawn
        ("4k3/8/4p3/3p4/4P3/8/8/4K3 w - - 0 1", "e4d5", 0),  # pawn trade
        ("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1", "e5d6", 1),  # en passant
    ],
)
def test_capture_gain(fen, move, gain):
    assert capture_gain(chess.Board(fen), chess.Move.from_uci(move)) == gain


@pytest.mark.parametrize(
    "fen, played, best, mate_after, expected",
    [
        pytest.param(
            "4k3/8/8/3q4/8/4N3/8/4K3 w - - 0 1", "e1f2", line("e3d5"), None,
            ["missed_capture"], id="knight can take an undefended queen",
        ),
        pytest.param(
            "3rk3/8/8/8/8/8/8/Q3K3 w - - 0 1", "a1d4", line("a1a4"), None,
            ["hung_piece"], id="moved queen to an attacked square",
        ),
        pytest.param(
            "3rk3/8/8/8/3N4/8/8/4K2R w - - 0 1", "h1h2", line("d4f3"), None,
            ["hung_piece"], id="left another piece hanging",
        ),
        pytest.param(
            "3qk3/3r4/8/8/8/8/3R4/3QK3 w - - 0 1", "d2d7", line("d1e2"), None,
            ["other"], id="even trade is not a hung piece",
        ),
        pytest.param(
            "3rk3/8/8/8/8/3P4/8/4K2R w - - 0 1", "h1h2", line("e1e2"), None,
            ["other"], id="hanging pawn is not a hung piece",
        ),
        pytest.param(
            "6k1/5ppp/8/8/8/8/8/R3K3 w - - 0 1", "a1a2", line("a1a8", mate=1), None,
            ["missed_mate"], id="missed back-rank mate",
        ),
        pytest.param(
            "r3k3/8/8/8/8/8/5PPP/6K1 b - - 0 1", "a8a7", line("a8a1", mate=-1), None,
            ["missed_mate"], id="missed mate as Black",
        ),
        pytest.param(
            "r3k3/8/8/8/8/8/5PPP/1R4K1 w - - 0 1", "b1b7", line("g2g3"), -1,
            ["allowed_mate"], id="allowed back-rank mate",
        ),
        pytest.param(
            "r3k3/8/8/3N4/8/8/8/4K3 w - - 0 1", "e1e2", line("d5c7", "e8d7", "c7a8"), None,
            ["missed_check_tactic"], id="missed knight fork",
        ),
    ],
)  # fmt: skip
def test_find_themes(fen, played, best, mate_after, expected):
    board = chess.Board(fen)
    assert find_themes(board, chess.Move.from_uci(played), best, mate_after) == expected


# --- Building, storing and counting ---

FREE_QUEEN = "4k3/8/8/3q4/8/4N3/8/4K3 w - - 0 1"


class FakeEngine:
    def top_lines(self, board, count):
        return [line("e3d5", cp=300), line("e1f2", cp=-900)]


def make_puzzles(config):
    before = chess.Board(FREE_QUEEN)
    after = before.copy()
    after.push_uci("e1f2")
    # Pad with unused positions so the bad move is at ply 6, past the opening filter.
    positions, evals = [before] * 7 + [after], [Eval(300)] * 7 + [Eval(-900)]
    return build_puzzles(
        positions, evals, [BadMove(6, 75.0, 3.5, "blunder")], FakeEngine(), config
    )


def test_puzzle_holds_the_position_before_my_mistake(config):
    (puzzle,) = make_puzzles(config)
    assert puzzle == {
        "ply": 6,
        "fen": FREE_QUEEN,
        "played_move": "e1f2",
        "best_move": "e3d5",
        "win_before": 75.0,
        "win_after": 3.5,
        "severity": "blunder",
        "themes": "missed_capture",
    }


def add_game(conn):
    game = dict.fromkeys(("url", "my_rating", "opp_rating", "result", "played_at"))
    game.update(id="g1", source="chesscom", pgn="*", my_color="white", time_class="rapid")
    with conn:
        db.insert_game(conn, game)


def test_saving_twice_keeps_one_puzzle_and_its_progress(conn, config):
    add_game(conn)
    puzzles = make_puzzles(config)

    assert db.finish_game(conn, "g1", puzzles) == 1
    box, due_at, created_at = conn.execute(
        "SELECT box, due_at, created_at FROM srs JOIN puzzles ON puzzles.id = puzzle_id"
    ).fetchone()
    assert (box, due_at) == (1, created_at)  # due right away

    conn.execute("UPDATE srs SET box = 4")
    assert db.finish_game(conn, "g1", puzzles) == 0
    assert [row["box"] for row in conn.execute("SELECT box FROM srs")] == [4]


def test_cli_stats(conn, config, tmp_path, capsys):
    path = tmp_path / "config.toml"
    path.write_text(
        '[player]\nchesscom_username = "me"\n[fetch]\ncontact_email = "me@test.invalid"\n'
    )
    argv = ["--config", str(path), "stats"]
    assert main(argv) == 0
    assert "Total puzzles: 0" in capsys.readouterr().out

    add_game(conn)
    db.finish_game(conn, "g1", make_puzzles(config))
    assert main(argv) == 0
    words = capsys.readouterr().out.split()
    assert words[words.index("missed_capture") + 1] == "1"
    assert words[words.index("rapid") + 1] == "1"
