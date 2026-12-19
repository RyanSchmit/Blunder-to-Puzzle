"""Spaced repetition with Leitner boxes.

Each puzzle sits in a box from 1 to 5. A correct answer moves it up a box and a
wrong one sends it back to box 1. Higher boxes come back after longer waits.
"""

MINUTE = 60
DAY = 24 * 60 * MINUTE

# Box 1 waits a few minutes, so a missed puzzle returns in the same sitting but
# not while its answer is still on my mind.
INTERVALS = {1: 10 * MINUTE, 2: 1 * DAY, 3: 3 * DAY, 4: 7 * DAY, 5: 21 * DAY}


def schedule(box: int, due_at: int, correct: bool, now: int) -> tuple[int, int]:
    """Return the new (box, due_at) after an attempt at time `now`.

    A correct answer before the puzzle is due changes nothing. Otherwise extra
    practice could push a puzzle up to box 5 in one evening.
    """
    if not correct:
        box = 1
    elif now < due_at:
        return box, due_at
    else:
        box = min(box + 1, max(INTERVALS))
    return box, now + INTERVALS[box]
