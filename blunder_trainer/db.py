"""SQLite schema and queries."""

import sqlite3
import time
from collections import Counter
from pathlib import Path

# The whole v1 schema is created up front so later phases need no migrations.
# `evals` is an addition to PLAN.md: it lets an interrupted analysis resume, and
# lets thresholds change without running the engine again.
SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
  id            TEXT PRIMARY KEY,   -- chess.com uuid or lichess game id
  source        TEXT NOT NULL,      -- 'chesscom' | 'lichess'
  url           TEXT,
  pgn           TEXT NOT NULL,
  time_class    TEXT,               -- rapid / blitz / bullet
  my_color      TEXT NOT NULL,      -- 'white' | 'black'
  my_rating     INTEGER,
  opp_rating    INTEGER,
  result        TEXT,               -- 'win' | 'loss' | 'draw'
  played_at     INTEGER,            -- unix time
  analyzed      INTEGER DEFAULT 0   -- 0/1 so re-runs skip finished games
);

CREATE TABLE IF NOT EXISTS evals (
  game_id     TEXT NOT NULL REFERENCES games(id),
  ply         INTEGER NOT NULL,      -- half-moves played before this position
  cp          INTEGER NOT NULL,      -- White's point of view, limited to -1000..1000
  mate        INTEGER,               -- forced mate in N (+ White mates, - Black mates), else NULL
  best_move   TEXT,                  -- engine's move, UCI; NULL if the game is over here
  PRIMARY KEY (game_id, ply)
);

CREATE TABLE IF NOT EXISTS puzzles (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  game_id         TEXT NOT NULL REFERENCES games(id),
  ply             INTEGER NOT NULL,  -- half-move index of my bad move
  fen             TEXT NOT NULL,     -- position BEFORE my bad move (me to move)
  played_move     TEXT NOT NULL,     -- my move, UCI
  best_move       TEXT NOT NULL,     -- engine's move, UCI
  solution_line   TEXT,              -- UCI moves: mine, reply, mine, ...; NULL until worked out
  win_before      REAL,              -- my win% before the move
  win_after       REAL,              -- my win% after my move
  severity        TEXT,              -- 'mistake' | 'blunder'
  themes          TEXT,              -- comma-separated tags, e.g. 'hung_piece,missed_capture'
  created_at      INTEGER,
  UNIQUE(game_id, ply)
);

CREATE TABLE IF NOT EXISTS attempts (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  puzzle_id   INTEGER NOT NULL REFERENCES puzzles(id),
  correct     INTEGER NOT NULL,      -- 0/1
  move_tried  TEXT,
  attempted_at INTEGER
);

CREATE TABLE IF NOT EXISTS srs (
  puzzle_id   INTEGER PRIMARY KEY REFERENCES puzzles(id),
  box         INTEGER DEFAULT 1,     -- Leitner box 1-5
  due_at      INTEGER                -- unix time
);
"""


def connect(path: Path) -> sqlite3.Connection:
    """Open the database at `path`, creating the file and tables if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def insert_game(conn: sqlite3.Connection, game: dict) -> bool:
    """Insert one game. Returns False if that game id is already stored.

    The caller commits, so a batch of games can share one transaction.
    """
    cursor = conn.execute(
        """
        INSERT INTO games (id, source, url, pgn, time_class, my_color,
                           my_rating, opp_rating, result, played_at)
        VALUES (:id, :source, :url, :pgn, :time_class, :my_color,
                :my_rating, :opp_rating, :result, :played_at)
        ON CONFLICT(id) DO NOTHING
        """,
        game,
    )
    return cursor.rowcount == 1


def games_to_analyze(
    conn: sqlite3.Connection, limit: int | None = None, recheck: bool = False
) -> list[sqlite3.Row]:
    """Return unanalyzed games, newest first. `recheck` includes the analyzed ones too."""
    return conn.execute(
        "SELECT * FROM games WHERE analyzed = 0 OR ? ORDER BY played_at DESC, id LIMIT ?",
        (recheck, -1 if limit is None else limit),  # SQLite reads -1 as "no limit"
    ).fetchall()


def load_evals(conn: sqlite3.Connection, game_id: str) -> dict[int, sqlite3.Row]:
    """Return a game's stored evals, keyed by ply."""
    rows = conn.execute("SELECT * FROM evals WHERE game_id = ?", (game_id,))
    return {row["ply"]: row for row in rows}


def save_eval(
    conn: sqlite3.Connection, game_id: str, ply: int, cp: int, mate: int | None, best_move: str | None
) -> None:
    """Store one position's eval and commit, so a crash loses at most one position."""
    with conn:
        conn.execute(
            "INSERT INTO evals (game_id, ply, cp, mate, best_move) VALUES (?, ?, ?, ?, ?)",
            (game_id, ply, cp, mate, best_move),
        )


def finish_game(conn: sqlite3.Connection, game_id: str, puzzles: list[dict]) -> int:
    """Store a game's puzzles and mark it analyzed, in one transaction.

    New puzzles are due right away. A puzzle that already exists is left alone,
    so its training history survives. Returns the number of new puzzles.
    """
    now = int(time.time())
    new = 0
    with conn:
        for puzzle in puzzles:
            cursor = conn.execute(
                """
                INSERT INTO puzzles (game_id, ply, fen, played_move, best_move,
                                     win_before, win_after, severity, themes, created_at)
                VALUES (:game_id, :ply, :fen, :played_move, :best_move,
                        :win_before, :win_after, :severity, :themes, :created_at)
                ON CONFLICT(game_id, ply) DO NOTHING
                """,
                {**puzzle, "game_id": game_id, "created_at": now},
            )
            if cursor.rowcount == 1:
                conn.execute(
                    "INSERT INTO srs (puzzle_id, box, due_at) VALUES (?, 1, ?)",
                    (cursor.lastrowid, now),
                )
                new += 1
        conn.execute("UPDATE games SET analyzed = 1 WHERE id = ?", (game_id,))
    return new


