"""Phase 2 tests. Only the tests marked `needs_stockfish` run the real engine."""

import shutil
from pathlib import Path

import chess
import pytest

from blunder_trainer import db
from blunder_trainer.analyze import (
    AnalysisError,
    Eval,
    classify,
    evaluate_finished,
    evaluate_game,
    find_bad_moves,
    game_positions,
    open_engine,
    win_percent,
)
from blunder_trainer.cli import main
from blunder_trainer.config import Config, ConfigError, load_config

ROOT = Path(__file__).parent.parent
FIXTURES = Path(__file__).parent / "fixtures"

# Use Stockfish from PATH, or the copy in the project's engine/ folder.
STOCKFISH = shutil.which("stockfish") or shutil.which(str(ROOT / "engine" / "stockfish"))
needs_stockfish = pytest.mark.skipif(STOCKFISH is None, reason="Stockfish is not installed")


@pytest.fixture
def config(tmp_path):
    return Config(
        chesscom_username="me",
        time_classes=("rapid",),
        months_back=1,
        contact_email="me@test.invalid",
        db_path=tmp_path / "data" / "trainer.db",
        engine_path=STOCKFISH or "stockfish",
        depth=10,
        threads=1,
        hash_mb=16,
    )


@pytest.fixture
def conn(config):
    connection = db.connect(config.db_path)
    yield connection
    connection.close()


def add_game(conn, fixture, my_color, game_id="g1", played_at=0):
    """Store a fixture PGN as an unanalyzed game and return its row."""
    game = dict.fromkeys(("url", "time_class", "my_rating", "opp_rating", "result"))
    game.update(id=game_id, source="chesscom", my_color=my_color, played_at=played_at)
    game["pgn"] = (FIXTURES / fixture).read_text()
    with conn:
        db.insert_game(conn, game)
    return conn.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()


def test_win_percent():
    assert win_percent(0) == 50
    assert win_percent(100) == pytest.approx(59.1, abs=0.1)
    assert win_percent(1000) == pytest.approx(97.5, abs=0.1)
    assert win_percent(300) + win_percent(-300) == pytest.approx(100)


@pytest.mark.parametrize(
    "drop, expected",
    [(-5, None), (19.9, None), (20, "mistake"), (29.9, "mistake"), (30, "blunder"), (90, "blunder")],
)
def test_classify(drop, expected):
    assert classify(drop, mistake_drop=20, blunder_drop=30) == expected


def test_only_my_moves_are_judged(config):
    # White's move at ply 0 throws the game away; Black's at ply 1 hands it back.
    turns = [chess.WHITE, chess.BLACK, chess.WHITE]
    evals = [Eval(0), Eval(-900), Eval(0)]

    (white,) = find_bad_moves(turns, evals, chess.WHITE, config)
    (black,) = find_bad_moves(turns, evals, chess.BLACK, config)

    assert (white.ply, black.ply) == (0, 1)
    assert white.win_before == 50 and white.win_after < 5
    assert black.win_before > 95 and black.win_after == 50


def test_finished_positions_are_scored_without_the_engine():
    fools_mate = chess.Board()
    for san in ("f3", "e5", "g4", "Qh4#"):
        fools_mate.push_san(san)
    assert evaluate_finished(fools_mate) == Eval(cp=-1000, mate=0)  # Black won

    stalemate = chess.Board("7k/5Q2/6K1/8/8/8/8/8 b - - 0 1")
    assert evaluate_finished(stalemate) == Eval(cp=0)

    repetition = chess.Board()
    for san in ("Nf3", "Nf6", "Ng1", "Ng8") * 2:
        assert evaluate_finished(repetition) is None
        repetition.push_san(san)
    assert evaluate_finished(repetition) == Eval(cp=0)


def test_bad_pgn_is_rejected():
    with pytest.raises(ValueError):
        game_positions("1. e4 e5 2. Ke5 *")


def test_interrupted_game_resumes_where_it_stopped(conn):
    game = add_game(conn, "black_hangs_queen.pgn", "black")
    positions = game_positions(game["pgn"])  # 5 half-moves, so 6 positions
    seen = []

    class FakeEngine:
        crash_at = 3

        def evaluate(self, board):
            if board.ply() == self.crash_at:
                raise KeyboardInterrupt
            seen.append(board.ply())
            return Eval(0)

    engine = FakeEngine()
    with pytest.raises(KeyboardInterrupt):
        evaluate_game(conn, "g1", positions, engine)

    engine.crash_at = None
    evals = evaluate_game(conn, "g1", positions, engine)
    assert len(evals) == 6
    assert seen == [0, 1, 2, 3, 4, 5]  # every position evaluated exactly once


def test_newest_games_come_first(conn):
    add_game(conn, "white_hangs_queen.pgn", "white", "old", played_at=1)
    add_game(conn, "white_hangs_queen.pgn", "white", "new", played_at=2)
    assert [game["id"] for game in db.games_to_analyze(conn, limit=1)] == ["new"]


def test_finished_games_return_only_for_a_recheck(conn):
    add_game(conn, "white_hangs_queen.pgn", "white")
    db.finish_game(conn, "g1", puzzles=[])
    assert db.games_to_analyze(conn) == []
    assert len(db.games_to_analyze(conn, recheck=True)) == 1


def test_missing_engine_gives_a_clear_error(config):
    bad = Config(**{**vars(config), "engine_path": "/no/such/stockfish"})
    with pytest.raises(AnalysisError, match="engine.path"):
        with open_engine(bad):
            pass


CONFIG_TOML = """
[player]
chesscom_username = "me"
[fetch]
contact_email = "me@test.invalid"
[engine]
path = '{path}'
depth = {depth}
[detection]
mistake_drop = {mistake_drop}
"""


def write_config(tmp_path, path="stockfish", depth=10, mistake_drop=20):
    file = tmp_path / "config.toml"
    file.write_text(CONFIG_TOML.format(path=path, depth=depth, mistake_drop=mistake_drop))
    return file


@pytest.mark.parametrize(
    "bad, message", [({"depth": 0}, "engine.depth"), ({"mistake_drop": 40}, "mistake_drop")]
)
def test_config_rejects_bad_values(tmp_path, bad, message):
    with pytest.raises(ConfigError, match=message):
        load_config(write_config(tmp_path, **bad))


@needs_stockfish
@pytest.mark.parametrize(
    "fixture, my_color, ply",
    [("white_hangs_queen.pgn", "white", 4), ("black_hangs_queen.pgn", "black", 3)],
)
def test_hanging_my_queen_is_a_blunder(conn, config, fixture, my_color, ply):
    game = add_game(conn, fixture, my_color)
    positions = game_positions(game["pgn"])
    with open_engine(config) as engine:
        evals = evaluate_game(conn, "g1", positions, engine)
    turns = [board.turn for board in positions]
    bad_moves = find_bad_moves(turns, evals, my_color == "white", config)
    assert ("blunder", ply) in [(move.severity, move.ply) for move in bad_moves]


@needs_stockfish
def test_cli_analyze(conn, tmp_path, capsys):
    add_game(conn, "black_hangs_queen.pgn", "black")
    argv = ["--config", str(write_config(tmp_path, path=STOCKFISH)), "analyze"]

    assert main(argv) == 0
    assert "Found 1 blunders and 0 mistakes in 1 games." in capsys.readouterr().out
    assert main(argv) == 0
    assert "No new games to analyze." in capsys.readouterr().out
