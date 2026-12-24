# Blunder Trainer

A personal chess training tool. It downloads my own games, finds my mistakes with
Stockfish, and turns them into puzzles that come back until I stop missing them.

**Status:** Phase 5 of 6 (spaced repetition and multi-move puzzles). The full plan is in [PLAN.md](PLAN.md).

## Setup

Needs Python 3.11 or newer.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp config.example.toml config.toml
```

Install Stockfish with `brew install stockfish`, or download a build from
[stockfishchess.org](https://stockfishchess.org/download/) into `engine/` (gitignored).

Then edit `config.toml` and set `chesscom_username`, `contact_email` and the engine `path`. chess.com asks
API users for a contact, so the email is sent to chess.com with each request and nowhere
else. `config.toml` is gitignored.

## Usage

```bash
python -m blunder_trainer fetch
```

This prints a summary such as `Fetched 143 games (rapid 80, blitz 50, bullet 13), 12 new.`
Run it as often as you like: games that are already stored are skipped.

`months_back` counts monthly archives. chess.com has no archive for a month without games,
so 6 means the last 6 months you played in.

```bash
python -m blunder_trainer analyze
```

This runs every new game through Stockfish, turns the good candidates into puzzles, and prints a summary such as
`Found 41 blunders and 25 mistakes in 60 games.` The counts cover the games finished in
that run. Press Ctrl-C to stop; the next run picks up where it left off. Use `--limit 5`
to analyze only the 5 newest games.

It also works out whether each puzzle continues past the first move, for up to three of my
moves. Puzzles made by an older version get this the next time `analyze` runs.

After changing `[detection]` settings, run `analyze --recheck` to revisit games that are
already analyzed. It reuses the saved evals, so it is much faster. It only adds puzzles;
existing ones and their training history stay as they are.

```bash
python -m blunder_trainer stats
```

This shows the number of puzzles, per theme and per time class.

```bash
python -m blunder_trainer serve
```

Then open <http://localhost:5001> and press "Start training". Each puzzle opens with the
opponent's last move, highlighted in yellow. Drag a piece, or click it and then its target
square. If the puzzle continues, the opponent's reply plays by itself and it is my turn
again.

To work on one kind of mistake, pick a category under "Play by category" on the dashboard,
such as "Missed mate". Due puzzles in it come first, then the rest, and "Next puzzle" stays
in that category. The categories are the theme tags that `analyze` gives each puzzle; a
puzzle with several tags appears in each of them.

"Missed mate" covers a forced mate of any length. These puzzles go on until checkmate, and
any move that keeps the mate forced is accepted. Stockfish checks that as I play. The review shows how many moves the mate takes, and warns when the 50-move rule is close.

After each puzzle, press `n` for the next one or `r` to retry. Retries aren't recorded, so
they don't change my accuracy or schedule. The board library loads from a CDN, so you need
to be online.

Moves, captures, checks and answers have sounds, generated in the browser by `sounds.js`.
The button at the top right turns them off, and the browser remembers the choice.

The default port is 5001 because macOS uses 5000 for AirPlay Receiver. Use `--port` to
change it.

## How it works

| File | Job |
|---|---|
| `cli.py` | Parses the command and prints results or errors |
| `config.py` | Loads and checks `config.toml` |
| `fetch_chesscom.py` | Calls the chess.com API and converts each game to a database row |
| `analyze.py` | Evaluates positions with Stockfish and flags my bad moves |
| `puzzles.py` | Filters bad moves down to good puzzles and tags their themes |
| `srs.py` | Decides when a puzzle comes back (spaced repetition) |
| `web/app.py` | Flask routes and the JSON API; grades answers |
| `web/static/app.js` | The puzzle page: board, moves and feedback |
| `db.py` | SQLite schema and queries; the data is in `data/trainer.db` |

Design choices:

- **No duplicates:** chess.com's game `uuid` is the primary key, and inserts use
  `ON CONFLICT DO NOTHING`. The database enforces uniqueness, not the Python code, and
  fetching again never resets a game's `analyzed` flag.
- **Rate limits:** requests run one at a time. On HTTP 429 the client waits as long as the
  server's `Retry-After` header says, or 1, 2, 4, then 8 seconds, before giving up.
- **Interrupted runs:** each month is its own transaction, so finished months are kept.
- **Results:** chess.com has many codes for how a game ended, but only a winner has the
  code `win`. If neither player has it, the game was a draw.

- **Win chance, not centipawns:** losing a pawn matters in an equal game and hardly at all
  when a queen up. Evals are converted to a 0-100 win chance (Lichess's formula), and a
  move is a mistake if it loses 20 points or a blunder if it loses 30.
- **One eval per position:** the eval after one move is also the eval before the next, so
  a game of N half-moves needs N + 1 evals, not 2N.
- **Saved evals:** each eval goes into the `evals` table as soon as it is ready. A crash
  loses at most one position, and thresholds can change without running the engine again.
- **Finished positions:** checkmates and draws are scored by rule. Stockfish would score a
  threefold repetition as if play continued, hiding a thrown-away win.

- **Puzzle filters:** a bad move becomes a puzzle only if it is past the opening, the game
  was not already decided, and the best move beats the second best by 15 points of win
  chance. That last check is a second, two-line search of just the candidate positions.
- **Theme tags:** "wins material" is decided by static exchange evaluation: play out every
  recapture on the target square, cheapest piece first, and see who comes out ahead. So a
  defended piece is not "hanging", and an even trade is not a blunder. Tags are heuristics.

- **The server grades answers:** the browser only checks that moves are legal, and never
  receives the answer before I move. Any checkmate counts, not just the engine's.
- **Multi-move puzzles:** a line goes on while my next move is also the only good one, by
  the same 15-point rule, so I am never marked wrong for a move that is just as good. The
  server sends one reply at a time, and the whole line counts as a single attempt.
- **Mates are played out:** late in a mating attack there is often more than one good move, so
  the stored line would stop early. The server asks Stockfish about each move instead. If
  Stockfish can't start, the puzzle falls back to its stored line.
- **Spaced repetition:** a correct answer moves a puzzle up a box (next seen after 1, 3, 7,
  then 21 days), and a miss sends it back to box 1 (10 minutes). Extra practice on a puzzle
  that isn't due can't move it up, but a miss still counts.
- **Local only:** the server listens on 127.0.0.1, so other devices can't reach it.

## Tests

```bash
python -m pytest
```

The tests use saved API responses in `tests/fixtures/`, so they need no network.
Tests that need Stockfish are skipped if it is not on PATH or in `engine/`.
