"""tests/test_metronome_live_frames.py: MetronomeBit 2.0.0 with no Dev Tower,
with a Dev Tower that joins late or replaces the seat, and rendered the way a
live run renders it (Task 9 of the Metronome plan).

The first tests drive the Bit directly, as the other Metronome tests do. The
live ones assert on the bytes the Dev Tower displays: a real GameServer, a
real DeviceLinkAgent and real luxaeterna LightSessions, ticked at 44 Hz on a
hand-advanced clock (tests/test_minigame_bit_live_frames.py's rig). The Dev
Tower is devtower1 carrying the devtower instrument: a 196 px frame, the
100-pixel bar (0..99) then four 24-pixel responders (100..195), as
DEVTOWER_ZONES declares them.
"""

import math
from pathlib import Path

import pytest

from bits.metronome.lights import DEVTOWER_ZONES
from bits.metronome.metronome_bit import (
    ENDING_OFF,
    MetronomeBit,
    beat_light,
    round_start,
)
from bits.metronome.rounds import tilt_level
from control.cues import LightCue, MusicCue
from tests.metronome_helpers import (
    DEVTOWER,
    PLAYER,
    build,
    fired,
    gains,
    press_start,
    tick,
    tilt,
    time_of,
)

ROOT = Path(__file__).resolve().parents[1]


def _bit():
    """A MetronomeBit built from the registry, nobody seated, horizon 0."""
    bit = build()
    bit.cue_horizon = 0.0
    return bit


def _start(bit):
    out = press_start(bit)
    assert isinstance(out, list), out
    return out


def _run(bit, beats, start_beat=0):
    """Tick `bit` for `beats` beats from `start_beat`; its fires as (name,
    dev, at)."""
    return fired(tick(bit, beats, start_beat))


def _count(fires, name):
    return sum(1 for n, _, _ in fires if n == name)


def _tower_gains(cues, dev=DEVTOWER):
    return [g for g in gains(cues) if g[0] == dev]


# -- with no Dev Tower, and a Dev Tower that joins late ------------------------

def test_with_no_tower_the_shroom_carries_the_pulse_and_nothing_fires_at_a_tower():
    bit = _bit(); bit.on_join("ie1", "player"); _start(bit)
    fired_ = _run(bit, beats=12)
    assert not [f for f in fired_ if f[0].endswith("_dt")]
    assert _count(fired_, "pulse_pl") == 8 and _count(fired_, "beat_pl") == 4


def test_with_no_tower_a_whole_game_reaches_the_player_only():
    bit = _bit(); bit.on_join("ie1", "player"); _start(bit)
    cues = tick(bit, beats=round_start(8) + 8)
    assert not [f for f in fired(cues) if f[0].endswith("_dt")]
    assert {f[1] for f in fired(cues)} == {PLAYER}
    assert {c.dev for c in cues if isinstance(c, LightCue)} == {PLAYER}


def test_with_a_tower_seated_the_player_gets_no_stand_in_pulse():
    bit = _bit()
    bit.on_join("ie1", "player"); bit.on_join("devtower1", "devtower")
    _start(bit)
    fires = _run(bit, beats=12)
    assert _count(fires, "pulse_pl") == 0 and _count(fires, "beat_pl") == 0
    assert _count(fires, "barpulse_dt") == 8 and _count(fires, "beat_dt") == 4


def test_a_tower_joining_mid_game_is_lit_from_the_next_beat():
    # Ticking to beat 4 walks beat 4 only (the look-ahead is 0.25 s, a third of
    # a beat), so beat 5 is the next beat: 5, 6 and 7 are the presentation's.
    bit = _bit(); bit.on_join("ie1", "player"); _start(bit); _run(bit, beats=4)
    bit.on_join("devtower1", "devtower")
    fires = _run(bit, beats=3, start_beat=5)
    assert _count(fires, "beat_dt") == 3
    # The beats it now lights are not also stood in for on the shroom.
    assert _count(fires, "beat_pl") == 0 and _count(fires, "pulse_pl") == 0


