"""Pure rules of the Metronome test Bit: outcome table, tempo ladder, tilt curve."""

import pytest

from bits.metronome.rounds import ending_for, next_bpm, tilt_level

H = lambda g: (True, g)  # noqa: E731
M = (False, None)


@pytest.mark.parametrize("verdicts, ending", [
    ([H("tap")] * 4, "tap"), ([H("swing")] * 4, "swing"), ([H("squeeze")] * 4, "squeeze"),
    ([H("tap"), H("tap"), H("swing"), H("tap")], "g4"),
    ([H("tap"), H("tap"), H("tap"), (False, "tap")], "g3"),
    ([H("tap"), M, H("swing"), M], "g2"),
    ([M, M, H("squeeze"), M], "g1"),
    ([M, M, M, M], None),
    ([H("tap")] * 5, "tap"),
    ([H("tap"), H("tap"), H("swing"), H("tap"), H("tap")], "g4"),
    ([H("tap"), M, M, M, H("tap"), H("tap")], "g1"),
])
def test_ending_for(verdicts, ending):
    assert ending_for(verdicts) == ending


@pytest.mark.parametrize("bpm, hits, expected", [
    (80, 4, 100), (120, 4, 140), (140, 4, 140),
    (100, 3, 100),
    (100, 2, 80), (80, 2, 80), (120, 1, 100), (100, 0, 80),
])
def test_next_bpm(bpm, hits, expected):
    verdicts = [H("tap")] * hits + [M] * (4 - hits)
    assert next_bpm(bpm, verdicts) == expected


def test_mixed_four_hits_still_raise_the_tempo():
    assert next_bpm(80, [H("tap"), H("swing"), H("tap"), H("squeeze")]) == 100


@pytest.mark.parametrize("gamma, level", [
    (0, 0.20), (40, 0.60), (80, 1.00), (90, 1.00), (-40, 0.60),
    (100, 1.00), (135, 0.65), (180, 0.20), (500, 0.20), (-30, 0.50),
    (float("nan"), 0.20), (None, 0.20), ("x", 0.20),
    (True, 0.20), (False, 0.20), (float("inf"), 0.20), (float("-inf"), 0.20),
    (10**400, 0.20), (-10**400, 0.20),
])
def test_tilt_level(gamma, level):
    assert tilt_level(gamma) == pytest.approx(level)
