"""tests/test_metronome_grid.py: MetronomeBit 2.0.0's beat grid, phases,
tempo ladder and music (Task 5 of the Metronome plan)."""

from collections import Counter

import pytest

from bits.metronome.lights import GAIN_CC
from control.bit import MEAN_TAP_DELAY_S
from control.cues import FireFunction, LightCue, MusicCue, MusicPurge, PixelFlashCue, SolidCue
from tests.metronome_helpers import (
    BEAT0,
    DEVTOWER,
    PLAYER,
    TICK,
    fired,
    joined,
    press_start,
    started,
    tick,
)

BEAT_S = 0.75                   # one beat at 80 BPM


def _joined():
    return joined()


def _started():
    return started()


def _start(bit):
    return press_start(bit)


def _run(bit, beats, start_beat=0):
    """Tick `bit` for `beats` beats; its fires as (name, dev, at)."""
    return fired(tick(bit, beats, start_beat))


def _run_cues(bit, beats, start_beat=0):
    return tick(bit, beats, start_beat)


def _times(fires, name):
    return [at for n, _, at in fires if n == name]


def _enabled_at(cues, track):
    """The grid beats (at 80 BPM) at which `track` came in: Sequencer.enable
    opens with the track's CC 7."""
    return [(c.when - BEAT0) / BEAT_S for c in cues
            if isinstance(c, MusicCue) and c.tag == track
            and c.status & 0xF0 == 0xB0 and c.data1 == 7]


# -- the brief's tests -------------------------------------------------------

def test_start_twice_is_refused():
    bit = _joined(); assert _start(bit) != "already started"
    assert bit.actions()["start"][1](11.0) == "already started"


def test_count_in_then_presentation_then_answer_fire_on_the_grid():
    fired = _run(_started(), beats=12)             # [(name, dev, at)]
    t0, b = 10.5, 0.75
    assert _times(fired, "barpulse_dt")[:4] == pytest.approx([t0 + i * b for i in range(4)])
    assert _times(fired, "beat_dt") == pytest.approx([t0 + i * b for i in range(4, 8)])
    assert _times(fired, "barpulse_dt")[4:8] == pytest.approx([t0 + i * b for i in range(8, 12)])


def test_phase_at():
    bit = _started()
    assert bit.phase_at(2.0) == ("countin", 0)
    assert bit.phase_at(4.0) == ("presentation", 0) and bit.phase_at(8.0) == ("answer", 0)
    assert bit.phase_at(12.0) == ("ending", 0) and bit.phase_at(20.0) == ("presentation", 1)
    assert bit.phase_at(4 + 16 * 8) == ("done", 7)


def test_drums_go_half_time_for_the_ending_and_back():
    cues = _run_cues(_started(), beats=22)
    assert _enabled_at(cues, "drums_half") == pytest.approx([12.0])   # in beats
    assert _enabled_at(cues, "drums") == pytest.approx([0.0, 20.0])


def test_tempo_changes_only_on_the_next_rounds_downbeat():
    bit = _started(); _run(bit, beats=10)
    bit._close_round(0, [(True, "tap")] * 4)
    _run(bit, beats=14, start_beat=10)
    assert bit.status()["bpm"] == 100
    seq = bit._seq
    assert seq.time_at(20.0) - seq.time_at(19.0) == pytest.approx(0.75)
    assert seq.time_at(21.0) - seq.time_at(20.0) == pytest.approx(0.60)


def test_eight_rounds_then_done_and_music_off():
    bit = _started(); cues = _run_cues(bit, beats=4 + 16 * 8 + 5)
    assert bit.update(0.0) is True
    assert not any(bit._seq.is_on(n) for n in ("drums", "drums_half", "bass"))
    assert len(bit.result()["rounds"]) == 8


def test_a_stalled_tick_emits_every_beat_once():
    bit = _started()
    fired = bit.fires(10.5 + 33 * 0.75)            # one call, 33 beats late
    names = [f.name for f in fired if isinstance(f, FireFunction)]
    assert names.count("beat_dt") == 8             # rounds 0 and 1
    assert names.count("resp_clear_dt") == 2


def test_the_beat_flash_is_held_back_by_the_calibrated_delay():
    bit = _joined(); bit.carried[MEAN_TAP_DELAY_S] = 0.120; _start(bit)
    assert _times(_run(bit, beats=6), "beat_dt")[0] == pytest.approx(10.5 + 4 * 0.75 + 0.120)


# -- exactly once, stalls and repeats ---------------------------------------