def test_a_late_tower_gets_the_tilt_level_with_its_first_beat():
    bit = _bit(); bit.on_join("ie1", "player"); _start(bit)
    _run(bit, beats=5)                          # into round 0's presentation
    assert gains(tilt(bit, 40))                 # sent to the player only
    level = round(tilt_level(40) * 127)
    first = time_of(bit, bit._next_beat)
    bit.on_join("devtower1", "devtower")
    cues = tick(bit, beats=1, start_beat=5)
    # Once, with the first beat it is fired: no repeat on the beats after.
    assert _tower_gains(cues) == [pytest.approx((DEVTOWER, level, first))]
    assert [f for f in fired(cues) if f[1] == DEVTOWER][0][2] == \
        pytest.approx(first)


def test_a_tower_joining_in_an_ending_gets_full_gain():
    bit = _bit(); bit.on_join("ie1", "player"); _start(bit)
    ending = round_start(0) + ENDING_OFF
    _run(bit, beats=ending + 1)                 # the walk sent the ending
    assert not gains(tilt(bit, 0))              # remembered, nothing sent
    first = time_of(bit, bit._next_beat)
    bit.on_join("devtower1", "devtower")
    cues = tick(bit, beats=1, start_beat=ending + 1)
    assert _tower_gains(cues) == [pytest.approx((DEVTOWER, 127, first))]
    # And at the next round it is restored with the player.
    later = tick(bit, beats=round_start(1) - ending, start_beat=ending + 2)
    assert [v for _, v, _ in _tower_gains(later)] == [round(tilt_level(0) * 127)]


def test_a_tower_joining_before_any_gain_was_sent_gets_none():
    bit = _bit(); bit.on_join("ie1", "player"); _start(bit)
    _run(bit, beats=2)
    bit.on_join("devtower1", "devtower")
    assert not _tower_gains(tick(bit, beats=2, start_beat=2))


def test_a_tower_seated_from_the_start_gets_no_extra_gain():
    bit = _bit()
    bit.on_join("ie1", "player"); bit.on_join("devtower1", "devtower")
    _start(bit)
    cues = tick(bit, beats=round_start(1) + 1)
    # Only the walk's own: 127 at the ending, the level at round 1.
    assert [v for _, v, _ in _tower_gains(cues)] == [127, 127]


def test_a_replacement_tower_takes_every_fire_and_the_gain():
    bit = _bit()
    bit.on_join("ie1", "player"); bit.on_join("devtower1", "devtower")
    _start(bit)
    _run(bit, beats=5)
    tilt(bit, 30)
    bit.on_join("devtower2", "devtower")
    cues = tick(bit, beats=round_start(1) + 2 - 5, start_beat=5)
    assert bit.devtower == "devtower2"
    # The old device simply stops receiving anything.
    assert not [c for c in cues if getattr(c, "dev", None) == DEVTOWER]
    # Beats 6 and 7 (beat 5 was walked before the swap) and round 1's
    # 20 to 22.
    assert _count([f for f in fired(cues) if f[1] == "devtower2"],
                  "beat_dt") == 5
    assert _tower_gains(cues, "devtower2")[0][1] == round(tilt_level(30) * 127)


def _player_gains(cues, dev):
    return [g for g in gains(cues) if g[0] == dev]


def test_a_replacement_player_gets_the_gain_in_force_once():
    bit = _bit()
    bit.on_join("ie1", "player"); bit.on_join("devtower1", "devtower")
    _start(bit)
    _run(bit, beats=5)                          # into round 0's presentation
    assert gains(tilt(bit, 30))
    level = round(tilt_level(30) * 127)
    first = time_of(bit, bit._next_beat)
    bit.on_join("ie2", "player")
    cues = tick(bit, beats=1, start_beat=5)
    assert _player_gains(cues, "ie2") == [pytest.approx(("ie2", level, first))]
    assert not _player_gains(cues, "ie1") and not _tower_gains(cues)
    # Once: the beats after it send ie2 nothing until the walk's own 127
    # at the ending.
    later = tick(bit, beats=round_start(0) + ENDING_OFF - 6, start_beat=6)
    assert [v for _, v, _ in _player_gains(later, "ie2")] == [127]


