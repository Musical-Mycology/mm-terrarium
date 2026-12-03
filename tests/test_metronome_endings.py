"""tests/test_metronome_endings.py: MetronomeBit 2.0.0's seven round endings
(three gesture rewards, four generic celebrations) and end_stop (Task 7 of
the Metronome plan)."""

import itertools

import numpy as np
import pytest

from bits.metronome.lights import (
    DEVTOWER_LIGHT,
    DEVTOWER_ZONES,
    DT_BARFILL_FRACTION,
    DT_CHASE_HUE,
    DT_CHASE_TRIG,
    DT_RAINBOW_LEVEL,
    DT_RESP_HUE,
    DT_RESP_TRIG,
    DT_SPARKLE_DENSITY,
    DT_SWEEP_DOWN_HUE,
    DT_SWEEP_DOWN_TRIG,
    DT_SWEEP_UP_HUE,
    DT_SWEEP_UP_TRIG,
    PL_RAINBOW_LEVEL,
    PL_SPARKLE_DENSITY,
    PLAYER_LIGHT,
)
from bits.metronome.metronome_bit import (
    ANSWER_OFF,
    END_BEAT,
    ROUNDS,
    pulse_beat,
    round_start,
)
from control.bit import MEAN_TAP_DELAY_S
from tests.metronome_helpers import (
    DEVTOWER,
    HORIZON,
    PLAYER,
    answer_on_beat,
    at_answer,
    beat80,
    build,
    count,
    fired,
    joined,
    play_round,
    press_start,
    run_until,
    started,
    time_of,
    times,
)

KEYS = ("tap", "swing", "squeeze", "g4", "g3", "g2", "g1")

_bit = build
_at_answer = at_answer
_answer_on_beat = answer_on_beat
_run_until = run_until
_beat = beat80
_times = times
_count = count
_fired = fired      # the brief's tests read fires as (name, dev, at) tuples


# -- rendering into a real Lux Aeterna session --------------------------------

FPS = 44
PULSE_FRAMES = 33               # 0.75 s apart, as the brief asks
ENDING_FRAMES = 4 * PULSE_FRAMES
SAMPLES = 24
# One measure at the top tempo (140 BPM): the longest an end_stop may take
# to leave a device dark at its 8-bit output.
MEASURE_FRAMES_140 = int(4 * 60.0 / 140 * FPS)


class _Device:
    """A LightSession for the Dev Tower (196 px, DEVTOWER_ZONES) or the
    player (shroom_capability), on a clock the test steps at 44 Hz; frames
    read back as the universe's 8-bit bytes, scaled to 0..1."""

    def __init__(self, surface, start=0.0):
        from harness.device_bridge import zoned_capability
        from luxaeterna.synth.capability import shroom_capability
        from luxaeterna.synth.manifest import LightManifest
        from luxaeterna.synth.session import build_session
        from luxaeterna.universe import Universe

        if surface == "dt":
            cap, manifest = (zoned_capability(DEVTOWER, DEVTOWER_ZONES, 196),
                             DEVTOWER_LIGHT)
        else:
            cap, manifest = shroom_capability(PLAYER), PLAYER_LIGHT
        self.suffix = f"_{surface}"
        self.now = start
        self.table = build().function_table.functions
        self.session = build_session(LightManifest.from_dict(manifest), cap,
                                     clock=lambda: self.now)
        self.uni = Universe(channel_count=cap.pixel_count * 4)
        for _ in range(400):
            self.step()
            if self.session.state == "running":
                break
        assert self.session.state == "running"
        self.step()

    def fire(self, name):
        for step in self.table[name].script:
            _, status, cc, value = step.cue
            self.session.feed_midi(status, cc, value)

    def step(self, dt=1.0 / FPS):
        self.now += dt
        self.session.render_into(self.uni)
        return np.frombuffer(bytes(self.uni.get_frame()), dtype=np.uint8) / 255.0


def _play_ending(dev, key):
    """Fire `key`'s four pulses on `dev`, PULSE_FRAMES apart; every frame."""
    frames = []
    for i in range(ENDING_FRAMES):
        if i % PULSE_FRAMES == 0:
            dev.fire(f"end_{key}_p{i // PULSE_FRAMES + 1}{dev.suffix}")
        frames.append(dev.step())
    return frames


