"""tests/test_metronome_tilt.py: MetronomeBit 2.0.0's tilt scales the light
gain on both devices and the Room music's master level in the count-in,
presentation and answer phases; endings run at full (Task 8 of the
Metronome plan)."""

import pytest

from bits.metronome.lights import GAIN_CC
from bits.metronome.metronome_bit import ENDING_OFF, END_BEAT, ROUNDS, round_start
from control.bit import MEAN_TAP_DELAY_S
from control.cues import LightCue, MusicCue
from tests.metronome_helpers import (
    DEVTOWER,
    HORIZON,
    PLAYER,
    at_answer,
    beat80,
    gain,
    gains,
    joined,
    press_start,
    run_cues_between,
    run_cues_until,
    run_until,
    tick,
    tilt,
    time_of,
)


def _at_answer(**kw):
    return at_answer(**kw)


_tilt = tilt
_gain = gain
_beat = beat80
_run_cues_until = run_cues_until
_run_cues_between = run_cues_between


def _masters(cues):
    """The cc 7 MusicCues among `cues`, as (part, value, when)."""
    return [(c.status & 0x0F, c.data2, c.when) for c in cues
            if isinstance(c, MusicCue) and c.status & 0xF0 == 0xB0
            and c.data1 == 7]


def _scaled(bit, level):
    """Each playing track's cc 7 at master `level`, in track order."""
    return [max(0, min(127, round(tr.cc7 * level)))
            for tr in bit._seq._tracks.values() if tr.on]


# -- the brief's tests -------------------------------------------------------

def test_tilt_sets_gain_on_both_devices_and_the_music():
    bit = _at_answer(); out = _tilt(bit, 40.0)
    gains = {(c.dev, c.data1, c.data2) for c in out if isinstance(c, LightCue)}
    assert gains == {("ie1", GAIN_CC, 76), ("devtower1", GAIN_CC, 76)}
    assert [c.data2 for c in out if isinstance(c, MusicCue) and c.data1 == 7]
    assert bit.status()["level"] == pytest.approx(0.6)


def test_upright_is_twenty_percent_and_eighty_degrees_is_full():
    bit = _at_answer()
    assert _gain(_tilt(bit, 0.0)) == 25 and _gain(_tilt(bit, 80.0)) == 127


def test_an_unchanged_level_sends_nothing():
    bit = _at_answer(); _tilt(bit, 40.0); assert _tilt(bit, 40.1) == []


def test_tilt_is_ignored_in_the_ending_which_runs_at_full():
    bit = _at_answer(); _tilt(bit, 0.0)
    fired = _run_cues_until(bit, _beat(12) + 0.1)
    assert _gain(fired) == 127
    assert _tilt(bit, 10.0, moment=_beat(13)) == []


def test_the_next_round_returns_to_the_last_tilt():
    bit = _at_answer(); _tilt(bit, 0.0); _run_cues_until(bit, _beat(13))
    _tilt(bit, 40.0, moment=_beat(14))
    assert _gain(_run_cues_between(bit, _beat(19), _beat(20) + 0.1)) == 76


@pytest.mark.parametrize("args", [["ie1"], ["ie1", float("nan")], ["ie1", 500.0], ["ie1", -30.0], []])
def test_tilt_garbage_never_raises(args):
    out = _at_answer().verb_handlers()["tilt"]("ie1", args, _beat(8))
    assert isinstance(out, list)


# -- the controller's rulings -------------------------------------------------

def test_the_gain_and_master_cues_carry_the_handlers_at():
    bit = _at_answer()
    at = _beat(8) + HORIZON
    out = bit.verb_handlers()["tilt"](PLAYER, [PLAYER, 40.0], at)
    assert {w for _, _, w in gains(out)} == {at}
    masters = _masters(out)
    assert {w for _, _, w in masters} == {at}
    assert [v for _, v, _ in masters] == _scaled(bit, 0.6)
    assert sorted(p for p, _, _ in masters) == [0, 1]   # drums_half is off


def test_tilt_from_anyone_but_the_seated_player_is_ignored():
    bit = _at_answer()
    assert _tilt(bit, 40.0, dev="ie9") == []
    assert _tilt(bit, 40.0, dev=DEVTOWER) == []
    assert bit.status()["level"] == 1.0
    unseated = joined(player=False, horizon=HORIZON)
    assert _tilt(unseated, 40.0, moment=5.0) == []


