"""Window arithmetic for rhythm Bits: was a gesture on the beat.

Pure functions over seconds and beats, shared by any Bit that judges
gestures against a beat grid. Errors are signed in beats, late positive.
The judged beat sits JUDGE_DELAY_S after its scheduled time (output and
sensor latency), and a little lateness is forgiven.
"""

import math

HIT_WINDOW_BEATS = 0.35
LATE_GRACE_S = 0.020
JUDGE_DELAY_S = 0.050
JUDGE_SLACK_S = 0.050


def beat_error(
    t: float,
    beat_time: float,
    beat_s: float,
    *,
    late_grace_s: float = LATE_GRACE_S,
    judge_delay_s: float = JUDGE_DELAY_S,
) -> float:
    """Signed error of a gesture at t, in beats, from the delayed beat.

    Late is positive. Up to late_grace_s of lateness is forgiven, and
    lateness past it is counted from the end of the grace. Early is
    never graced.
    """
    d = t - (beat_time + judge_delay_s)
    if d > 0.0:
        d = max(0.0, d - late_grace_s)
    return d / beat_s


def is_hit(error_beats: float, window: float = HIT_WINDOW_BEATS) -> bool:
    """True when the error is within the hit window, edges included."""
    return abs(error_beats) <= window


def slot_index(
    t: float,
    first_beat_time: float,
    beat_s: float,
    *,
    judge_delay_s: float = JUDGE_DELAY_S,
) -> int:
    """Index of the beat whose slot t falls in.

    Slot k covers half a beat either side of beat k's delayed time. The
    result may be negative or past the last beat.
    """
    return math.floor((t - first_beat_time - judge_delay_s) / beat_s + 0.5)


def slot_close(
    beat_time: float,
    beat_s: float,
    *,
    judge_delay_s: float = JUDGE_DELAY_S,
    slack_s: float = JUDGE_SLACK_S,
) -> float:
    """When a silent slot may be called a miss."""
    return beat_time + judge_delay_s + 0.5 * beat_s + slack_s
