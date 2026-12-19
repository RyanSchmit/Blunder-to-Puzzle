"""Leitner box transitions and due dates."""

import pytest

from blunder_trainer.srs import DAY, MINUTE, schedule

NOW = 1_000_000


@pytest.mark.parametrize(
    "box, new_box, wait", [(1, 2, DAY), (2, 3, 3 * DAY), (3, 4, 7 * DAY), (4, 5, 21 * DAY), (5, 5, 21 * DAY)]
)
def test_correct_moves_up_a_box(box, new_box, wait):
    assert schedule(box, NOW, correct=True, now=NOW) == (new_box, NOW + wait)


@pytest.mark.parametrize("box", [1, 3, 5])
@pytest.mark.parametrize("due_at", [NOW, NOW + DAY])
def test_wrong_goes_back_to_box_one(box, due_at):
    assert schedule(box, due_at, correct=False, now=NOW) == (1, NOW + 10 * MINUTE)


def test_correct_before_it_is_due_changes_nothing():
    assert schedule(3, NOW + DAY, correct=True, now=NOW) == (3, NOW + DAY)