def test_with_no_dev_tower_the_gain_goes_to_the_player_only():
    bit = _at_answer(devtower=False)
    out = _tilt(bit, 40.0)
    assert {(d, v) for d, v, _ in gains(out)} == {(PLAYER, 76)}
    assert _masters(out)
    ending = _run_cues_until(bit, _beat(12) + 0.1)
    assert {(d, v) for d, v, _ in gains(ending)} == {(PLAYER, 127)}
    assert bit._seq._master == 1.0


def test_after_the_restore_the_same_level_sends_nothing():
    bit = _at_answer(); _tilt(bit, 40.0)
    restored = _run_cues_until(bit, _beat(20) + 0.1)
    assert [v for _, v, _ in gains(restored)] == [127, 127, 76, 76]
    assert _tilt(bit, 40.0, moment=_beat(21)) == []
    assert _gain(_tilt(bit, 0.0, moment=_beat(21))) == 25


def test_the_ending_runs_the_music_at_full_and_the_round_restores_it():
    bit = _at_answer(); _tilt(bit, 0.0)
    assert bit._seq._master == pytest.approx(0.2)
    _run_cues_until(bit, _beat(12) + 0.1)
    assert bit._seq._master == 1.0
    _run_cues_between(bit, _beat(19), _beat(20) + 0.1)
    assert bit._seq._master == pytest.approx(0.2)


def test_the_walks_gain_lands_with_the_lights_and_the_master_on_the_beat():
    bit = joined(horizon=HORIZON)
    bit.carried[MEAN_TAP_DELAY_S] = 0.040
    press_start(bit)
    run_until(bit, _beat(7.5))
    _tilt(bit, 0.0)
    ending = run_until(bit, _beat(12) + 0.1)
    beat12 = time_of(bit, round_start(0) + ENDING_OFF)
    whens = [w for _, _, w in gains(ending)]
    assert len(whens) == 2 and all(w == pytest.approx(beat12 + 0.040)
                                   for w in whens)
    full = [(v, w) for _, v, w in _masters(ending) if w > beat12 - 1e-6]
    assert full and all(w == pytest.approx(beat12) for _, w in full)


def test_a_late_tilt_in_the_ending_is_restored_at_the_next_round():
    # Tilted to 0 degrees, not 80: the restore's 25 tells "the angle
    # remembered" from the ending's full 127.
    bit = _at_answer(); _tilt(bit, 40.0)
    _run_cues_until(bit, _beat(18))
    assert _tilt(bit, 0.0, moment=_beat(18)) == []
    assert bit.status()["level"] == pytest.approx(0.2)
    assert _gain(_run_cues_between(bit, _beat(19), _beat(20) + 0.1)) == 25


@pytest.mark.parametrize("bad", [None, "40", float("nan"), float("inf"),
                                 True, [40.0], {"a": 1}])
def test_an_unusable_angle_changes_nothing(bad):
    bit = _at_answer(); _tilt(bit, 40.0)
    assert _tilt(bit, bad) == []
    assert bit.status()["level"] == pytest.approx(0.6)
    assert bit.status()["tilt"] == 40


@pytest.mark.parametrize("at", [None, "soon", float("nan"), float("inf")])
def test_an_unusable_at_changes_nothing(at):
    bit = _at_answer()
    assert bit.verb_handlers()["tilt"](PLAYER, [PLAYER, 40.0], at) == []
    assert bit.status()["level"] == 1.0


def test_args_that_are_not_a_list_never_raise():
    bit = _at_answer()
    for args in (None, 40.0, "ie1", (PLAYER, 40.0), {1: 40.0}):
        assert isinstance(bit.verb_handlers()["tilt"](PLAYER, args, _beat(8)),
                          list)


def test_a_signed_folded_or_huge_angle_uses_the_tilt_curve():
    bit = _at_answer()
    assert _gain(_tilt(bit, -40.0)) == 76         # a phone's signed angle
    assert _tilt(bit, 140.0) == []                # folded to 40: unchanged
    assert _gain(_tilt(bit, 10 ** 400)) == 25     # past 180: upright


def test_status_shows_the_angle_rounded_and_the_level():
    bit = _at_answer()
    s = bit.status()
    assert s["tilt"] == 0 and s["level"] == 1.0
    _tilt(bit, 39.6)
    s = bit.status()
    assert s["tilt"] == 40
    assert s["level"] == pytest.approx(0.2 + 0.8 * 39.6 / 80)


def test_before_start_tilt_sets_the_light_gain_only():
    bit = joined(horizon=HORIZON)
    out = _tilt(bit, 40.0, moment=5.0)
    assert {(d, v) for d, v, _ in gains(out)} == {(PLAYER, 76), (DEVTOWER, 76)}
    assert not [c for c in out if isinstance(c, MusicCue)]
    assert _tilt(bit, 40.0, moment=5.1) == []


