"""Pure rules of the Metronome test Bit: outcome table, tempo ladder, tilt curve.

Stdlib only; nothing here touches the clock, the network or the lights.
"""

import math
from numbers import Real

START_BPM = 80
BPM_STEP = 20
MIN_BPM = 80
MAX_BPM = 140
ROUNDS = 8
BEATS_PER_MEASURE = 4
ROUND_MEASURES = 4

# (hit, gesture or None for a silent beat)
Verdict = tuple[bool, str | None]

_GESTURES = ("tap", "swing", "squeeze")


def _hits(verdicts: list[Verdict]) -> int:
    return sum(1 for hit, _ in verdicts if hit)


def ending_for(verdicts: list[Verdict]) -> str | None:
    """Pick the ending: a gesture for four hits of one gesture, else a generic level."""
    verdicts = verdicts[:4]
    hits = _hits(verdicts)
    if hits == 0:
        return None
    if hits == 4:
        gestures = {gesture for _, gesture in verdicts}
        if len(gestures) == 1:
            only = next(iter(gestures))
            if only in _GESTURES:
                return only
        return "g4"
    return f"g{hits}"


def next_bpm(bpm: int, verdicts: list[Verdict]) -> int:
    """Four hits raise the tempo, two or fewer lower it, exactly three leave it."""
    hits = _hits(verdicts)
    if hits >= 4:
        return min(MAX_BPM, bpm + BPM_STEP)
    if hits <= 2:
        return max(MIN_BPM, bpm - BPM_STEP)
    return bpm


def tilt_level(gamma) -> float:
    """Map a tilt angle in degrees to a 0.20..1.00 brightness and volume level.

    Anything that is not a finite real number (including bool, NaN, infinities
    and non-numbers) counts as 0 degrees.
    """
    if isinstance(gamma, bool) or not isinstance(gamma, Real):
        angle = 0.0
    else:
        magnitude = abs(gamma)
        if isinstance(magnitude, float) and not math.isfinite(magnitude):
            angle = 0.0
        else:
            # Compare before converting so a huge int cannot overflow float().
            angle = 180.0 if magnitude > 180 else float(magnitude)
    if angle > 90.0:
        angle = 180.0 - angle
    return 0.2 + 0.8 * min(angle, 80.0) / 80.0