def _grid_fires(cues):
    return [(n, d, round(at, 6)) for n, d, at in fired(cues)]


def test_every_beat_fires_once_under_normal_ticking():
    bit = _started()
    fires = _grid_fires(_run_cues(bit, beats=4 + 16 * 8 + 5))
    assert all(n == 1 for n in Counter(fires).values())
    names = Counter(n for n, _, _ in fires)
    assert names["beat_dt"] == 4 * 8
    assert names["barpulse_dt"] == 4 + 4 * 8
    assert names["resp_clear_dt"] == 8
    # Every round ends with end_stop on both seated devices (Task 7); every
    # other light goes to the Dev Tower.
    assert names["end_stop_dt"] == names["end_stop_pl"] == 8
    assert {d for n, d, _ in fires if n != "end_stop_pl"} == {DEVTOWER}


def test_fires_twice_with_the_same_at_adds_nothing():
    bit = _started()
    at = BEAT0 + 5 * BEAT_S
    first = bit.fires(at)
    assert first and bit.fires(at) == []


def test_a_stall_over_rounds_matches_normal_ticking():
    """One call spanning three rounds gives the same fires, tempo changes and
    track switches, in grid order, as ticking every 1/44 s does."""
    ticked = _started()
    ticked_cues = tick(ticked, beats=50)
    stalled = _started()
    stalled_cues = stalled.fires(ticked._seq.time_at(50) + TICK / 2)

    def lights(cues):
        return [(n, d, round(at, 6)) for n, d, at in fired(cues)]

    def switches(cues):
        return [(type(c).__name__, c.tag, round(getattr(c, "when", 0.0), 6))
                for c in cues if isinstance(c, MusicPurge)
                or (isinstance(c, MusicCue) and c.status & 0xF0 == 0xB0
                    and c.data1 == 7)]

    def notes(cues):
        return sorted((c.tag, round(c.when, 6), c.status, c.data1)
                      for c in cues if isinstance(c, MusicCue)
                      and c.status & 0xF0 in (0x80, 0x90))

    assert lights(stalled_cues) == lights(ticked_cues)
    at_ = [at for _, _, at in lights(stalled_cues)]
    assert at_ == sorted(at_)
    assert switches(stalled_cues) == switches(ticked_cues)
    assert notes(stalled_cues) == notes(ticked_cues)
    assert stalled._seq._segments == ticked._seq._segments
    assert [s[0] for s in stalled._seq._segments] == [0.0, 20.0, 36.0]


def test_a_stall_with_a_raised_tempo_keeps_the_new_rounds_on_their_grid():
    bit = _started()
    _run(bit, beats=10)
    bit._close_round(0, [(True, "swing")] * 4)       # 80 -> 100 at beat 20
    late = bit._seq.time_at(20) + 4 * 0.6            # beat 24 at 100 BPM
    names = [(f.name, round(f.at, 6)) for f in bit.fires(late)
             if isinstance(f, FireFunction)]
    beats = [at for n, at in names if n == "beat_dt"]
    t20 = bit._seq.time_at(20)
    assert beats == pytest.approx([t20 + i * 0.6 for i in range(4)])


def test_nothing_before_start():
    bit = _joined()
    assert bit.fires(12.0) == []
    assert bit.phase_at(0.0) == ("idle", 0)
    assert bit.update(0.0) is False


# -- tempo ladder ------------------------------------------------------------

def test_a_run_with_no_player_stays_at_80():
    bit = _started()
    _run_cues(bit, beats=4 + 16 * 8 + 5)
    result = bit.result()
    assert [r["bpm"] for r in result["rounds"]] == [80] * 8
    assert all(r["hits"] == 0 for r in result["rounds"])
    assert result["rounds"][0]["gestures"] == [None] * 4
    assert result["final_bpm"] == 80
    assert [s[2] for s in bit._seq._segments] == [80] * 8


def test_the_ladder_climbs_by_twenty_and_caps_at_140():
    bit = _started()
    beat = 0
    for r in range(5):
        _run(bit, beats=10 + 16 * r - beat, start_beat=beat)
        beat = 10 + 16 * r
        bit._close_round(r, [(True, "tap")] * 4)
    _run(bit, beats=4 + 16 * 8 + 5 - beat, start_beat=beat)
    rounds = bit.result()["rounds"]
    assert [r["bpm"] for r in rounds] == [80, 100, 120, 140, 140, 140, 120, 100]
    assert rounds[0] == {"hits": 4, "gestures": ["tap"] * 4, "bpm": 80}
    assert bit.result()["final_bpm"] == 100           # the last round played