def _render_ending(key, surface="dt"):
    """SAMPLES frames spread evenly across `key`'s four pulses."""
    frames = _play_ending(_Device(surface), key)
    picks = np.linspace(0, ENDING_FRAMES - 1, SAMPLES).astype(int)
    return np.array([frames[i] for i in picks])


def _render_after_stop(key, surface="dt", frames=MEASURE_FRAMES_140):
    """The frame `frames` after end_stop, fired straight after `key`'s
    fourth pulse has had its half note: long enough for the rainbow's glide
    down, and within one measure at 140 BPM."""
    dev = _Device(surface)
    _play_ending(dev, key)
    dev.fire(f"end_stop{dev.suffix}")
    for _ in range(frames):
        frame = dev.step()
    return frame


# -- the brief's tests -------------------------------------------------------

def test_every_ending_function_is_declared():
    names = set(_bit().function_table.functions)
    for key in KEYS:
        for n in range(1, 5):
            assert {f"end_{key}_p{n}_dt", f"end_{key}_p{n}_pl"} <= names
    assert {"end_stop_dt", "end_stop_pl"} <= names


@pytest.mark.parametrize("gestures, key", [(["tap"] * 4, "tap"), (["swing"] * 4, "swing"),
                                           (["squeeze"] * 4, "squeeze"), (["tap", "swing", "tap", "tap"], "g4")])
def test_the_rounds_ending_fires_four_pulses_on_the_half_notes(gestures, key):
    bit = _at_answer(); _answer_on_beat(bit, gestures)
    fired = _run_until(bit, _beat(21))
    assert _times(fired, f"end_{key}_p1_dt") == pytest.approx([_beat(12)])
    assert [_times(fired, f"end_{key}_p{n}_pl")[0] for n in range(1, 5)] == \
        pytest.approx([_beat(12), _beat(14), _beat(16), _beat(18)])
    assert _times(fired, "end_stop_dt") == pytest.approx([_beat(20)])
    assert not [f for f in _fired(fired) if f[0].startswith("end_") and key not in f[0]
                and "stop" not in f[0]]


def test_a_round_with_no_hits_has_no_celebration():
    bit = _at_answer(); fired = _run_until(bit, _beat(21))
    assert not [f for f in _fired(fired) if f[0].startswith("end_") and "stop" not in f[0]]
    assert _count(fired, "end_stop_dt") == 1


def test_the_three_rewards_render_differently_from_each_other_and_from_g4():
    pytest.importorskip("luxaeterna")
    looks = {key: _render_ending(key) for key in ("tap", "swing", "squeeze", "g4")}
    for a, b in itertools.combinations(looks, 2):
        assert np.abs(looks[a] - looks[b]).mean() > 0.02, (a, b)


def test_generic_levels_get_dimmer():
    pytest.importorskip("luxaeterna")
    energy = [_render_ending(k).sum() for k in ("g4", "g3", "g2", "g1")]
    assert energy == sorted(energy, reverse=True) and energy[3] == 0.0


def test_end_stop_leaves_the_tower_dark():
    pytest.importorskip("luxaeterna")
    for key in KEYS:
        assert _render_after_stop(key).max() == 0.0, key


# -- beyond the brief --------------------------------------------------------

def _end_fires(cues):
    return [(n, d, round(at, 6)) for n, d, at in fired(cues) if n.startswith("end_")]


def test_every_ending_lights_the_player_and_end_stop_leaves_it_dark():
    pytest.importorskip("luxaeterna")
    for key in KEYS:
        assert _render_ending(key, "pl").max() > 0.0, key
        assert _render_after_stop(key, "pl").max() == 0.0, key


def test_every_ending_but_g1_lights_the_tower():
    pytest.importorskip("luxaeterna")
    for key in KEYS[:-1]:
        assert _render_ending(key).max() > 0.0, key


def test_end_stop_rests_everything_an_ending_may_leave_on():
    table = _bit().function_table.functions

    def steps(name):
        return [step.cue[2:] for step in table[name].script]

    assert set(steps("end_stop_dt")) == {
        (DT_SPARKLE_DENSITY, 0), (DT_RAINBOW_LEVEL, 0), (DT_BARFILL_FRACTION, 0),
        (DT_CHASE_TRIG, 0), *[(cc, 0) for cc in DT_RESP_TRIG]}
    assert set(steps("end_stop_pl")) == {(PL_SPARKLE_DENSITY, 0), (PL_RAINBOW_LEVEL, 0)}


