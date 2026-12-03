"""Window arithmetic for rhythm Bits: was a gesture on the beat."""

import pytest

from control.beat_judge import (
    HIT_WINDOW_BEATS,
    JUDGE_DELAY_S,
    JUDGE_SLACK_S,
    LATE_GRACE_S,
    beat_error,
    is_hit,
    slot_close,
    slot_index,
)

B = 0.75  # 80 BPM


def test_constants():
    assert HIT_WINDOW_BEATS == 0.35
    assert LATE_GRACE_S == 0.020
    assert JUDGE_DELAY_S == 0.050
    assert JUDGE_SLACK_S == 0.050


def test_dead_on_is_the_delayed_beat():
    assert beat_error(10.050, 10.0, B) == pytest.approx(0.0)


def test_late_within_grace_is_dead_on_and_past_grace_counts_from_it():
    assert beat_error(10.070, 10.0, B) == pytest.approx(0.0)
    assert beat_error(10.070 + 0.075, 10.0, B) == pytest.approx(0.1)


def test_early_is_negative_and_ungraced():
    assert beat_error(10.050 - 0.075, 10.0, B) == pytest.approx(-0.1)


def test_hit_window_edges():
    assert is_hit(0.35) and is_hit(-0.35) and not is_hit(0.3501)


def test_slot_index_and_close():
    assert slot_index(10.05, 10.0, B) == 0
    assert slot_index(10.05 + 0.374, 10.0, B) == 0
    assert slot_index(10.05 + 0.376, 10.0, B) == 1
    assert slot_index(9.0, 10.0, B) == -1
    assert slot_close(10.0, B) == pytest.approx(10.475)
