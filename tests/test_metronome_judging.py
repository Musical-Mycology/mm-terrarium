"""tests/test_metronome_judging.py: MetronomeBit 2.0.0 judges tap, swing and
squeeze against the four answer beats (Task 6 of the Metronome plan)."""

import pytest

from bits.metronome.lights import GAIN_CC
from bits.metronome.metronome_bit import ANSWER_OFF, round_start
from control.beat_judge import JUDGE_DELAY_S, slot_close
from control.bit import MEAN_TAP_DELAY_S
from control.cues import FireFunction, LightCue, PixelFlashCue, SolidCue
from tests.metronome_helpers import (
    DEVTOWER,
    HORIZON,
    PLAYER,
    TICK,
    answer_time,
    at_answer,
    beat80,
    count,
    fired,
    gesture,
    joined,
    names,
    play_round,
    press_start,
    run_until,
    started,
    time_of,
)


def _at_answer(**kw):
    return at_answer(**kw)


def _started():
    return started(horizon=HORIZON)


def _joined():
    return joined(horizon=HORIZON)


_gesture = gesture
_beat = beat80
_names = names
_count = count
_run_until = run_until


# -- the brief's tests -------------------------------------------------------

def test_a_tap_on_the_beat_is_a_hit_on_tower_responder_and_shroom():
    bit = _at_answer(); out = _gesture(bit, "tap", _beat(8) + 0.050)
    assert _names(out) == {("hit_dt", "devtower1"), ("resp1_hit_dt", "devtower1"), ("tap_pl", "ie1")}
    assert bit.status()["verdicts"] == ["hit", "-", "-", "-"]


def test_off_the_beat_inside_the_slot_is_a_miss_whatever_the_gesture():
    for verb in ("tap", "swing", "squeeze"):
        bit = _at_answer(); out = _gesture(bit, verb, _beat(9) + 0.050 + 0.40 * 0.75)
        assert _names(out) == {("miss_dt", "devtower1"), ("resp2_miss_dt", "devtower1"), ("miss_pl", "ie1")}


def test_each_gesture_fires_its_own_shroom_effect_on_a_hit():
    for verb in ("tap", "swing", "squeeze"):
        bit = _at_answer()
        assert (f"{verb}_pl", "ie1") in _names(_gesture(bit, verb, _beat(8) + 0.050))


def test_a_second_gesture_in_a_slot_is_not_judged():
    bit = _at_answer(); _gesture(bit, "tap", _beat(8) + 0.050)
    assert _names(_gesture(bit, "tap", _beat(8) + 0.150)) == {("idle_tap_pl", "ie1")}
    assert bit.status()["verdicts"] == ["hit", "-", "-", "-"]


def test_a_silent_slot_closes_as_a_miss_once():
    bit = _at_answer()
    fired = _run_until(bit, _beat(8) + 0.050 + 0.375 + 0.050 + HORIZON + 0.03)
    assert _count(fired, "miss_dt") == 1 and _count(fired, "resp1_miss_dt") == 1
    assert bit.status()["verdicts"][0] == "miss"


def test_gestures_outside_the_answer_measure_are_idle():
    bit = _started()
    assert _names(_gesture(bit, "swing", _beat(5))) == {("idle_swing_pl", "ie1")}   # presentation
    assert _names(_gesture(bit, "tap", _beat(13))) == {("idle_tap_pl", "ie1")}      # ending
    assert _names(_gesture(_joined(), "tap", 5.0)) == {("idle_tap_pl", "ie1")}      # before Start


def test_a_gesture_on_the_last_slots_far_edge_belongs_to_the_ending():
    bit = _at_answer()
    out = _gesture(bit, "tap", _beat(11) + 0.050 + 0.376)
    assert _names(out) == {("idle_tap_pl", "ie1")}


def test_a_gesture_from_another_device_is_ignored():
    assert _at_answer().verb_handlers()["tap"]("ie9", ["ie9", 0.0, 1.0], _beat(8)) == []


def test_bad_args_and_an_unsynced_stamp_never_raise():
    bit = _at_answer(); h = bit.verb_handlers()["tap"]
    for args in ([], ["ie1"], ["ie1", "x", -1.0], ["ie1", None, None]):
        assert isinstance(h("ie1", args, _beat(8) + 0.050 + HORIZON), list)


