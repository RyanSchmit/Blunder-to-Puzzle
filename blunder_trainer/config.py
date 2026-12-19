"""Loads and validates config.toml."""

import tomllib
from dataclasses import dataclass
from pathlib import Path

PLACEHOLDERS = {"", "YOUR_USERNAME", "you@example.com"}


class ConfigError(Exception):
    """The config file is missing or has a bad value. The message is shown to the user."""


@dataclass(frozen=True)
class Config:
    """Settings the app needs."""

    chesscom_username: str
    time_classes: tuple[str, ...]
    months_back: int
    contact_email: str
    db_path: Path
    engine_path: str = "stockfish"
    depth: int = 14
    threads: int = 2
    hash_mb: int = 128
    mistake_drop: float = 20
    blunder_drop: float = 30
    min_gap_to_second_best: float = 15
    skip_if_already_decided: float = 90
    skip_first_plies: int = 6


def load_config(path: Path) -> Config:
    """Read the TOML file at `path`. The database lives in `data/` next to that file."""
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(
            f"{path} not found. Copy config.example.toml to config.toml and fill it in."
        ) from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path} is not valid TOML: {exc}") from None

    player = raw.get("player", {})
    fetch = raw.get("fetch", {})
    engine = raw.get("engine", {})
    detection = raw.get("detection", {})

    time_classes = fetch.get("time_classes", ["rapid", "blitz", "bullet"])
    if not isinstance(time_classes, list) or not time_classes:
        raise ConfigError('fetch.time_classes must be a list such as ["rapid", "blitz"].')

    mistake_drop = _percent(detection, "mistake_drop", Config.mistake_drop)
    blunder_drop = _percent(detection, "blunder_drop", Config.blunder_drop)
    if not 0 < mistake_drop <= blunder_drop:
        raise ConfigError("detection.mistake_drop must be above 0 and no more than blunder_drop.")

    return Config(
        chesscom_username=_required(player, "player", "chesscom_username"),
        time_classes=tuple(time_classes),
        months_back=_whole_number(fetch, "fetch", "months_back", 6),
        contact_email=_required(fetch, "fetch", "contact_email"),
        db_path=path.resolve().parent / "data" / "trainer.db",
        engine_path=str(engine.get("path", Config.engine_path)),
        depth=_whole_number(engine, "engine", "depth", Config.depth),
        threads=_whole_number(engine, "engine", "threads", Config.threads),
        hash_mb=_whole_number(engine, "engine", "hash_mb", Config.hash_mb),
        mistake_drop=mistake_drop,
        blunder_drop=blunder_drop,
        min_gap_to_second_best=_percent(
            detection, "min_gap_to_second_best", Config.min_gap_to_second_best
        ),
        skip_if_already_decided=_percent(
            detection, "skip_if_already_decided", Config.skip_if_already_decided
        ),
        skip_first_plies=_whole_number(
            detection, "detection", "skip_first_plies", Config.skip_first_plies, minimum=0
        ),
    )


def _whole_number(section: dict, section_name: str, key: str, default: int, minimum: int = 1) -> int:
    """Return a whole-number setting, rejecting anything below `minimum`."""
    value = section.get(key, default)
    if type(value) is not int or value < minimum:
        raise ConfigError(f"{section_name}.{key} must be a whole number, {minimum} or more.")
    return value


def _percent(detection: dict, key: str, default: float) -> float:
    """Return a [detection] setting measured in win%, which must be 0 to 100."""
    value = detection.get(key, default)
    if type(value) not in (int, float) or not 0 <= value <= 100:
        raise ConfigError(f"detection.{key} must be a number from 0 to 100.")
    return value


def _required(section: dict, section_name: str, key: str) -> str:
    """Return a text setting, rejecting blanks and the example file's placeholders."""
    value = str(section.get(key, "")).strip()
    if value in PLACEHOLDERS:
        raise ConfigError(f"Set {section_name}.{key} in your config file.")
    return value