def puzzles_without_line(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Return the puzzles whose solution line has not been worked out yet."""
    return conn.execute(
        "SELECT id, fen, best_move FROM puzzles WHERE solution_line IS NULL ORDER BY id"
    ).fetchall()


def save_line(conn: sqlite3.Connection, puzzle_id: int, line: list[str]) -> None:
    """Store a puzzle's solution line."""
    with conn:
        conn.execute(
            "UPDATE puzzles SET solution_line = ? WHERE id = ?", (" ".join(line), puzzle_id)
        )


def puzzle_counts(conn: sqlite3.Connection) -> tuple[int, Counter, Counter]:
    """Return the number of puzzles in total, per theme, and per time class."""
    rows = conn.execute(
        "SELECT themes, time_class FROM puzzles JOIN games ON games.id = puzzles.game_id"
    ).fetchall()
    themes = Counter(theme for row in rows for theme in row["themes"].split(","))
    time_classes = Counter(row["time_class"] for row in rows)
    return len(rows), themes, time_classes


def get_puzzle(conn: sqlite3.Connection, puzzle_id: int) -> sqlite3.Row | None:
    """Return a puzzle with its schedule and its game's url, PGN and my color.

    `mate` is the forced mate that the best move starts (+ White mates, - Black
    mates), or NULL.
    """
    return conn.execute(
        """
        SELECT puzzles.*, games.url AS game_url, games.pgn, games.my_color, srs.box, srs.due_at,
               evals.mate
        FROM puzzles
        JOIN games ON games.id = puzzles.game_id
        JOIN srs ON srs.puzzle_id = puzzles.id
        LEFT JOIN evals ON evals.game_id = puzzles.game_id AND evals.ply = puzzles.ply
                       AND evals.best_move = puzzles.best_move
        WHERE puzzles.id = ?
        """,
        (puzzle_id,),
    ).fetchone()


# True for puzzles tagged :theme, or for every puzzle if :theme is NULL. The commas
# make it match whole tags only.
HAS_THEME = "(:theme IS NULL OR instr(',' || puzzles.themes || ',', ',' || :theme || ',') > 0)"


def next_due_puzzle(conn: sqlite3.Connection, now: int, theme: str | None = None) -> int | None:
    """Return the id of the puzzle that has been due longest, or None if none is due.

    With a `theme`, only puzzles with that tag are considered.
    """
    row = conn.execute(
        f"""
        SELECT puzzle_id FROM srs JOIN puzzles ON puzzles.id = srs.puzzle_id
        WHERE due_at <= :now AND {HAS_THEME}
        ORDER BY due_at, RANDOM() LIMIT 1
        """,
        {"now": now, "theme": theme},
    ).fetchone()
    return row["puzzle_id"] if row else None


def next_practice_puzzle(conn: sqlite3.Connection, theme: str | None = None) -> int | None:
    """Return the puzzle I have gone longest without trying, whether or not it is due.

    With a `theme`, only puzzles with that tag are considered.
    """
    row = conn.execute(
        f"""
        SELECT puzzles.id FROM puzzles LEFT JOIN attempts ON attempts.puzzle_id = puzzles.id
        WHERE {HAS_THEME}
        GROUP BY puzzles.id ORDER BY MAX(attempts.id) LIMIT 1
        """,
        {"theme": theme},
    ).fetchone()
    return row["id"] if row else None


def record_attempt(
    conn: sqlite3.Connection,
    puzzle_id: int,
    move: str,
    correct: bool,
    now: int,
    box: int,
    due_at: int,
) -> None:
    """Log an attempt and store the puzzle's new schedule, in one transaction."""
    with conn:
        conn.execute(
            "INSERT INTO attempts (puzzle_id, correct, move_tried, attempted_at) VALUES (?, ?, ?, ?)",
            (puzzle_id, int(correct), move, now),
        )
        conn.execute(
            "UPDATE srs SET box = ?, due_at = ? WHERE puzzle_id = ?", (box, due_at, puzzle_id)
        )


def training_stats(conn: sqlite3.Connection, now: int) -> dict:
    """Return the dashboard's numbers. `solved` counts puzzles I got right at least once."""
    due, total, next_due = conn.execute(
        "SELECT COALESCE(SUM(due_at <= ?), 0), COUNT(*), MIN(due_at) FROM srs", (now,)
    ).fetchone()
    puzzles = conn.execute(
        "SELECT themes, due_at <= ? AS due FROM puzzles JOIN srs ON srs.puzzle_id = puzzles.id",
        (now,),
    ).fetchall()
    in_theme, due_in_theme = Counter(), Counter()
    for row in puzzles:
        for theme in row["themes"].split(","):
            in_theme[theme] += 1
            due_in_theme[theme] += row["due"]
    attempts = conn.execute(
        """
        SELECT puzzle_id, correct, themes
        FROM attempts JOIN puzzles ON puzzles.id = attempts.puzzle_id
        """
    ).fetchall()
    tried, right = Counter(), Counter()
    for row in attempts:
        for theme in row["themes"].split(","):
            tried[theme] += 1
            right[theme] += row["correct"]
    return {
        "due": due,
        "total": total,
        "next_due": next_due,
        "solved": len({row["puzzle_id"] for row in attempts if row["correct"]}),
        "attempts": len(attempts),
        "correct": sum(row["correct"] for row in attempts),
        "themes": [
            {
                "tag": theme,
                "total": count,
                "due": due_in_theme[theme],
                "right": right[theme],
                "tried": tried[theme],
            }
            for theme, count in in_theme.most_common()
        ],
    }