def test_the_swing_reward_starts_a_yellow_chase_once_and_sweeps_each_pulse():
    """Spec 4.6: the swing reward chases round the responders. Lux Aeterna
    refuses overlapping zones, so the chase runs round `primary`; pulse 1
    colours then starts it, end_stop_dt stops it, and no pulse touches a
    responder latch."""
    table = _bit().function_table.functions

    def steps(name):
        return [step.cue[2:] for step in table[name].script]

    yellow = round(0.17 * 127)
    p1 = steps("end_swing_p1_dt")
    assert p1.index((DT_CHASE_HUE, yellow)) < p1.index((DT_CHASE_TRIG, 127))
    for n in range(1, 5):
        s = steps(f"end_swing_p{n}_dt")
        sweep, hue = ((DT_SWEEP_UP_TRIG, DT_SWEEP_UP_HUE) if n % 2
                      else (DT_SWEEP_DOWN_TRIG, DT_SWEEP_DOWN_HUE))
        assert s.index((hue, yellow)) < s.index((sweep, 127))
        assert not {cc for cc, _ in s} & {*DT_RESP_TRIG, *DT_RESP_HUE}
        assert all(32 <= cc <= 56 for cc, _ in s)
        if n > 1:
            assert DT_CHASE_TRIG not in {cc for cc, _ in s}
    assert (DT_CHASE_TRIG, 0) in steps("end_stop_dt")


def test_the_chase_goes_round_at_least_once_in_two_beats_at_80():
    chase = [i for i in DEVTOWER_LIGHT["instruments"] if i["instrument"] == "chase"]
    assert len(chase) == 1 and not [lane for lane in chase[0]["lanes"]
                                    if lane["dest"] == "rate"]
    params = chase[0]["params"]
    assert params["segments"] / params["rate"] <= 2 * 60.0 / 80


def test_the_swing_reward_lights_the_responders():
    pytest.importorskip("luxaeterna")
    frames = _render_ending("swing")
    responders = frames[:, 4 * 100:]    # 4 bytes a pixel, the bar first
    assert responders.max() > 0.0
    lit = {int(np.argmax(f.reshape(-1, 4).max(axis=1)[100:] > 0)) // 24
           for f in frames if f.reshape(-1, 4)[100:].max() > 0}
    assert len(lit) >= 2                # the chase moves between responders


def test_a_silent_last_slot_still_lights_its_ending_on_its_beat():
    """Slot 3 silent: it closes as a miss after the walk has passed the
    ending's downbeat, and the owed first pulse still fires, once, stamped
    with that beat."""
    bit = _at_answer(); _answer_on_beat(bit, ["tap", "tap", "tap", None])
    fired_ = _run_until(bit, _beat(21))
    assert bit._endings == ["g3"]
    for n, b in zip(range(1, 5), (12, 14, 16, 18)):
        assert _times(fired_, f"end_g3_p{n}_dt") == pytest.approx([_beat(b)])
        assert _times(fired_, f"end_g3_p{n}_pl") == pytest.approx([_beat(b)])


@pytest.mark.parametrize("gestures", [["tap"] * 4, ["swing"] * 4,
                                      ["tap", "tap", "tap", None], ["squeeze", None, None, None],
                                      [None] * 4])
def test_a_stall_gives_the_same_ending_fires_as_ticking(gestures):
    ticked = _at_answer(); _answer_on_beat(ticked, gestures)
    ticked_cues = _run_until(ticked, _beat(21))
    stalled = _at_answer(); _answer_on_beat(stalled, gestures)
    stalled_cues = stalled.fires(_beat(21))
    assert _end_fires(stalled_cues) == _end_fires(ticked_cues)
    assert [(n, d, round(at, 6)) for n, d, at in fired(stalled_cues)] == \
        [(n, d, round(at, 6)) for n, d, at in fired(ticked_cues)]


def test_with_no_dev_tower_only_the_player_celebrates():
    bit = _at_answer(devtower=False); _answer_on_beat(bit, ["tap"] * 4)
    fired_ = _run_until(bit, _beat(21))
    ends = [(n, d) for n, d, _ in fired(fired_) if n.startswith("end_")]
    assert ends and all(n.endswith("_pl") and d == PLAYER for n, d in ends)
    assert _count(fired_, "end_tap_p4_pl") == 1 and _count(fired_, "end_stop_pl") == 1