def test_four_same_gesture_hits_pick_that_reward_and_raise_the_tempo():
    bit = _at_answer()
    for k in range(4): _gesture(bit, "squeeze", _beat(8 + k) + 0.050)
    assert bit.result()["rounds"][0] == {"hits": 4, "gestures": ["squeeze"] * 4, "bpm": 80}
    _run_until(bit, _beat(21)); assert bit.status()["bpm"] == 100


def test_a_whole_round_skipped_by_one_stalled_tick_still_closes_four_misses():
    bit = _at_answer(); fired = bit.fires(_beat(20) + HORIZON)
    assert _count(fired, "miss_dt") == 4 and bit.result()["rounds"][0]["hits"] == 0


# -- one verdict per slot -----------------------------------------------------

def test_the_hit_window_and_late_grace_decide_the_verdict():
    beat = _beat(8) + JUDGE_DELAY_S
    cases = [(-0.34 * 0.75, "hit"), (-0.36 * 0.75, "miss"),
             (0.34 * 0.75 + 0.020, "hit"), (0.36 * 0.75 + 0.020, "miss")]
    for offset, verdict in cases:
        bit = _at_answer()
        _gesture(bit, "tap", beat + offset)
        assert bit.status()["verdicts"][0] == verdict, offset


def test_an_early_first_beat_inside_its_slot_is_judged():
    """Slot 0 opens half a beat before the first answer beat, still in the
    presentation measure: an early first answer is judged, not idle."""
    bit = _at_answer()
    out = _gesture(bit, "swing", _beat(8) + JUDGE_DELAY_S - 0.30 * 0.75)
    assert ("hit_dt", DEVTOWER) in _names(out)
    assert bit.status()["verdicts"] == ["hit", "-", "-", "-"]


def test_a_gesture_exactly_on_the_ending_boundary_is_not_judged():
    bit = _at_answer()
    for k in range(3):
        _gesture(bit, "tap", _beat(8 + k) + JUDGE_DELAY_S)
    edge = _beat(11) + JUDGE_DELAY_S + 0.5 * 0.75
    assert _names(_gesture(bit, "tap", edge)) == {("idle_tap_pl", PLAYER)}
    assert bit.status()["verdicts"] == ["hit", "hit", "hit", "-"]
    _gesture(bit, "tap", edge - 0.5 * 0.75)          # slot 3's own beat: judged
    assert bit.status()["verdicts"] == ["hit"] * 4


def test_a_gesture_after_its_slot_closed_is_idle():
    bit = _at_answer()
    _run_until(bit, slot_close(_beat(8), 0.75) + HORIZON)
    assert bit.status()["verdicts"][0] == "miss"
    # A late arrival stamped inside slot 0 changes nothing.
    assert _names(_gesture(bit, "tap", _beat(8) + 0.40)) == {("idle_tap_pl", PLAYER)}
    assert bit.status()["verdicts"][0] == "miss"


def test_every_verdict_once_whatever_the_interleaving():
    """Gestures before, between and after ticks: four verdicts, each once."""
    bit = _at_answer()
    cues = []
    cues += _gesture(bit, "tap", _beat(8) + 0.05)
    cues += _gesture(bit, "tap", _beat(8) + 0.06)                 # same slot
    cues += _run_until(bit, _beat(9) + 0.30)
    cues += _gesture(bit, "swing", _beat(10) + 0.05)              # ahead of the tick
    cues += _run_until(bit, _beat(12))
    cues += _gesture(bit, "tap", _beat(11) + 0.05)                # slot 3 closed
    cues += _run_until(bit, _beat(20))
    for k in range(1, 5):
        assert (_count(cues, f"resp{k}_hit_dt")
                + _count(cues, f"resp{k}_miss_dt")) == 1, k
    assert bit.result()["rounds"][0] == {
        "hits": 2, "gestures": ["tap", None, "swing", None], "bpm": 80}


def test_slot_three_judged_early_waits_for_slot_two_to_close():
    """A gesture in slot 3's first moments can arrive before slot 2 closes:
    the round closes only once all four slots have their verdict."""
    bit = _at_answer()
    _gesture(bit, "tap", _beat(8) + 0.05); _gesture(bit, "tap", _beat(9) + 0.05)
    _run_until(bit, _beat(10) + 0.30)
    _gesture(bit, "tap", _beat(11) + JUDGE_DELAY_S - 0.5 * 0.75 + 0.01)
    assert bit.status()["verdicts"] == ["hit", "hit", "-", "miss"]
    assert bit.result()["rounds"] == []
    _run_until(bit, slot_close(_beat(10), 0.75) + HORIZON)
    assert bit.result()["rounds"][0] == {
        "hits": 2, "gestures": ["tap", "tap", None, "tap"], "bpm": 80}


