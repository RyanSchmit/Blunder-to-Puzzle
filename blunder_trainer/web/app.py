"""Flask routes: a dashboard, a puzzle page, and the small JSON API the page uses."""

import sqlite3
import time
from datetime import datetime
from pathlib import Path

import chess
from flask import Flask, abort, g, jsonify, redirect, render_template, request, url_for

from .. import db, srs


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
            themes=puzzle["themes"].split(","),
            game_url=puzzle["game_url"],
        )

    @app.post("/api/puzzle/<int:puzzle_id>/attempt")
    def attempt(puzzle_id: int):
        puzzle = db.get_puzzle(conn(), puzzle_id)
        if puzzle is None:
            return jsonify(error="No such puzzle."), 404

        body = request.get_json()
        move = body.get("move") if isinstance(body, dict) else None
        if not is_legal(puzzle["fen"], move):
            return jsonify(error="That is not a legal move here."), 400

        correct = is_correct(puzzle["fen"], move, puzzle["best_move"])
        # A retry comes right after seeing the answer, so it says nothing about
        # whether I know the puzzle. Grade it, but keep it out of my stats.
        if body.get("retry") is not True:
            now = int(time.time())
            box, due_at = srs.schedule(puzzle["box"], puzzle["due_at"], correct, now)
            db.record_attempt(conn(), puzzle_id, move, correct, now, box, due_at)
        return jsonify(
            correct=correct, best_move=puzzle["best_move"], played_move=puzzle["played_move"]
        )

    return app


def is_legal(fen: str, move: object) -> bool:
    """Check that `move` is a legal UCI move, such as "e2e4" or "e7e8q"."""
    return move in [legal.uci() for legal in chess.Board(fen).legal_moves]


def is_correct(fen: str, move: str, best_move: str) -> bool:
    """Accept the engine's move, or any move that gives checkmate at once."""
    if move == best_move:
        return True
    board = chess.Board(fen)
    board.push_uci(move)
    return board.is_checkmate()