def test_a_rejoining_player_gets_the_gain_in_force_once():
    bit = _bit(); bit.on_join("ie1", "player"); _start(bit)
    _run(bit, beats=5)
    tilt(bit, 50)
    bit.on_join("ie1", "solo")                  # gone
    bit.on_join("ie1", "player")                # and back
    first = time_of(bit, bit._next_beat)
    cues = tick(bit, beats=1, start_beat=5)
    assert _player_gains(cues, PLAYER) == [
        pytest.approx((PLAYER, round(tilt_level(50) * 127), first))]


def test_a_player_seated_before_any_gain_is_owed_none():
    bit = _bit(); _start(bit)
    _run(bit, beats=2)
    bit.on_join("ie1", "player")
    assert not gains(tick(bit, beats=2, start_beat=2))


def _late_join_cues(stall: bool):
    """The player alone, a tilt, then devtower1 joining in the presentation;
    from the join on, ticked at 44 Hz or in one stalled call."""
    bit = _bit(); bit.on_join("ie1", "player"); _start(bit)
    _run(bit, beats=5)
    tilt(bit, 50)
    bit.on_join("devtower1", "devtower")
    end = round_start(1) + 2
    if stall:
        return bit.fires(time_of(bit, end))
    return tick(bit, beats=end - 5, start_beat=5)


def _lights(cues):
    """Every non-music cue as (kind, name, dev, data1, data2, moment)."""
    return [(type(c).__name__, getattr(c, "name", None),
             getattr(c, "dev", None), getattr(c, "data1", None),
             getattr(c, "data2", None),
             round(getattr(c, "at", None) or getattr(c, "when", 0.0), 6))
            for c in cues if not isinstance(c, MusicCue)]


def test_a_stall_after_a_late_join_gives_the_same_cues_as_ticking():
    assert _lights(_late_join_cues(stall=True)) == \
        _lights(_late_join_cues(stall=False))


# -- live frames ---------------------------------------------------------------

HORIZON = 0.060
TICK = 1.0 / 44.0
# (client, dev, the instrument its hello declares carrying)
DEVICES = (("c1", "devtower1", "devtower"), ("c2", "ie1", "testshroom"))
BAR = range(0, 100)
RESPONDER1 = range(100, 124)
_FULL = 255


class _Levels(list):
    def min(self):
        return min(self)

    def max(self):
        return max(self)


def _pixels(frame, px):
    return [tuple(frame[3 * p:3 * p + 3]) for p in px]


def _white(frame, px):
    """Each pixel's white level: its least channel (the bar's W is folded
    into R, G and B alike)."""
    return _Levels(min(p) for p in _pixels(frame, px))


def _lit(frame, px):
    """How many of the pixels are lit at all."""
    return sum(1 for p in _pixels(frame, px) if max(p) > 0)


def _is_green(frame, px):
    """Every pixel lit, green its strongest channel by a clear margin."""
    return all(p[1] > 2 * max(p[0], p[2]) for p in _pixels(frame, px))


def _is_red(frame, px):
    return all(p[0] > 2 * max(p[1], p[2]) for p in _pixels(frame, px))


