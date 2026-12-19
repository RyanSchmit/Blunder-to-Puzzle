"""chess.com published-data API client.

Requests run one at a time, because chess.com may answer parallel requests
with HTTP 429 (too many requests).
"""

import sqlite3
import time
from collections import Counter
from dataclasses import dataclass, field

import requests

from . import db
from .config import Config

ARCHIVES_URL = "https://api.chess.com/pub/player/{username}/games/archives"
MAX_ATTEMPTS = 5
TIMEOUT_SECONDS = 30


class FetchError(Exception):
    """chess.com could not be read. The message is shown to the user."""


@dataclass
class FetchSummary:
    """What one fetch run found: matching games per time class, and how many were new."""

    per_class: Counter = field(default_factory=Counter)
    new: int = 0

    def __str__(self) -> str:
        total = self.per_class.total()
        counts = ", ".join(f"{name} {count}" for name, count in self.per_class.most_common())
        return f"Fetched {total} games{f' ({counts})' if counts else ''}, {self.new} new."


def fetch_games(config: Config, conn: sqlite3.Connection) -> FetchSummary:
    """Download the newest `months_back` archives and store the matching games.

    Each month is committed separately, so an interrupted run keeps the months
    it finished. Games that are already stored are left untouched.
    """
    session = requests.Session()
    session.headers["User-Agent"] = f"blunder-trainer/0.1 (contact: {config.contact_email})"

    username = config.chesscom_username
    archives = get_json(session, ARCHIVES_URL.format(username=username.lower()))["archives"]

    summary = FetchSummary()
    for url in archives[-config.months_back :]:  # chess.com lists oldest month first
        with conn:  # one transaction per month
            for raw in get_json(session, url)["games"]:
                if not is_wanted(raw, config.time_classes):
                    continue
                summary.per_class[raw["time_class"]] += 1
                summary.new += db.insert_game(conn, parse_game(raw, username))
    return summary


def get_json(session: requests.Session, url: str) -> dict:
    """GET `url` as JSON, waiting and retrying when chess.com answers 429."""
    for attempt in range(MAX_ATTEMPTS):
        try:
            response = session.get(url, timeout=TIMEOUT_SECONDS)
            if response.status_code == 404:
                raise FetchError("chess.com returned 404. Check chesscom_username in your config.")
            if response.status_code != 429:
                response.raise_for_status()
                return response.json()
        except requests.RequestException as exc:
            raise FetchError(f"Could not read {url}: {exc}") from exc

        if attempt < MAX_ATTEMPTS - 1:
            # Use the server's suggested wait if it gives one, else 1, 2, 4, 8 seconds.
            retry_after = response.headers.get("Retry-After", "")
            time.sleep(int(retry_after) if retry_after.isdecimal() else 2**attempt)
    raise FetchError("chess.com is still rate limiting requests. Try again in a few minutes.")


def is_wanted(raw: dict, time_classes: tuple[str, ...]) -> bool:
    """Keep standard chess in the chosen time classes; skip variants and games with no PGN."""
    return (
        raw.get("rules") == "chess"
        and raw.get("time_class") in time_classes
        and bool(raw.get("pgn"))
    )


def parse_game(raw: dict, username: str) -> dict:
    """Convert a chess.com game into a `games` row seen from `username`'s side."""
    if raw["white"]["username"].lower() == username.lower():
        my_color, opp_color = "white", "black"
    else:
        my_color, opp_color = "black", "white"
    me, opponent = raw[my_color], raw[opp_color]
    return {
        "id": raw["uuid"],
        "source": "chesscom",
        "url": raw.get("url"),
        "pgn": raw["pgn"],
        "time_class": raw["time_class"],
        "my_color": my_color,
        "my_rating": me.get("rating"),
        "opp_rating": opponent.get("rating"),
        "result": map_result(me["result"], opponent["result"]),
        "played_at": raw.get("end_time"),
    }


def map_result(my_code: str, opp_code: str) -> str:
    """Map chess.com's two result codes to 'win', 'loss' or 'draw'.

    chess.com gives the winner the code "win" and the loser the reason
    ("checkmated", "resigned", "timeout", ...). In a draw neither side has
    "win" ("agreed", "stalemate", ...). Checking only for "win" means a reason
    code we have never seen still maps correctly.
    """
    if my_code == "win":
        return "win"
    if opp_code == "win":
        return "loss"
    return "draw"
