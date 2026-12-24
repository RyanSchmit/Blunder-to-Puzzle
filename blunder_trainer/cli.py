"""Command-line entry point: fetch, analyze, stats and serve."""

import argparse
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path

import chess

from . import db
from .analyze import (
    AnalysisError,
    Engine,
    evaluate_game,
    find_bad_moves,
    game_positions,
    open_engine,
)
from .config import Config, ConfigError, load_config
from .fetch_chesscom import FetchError, fetch_games
from .puzzles import build_puzzles, solution_line
from .web.app import create_app


def cmd_fetch(config: Config, args: argparse.Namespace) -> None:
    """Download new games and print a summary."""
    with closing(db.connect(config.db_path)) as conn:
        print(fetch_games(config, conn))


def cmd_analyze(config: Config, args: argparse.Namespace) -> None:
    """Run new games through Stockfish and turn my bad moves into puzzles."""
    with closing(db.connect(config.db_path)) as conn:
        games = db.games_to_analyze(conn, args.limit, args.recheck)
        if not games:
            print("No new games to analyze.")
            if not db.puzzles_without_line(conn):
                return
        try:
            with open_engine(config) as engine:
                if games:
                    analyze_games(conn, games, engine, config)
                extend_puzzles(conn, engine, config)
        except KeyboardInterrupt:
            print("Stopped early. Run analyze again to pick up where this left off.")


def analyze_games(
    conn: sqlite3.Connection, games: list[sqlite3.Row], engine: Engine, config: Config
) -> None:
    """Find my bad moves in each game, store puzzles, and print a summary."""
    found = Counter()
    done = new_puzzles = 0
    try:
        for number, game in enumerate(games, start=1):
            print(f"\rAnalyzing game {number}/{len(games)}...", end="", flush=True)
            try:
                positions = game_positions(game["pgn"])
            except ValueError as exc:
                print(f"\nSkipped {game['url']}: {exc}", file=sys.stderr)
                continue
            evals = evaluate_game(conn, game["id"], positions, engine)
            my_color = chess.WHITE if game["my_color"] == "white" else chess.BLACK
            turns = [board.turn for board in positions]
            bad_moves = find_bad_moves(turns, evals, my_color, config)
            puzzles = build_puzzles(positions, evals, bad_moves, engine, config)
            new_puzzles += db.finish_game(conn, game["id"], puzzles)
            found.update(move.severity for move in bad_moves)
            done += 1
    finally:  # an interrupted run still reports what it finished
        print()
        print(f"Found {found['blunder']} blunders and {found['mistake']} mistakes in {done} games.")
        print(f"Created {new_puzzles} new puzzles.")


def extend_puzzles(conn: sqlite3.Connection, engine: Engine, config: Config) -> None:
    """Work out the solution line of every puzzle that lacks one, old or new."""
    puzzles = db.puzzles_without_line(conn)
    if not puzzles:
        return
    extended = 0
    for number, puzzle in enumerate(puzzles, start=1):
        print(f"\rExtending puzzle {number}/{len(puzzles)}...", end="", flush=True)
        line = solution_line(puzzle["fen"], puzzle["best_move"], engine, config)
        db.save_line(conn, puzzle["id"], line)
        extended += len(line) > 1
    print(f"\n{extended} of {len(puzzles)} puzzles continue for more than one move.")


def cmd_stats(config: Config, args: argparse.Namespace) -> None:
    """Print how many puzzles there are, per theme and per time class."""
    with closing(db.connect(config.db_path)) as conn:
        total, themes, time_classes = db.puzzle_counts(conn)
    print(f"Total puzzles: {total}")
    if not total:
        print("Run fetch, then analyze, to create some.")
        return
    for title, counts in (("By theme", themes), ("By time class", time_classes)):
        print(f"\n{title}:")
        for name, count in counts.most_common():
            print(f"  {name:<20} {count:>4}")
    print("\nA puzzle can have several themes, so theme counts can add up to more than the total.")


def cmd_serve(config: Config, args: argparse.Namespace) -> None:
    """Run the web app on this computer only, until Ctrl-C."""
    print(f"Open http://localhost:{args.port} to train. Press Ctrl-C to stop.", flush=True)
    create_app(config.db_path, lambda: open_engine(config)).run(host="127.0.0.1", port=args.port)


def positive_int(text: str) -> int:
    """Parse a command-line number that must be 1 or more."""
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def main(argv: list[str] | None = None) -> int:
    """Run one command and return the process exit code."""
    parser = argparse.ArgumentParser(
        prog="blunder_trainer", description="Practice puzzles built from your own chess mistakes."
    )
    parser.add_argument(
        "--config", type=Path, default=Path("config.toml"), help="default: ./config.toml"
    )
    commands = parser.add_subparsers(required=True, metavar="command")

    fetch = commands.add_parser("fetch", help="download games from chess.com")
    fetch.set_defaults(run=cmd_fetch)

    analyze = commands.add_parser("analyze", help="find mistakes in new games with Stockfish")
    analyze.add_argument("--limit", type=positive_int, help="analyze only the newest N games")
    analyze.add_argument(
        "--recheck",
        action="store_true",
        help="also revisit analyzed games, e.g. after changing [detection] settings",
    )
    analyze.set_defaults(run=cmd_analyze)

    stats = commands.add_parser("stats", help="count puzzles by theme and time class")
    stats.set_defaults(run=cmd_stats)

    serve = commands.add_parser("serve", help="solve puzzles in your browser")
    serve.add_argument("--port", type=positive_int, default=5001, help="default: 5001")
    serve.set_defaults(run=cmd_serve)

    args = parser.parse_args(argv)
    try:
        args.run(load_config(args.config), args)
    except (ConfigError, FetchError, AnalysisError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0