class _Rig:
    """A running MetronomeBit: devtower1 holding the devtower role, ie1 the
    player, on one hand-advanced clock."""

    def __init__(self):
        pytest.importorskip("luxaeterna")
        from control.catalog import load_catalog
        from control.engine import GameServer
        from devicelink.agent import DeviceLinkAgent
        from tests.test_devicelink_agent import FakeServer, _Clock

        self.clk = _Clock(100.0)
        catalog = load_catalog(ROOT / "instruments")
        carried = {name: catalog.get("published", name).instrument
                   for name in ("devtower", "testshroom")}
        self.gs = GameServer({"MetronomeBit": MetronomeBit},
                             cue_horizon=HORIZON, clock=self.clk,
                             carried_instruments=carried)
        self.server = FakeServer()
        self.agent = DeviceLinkAgent(self.gs, self.server, clock=self.clk,
                                     horizon=HORIZON)
        self.gs.load_bit("MetronomeBit")
        for client, dev, instrument in DEVICES:
            self._hello(client, dev, instrument)
        self.gs.run()
        self.agent.poll()
        assert (self.bit.player, self.bit.devtower) == ("ie1", "devtower1")
        self._seen = 0
        self._last_hello = self.clk()
        self.frames = []           # [(display time, frame)] for devtower1

    def _hello(self, client, dev, instrument):
        self.server.arrive(client)
        self.server.deliver(client, "/game/hello", "ssss",
                            [dev, "sim", "1", instrument])
        self.agent.poll()

    @property
    def bit(self):
        return self.gs.bit

    def _step(self):
        from devicelink.contract import HELLO_INTERVAL_S
        self.clk.advance(TICK)
        if self.clk() - self._last_hello >= HELLO_INTERVAL_S:
            # Real devices' heartbeats; without them Control reaps the
            # silent devices after 15 s.
            for client, dev, instrument in DEVICES:
                self.server.deliver(client, "/game/hello", "ssss",
                                    [dev, "sim", "1", instrument])
            self._last_hello = self.clk()
        self.agent.poll()
        self.gs.tick(TICK)
        for _dev, msg in self.server.sent[self._seen:]:
            if msg["address"] == "/devtower1/leds":
                self.frames.append((msg["timestamp"], bytes(msg["args"][0])))
        self._seen = len(self.server.sent)

    def run(self, seconds):
        for _ in range(int(round(seconds / TICK))):
            self._step()

    def run_until(self, t):
        while self.clk() < t:
            self._step()

    def start(self):
        """Clear the ~1.5 s role signature, then press Start."""
        self.run(3.0)
        assert self.gs.run_action("start") is None

    def beat(self, b):
        """Grid beat b's time: on this clock, the moment its light shows
        (no light delay is calibrated here)."""
        return self.bit._seq.time_at(b)

    def tap(self, t):
        """ie1 taps, sensed at clock time `t` (the rig runs up to it)."""
        self.run_until(t)
        self.server.deliver("c2", "/game/tap", "sft", ["ie1", 0.0, t])

    def tower_frame_at(self, t):
        """The Dev Tower frame showing at clock time `t`: the last one sent
        whose display time is at or before it."""
        self.run_until(t)
        shown = [f for when, f in self.frames if when <= t]
        assert shown, f"no Dev Tower frame shows by {t}"
        return shown[-1]

    def run_rounds(self, n):
        """Run through the count-in and rounds 0 to n - 1."""
        self.run_until(self.beat(round_start(n)))

    def lateness_ms(self):
        """p50 and p95, in ms, of the Dev Tower's beat-light lateness: for
        each beat light the walk has emitted and the clock has passed (the
        presentation's white flash, the count-in's and answer's dim bar
        pulse), the display time of the first frame at or after the light's
        moment (its beat plus the light delay) in which the bar is brighter
        than in the frame before, minus that moment. A beat whose rise never
        showed would leave a gap the caller sees as a missing sample."""
        delay = self.bit._light_delay()
        out, beats = [], 0
        for b in range(self.bit._next_beat):
            due = self.beat(b) + delay
            if beat_light(b) is None or due > self.clk():
                continue
            beats += 1
            prev = None
            for when, frame in self.frames:
                level = _white(frame, BAR).max()
                if when >= due and prev is not None and level > prev:
                    out.append((when - due) * 1000.0)
                    break
                prev = level
        assert beats and len(out) == beats, (beats, len(out))
        out.sort()
        return (out[len(out) // 2],
                out[min(len(out) - 1, math.ceil(0.95 * len(out)) - 1)])


def test_the_rig_uses_the_declared_dev_tower_zones():
    assert DEVTOWER_ZONES == (("bar", 0, 100), ("resp1", 100, 24),
                              ("resp2", 124, 24), ("resp3", 148, 24),
                              ("resp4", 172, 24))


def test_live_presentation_beat_is_white_on_the_whole_tower():
    rig = _Rig(); rig.start(); frame = rig.tower_frame_at(rig.beat(4) + 0.02)
    assert _white(frame, range(0, 196)).min() > 0        # bar and responders


def test_live_answer_pulse_is_dim_and_on_the_bar_only():
    rig = _Rig(); rig.start(); frame = rig.tower_frame_at(rig.beat(8) + 0.02)
    assert 0 < _white(frame, range(0, 100)).max() < _FULL * 0.4
    assert _lit(frame, range(100, 196)) == 0


def test_live_hit_latches_the_responder_green_until_the_ending():
    rig = _Rig(); rig.start(); rig.tap(rig.beat(8) + 0.050)
    # Before the next slot's silent miss closes, only responder 1 is lit.
    early = rig.tower_frame_at(rig.beat(9) + 0.1)
    assert _is_green(early, RESPONDER1) and _lit(early, range(124, 196)) == 0
    # Still held at the last answer beat; responders 2 to 4 now hold the
    # red of their silent misses, each closed half a beat after its beat.
    held = rig.tower_frame_at(rig.beat(11))
    assert _is_green(held, RESPONDER1) and _is_red(held, range(124, 196))
    # The ending's first beat releases every verdict latch.
    ended = rig.tower_frame_at(rig.beat(12) + 0.5)
    assert not _is_green(ended, RESPONDER1)
    assert _lit(ended, range(100, 196)) == 0


def test_live_a_flash_is_dark_within_its_decay():
    rig = _Rig(); rig.start()
    # Lit first, in the same rig, so the dark frame is the flash's decay.
    assert _lit(rig.tower_frame_at(rig.beat(4) + 0.02), range(0, 100)) == 100
    assert _lit(rig.tower_frame_at(rig.beat(4) + 0.15 + 2 / 44), range(0, 100)) == 0


def test_live_frame_lateness_is_recorded():
    rig = _Rig(); rig.start(); rig.run_rounds(2)
    p50, p95 = rig.lateness_ms()
    print(f"METRONOME_FRAME_LATENESS_MS p50={p50:.1f} p95={p95:.1f}")
    assert math.isfinite(p50) and math.isfinite(p95)
    assert 0 <= p50 <= p95


def test_live_every_function_fires_by_hand_at_a_device_and_none_without():
    """Spec section 5: the operator fires each Function from the Console,
    picking the device. Through GameServer.fire_function as the Console
    does: every name fires (None) at its device, `_dt` at devtower1, `_pl`
    at ie1, a gain_ level at both; with no device each is refused."""
    from control.functions import FIRED_BY_ADMIN_MANUAL
    rig = _Rig()
    names = sorted(rig.bit.function_table.functions)
    assert {"gain_20", "gain_60", "gain_100"} <= set(names)
    for name in names:
        if name.endswith("_dt"):
            devs = ("devtower1",)
        elif name.endswith("_pl"):
            devs = ("ie1",)
        else:
            devs = ("devtower1", "ie1")
        for dev in devs:
            assert rig.gs.fire_function(name, fired_by=FIRED_BY_ADMIN_MANUAL,
                                        dev=dev) is None, (name, dev)
        refusal = rig.gs.fire_function(name, fired_by=FIRED_BY_ADMIN_MANUAL)
        assert isinstance(refusal, str) and "no device" in refusal, name


def test_live_an_unsynced_tap_is_judged_on_controls_clock():
    """An o2lite device sends -1 until its clock syncs: Control judges the
    tap at its own clock instead, and nothing raises."""
    rig = _Rig(); rig.start()
    t = rig.beat(8) + 0.050                     # dead on the judged beat
    rig.run_until(t)
    rig.server.deliver("c2", "/game/tap", "sft", ["ie1", 0.0, -1.0])
    rig.run(0.2)
    status = rig.bit.status()
    assert status["verdicts"][0] == "hit"
    # Judged when Control handled it, within a tick of `t`, not at -1.
    assert len(status["errors_ms"]) == 1
    assert 0.0 <= status["errors_ms"][0] <= 1000.0 * TICK