def test_a_silent_slots_miss_is_stamped_when_the_slot_closes():
    bit = _at_answer()
    cues = _run_until(bit, _beat(12))
    misses = [at for n, _, at in fired(cues) if n == "miss_dt"]
    assert misses == pytest.approx(
        [slot_close(_beat(8 + k), 0.75) + HORIZON for k in range(4)])


def test_a_gestures_verdict_fires_at_the_handlers_at_without_light_delay():
    bit = joined(horizon=HORIZON); bit.carried[MEAN_TAP_DELAY_S] = 0.120
    press_start(bit)
    run_until(bit, _beat(7.5))
    out = _gesture(bit, "tap", _beat(8) + 0.05)
    assert [at for _, _, at in fired(out)] == pytest.approx(
        [_beat(8) + 0.05 + HORIZON] * 3)


# -- stalls and tempo ---------------------------------------------------------

def test_a_stall_after_some_gestures_closes_only_the_empty_slots():
    bit = _at_answer()
    _gesture(bit, "tap", _beat(8) + 0.05); _gesture(bit, "tap", _beat(10) + 0.05)
    cues = bit.fires(_beat(20) + HORIZON)
    assert _count(cues, "miss_dt") == 2
    assert _count(cues, "resp2_miss_dt") == 1 and _count(cues, "resp4_miss_dt") == 1
    assert _count(cues, "resp1_miss_dt") == 0 and _count(cues, "resp3_miss_dt") == 0
    assert bit.result()["rounds"][0]["gestures"] == ["tap", None, "tap", None]


def test_a_stall_over_two_rounds_changes_the_tempo_once_per_round():
    bit = _at_answer()
    for k in range(4):
        _gesture(bit, "squeeze", _beat(8 + k) + 0.05)              # 80 -> 100
    # One call well into round 2: round 1 (at 100) is silent, back to 80.
    cues = bit.fires(_beat(20) + 16 * 0.6 + 2.0)
    assert [s[2] for s in bit._seq._segments] == [80, 100, 80]
    assert [r["bpm"] for r in bit.result()["rounds"]] == [80, 100]
    assert _count(cues, "miss_dt") == 4                # round 1's four, once
    for k in range(1, 5):
        assert _count(cues, f"resp{k}_miss_dt") == 1


def test_at_140_the_fourth_verdict_lands_before_the_ending():
    bit = _started()
    for r in range(3):
        play_round(bit, r, ["tap"] * 4)               # 80, 100, 120, then 140
    out = play_round(bit, 3, ["tap", "tap", "tap", None])
    assert bit._bpms[3] == 140 and count(out, "hit_dt") == 3
    a = round_start(3) + ANSWER_OFF
    close = slot_close(time_of(bit, a + 3), 60.0 / 140) + HORIZON
    assert close < time_of(bit, a + 4)                # before the ending's beat
    cues = run_until(bit, close - TICK)
    assert len(bit.result()["rounds"]) == 3 and count(cues, "resp4_miss_dt") == 0
    cues = run_until(bit, close + 1e-9)
    assert count(cues, "resp4_miss_dt") == 1
    assert bit.result()["rounds"][3] == {
        "hits": 3, "gestures": ["tap", "tap", "tap", None], "bpm": 140}
    assert bit._endings[3] == "g3"
    cues = run_until(bit, time_of(bit, round_start(4)) + 0.5)
    assert count(cues, "miss_dt") == 0 and bit.status()["bpm"] == 140


def test_final_bpm_is_the_last_round_played():
    bit = _started()
    assert bit.result()["final_bpm"] == 80
    play_round(bit, 0, ["tap"] * 4)
    assert bit.result()["final_bpm"] == 80             # round 0 was at 80
    play_round(bit, 1, ["tap"] * 4)
    assert bit.result()["final_bpm"] == 100


# -- status, no Dev Tower, robustness ----------------------------------------

