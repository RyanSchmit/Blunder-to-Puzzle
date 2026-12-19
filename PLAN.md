# Blunder Trainer — Build Plan

## Goal

Build a personal chess training tool that:

1. Downloads my games from chess.com (and optionally Lichess)
2. Runs every game through Stockfish to find my blunders and mistakes
3. Turns each one into a puzzle: the position *before* my bad move, where I have to find the right move
4. Lets me solve those puzzles in a simple local web app, and brings back the ones I miss using spaced repetition

The point is to train on **my own recurring mistakes**, not random puzzles.

**My stats for context:** chess.com rapid ~232, blitz ~139, bullet ~100. Most of my mistakes are hung pieces and missed captures, so the tool should be good at catching those.

---

## Instructions for Claude Code

- Build **one phase at a time**, in order. At the end of each phase, run the tests, show me how to try it, and stop for my review before starting the next phase.
- Keep it simple. This is a personal tool, not a product. Prefer the standard library and a few well-known packages.
- Write clear docstrings and a README as you go. I want to be able to explain this project in a job interview.
- Don't hardcode my username. Read it from config.
- Commit after each phase with a clear message (if the folder is a git repo).

---

## Tech Stack

| Piece | Choice | Why |
|---|---|---|
| Language | Python 3.11+ | |
| Chess logic | `python-chess` | Board, move legality, PGN parsing, and a UCI engine interface |
| Engine | Stockfish (local binary) | Free, strongest engine, works with `python-chess` |
| HTTP | `requests` | Fetches games from the chess.com / Lichess APIs |
| Storage | SQLite (`sqlite3` stdlib) | Single file, no server |
| Web app | Flask | Small, easy to read |
| Board UI | `chessground` or `chessboard.js` + `chess.js` loaded from a CDN | Drag-and-drop board without a JS build step |
| CLI | `argparse` or `typer` | `fetch`, `analyze`, `serve`, `stats` commands |
| Tests | `pytest` | |

Stockfish install: `brew install stockfish` (Mac), `sudo apt install stockfish` (Linux), or download from stockfishchess.org (Windows). The engine path goes in config.

---

## Project Structure

```
blunder-trainer/
├── README.md
├── PLAN.md
├── config.example.toml
├── requirements.txt
├── blunder_trainer/
│   ├── __init__.py
│   ├── cli.py            # entry point: fetch / analyze / serve / stats
│   ├── config.py         # loads config.toml
│   ├── db.py             # SQLite schema + queries
│   ├── fetch_chesscom.py # chess.com API client
│   ├── fetch_lichess.py  # Lichess API client (Phase 6)
│   ├── analyze.py        # Stockfish analysis + blunder detection
│   ├── puzzles.py        # turn blunders into puzzles, quality filters, tagging
│   ├── srs.py            # spaced repetition scheduling
│   └── web/
│       ├── app.py        # Flask routes
│       ├── templates/
│       │   ├── index.html
│       │   └── puzzle.html
│       └── static/
│           ├── app.js
│           └── style.css
├── data/                 # trainer.db lives here (gitignored)
└── tests/
    ├── fixtures/         # sample PGNs with known blunders
    ├── test_fetch.py
    ├── test_analyze.py
    ├── test_puzzles.py
    └── test_srs.py
```

---

## Config (`config.toml`)

```toml
[player]
chesscom_username = "YOUR_USERNAME"
lichess_username = ""          # optional, Phase 6

[fetch]
time_classes = ["rapid", "blitz", "bullet"]   # chess.com time_class values
months_back = 6                               # how many monthly archives to pull
contact_email = "you@example.com"             # sent in User-Agent (chess.com asks for this)

[engine]
path = "/usr/local/bin/stockfish"
depth = 14              # depth per position; raise later if it's fast enough
threads = 2
hash_mb = 128

[detection]
mistake_drop = 20       # win% drop that counts as a mistake
blunder_drop = 30       # win% drop that counts as a blunder
min_gap_to_second_best = 15   # win% gap between best and 2nd-best move (keeps puzzles to one clear answer)
skip_if_already_decided = 90  # skip positions where either side already has >90% win chance
skip_first_plies = 6          # ignore the first few opening moves
```

---

## Database Schema