def test_start_plays_the_music_at_the_level_tilted_before_it():
    bit = joined(horizon=HORIZON)
    _tilt(bit, 0.0, moment=5.0)
    out = press_start(bit) + run_until(bit, _beat(0) + 0.1)
    assert bit._seq._master == pytest.approx(0.2)
    drums = [v for p, v, _ in _masters(out) if p == 0]
    assert drums and all(v <= round(127 * 0.2) for v in drums)


def test_after_the_last_ending_tilt_sets_the_light_gain_only():
    bit = _at_answer(); _tilt(bit, 40.0)
    run_until(bit, time_of(bit, END_BEAT) + 0.1)
    out = _tilt(bit, 0.0, moment=time_of(bit, END_BEAT) + 0.1)
    assert {(d, v) for d, v, _ in gains(out)} == {(PLAYER, 25), (DEVTOWER, 25)}
    assert not [c for c in out if isinstance(c, MusicCue)]


def test_a_stall_gives_the_same_gain_and_master_cues_as_ticking():
    """Tilt in round 0, then one call spanning three endings and the
    restores between them gives the same gain and cc 7 cues, in the same
    order and at the same times, as ticking every 1/44 s does."""
    def tilted():
        bit = _at_answer(); _tilt(bit, 40.0)
        return bit

    ticked = tilted()
    ticked_cues = tick(ticked, beats=40,
                       start_beat=ticked._seq.beat_at(ticked._now))
    stalled = tilted()
    stalled_cues = stalled.fires(ticked._now)

    def levels(cues):
        return ([(d, v, round(w, 6)) for d, v, w in gains(cues)],
                [(p, v, round(w, 6)) for p, v, w in _masters(cues)])

    assert levels(stalled_cues) == levels(ticked_cues)
    assert [v for _, v, _ in gains(ticked_cues)] \
        == [127, 127, 76, 76] * 2 + [127, 127]


# -- fix round 1: the phase edges -------------------------------------------

def _ending_start(bit, r=0):
    return time_of(bit, round_start(r) + ENDING_OFF)


def test_a_tilt_in_the_answers_last_horizon_cannot_dim_the_ending():
    bit = _at_answer(); _tilt(bit, 40.0)
    b12 = _ending_start(bit)
    run_until(bit, b12 - 0.03)
    assert _tilt(bit, 0.0, moment=b12 - 0.02) == []
    assert bit._seq._master == 1.0
    ending = run_until(bit, _beat(19))
    assert bit._seq._master == 1.0
    assert gains(ending) == []
    assert all(v == 100 for _, v, _ in _masters(ending))
    assert _gain(_run_cues_between(bit, _beat(19), _beat(20) + 0.1)) == 25


def test_a_tilt_anywhere_in_the_walks_look_ahead_cannot_dim_the_ending():
    bit = _at_answer(); _tilt(bit, 40.0)
    b12 = _ending_start(bit)
    run_until(bit, b12 - 0.24)                  # the walk has sent beat 12
    assert bit._next_beat > round_start(0) + ENDING_OFF
    assert _tilt(bit, 0.0, moment=b12 - 0.2) == []
    assert bit._seq._master == 1.0
    assert bit.status()["level"] == pytest.approx(0.2)


def test_a_tilt_before_the_walk_sends_the_ending_still_counts():
    bit = _at_answer(); _tilt(bit, 40.0)
    b12 = _ending_start(bit)
    run_until(bit, b12 - 0.4)                   # beat 12 not sent yet
    assert bit._next_beat <= round_start(0) + ENDING_OFF
    assert _gain(_tilt(bit, 0.0, moment=b12 - 0.35)) == 25
    assert _gain(run_until(bit, b12 + 0.1)) == 127
    assert bit._seq._master == 1.0


def test_a_tilt_late_in_the_ending_after_the_restore_is_sent_at_once():
    bit = _at_answer(); _tilt(bit, 40.0)
    rs1 = time_of(bit, round_start(1))
    run_until(bit, rs1 - 0.1)                   # the walk has restored 76
    assert bit._next_beat > round_start(1)
    at = rs1 - 0.05 + HORIZON
    out = _tilt(bit, 0.0, moment=rs1 - 0.05)
    assert {(d, v) for d, v, _ in gains(out)} == {(PLAYER, 25), (DEVTOWER, 25)}
    assert {w for _, _, w in gains(out)} == {at}        # later than rs1
    masters = _masters(out)
    assert masters and {w for _, _, w in masters} == {at}
    assert bit._seq._master == pytest.approx(0.2)
    assert _tilt(bit, 0.0, moment=rs1 - 0.04) == []     # now unchanged


