"""Flask routes: a dashboard, a puzzle page, and the small JSON API the page uses."""

import sqlite3
import time
from datetime import datetime
from pathlib import Path

import chess
from flask import Flask, abort, g, jsonify, redirect, render_template, request, url_for

from .. import db, srs
from ..analyze import game_positions


def create_app(db_path: Path) -> Flask:
    """Build the app around one database file."""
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
        """Send me to the next due puzzle, or with ?practice=1 to any puzzle."""
        practice = request.args.get("practice") == "1"
        now = int(time.time())
        puzzle_id = db.next_due_puzzle(conn(), now)
        if puzzle_id is None and practice:
            puzzle_id = db.next_practice_puzzle(conn())
        if puzzle_id is None:
            return render_template("nothing_due.html", stats=db.training_stats(conn(), now))
        # Keep practicing once started, instead of stopping at "nothing due" every time.
        extra = {"practice": 1} if practice else {}
        return redirect(url_for("show_puzzle", puzzle_id=puzzle_id, **extra))

    @app.get("/puzzle/<int:puzzle_id>")
    def show_puzzle(puzzle_id: int):
        if db.get_puzzle(conn(), puzzle_id) is None:
            abort(404)
        extra = {"practice": 1} if request.args.get("practice") == "1" else {}
        return render_template(
            "puzzle.html", puzzle_id=puzzle_id, next_url=url_for("next_puzzle", **extra)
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

        # The puzzle is over, so it now counts as one attempt. A retry comes right
        # after seeing the answer and says nothing about whether I know the
        # puzzle, so it stays out of my stats.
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
        )

    return app


def previous_move(pgn: str, ply: int) -> dict | None:
    """Return the opponent's move that led to the position after `ply` half-moves.

    It comes with the position before it, so the page can play it on the board.
    There is none if the puzzle is the first position of the game.
    """
    positions = game_positions(pgn)
    if not 0 < ply < len(positions):
        return None
    return {"fen": positions[ply - 1].fen(), "move": positions[ply].peek().uci()}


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
