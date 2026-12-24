"""Flask routes: a dashboard, a puzzle page, and the small JSON API the page uses."""

import sqlite3
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime
from pathlib import Path

import chess
from flask import Flask, abort, g, jsonify, redirect, render_template, request, url_for

from .. import db, srs
from ..analyze import AnalysisError, Engine, evaluate_finished, game_positions

EngineOpener = Callable[[], AbstractContextManager[Engine]]


def create_app(db_path: Path, open_engine: EngineOpener | None = None) -> Flask:
    """Build the app around one database file.

    The engine lets forced mates be played out to checkmate. Without it, they end
    with their stored line, like any other puzzle.
    """
    app = Flask(__name__)

    def conn() -> sqlite3.Connection:
        """Open the database once per request."""
        if "conn" not in g:
            g.conn = db.connect(db_path)
        return g.conn

    @app.teardown_appcontext
    def close_conn(_error) -> None:
        if "conn" in g:
            g.pop("conn").close()

    @app.template_filter("theme")
    def theme_name(tag: str) -> str:
        return tag.replace("_", " ").capitalize()

    @app.template_filter("when")
    def when(timestamp: int) -> str:
        return datetime.fromtimestamp(timestamp).strftime("%a %d %b, %H:%M")

    @app.get("/")
    def index():
        return render_template("index.html", stats=db.training_stats(conn(), int(time.time())))

    @app.get("/puzzle/next")
    def next_puzzle():
        """Send me to the next due puzzle, or with ?practice=1 to any puzzle.

        ?theme=missed_mate keeps to one category. I chose what to play, so that
        goes on to puzzles that aren't due, just like practice.
        """
        theme = request.args.get("theme") or None
        practice = request.args.get("practice") == "1"
        now = int(time.time())
        puzzle_id = db.next_due_puzzle(conn(), now, theme)
        if puzzle_id is None and (practice or theme):
            puzzle_id = db.next_practice_puzzle(conn(), theme)
        if puzzle_id is None and theme:
            abort(404)  # no puzzle has this tag
        if puzzle_id is None:
            return render_template("nothing_due.html", stats=db.training_stats(conn(), now))
        return redirect(url_for("show_puzzle", puzzle_id=puzzle_id, **mode()))

    @app.get("/puzzle/<int:puzzle_id>")
    def show_puzzle(puzzle_id: int):
        if db.get_puzzle(conn(), puzzle_id) is None:
            abort(404)
        return render_template(
            "puzzle.html",
            puzzle_id=puzzle_id,
            theme=request.args.get("theme"),
            next_url=url_for("next_puzzle", **mode()),
        )

    @app.get("/api/puzzle/<int:puzzle_id>")
    def puzzle_json(puzzle_id: int):
        puzzle = db.get_puzzle(conn(), puzzle_id)
        if puzzle is None:
            return jsonify(error="No such puzzle."), 404
        return jsonify(
            fen=puzzle["fen"],
            my_color=puzzle["my_color"],
            previous=previous_move(puzzle["pgn"], puzzle["ply"]),
            themes=puzzle["themes"].split(","),
            game_url=game_link(puzzle["game_url"], puzzle["ply"]),
        )

    @app.post("/api/puzzle/<int:puzzle_id>/attempt")
    def attempt(puzzle_id: int):
        """Grade one move. The answer stays hidden until the puzzle is over."""
        puzzle = db.get_puzzle(conn(), puzzle_id)
        if puzzle is None:
            return jsonify(error="No such puzzle."), 404

        body = request.get_json()
        if not isinstance(body, dict):
            body = {}
        move, step = body.get("move"), body.get("step", 0)
        mate_in = my_mate(puzzle["mate"], puzzle["my_color"])

        def finish(correct: bool, best_move: str, line: list[str]):
            """End the puzzle, which now counts as one attempt, and show the answer.

            A retry comes right after seeing the answer and says nothing about
            whether I know the puzzle, so it stays out of my stats.
            """
            if body.get("retry") is not True:
                now = int(time.time())
                box, due_at = srs.schedule(puzzle["box"], puzzle["due_at"], correct, now)
                db.record_attempt(conn(), puzzle_id, move, correct, now, box, due_at)
            return jsonify(
                correct=correct,
                done=True,
                best_move=best_move,
                played_move=puzzle["played_move"],
                line=line,
                mate_in=mate_in,
            )

        if mate_in and open_engine:
            earlier = body.get("earlier", [])
            board = replay(puzzle["fen"], earlier)
            if board is None or not is_legal(board, move):
                return jsonify(error="That is not a legal move here."), 400
            try:
                with open_engine() as engine:
                    correct, reply = grade_mating_move(board, move, engine)
                    if reply:
                        return jsonify(correct=True, done=False, reply=reply)
                    if correct:
                        return finish(True, move, [*earlier, move])
                    rest = mating_line(board, engine, None if earlier else puzzle["best_move"])
                    return finish(False, rest[0], [*earlier, *rest])
            except AnalysisError as exc:
                if earlier:
                    return jsonify(error=str(exc)), 503
                # No engine, so grade the stored line below instead.

        # The line alternates my moves and the replies, so my move number `step`
        # (from 0) is at index 2 * step.
        line = (puzzle["solution_line"] or puzzle["best_move"]).split()
        if type(step) is not int or not 0 <= 2 * step < len(line):
            return jsonify(error="This puzzle has no such step."), 400
        board = chess.Board(puzzle["fen"])
        for earlier in line[: 2 * step]:
            board.push_uci(earlier)
        if not is_legal(board, move):
            return jsonify(error="That is not a legal move here."), 400

        best_move = line[2 * step]
        correct = is_correct(board, move, best_move)
        if correct and move == best_move and 2 * step + 1 < len(line):
            return jsonify(correct=True, done=False, reply=line[2 * step + 1])

        return finish(correct, best_move, line)

    return app