```sql
CREATE TABLE games (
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

CREATE TABLE puzzles (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  game_id         TEXT NOT NULL REFERENCES games(id),
  ply             INTEGER NOT NULL,  -- half-move index of my bad move
  fen             TEXT NOT NULL,     -- position BEFORE my bad move (me to move)
  played_move     TEXT NOT NULL,     -- my move, UCI
  best_move       TEXT NOT NULL,     -- engine's move, UCI
  solution_line   TEXT,              -- space-separated UCI moves (Phase 5 multi-move)
  win_before      REAL,              -- my win% before the move
  win_after       REAL,              -- my win% after my move
  severity        TEXT,              -- 'mistake' | 'blunder'
  themes          TEXT,              -- comma-separated tags, e.g. 'hung_piece,missed_capture'
  created_at      INTEGER,
  UNIQUE(game_id, ply)
);

CREATE TABLE attempts (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  puzzle_id   INTEGER NOT NULL REFERENCES puzzles(id),
  correct     INTEGER NOT NULL,      -- 0/1
  move_tried  TEXT,
  attempted_at INTEGER
);

CREATE TABLE srs (
  puzzle_id   INTEGER PRIMARY KEY REFERENCES puzzles(id),
  box         INTEGER DEFAULT 1,     -- Leitner box 1-5
  due_at      INTEGER                -- unix time
);
```

---

## Phase 1 — Fetch games from chess.com

**API details (chess.com published data API, no auth needed):**
- `GET https://api.chess.com/pub/player/{username}/games/archives` returns `{"archives": [url, ...]}`, one URL per month
- `GET {archive_url}` returns `{"games": [...]}`. Each game has `uuid`, `url`, `pgn`, `time_class`, `rules`, `end_time`, `white` / `black` (`username`, `rating`, `result`)
- Send a `User-Agent` header that includes a contact email
- Make requests **one at a time** (chess.com may return 429 for parallel requests). On 429, wait and retry with backoff.

**Tasks:**
- Fetch the last `months_back` archives
- Keep only `rules == "chess"` and the configured `time_classes`
- Work out `my_color`, `my_rating`, `opp_rating`, and `result` from my point of view (chess.com uses result codes like `win`, `checkmated`, `resigned`, `timeout`, `agreed`, `stalemate`, `repetition`, and so on; map these to win/loss/draw)
- Insert into `games`, skipping duplicates

**CLI:** `python -m blunder_trainer fetch`

**Done when:** running `fetch` twice doesn't create duplicates, and it prints a summary like "Fetched 143 games (rapid 80, blitz 50, bullet 13), 12 new."

**Tests:** mock the HTTP calls with a saved JSON fixture. Test the result mapping and the duplicate skipping.

---

## Phase 2 — Analyze games with Stockfish

**Approach:**
- Open Stockfish once with `chess.engine.SimpleEngine.popen_uci(path)` and reuse it for every game. Configure threads and hash.
- For each unanalyzed game, replay the PGN and evaluate **every position once** (positions 0..N). Each of my moves is judged by comparing the eval before it with the eval after it, so you never need to evaluate a position twice.
- Store or log evals so a crash halfway through doesn't lose all the work. Mark a game `analyzed = 1` only when it finishes.

**Win-percentage conversion** (same idea Lichess uses, so thresholds stay stable across ratings):

```
cp = score from MY point of view, mates clamped (python-chess: score.pov(my_color).score(mate_score=1000))
win% = 50 + 50 * (2 / (1 + exp(-0.00368208 * cp)) - 1)
```

**Classifying my moves:**
- `drop = win_before - win_after` (both from my point of view)
- `drop >= blunder_drop` → blunder; `drop >= mistake_drop` → mistake
- Only judge **my** moves, not my opponent's

**Done when:** `python -m blunder_trainer analyze` processes all unanalyzed games, shows a progress bar or counter, and prints "Found X blunders and Y mistakes in Z games."

**Tests:** a fixture PGN where I obviously hang my queen on a known move. Assert that move is flagged as a blunder. This test needs Stockfish installed; skip it cleanly with `pytest.mark.skipif` if Stockfish isn't found.

---

## Phase 3 — Build puzzles from blunders

For each flagged move:

