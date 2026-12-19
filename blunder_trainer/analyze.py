"""Stockfish analysis and blunder detection.

Every position of a game is evaluated once. Each of my moves is then judged by
comparing the eval before it with the eval after it.
"""

import io
import math
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import chess
import chess.engine
import chess.pgn

from . import db
from .config import Config

MAX_CP = 1000  # evals are limited to +-10 pawns; beyond that a game is simply won


class AnalysisError(Exception):
    """Stockfish could not be used. The message is shown to the user."""


@dataclass(frozen=True)
class Eval:
    """The engine's view of one position. Scores are from White's point of view."""

    cp: int
    mate: int | None = None
    best_move: str | None = None


@dataclass(frozen=True)
class BadMove:
    """One of my moves that lost a lot of win chance. `ply` counts half-moves before it."""

    ply: int
    win_before: float
    win_after: float
    severity: str  # 'mistake' | 'blunder'


@dataclass(frozen=True)
class Line:
    """One of the engine's candidate lines. Scores are from White's point of view."""

    cp: int
    mate: int | None
    moves: tuple[chess.Move, ...]


class Engine:
    """Stockfish with this app's search settings. Create it with `open_engine`."""

    def __init__(self, uci: chess.engine.SimpleEngine, depth: int):
        self._uci = uci
        self._limit = chess.engine.Limit(depth=depth)

    def evaluate(self, board: chess.Board) -> Eval:
        """Score a position and find its best move."""
        finished = evaluate_finished(board)
        if finished:
            return finished
        best = self.top_lines(board, 1)[0]
        return Eval(best.cp, best.mate, best.moves[0].uci())

    def top_lines(self, board: chess.Board, count: int) -> list[Line]:
        """Return the best `count` moves with their lines, best first.

        The list is shorter if there are fewer legal moves.
        """
        lines = []
        for info in self._uci.analyse(board, self._limit, multipv=count):
            score = info["score"].white()
            cp = max(-MAX_CP, min(MAX_CP, score.score(mate_score=MAX_CP)))
            lines.append(Line(cp, score.mate(), tuple(info["pv"])))
        return lines


def win_percent(cp: int) -> float:
    """Convert centipawns to a 0-100 win chance, using Lichess's formula.

    Losing a pawn matters a lot in an equal game and hardly at all when a queen
    up. Win chance captures that; raw centipawns do not.
    """
    return 50 + 50 * (2 / (1 + math.exp(-0.00368208 * cp)) - 1)


def classify(drop: float, mistake_drop: float, blunder_drop: float) -> str | None:
    """Name a win% drop: 'blunder', 'mistake', or None if the move was acceptable."""
    if drop >= blunder_drop:
        return "blunder"
    if drop >= mistake_drop:
        return "mistake"
    return None


def find_bad_moves(
    turns: list[chess.Color], evals: list[Eval], my_color: chess.Color, config: Config
) -> list[BadMove]:
    """Judge my moves. `turns[i]` and `evals[i]` describe the position after i half-moves."""
    sign = 1 if my_color == chess.WHITE else -1
    wins = [win_percent(sign * ev.cp) for ev in evals]
    bad_moves = []
    for ply in range(len(evals) - 1):
        if turns[ply] != my_color:
            continue
        before, after = wins[ply], wins[ply + 1]
        severity = classify(before - after, config.mistake_drop, config.blunder_drop)
        if severity:
            bad_moves.append(BadMove(ply, before, after, severity))
    return bad_moves


def game_positions(pgn: str) -> list[chess.Board]:
    """Replay a PGN and return every position, from the start to the final one."""
    game = chess.pgn.read_game(io.StringIO(pgn))
    if game is None or game.errors:
        raise ValueError("unreadable PGN")
    board = game.board()
    positions = [board.copy()]
    for move in game.mainline_moves():
        board.push(move)
        positions.append(board.copy())
    return positions


def evaluate_game(
    conn: sqlite3.Connection, game_id: str, positions: list[chess.Board], engine: Engine
) -> list[Eval]:
    """Evaluate a game's positions, reusing evals that are already stored."""
    stored = db.load_evals(conn, game_id)
    evals = []
    for ply, board in enumerate(positions):
        if ply in stored:
            row = stored[ply]
            evals.append(Eval(row["cp"], row["mate"], row["best_move"]))
        else:
            ev = engine.evaluate(board)
            db.save_eval(conn, game_id, ply, ev.cp, ev.mate, ev.best_move)
            evals.append(ev)
    return evals


@contextmanager
def open_engine(config: Config) -> Iterator[Engine]:
    """Start Stockfish once, for use on every game."""
    try:
        uci = chess.engine.SimpleEngine.popen_uci(config.engine_path)
    except (OSError, chess.engine.EngineError) as exc:
        raise AnalysisError(
            f"Could not start Stockfish at {config.engine_path}. Check engine.path in your config."
        ) from exc

    with uci:
        try:
            uci.configure({"Threads": config.threads, "Hash": config.hash_mb})
            yield Engine(uci, config.depth)
        except chess.engine.EngineError as exc:
            raise AnalysisError(f"Stockfish failed: {exc}. Run analyze again to resume.") from exc


def evaluate_finished(board: chess.Board) -> Eval | None:
    """Score a position where the game has ended, or return None if play continues.

    The engine cannot be asked about these: checkmate has no moves to search,
    and it would score a drawn threefold repetition as if play went on.
    """
    if board.is_checkmate():
        return Eval(cp=-MAX_CP if board.turn == chess.WHITE else MAX_CP, mate=0)
    if board.is_game_over() or board.is_repetition(3) or board.is_fifty_moves():
        return Eval(cp=0)
    return None