def test_a_late_ending_tilt_is_never_stamped_before_the_round_starts():
    bit = joined(horizon=0.0)
    bit.carried[MEAN_TAP_DELAY_S] = 0.040
    press_start(bit)
    run_until(bit, _beat(7.5)); _tilt(bit, 40.0)
    rs1 = time_of(bit, round_start(1))
    run_until(bit, rs1 - 0.2)
    out = _tilt(bit, 0.0, moment=rs1 - 0.15)
    assert [w for _, _, w in gains(out)] == [pytest.approx(rs1 + 0.040)] * 2
    assert [w for _, _, w in _masters(out)] == [pytest.approx(rs1)] * 2


def test_a_late_ending_tilt_before_the_restore_waits_for_it():
    bit = _at_answer(); _tilt(bit, 40.0)
    rs1 = time_of(bit, round_start(1))
    run_until(bit, rs1 - 0.4)                   # restore not sent yet
    assert _tilt(bit, 0.0, moment=rs1 - 0.35) == []
    assert _gain(run_until(bit, rs1 + 0.1)) == 25


def _to_last_round(bit):
    """Tick the whole game up to round 8's answer measure."""
    run_until(bit, time_of(bit, round_start(ROUNDS - 1) + 6))


def test_the_last_round_has_the_same_answer_edge():
    bit = _at_answer(); _tilt(bit, 40.0); _to_last_round(bit)
    edge = time_of(bit, round_start(ROUNDS - 1) + ENDING_OFF)
    run_until(bit, edge - 0.03)
    assert _tilt(bit, 0.0, moment=edge - 0.02) == []
    assert bit._seq._master == 1.0


def test_a_late_tilt_in_the_last_ending_restores_nothing():
    bit = _at_answer(); _tilt(bit, 40.0); _to_last_round(bit)
    end = time_of(bit, END_BEAT)
    run_until(bit, end - 0.1)                   # the walk has passed END_BEAT
    assert bit._next_beat > END_BEAT
    assert _tilt(bit, 0.0, moment=end - 0.05) == []
    out = _tilt(bit, 0.0, moment=end + 0.1)     # after it: the gain only
    assert {(d, v) for d, v, _ in gains(out)} == {(PLAYER, 25), (DEVTOWER, 25)}
    assert not [c for c in out if isinstance(c, MusicCue)]


# -- the final fix wave ---------------------------------------------------------

def test_a_tilt_just_after_a_downbeat_lands_after_the_delayed_restore():
    """Light delay 0.150 s above the 0.060 s horizon: the walk stamps round
    1's restore at its downbeat plus 0.150, so a tilt in the round's first
    0.09 s is stamped at that restore, never before it, and so never
    overridden by it."""
    bit = joined(horizon=HORIZON)
    bit.carried[MEAN_TAP_DELAY_S] = 0.150
    press_start(bit)
    run_until(bit, _beat(7.5)); _tilt(bit, 0.0)        # 25, in round 0
    rs1 = time_of(bit, round_start(1))
    restore = run_until(bit, rs1 + 0.01)
    assert gains(restore)[-2:] == [pytest.approx((PLAYER, 25, rs1 + 0.150)),
                                   pytest.approx((DEVTOWER, 25, rs1 + 0.150))]
    out = _tilt(bit, 80.0, moment=rs1 + 0.01)          # at = rs1 + 0.07
    assert {(d, v) for d, v, _ in gains(out)} == {(PLAYER, 127), (DEVTOWER, 127)}
    assert all(w >= rs1 + 0.150 for _, _, w in gains(out))
    # The last gain each device applies (by time, then emission order) is
    # the tilt's, so a repeat of the same angle rightly sends nothing.
    applied = {}
    for d, v, w in sorted(gains(restore) + gains(out), key=lambda g: g[2]):
        applied[d] = v
    assert applied == {PLAYER: 127, DEVTOWER: 127}
    assert _tilt(bit, 80.0, moment=rs1 + 0.02) == []


def test_a_huge_int_at_is_refused_not_raised():
    bit = _at_answer()
    assert bit.verb_handlers()["tilt"](PLAYER, [PLAYER, 40.0], 10 ** 400) == []
    assert bit.status()["level"] == 1.0


def test_status_rounds_the_level_to_three_places():
    bit = _at_answer(); _tilt(bit, 40.0)
    assert bit.status()["level"] == 0.6
    assert repr(bit.status()["level"]) == "0.6"