def test_close_round_records_the_ending():
    bit = _started()
    bit._close_round(0, [(True, "tap"), (True, "swing"), (True, "tap"),
                         (False, None)])
    assert bit._endings[0] == "g3"
    bit._close_round(0, [(True, "tap")] * 4)        # a second close is ignored
    assert bit._endings[0] == "g3"
    assert len(bit.result()["rounds"]) == 1


# -- phases, status ----------------------------------------------------------

def test_phase_at_covers_every_beat_of_a_round():
    bit = _started()
    for r in range(8):
        start = 4 + 16 * r
        for off in range(16):
            phase = ("presentation" if off < 4 else "answer" if off < 8
                     else "ending")
            assert bit.phase_at(start + off + 0.5) == (phase, r)
    assert bit.phase_at(-0.2) == ("countin", 0)


def test_status_before_and_after_start():
    bit = _joined()
    s = bit.status()
    assert set(s) == {"state", "round", "phase", "bpm", "verdicts", "tilt",
                      "level", "errors_ms"}
    assert s["phase"] == "idle" and s["bpm"] == 80 and s["round"] == 1
    _start(bit)
    _run(bit, beats=21)
    s = bit.status()
    assert s["phase"] == "presentation" and s["round"] == 2
    assert s["verdicts"] == ["-"] * 4
    assert s["tilt"] == 0 and s["level"] == 1.0 and s["errors_ms"] == []


# -- lights ------------------------------------------------------------------

def test_with_no_dev_tower_the_beat_shows_on_the_player():
    bit = started(devtower=False)
    fires = _run(bit, beats=12)
    # The silent answer slots show as miss_pl, with no Tower to show them.
    assert {(n, d) for n, d, _ in fires} == {("pulse_pl", PLAYER),
                                              ("beat_pl", PLAYER),
                                              ("miss_pl", PLAYER)}
    assert _times(fires, "beat_pl") == pytest.approx(
        [BEAT0 + i * BEAT_S for i in range(4, 8)])
    assert len(_times(fires, "pulse_pl")) == 8


def test_no_bare_light_cue_ever():
    cues = _run_cues(_started(), beats=40)
    assert not [c for c in cues
                if isinstance(c, (LightCue, PixelFlashCue, SolidCue, tuple))
                and not (isinstance(c, LightCue) and c.data1 == GAIN_CC)]


def test_beat_pl_is_a_full_pulse_on_the_player():
    fn = joined().function_table.functions["beat_pl"]
    pulse = joined().function_table.functions["pulse_pl"]
    assert [s.cue[2] for s in fn.script] == [s.cue[2] for s in pulse.script]
    assert [s.cue[3] for s in fn.script] == [127]


def test_music_is_three_tracks_on_the_rooms_parts():
    bit = _started()
    cues = _run_cues(bit, beats=4)
    parts = {c.tag: c.status & 0x0F for c in cues
             if isinstance(c, MusicCue) and c.tag}
    assert parts == {"drums": 0, "bass": 1}
    kicks = [round((c.when - BEAT0) / BEAT_S, 6) for c in cues
             if isinstance(c, MusicCue) and c.tag == "drums"
             and c.status & 0xF0 == 0x90 and c.data2 > 0]
    assert kicks == [0.0, 1.0, 2.0, 3.0, 4.0]


def test_a_whole_game_purges_nothing_and_every_kick_before_a_switch_plays():
    """The track switches are on the grid, where the walk has advanced the
    track exactly, so no MusicPurge goes out: a purge is applied on arrival,
    a look-ahead and a horizon before the beat, and would eat the drums
    still queued for that gap."""
    bit = _started()
    cues = _run_cues(bit, beats=4 + 16 * 8 + 5)
    assert not [c for c in cues if isinstance(c, MusicPurge)]
    kicks = [round((c.when - BEAT0) / BEAT_S, 6) for c in cues
             if isinstance(c, MusicCue) and c.tag == "drums"
             and c.status & 0xF0 == 0x90 and c.data2 > 0
             and c.when < BEAT0 + 20 * BEAT_S]
    # Round 0 at 80 BPM: every beat of the count-in, presentation and answer
    # up to the switch to half time at beat 12.
    assert kicks == [float(b) for b in range(12)]
    # And each switch still releases what the track struck, on its beat.
    offs = [round((c.when - BEAT0) / BEAT_S, 6) for c in cues
            if isinstance(c, MusicCue) and c.tag == "drums"
            and c.status & 0xF0 == 0x80 and c.when < BEAT0 + 20 * BEAT_S]
    assert 12.0 in offs