def test_errors_ms_keeps_the_last_eight_signed_errors():
    bit = _started()
    for r in range(3):
        play_round(bit, r, [None] * 4)
        for k in range(4):
            _gesture(bit, "tap", answer_time(bit, r, k) - 0.010 * (k + 1))
    assert bit.status()["errors_ms"] == pytest.approx(
        [-10.0, -20.0, -30.0, -40.0] * 2)
    bit2 = _at_answer()
    _gesture(bit2, "tap", _beat(8) + JUDGE_DELAY_S + 0.050)     # 30 ms past the grace
    assert bit2.status()["errors_ms"] == pytest.approx([30.0])


def test_with_no_dev_tower_only_the_shroom_answers():
    bit = _at_answer(devtower=False)
    assert _names(_gesture(bit, "swing", _beat(8) + 0.05)) == {("swing_pl", PLAYER)}
    assert _names(_gesture(bit, "tap", _beat(9) + 0.40)) == {("miss_pl", PLAYER)}
    cues = _run_until(bit, _beat(12))
    assert not [n for n, _, _ in fired(cues) if n.endswith("_dt")]
    assert bit.status()["verdicts"] == ["hit", "miss", "miss", "miss"]


def test_a_gesture_with_no_player_seated_is_ignored():
    bit = joined(player=False, horizon=HORIZON)
    assert gesture(bit, "tap", 5.0) == []


@pytest.mark.parametrize("at", [None, "soon", float("nan"), float("inf")])
def test_a_bad_at_never_raises(at):
    bit = _at_answer()
    for verb in ("tap", "swing", "squeeze", "tilt"):
        assert isinstance(bit.verb_handlers()[verb](PLAYER, [PLAYER], at), list)
    assert bit.status()["verdicts"] == ["-"] * 4


def test_handlers_only_ever_fire_functions():
    bit = _at_answer()
    out = []
    for k, verb in enumerate(("tap", "swing", "squeeze", "tap")):
        out += _gesture(bit, verb, _beat(8 + k) + 0.05 + 0.1 * k)
    out += _gesture(bit, "tap", _beat(13))
    assert out and all(isinstance(c, FireFunction) for c in out)
    cues = _run_until(bit, _beat(24))
    assert not [c for c in cues
                if isinstance(c, (LightCue, PixelFlashCue, SolidCue, tuple))
                and not (isinstance(c, LightCue) and c.data1 == GAIN_CC)]


# -- the final fix wave ---------------------------------------------------------

def _silent_closes(bit):
    """Round 0's four silent slots' close times, in the `at` frame."""
    beat_s = time_of(bit, 9) - time_of(bit, 8)
    return [slot_close(time_of(bit, round_start(0) + ANSWER_OFF + k), beat_s)
            + bit.cue_horizon for k in range(4)]


def test_with_no_dev_tower_a_silent_miss_shows_on_the_shroom():
    bit = _at_answer(devtower=False)
    cues = _run_until(bit, _beat(13))
    assert [(n, d) for n, d, _ in fired(cues) if n == "miss_pl"] == \
        [("miss_pl", PLAYER)] * 4
    assert [at for n, _, at in fired(cues) if n == "miss_pl"] == \
        pytest.approx(_silent_closes(bit))
    assert bit.status()["verdicts"] == ["miss"] * 4


def test_with_a_dev_tower_a_silent_miss_stays_off_the_shroom():
    bit = _at_answer()
    cues = _run_until(bit, _beat(13))
    assert _count(cues, "miss_pl") == 0 and _count(cues, "miss_dt") == 4


def test_with_no_dev_tower_a_stall_gives_the_same_silent_misses():
    ticked = _at_answer(devtower=False)
    ticked_cues = _run_until(ticked, _beat(21))
    stalled = _at_answer(devtower=False)
    stalled_cues = stalled.fires(_beat(21))

    def lights(cues):
        return [(n, d, round(at, 6)) for n, d, at in fired(cues)]

    assert lights(stalled_cues) == lights(ticked_cues)
    assert _count(stalled_cues, "miss_pl") == 4


@pytest.mark.parametrize("verb", ["tap", "swing", "squeeze"])
def test_a_huge_int_at_is_refused_not_raised(verb):
    bit = _at_answer()
    assert bit.verb_handlers()[verb](PLAYER, [PLAYER], 10 ** 400) == []
    assert bit.status()["verdicts"] == ["-"] * 4