def mode() -> dict:
    """The query arguments that keep me in the same category or practice run."""
    if theme := request.args.get("theme"):
        return {"theme": theme}
    return {"practice": 1} if request.args.get("practice") == "1" else {}


def previous_move(pgn: str, ply: int) -> dict | None:
    """Return the opponent's move that led to the position after `ply` half-moves.

    It comes with the position before it, so the page can play it on the board.
    There is none if the puzzle is the first position of the game.
    """
    positions = game_positions(pgn)
    if not 0 < ply < len(positions):
        return None
    return {"fen": positions[ply - 1].fen(), "move": positions[ply].peek().uci()}


def my_mate(mate: int | None, my_color: str) -> int | None:
    """Return how many moves I need to force mate, or None if I have no forced mate."""
    mine = (mate or 0) * (1 if my_color == "white" else -1)
    return mine if mine > 0 else None


def replay(fen: str, moves: object) -> chess.Board | None:
    """Play full rounds (my move, then the reply) from `fen`, or return None if they don't fit."""
    if not isinstance(moves, list) or len(moves) % 2:
        return None
    board = chess.Board(fen)
    for move in moves:
        if not is_legal(board, move):
            return None
        board.push_uci(move)
    return board


def grade_mating_move(board: chess.Board, move: str, engine: Engine) -> tuple[bool, str | None]:
    """Return whether `move` still forces mate, and the reply if it isn't mate yet.

    There are often several ways to mate, so any of them is accepted.
    """
    after = board.copy()
    after.push_uci(move)
    if after.is_checkmate():
        return True, None
    if evaluate_finished(after):  # a draw
        return False, None
    best = engine.top_lines(after, 1)[0]
    if not my_mate(best.mate, chess.COLOR_NAMES[board.turn]):
        return False, None
    return True, best.moves[0].uci()


def mating_line(board: chess.Board, engine: Engine, first: str | None = None) -> list[str]:
    """Return the engine's moves from `board` to checkmate, starting with `first` if given."""
    board = board.copy()
    line = [first] if first else []
    if first:
        board.push_uci(first)
    while not evaluate_finished(board):
        best = engine.top_lines(board, 1)[0]
        if best.mate is None:  # lost sight of the mate; stop rather than wander
            break
        # One move at a time: the end of a long engine line can be cut off.
        line.append(best.moves[0].uci())
        board.push(best.moves[0])
    return line or [engine.top_lines(board, 1)[0].moves[0].uci()]


def game_link(url: str | None, ply: int) -> str | None:
    """Link to a chess.com game at the position after `ply` half-moves.

    A puzzle's ply is the position just before my mistake, so stepping forward
    once on chess.com shows what I played.
    """
    return f"{url}?move={ply}" if url else None


def is_legal(board: chess.Board, move: object) -> bool:
    """Check that `move` is a legal UCI move, such as "e2e4" or "e7e8q"."""
    return move in [legal.uci() for legal in board.legal_moves]


def is_correct(board: chess.Board, move: str, best_move: str) -> bool:
    """Accept the engine's move, or any move that gives checkmate at once."""
    if move == best_move:
        return True
    after = board.copy(stack=False)
    after.push_uci(move)
    return after.is_checkmate()