def test_with_no_player_only_the_tower_stops():
    bit = _at_answer(player=False); fired_ = _run_until(bit, _beat(21))
    ends = [(n, d) for n, d, _ in fired(fired_) if n.startswith("end_")]
    assert ends == [("end_stop_dt", DEVTOWER)]


def test_endings_are_held_back_by_the_calibrated_delay():
    bit = joined(horizon=HORIZON); bit.carried[MEAN_TAP_DELAY_S] = 0.120
    assert isinstance(press_start(bit), list)
    run_until(bit, _beat(round_start(0) + ANSWER_OFF - 0.5))
    _answer_on_beat(bit, ["squeeze"] * 4)
    fired_ = _run_until(bit, _beat(21))
    assert _times(fired_, "end_squeeze_p1_dt") == pytest.approx([_beat(12) + 0.120])
    assert _times(fired_, "end_squeeze_p4_pl") == pytest.approx([_beat(18) + 0.120])
    assert _times(fired_, "end_stop_dt") == pytest.approx([_beat(20) + 0.120])
    assert _times(fired_, "end_stop_pl") == pytest.approx([_beat(20) + 0.120])


def _whole_game(last):
    """Eight rounds, the first seven four taps dead on (80 up to 140 BPM),
    the last `last`; every cue up to the done beat, in order."""
    bit = joined(horizon=HORIZON)
    cues = press_start(bit)
    for r in range(ROUNDS):
        cues += run_until(bit, time_of(bit, round_start(r)))
        cues += answer_on_beat(bit, ["tap"] * 4 if r < ROUNDS - 1 else last, r)
    cues += run_until(bit, time_of(bit, END_BEAT + 4))
    return bit, cues


@pytest.mark.parametrize("last, key", [(["tap"] * 4, "tap"), (["swing"] * 4, "swing"),
                                       (["squeeze"] * 4, "squeeze"),
                                       (["tap", "swing", "tap", "tap"], "g4")])
def test_after_the_last_round_both_devices_are_dark_within_a_measure(last, key):
    """Round 8's end_stop lands on END_BEAT, one measure before done: the
    whole last round replayed into real sessions, both devices are dark at
    their 8-bit output by the done beat."""
    pytest.importorskip("luxaeterna")
    bit, cues = _whole_game(last)
    assert bit._endings[-1] == key and bit._bpms[ROUNDS - 1] == 140
    assert _count(cues, "end_stop_dt") == ROUNDS and _count(cues, "end_stop_pl") == ROUNDS
    stop = time_of(bit, END_BEAT)
    assert _times(cues, "end_stop_dt")[-1] == pytest.approx(stop)
    done = time_of(bit, END_BEAT + 4)
    t0 = time_of(bit, round_start(ROUNDS - 1))
    for surface, dev in (("dt", DEVTOWER), ("pl", PLAYER)):
        device = _Device(surface, start=t0 - 0.5)
        queue = sorted(((at, n) for n, d, at in fired(cues) if d == dev and at >= t0),
                       key=lambda x: x[0])
        lit, frame = 0.0, None
        while device.now + 1.0 / FPS <= done:
            while queue and queue[0][0] <= device.now + 1.0 / FPS:
                device.fire(queue.pop(0)[1])
            frame = device.step()
            if device.now < stop:
                lit = max(lit, frame.max())
        assert not queue
        assert lit > 0.0, surface
        assert frame.max() == 0.0, surface


def test_at_140_a_silent_last_slot_still_owes_each_pulse_once_on_its_beat():
    """Three rounds of four taps climb to 140 BPM; round 3's fourth slot is
    silent, so it closes after the walk has passed the ending's downbeat.
    Each g3 pulse fires exactly once on each device, at its own beat."""
    bit = started(horizon=HORIZON)
    cues = []
    for r in range(3):
        cues += play_round(bit, r, ["tap"] * 4)
    cues += play_round(bit, 3, ["tap", "tap", "tap", None])
    assert bit._bpms[3] == 140
    cues += run_until(bit, time_of(bit, round_start(4)) + 0.1)
    assert bit._endings[3] == "g3"
    for n in range(1, 5):
        beat = time_of(bit, pulse_beat(3, n))
        assert _times(cues, f"end_g3_p{n}_dt") == pytest.approx([beat])
        assert _times(cues, f"end_g3_p{n}_pl") == pytest.approx([beat])