1. **Position:** the FEN *before* my move, with me to move
2. **Answer:** Stockfish's best move in that position
3. **Quality filters** (drop the candidate if any of these fail):
   - Ply is past `skip_first_plies`
   - The game wasn't already decided: win_before is between (100 − skip_if_already_decided) and skip_if_already_decided
   - There's one clear answer: run `analyse(..., multipv=2)` and require the best move to beat the second-best by at least `min_gap_to_second_best` win%. If there's no second move (only one legal move), skip it, since that isn't a useful puzzle.
4. **Theme tags** (simple heuristics; it's fine if they're imperfect):
   - `hung_piece`: my moved piece (or another of my pieces) can be captured next move with a material gain for the opponent
   - `missed_capture`: the best move was a capture that wins material
   - `missed_mate`: the engine shows a forced mate for me in the position before my move
   - `allowed_mate`: after my move, the opponent has a forced mate
   - `missed_check_tactic`: the best move gives check and wins material
   - fallback: `other`
5. Insert into `puzzles` (the unique constraint prevents duplicates) and create an `srs` row with `box = 1, due_at = now`

**Done when:** `analyze` creates puzzles automatically, and `python -m blunder_trainer stats` shows total puzzles, a count per theme, and a count per time class.

**Tests:** unit-test the filters and the theme tagger with hand-made FENs. For example, a position where a knight can take an undefended queen should be tagged `missed_capture`.

---

## Phase 4 — Web app to solve puzzles

**Routes:**
- `GET /`: dashboard with puzzles due today, total solved, accuracy, accuracy per theme, and a "Start training" button
- `GET /puzzle/next`: the next due puzzle (lowest `due_at`), or a "nothing due" message with an option to practice anyway
- `GET /api/puzzle/<id>`: JSON with `fen`, `my_color`, `themes`, `game_url`
- `POST /api/puzzle/<id>/attempt`: body `{ "move": "e2e4" }`. Returns `{ correct, best_move, played_move }`, logs the attempt, and updates SRS.

**Puzzle page behavior:**
- Show the board **from my side** (flip it if I was Black)
- Show "Find the best move for White/Black"
- I drag a piece; only legal moves are allowed (use `chess.js` client-side)
- **Correct:** green flash, then "Next puzzle"
- **Wrong:** red flash. Show the move I played in the real game, the correct move (animate it), and a link to the original game.
- Accept *any* move that delivers checkmate when the best move is mate in 1
- Keyboard shortcut: `n` for the next puzzle

**Done when:** `python -m blunder_trainer serve` opens on `http://localhost:5000` and I can solve puzzles end to end.

---

## Phase 5 — Spaced repetition and multi-move puzzles

**Spaced repetition (Leitner boxes):**
- Correct → move up one box (max 5); wrong → back to box 1
- Due intervals: box 1 = now / later today, box 2 = 1 day, box 3 = 3 days, box 4 = 7 days, box 5 = 21 days
- Keep this logic in `srs.py` as pure functions so it's easy to test

**Multi-move puzzles (optional, do after single-move works well):**
- If my best move forces a sequence (for example, check, then a forced reply, then a winning capture), extend `solution_line` while each of my next moves is still clearly the only good move (same `min_gap_to_second_best` rule). Cap it at 3 of my moves.
- The opponent's replies play automatically on the board

**Tests:** the Leitner box transitions and due dates. Line extension on a known forcing fixture.

---

## Phase 6 — Nice-to-haves (only after everything above works)

- **Lichess games:** `GET https://lichess.org/api/games/user/{username}` with header `Accept: application/x-ndjson` and params `pgnInJson=true`, `perfType=rapid,blitz,bullet`, `max=...`. Parse one JSON object per line.
- **Filters on the dashboard:** train only `hung_piece` puzzles, or only rapid games
- **Progress chart:** puzzle accuracy over time (Chart.js from a CDN)
- **"Weakness report":** which themes I miss most, and in which game phase (opening / middlegame / endgame by ply count)
- **Export:** write puzzles to a PGN file I can import into a Lichess Study

---

## Non-goals

- No user accounts, no deployment, no cloud database
- No custom engine. Stockfish does all evaluation.
- No mobile app

## Definition of done for v1 (Phases 1–4)

I can run three commands:

```
python -m blunder_trainer fetch
python -m blunder_trainer analyze
python -m blunder_trainer serve
```

Then I can open a browser and solve puzzles built from my own blunders, see what I actually played versus the right move, and click through to the original game.
