"""MetronomeBit 2.0.0: a single-player, unscored test Bit for Lux Aeterna's
effect presets.

One Tuneshroom player (an ie<N> device, the `player` role) and one Dev Tower
(a devtower<N> device, the `devtower` role), both unscored JAM roles of
capacity 1, sorted by dev id in admits() as BeatsBit does; anything else
falls through to its own solo role. The role is `devtower`, not `tower`,
because the MIDITEST Room's fixture is already called `tower`. The game
plays with no Dev Tower: every _dt fire is skipped and the shroom stands in
for the grid lights (pulse_pl, beat_pl). Either device may join at any
time, or replace the one seated; its next beat's fires reach it, and a
device seated once a gain has gone out is sent the gain in force with that
beat, once.

Every light is a Lux Aeterna preset instance (lights.py's PLAYER_LIGHT and
DEVTOWER_LIGHT) driven through a declared Function (lights.function_table).
The music plays from the MIDITEST Room's flsyn: three parts, the General
MIDI drum kit, synth bass 1 and a saw lead, each with a cc 7 volume lane.

The beat grid. Start puts grid beat 0 half a second ahead. Beats 0 to 3
are a count-in measure; round r (0 to 7) is beats 4 + 16r to 19 + 16r:
presentation (+0..+3, the whole Tower flashes white), answer (+4..+7, the
dim bar pulse), ending (+8..+15, half-time drums). A round's tempo comes from
the round before it (rounds.next_bpm) and takes effect on its first
downbeat. fires(at) walks the grid one whole beat at a time, in order, as
far as the Sequencer's look-ahead reaches: for each beat it first advances
the music to exactly that beat, then does that beat's work (a round close
still owed, the tempo change, the track switches, the beat's light). So a
stalled tick, however late, emits every beat once and in grid order, and
set_bpm never lands behind a track's cursor. The track switches are on the
grid, where the walk has advanced the track exactly, so they purge nothing
(Sequencer.disable(purge=False)): a purge would drop the drums still queued
for the look-ahead before the switch. Every light is stamped with its own
beat's time plus the calibrated light delay.

Judging. The seated player's tap, swing or squeeze is judged at its own
moment, `at - cue_horizon` (Control has already put the device's sensed_at
stamp, or its own clock for an unsynced -1 stamp, into `at`), against the
open round's four answer beats with control.beat_judge: slot k is half a
beat either side of answer beat k's delayed time. The first gesture in a
slot is its verdict, a hit or a miss, lit at the handler's `at`; anything
else (another slot's second gesture, outside the four slots, before Start,
after the end) plays the shroom's idle effect. A slot nobody answered is
closed as a miss by the walk once its slot_close time is a horizon behind
`at`, stamped at that time; with no Dev Tower seated it shows as the
shroom's dim red miss_pl, as a judged miss does. The walk takes slot closes and grid beats in
the order a 44 Hz tick would, so a stall gives the same cues. A round closes
once all four slots have a verdict, long before its next downbeat; that
downbeat closes any slot still open anyway, so set_bpm always has a tempo.

Endings. A closed round's ending (rounds.ending_for: a gesture reward, a
generic level g4 to g1, or None for no hits) plays four pulses on the
ending's half notes, ending beats 0, 2, 4 and 6, each pulse n the
end_<key>_p<n>_dt and _pl Functions; the next round's downbeat (for round
8, END_BEAT, one measure before done) fires end_stop_dt and end_stop_pl to
put both devices back to rest. A _dt fire is skipped with no Dev Tower
seated, a _pl one with no player. Each is stamped with its own beat plus
the light delay. A pulse whose beat the walk emitted before the round
closed (a silent last slot closes just after the walk passes the ending's
downbeat) fires as the round closes, stamped with its own beat.

Tilt. The seated player's tilt angle (args[1], in degrees) maps through
rounds.tilt_level to a level from 0.2 (upright) to 1.0 (80 degrees and
past). In the count-in, presentation and answer phases (the phase of the
tilt's moment, `at - cue_horizon`, as for a gesture) the handler sends the
level to the GAIN_CC lane of the player and of the Dev Tower if seated, as
LightCues at `at` (or at the last gain cue's own time if that is later,
so a restore the walk stamped with the light delay never overrides it), and
to the music through Sequencer.set_master. This is where the Bit emits a
light cue itself: a gain is a continuous control, not an effect. The
gain_20, gain_60 and gain_100 Functions are for an operator only. A tilt
whose 7-bit gain equals the last one sent to the devices (by the handler or
the walk) sends nothing. In an ending a tilt sends nothing but is remembered: the
walk sends gain 127 and master 1.0 at each ending's first beat and, at the
next round's first beat, the level for the last angle received, each gain
stamped with the beat plus the light delay and each master with the beat,
so a stall gives the same cues as ticking. At the edges the walk's progress
counts as well as the moment: a tilt still in the answer once the walk has
sent the ending counts as the ending's, so it can never dim it; and a tilt
in an ending once the walk has sent the next round's restore is sent at
once, never stamped before that restore (the last round has none). Before
Start and after the last
ending (no music to scale) a tilt sets the light gain only; Start sets the
master to the level tilted before it, so the music comes in at it.
"""

from __future__ import annotations

import math
import re
from numbers import Real
from pathlib import Path

from control.beat_judge import beat_error, is_hit, slot_close, slot_index
from control.bit import MEAN_TAP_DELAY_S, Bit
from control.cues import ROOM, FireFunction, LightCue, MusicCue
from control.functions import FunctionTable
from control.midifile import read_midi_file
from control.roles import Role, RoleClass, RoleTable
from control.sequencer import Sequencer

from .lights import (CC, DEVTOWER_LIGHT, DEVTOWER_ZONES, GAIN_CC,
                     PLAYER_LIGHT, PULSES, function_table)
from .rounds import (BEATS_PER_MEASURE, ROUND_MEASURES, ROUNDS, START_BPM,
                     Verdict, ending_for, next_bpm, tilt_level)

PLAYER_NODE = "METRO_PLAYER_NODE"
DEVTOWER_NODE = "METRO_DEVTOWER_NODE"

# The devices that take part: ie1, ie2, ... and devtower1, devtower2, ...
PLAYER_DEV_RE = re.compile(r"ie\d+")
DEVTOWER_DEV_RE = re.compile(r"devtower\d+")

# The Room's flsyn parts, list index = part: General MIDI programs numbered
# from 0, or None for the drum kit, which takes no program.
DRUM_PART = 0
BASS_PART = 1
LEAD_PART = 2
PART_PROGRAMS = (None,          # the drum kit, for drums and drums_half
                 38,            # synth bass 1, for bass
                 81)            # lead 2 (sawtooth)

# The music: bit.toml's [assets] key and the part it plays on, each a loop.
TRACKS = (("drums", DRUM_PART), ("drums_half", DRUM_PART),
          ("bass", BASS_PART))
_ASSETS = Path(__file__).parent / "assets"  # a Bit built with no config

# -- the grid: pure arithmetic over grid beats --------------------------------

START_DELAY_S = 0.5     # Start puts grid beat 0 this far ahead
COUNTIN_BEATS = BEATS_PER_MEASURE
ROUND_BEATS = BEATS_PER_MEASURE * ROUND_MEASURES
ANSWER_OFF = BEATS_PER_MEASURE          # a round's answer measure, in beats
ENDING_OFF = 2 * BEATS_PER_MEASURE      # its ending
PULSE_BEATS = 2                         # an ending pulse on each half note
END_BEAT = COUNTIN_BEATS + ROUNDS * ROUND_BEATS     # round 8's ending is over
DONE_BEAT = END_BEAT + BEATS_PER_MEASURE            # update() returns True


def round_start(r: int) -> int:
    """Round r's first downbeat (r from 0)."""
    return COUNTIN_BEATS + r * ROUND_BEATS


def phase_of(beat: float) -> tuple[str, int]:
    """("countin" | "presentation" | "answer" | "ending" | "done", round)
    for a grid beat of a started game. Anything before the first round is
    the count-in; anything from END_BEAT on is done, in the last round."""
    if beat < COUNTIN_BEATS:
        return "countin", 0
    if beat >= END_BEAT:
        return "done", ROUNDS - 1
    r, off = divmod(beat - COUNTIN_BEATS, ROUND_BEATS)
    if off < ANSWER_OFF:
        return "presentation", int(r)
    if off < ENDING_OFF:
        return "answer", int(r)
    return "ending", int(r)


def ending_pulse(beat: int) -> tuple[int, int] | None:
    """(round, pulse n from 1) when whole grid beat `beat` is pulse n of a
    round's ending, else None."""
    phase, r = phase_of(beat)
    if phase != "ending":
        return None
    n, off = divmod(beat - round_start(r) - ENDING_OFF, PULSE_BEATS)
    return (r, n + 1) if off == 0 else None


def pulse_beat(r: int, n: int) -> int:
    """The grid beat of pulse n (from 1) of round r's ending."""
    return round_start(r) + ENDING_OFF + PULSE_BEATS * (n - 1)


def beat_light(beat: int) -> str | None:
    """The light on whole grid beat `beat`: "beat" (the white flash) in a
    presentation measure, "pulse" (the dim pulse) in the count-in and an
    answer measure, else None."""
    phase, _ = phase_of(beat)
    if phase == "presentation":
        return "beat"
    if phase in ("countin", "answer"):
        return "pulse"
    return None


GESTURES = ("tap", "swing", "squeeze")
SLOTS = BEATS_PER_MEASURE       # answer slots per round, one per answer beat
ERRORS_KEPT = 8                 # status()'s errors_ms, the latest signed errors
TILT_PHASES = ("countin", "presentation", "answer")     # tilt acts in these


# The Function each beat light fires: with a Dev Tower seated, then without.
_DT_LIGHT = {"beat": "beat_dt", "pulse": "barpulse_dt"}
_PL_LIGHT = {"beat": "beat_pl", "pulse": "pulse_pl"}


class MetronomeBit(Bit):
    version = "2.0.0"
    room_types = {"MIDITEST"}

    def __init__(self, config=None) -> None:
        super().__init__(config)
        self.player: str | None = None      # the seated ie<N>
        self.devtower: str | None = None    # the seated devtower<N>
        self._seq = Sequencer(START_BPM)
        for name, part in TRACKS:
            path = (_ASSETS / f"{name}.mid" if self.config is None
                    else self.config.asset_path(name))
            self._seq.add_track(name, read_midi_file(path), part=part,
                                loop=True)
        self._started = False
        self._done = False
        self._now = 0.0                 # the latest `at` fires() was given
        self._next_beat = 0             # the next whole grid beat to emit
        self._bpms: list[int] = [START_BPM]     # round r's tempo at index r
        self._rounds: list[dict] = []           # each closed round's result
        self._endings: list[str | None] = []    # each closed round's ending
        # Judging: round r's four answer slots at index r, each its Verdict
        # or None while open; and the latest signed timing errors in ms.
        self._slots: list[list[Verdict | None]] = [
            [None] * SLOTS for _ in range(ROUNDS)]
        self._errors_ms: list[float] = []
        # Tilt: the last usable angle received (0 before any) and its level
        # (1.0 before any), and the 7-bit gain last sent to the devices, by
        # the handler or the walk (None before any).
        self._tilt: float = 0
        self._level = 1.0
        self._sent_gain: int | None = None
        # The `when` of the latest gain cue sent (-inf before any): a
        # handler's gain is never stamped before it.
        self._gain_when = -math.inf
        # Devices seated after a gain went out have never had it: each is
        # owed the gain in force with its next beat (_beat).
        self._gain_owed: set[str] = set()

    # -- declarations -----------------------------------------------------

    @property
    def role_table(self) -> RoleTable:
        player = Role(name="player", role_class=RoleClass.JAM, capacity=1,
                      scored=False, uses=["tap", "swing", "squeeze", "tilt"],
                      breath=False, light_manifest=PLAYER_LIGHT)
        devtower = Role(name="devtower", role_class=RoleClass.JAM, capacity=1,
                        scored=False, breath=False, zones=DEVTOWER_ZONES,
                        light_manifest=DEVTOWER_LIGHT)
        return RoleTable(roles={"player": player, "devtower": devtower},
                         node_map={PLAYER_NODE: ["player"],
                                   DEVTOWER_NODE: ["devtower"]})

    def room_manifests(self) -> tuple[dict, dict]:
        volume = {"source": "cc:7", "dest": "cc:7"}
        ugen = {"instruments": [
            {"instrument": "flsyn", "drums": True, "lanes": [volume]}
            if program is None else
            {"instrument": "flsyn", "program": program, "lanes": [volume]}
            for program in PART_PROGRAMS
        ]}
        return {}, ugen

    @property
    def function_table(self) -> FunctionTable:
        return function_table()

    def admits(self, dev: str, role_name: str) -> bool:
        if role_name == "player":
            return PLAYER_DEV_RE.fullmatch(dev) is not None
        if role_name == "devtower":
            return DEVTOWER_DEV_RE.fullmatch(dev) is not None
        return True

    def on_join(self, dev: str, role_name: str) -> None:
        """Seat `dev` at any time. A device rejoining into another role
        gives up the seat it held; a later devtower takes the seat from the
        one before it, which simply gets no more fires; so does a later
        player. A device seated once a gain has gone out is owed it with its
        next beat."""
        if self.player == dev:
            self.player = None
        if self.devtower == dev:
            self.devtower = None
        self._gain_owed.discard(dev)
        if role_name == "player":
            self.player = dev
        elif role_name == "devtower":
            self.devtower = dev
        else:
            return
        if self._sent_gain is not None:
            self._gain_owed.add(dev)

    # -- the Console ------------------------------------------------------

    def actions(self) -> dict:
        return {"start": ("Start", self._on_start)}

    def _on_start(self, at: float) -> list | str:
        """Grid beat 0 START_DELAY_S after `at`; the melodic programs
        restored (the lobby reprograms part 0). The music comes in on beat
        0, from the grid walk."""
        if self._started:
            return "already started"
        self._started = True
        self._seq.start(at + START_DELAY_S)
        # The music comes in at the level tilted before Start: every track's
        # cc 7 goes out scaled when the walk enables it on beat 0, so the
        # cues set_master returns here would only repeat that early.
        self._seq.set_master(self._level, at)
        out: list = [MusicCue(ROOM, 0xC0 | part, program, 0, when=at)
                     for part, program in enumerate(PART_PROGRAMS)
                     if program is not None]
        return out + self._walk(at)

    def status(self) -> dict:
        if self._started:
            phase, r = phase_of(self._seq.beat_at(self._now))
            state = "done" if phase == "done" else "playing"
        else:
            phase, r, state = "idle", 0, "waiting"
        verdicts = ["-" if v is None else "hit" if v[0] else "miss"
                    for v in self._slots[r]]
        return {"state": state, "round": r + 1, "phase": phase,
                "bpm": self._bpms[min(r, len(self._bpms) - 1)],
                "verdicts": verdicts, "tilt": round(self._tilt),
                "level": round(self._level, 3),
                "errors_ms": list(self._errors_ms)}

    def result(self) -> dict:
        """Each closed round's hits, gestures and tempo; final_bpm is the
        tempo of the last round played (START_BPM before any closes)."""
        return {"rounds": [dict(r) for r in self._rounds],
                "final_bpm": (self._rounds[-1]["bpm"] if self._rounds
                              else START_BPM)}

    # -- the player's gestures ----------------------------------------------

    def verb_handlers(self) -> dict:
        handlers = {g: (lambda dev, args, at, g=g: self._on_gesture(g, dev, at))
                    for g in GESTURES}
        handlers["tilt"] = self._on_tilt
        return handlers

    def _on_tilt(self, dev: str, args, at) -> list:
        """The seated player's tilt, args[1] degrees, at its moment `at -
        cue_horizon`: remembered, then in the count-in, presentation or
        answer phase the gain on both devices and the music's master, at
        `at`; before Start or after the last ending the gain only; in an
        ending, or in the answer once the walk has sent the ending, nothing
        (the walk restores it at the next round, or _late_restore if that
        restore has gone already). [] when
        the 7-bit gain is unchanged from the last one sent. Anyone else's
        tilt, a missing or non-numeric angle, or an unusable `at` is []
        and changes nothing; an out-of-range number is tilt_level's."""
        if self.player is None or dev != self.player:
            return []
        try:
            at = float(at)
            angle = args[1]
        except (TypeError, ValueError, OverflowError, IndexError, KeyError):
            return []
        if not math.isfinite(at) or not _usable_angle(angle):
            return []
        self._tilt, self._level = angle, tilt_level(angle)
        value = round(self._level * 127)
        if self._started:
            phase, r = phase_of(self._seq.beat_at(at - self.cue_horizon))
            # The walk runs a look-ahead early: once it has sent round r's
            # ending (gain 127, master 1.0), a tilt still in the answer would
            # land after it and dim the ending, so it counts as the ending's.
            if (phase == "answer"
                    and self._next_beat > round_start(r) + ENDING_OFF):
                phase = "ending"
            if phase == "ending":
                return self._late_restore(r, value, at)
            music = phase in TILT_PHASES
        else:
            music = False
        if value == self._sent_gain:
            return []
        out = self._gain_cues(value, max(at, self._gain_when))
        if music:
            out += self._set_master(self._level, at)
        return out

    def _late_restore(self, r: int, value: int, at: float) -> list:
        """A tilt in round r's ending, the level already remembered: nothing
        while the next round's restore is still to come (the walk sends it
        with this level), but if the walk has already sent it with an older
        level, the new level now, never stamped before that restore: the
        gain at the round's first beat plus the light delay, the master on
        it. The last round has no restore: its ending ignores the tilt."""
        nxt = round_start(r + 1)
        if r + 1 >= ROUNDS or self._next_beat <= nxt or value == self._sent_gain:
            return []
        t_rs = self._seq.time_at(nxt)
        return (self._gain_cues(value, max(at, t_rs + self._light_delay(),
                                           self._gain_when))
                + self._set_master(self._level, max(at, t_rs)))

    def _set_master(self, level: float, when: float) -> list:
        """The music's master at `level` from `when`: cc 7 on each playing
        track only. drums and drums_half share part 0, so the one not
        playing must not send its cc 7 there; it is scaled when it enters."""
        return [c for c in self._seq.set_master(level, when)
                if self._seq.is_on(c.tag)]

    def _gain_cues(self, value: int, when: float) -> list:
        """The 7-bit gain `value` on the GAIN_CC lane of the player and the
        Dev Tower, each if seated, at `when`; noted as the last sent, with
        its time. A seated device owed the gain has it now."""
        self._sent_gain = value
        self._gain_when = max(self._gain_when, when)
        seated = [d for d in (self.player, self.devtower) if d is not None]
        self._gain_owed.difference_update(seated)
        return [LightCue(d, CC, GAIN_CC, value, when=when) for d in seated]

    def _on_gesture(self, gesture: str, dev: str, at) -> list:
        """The seated player's gesture: judged in the open slot its moment
        falls in, else the shroom's idle effect. `args` is never read: the
        moment is `at - cue_horizon`, Control having resolved the device's
        stamp. Anyone else's gesture, or one with no usable `at`, is []."""
        if self.player is None or dev != self.player:
            return []
        try:
            at = float(at)
        except (TypeError, ValueError, OverflowError):
            return []
        if not math.isfinite(at):
            return []
        moment = at - self.cue_horizon
        slot = self._open_slot(moment)
        if slot is None:
            return [FireFunction(f"idle_{gesture}_pl", dev, at)]
        r, k, beat_time, beat_s = slot
        error = beat_error(moment, beat_time, beat_s)
        hit = is_hit(error)
        self._slots[r][k] = (hit, gesture)
        # The error kept is beat_error's: lateness counted from the end of
        # the 20 ms late grace, so a gesture within the grace shows 0.
        self._errors_ms = (self._errors_ms
                           + [round(error * beat_s * 1000.0, 1)])[-ERRORS_KEPT:]
        out = self._verdict_fires(k, hit, gesture, at)
        return out + self._close_if_judged(r)

    def _answer_grid(self, r: int) -> tuple[float, float]:
        """Round r's first answer beat's time and its beat length, read from
        the grid (round r's tempo must be in place)."""
        a = round_start(r) + ANSWER_OFF
        first = self._seq.time_at(a)
        return first, self._seq.time_at(a + 1) - first

    def _answer_beat(self, r: int, k: int) -> float:
        """Round r's answer beat k's time on the grid."""
        return self._seq.time_at(round_start(r) + ANSWER_OFF + k)

    def _round_in_place(self, r: int) -> bool:
        """Round r is open and the walk has passed its first downbeat, so its
        tempo, and so its answer beats' times, are settled."""
        return (self._started and r == len(self._rounds) < ROUNDS
                and self._next_beat > round_start(r))

    def _open_slot(self, moment: float):
        """(round, slot, that beat's time, beat length) for an open slot of
        the open round that `moment` falls in, else None."""
        r = len(self._rounds)
        if not self._round_in_place(r):
            return None
        first, beat_s = self._answer_grid(r)
        k = slot_index(moment, first, beat_s)
        if not 0 <= k < SLOTS or self._slots[r][k] is not None:
            return None
        return r, k, self._answer_beat(r, k), beat_s

    def _verdict_fires(self, k: int, hit: bool, gesture: str | None,
                       at: float) -> list:
        """What answer slot k's verdict lights, at `at`: the whole Dev Tower
        and responder k+1 green or red, if a Dev Tower is seated; and on the
        shroom, for a judged gesture, its own effect on a hit or a dim red
        miss, and for a silent miss (`gesture` None) the dim red only when
        no Dev Tower is seated, so the miss still shows somewhere."""
        word = "hit" if hit else "miss"
        out: list = []
        if self.devtower is not None:
            out += [FireFunction(f"{word}_dt", self.devtower, at),
                    FireFunction(f"resp{k + 1}_{word}_dt", self.devtower, at)]
        if self.player is not None:
            if gesture is not None:
                out.append(FireFunction(f"{gesture}_pl" if hit else "miss_pl",
                                        self.player, at))
            elif self.devtower is None:
                out.append(FireFunction("miss_pl", self.player, at))
        return out

    def _close_if_judged(self, r: int) -> list:
        """Close round r once all four slots have their verdict; the ending
        pulses its close owes (_owed_pulses)."""
        slots = self._slots[r]
        if r != len(self._rounds) or not all(v is not None for v in slots):
            return []
        self._close_round(r, slots)
        return self._owed_pulses(r)

    def _owed_pulses(self, r: int) -> list:
        """Round r has just closed: the pulses of its ending whose beat the
        walk has already emitted, each stamped with its own beat as if fired
        there. A silent last slot closes a little after the walk passes the
        ending's downbeat (its close is a horizon after slot_close, and the
        walk runs a look-ahead early), so this is how pulse 1 still lands on
        its beat. A tick and a stall close the slot at the same point of the
        walk, so they owe the same pulses."""
        out: list = []
        for n in range(1, PULSES + 1):
            if pulse_beat(r, n) < self._next_beat:
                out += self._ending_fires(r, n, self._seq.time_at(pulse_beat(r, n)))
        return out

    def _close_due(self, limit: float, through: int = ROUNDS - 1) -> list:
        """Close, as silent misses, the open slots whose close time (a
        horizon after slot_close, in the `at` frame) is at or before
        `limit`, in order, rounds up to `through` only; each round closes as
        its fourth slot does. A slot is closed here or by a gesture, never
        both: either way it stops being None."""
        out: list = []
        while True:
            r = len(self._rounds)
            if r > through or not self._round_in_place(r):
                return out
            _, beat_s = self._answer_grid(r)
            for k, verdict in enumerate(self._slots[r]):
                if verdict is not None:
                    continue
                # At a horizon well above the default, a silent fourth
                # slot's close (and so its responder latch) can be stamped
                # after the ending's resp_clear_dt, leaving it lit.
                due = (slot_close(self._answer_beat(r, k), beat_s)
                       + self.cue_horizon)
                if due > limit:
                    return out
                self._slots[r][k] = (False, None)
                out += self._verdict_fires(k, False, None, due)
            out += self._close_if_judged(r)

    # -- the grid ---------------------------------------------------------

    def phase_at(self, beat: float) -> tuple[str, int]:
        if not self._started:
            return "idle", 0
        return phase_of(beat)

    def _light_delay(self) -> float:
        """Seconds a beat's light is held behind its beat: calibration's
        saved mean tap delay, else none."""
        return self.carried.get(MEAN_TAP_DELAY_S, 0.0)

    def _close_round(self, r: int, verdicts: list[Verdict]) -> None:
        """Record round r's result, its ending and the next round's tempo.
        A round closes once, in order: a second close, a round out of
        range or one ahead of the open round is ignored, never raised into
        the tick loop or a verb handler."""
        if r != len(self._rounds) or not 0 <= r < ROUNDS:
            return
        verdicts = list(verdicts)[:4]
        bpm = self._bpms[r]
        self._rounds.append({"hits": sum(1 for hit, _ in verdicts if hit),
                             "gestures": [g for _, g in verdicts],
                             "bpm": bpm})
        self._endings.append(ending_for(verdicts))
        self._bpms.append(next_bpm(bpm, verdicts))

    # -- the tick ---------------------------------------------------------

    def update(self, dt: float) -> bool:
        return self._done

    def fires(self, at: float) -> list:
        if not self._started:
            return []
        return self._walk(at)

    def _walk(self, at: float) -> list:
        """Emit every whole grid beat the look-ahead reaches by `at`, once
        and in order: the silent slots due before the beat would be emitted
        closed first, the music advanced to exactly that beat, then the
        beat's own work (_beat). Then the slots due by `at` closed, the music
        up to the look-ahead, and the end noted. Slot closes and beats come
        out in the order a 44 Hz tick would give them."""
        self._now = max(self._now, at)
        seq = self._seq
        out: list = []
        while self._next_beat <= END_BEAT:
            b = self._next_beat
            t = seq.time_at(b)
            if t >= at + seq.lookahead:
                break
            out += self._close_due(min(at, t - seq.lookahead))
            out += seq.advance(t - seq.lookahead)   # up to beat b, exclusive
            self._next_beat += 1
            out += self._beat(b)
        out += self._close_due(at)
        out += seq.advance(at)
        if at >= seq.time_at(DONE_BEAT):
            self._done = True
        return out

    def _beat(self, b: int) -> list:
        """Whole grid beat b's work, the music already advanced to it: a
        round still open closed first, then the tempo change, the track
        switches (drops before entries) and the beat's lights."""
        seq = self._seq
        out: list = []
        phase, r = phase_of(b)
        when = seq.time_at(b)
        if b == 0:
            out += seq.enable("drums", when) + seq.enable("bass", when)
        elif b == END_BEAT:
            out += self._close_due(math.inf)        # a backstop: closed by now
            for name, _ in TRACKS:
                out += seq.disable(name, when, purge=False)
            # The last round's ending stops one measure before done, so
            # both devices are dark by then.
            out += self._fire_both("end_stop", when)
        elif r > 0 and b == round_start(r):
            # A later round's first downbeat: the round before it closes now if
            # nothing closed it (a backstop: its fourth slot closed half a
            # measure ago), so its tempo is known; set_bpm goes before any
            # track enters at this beat.
            out += self._close_due(math.inf, through=r - 1)
            seq.set_bpm(self._bpms[min(r, len(self._bpms) - 1)], b)
            # Back to the level for the last angle received, set between the
            # drop and the entry so the entering track's cc 7 is scaled by it.
            out += seq.disable("drums_half", when, purge=False)
            out += self._set_level(self._level, when)
            out += seq.enable("drums", when)
            out += self._fire_both("end_stop", when)    # round r - 1's ending
        elif b == round_start(r) + ENDING_OFF:
            out += seq.disable("drums", when, purge=False)
            out += self._set_level(1.0, when)       # the ending runs at full
            out += seq.enable("drums_half", when)
            out += self._fire_dt("resp_clear_dt", when)
        for dev in (self.player, self.devtower):
            if dev is None or dev not in self._gain_owed:
                continue
            # A device seated since the last gain went out: the gain in
            # force (127 in an ending, else the tilt level) ahead of this
            # beat's lights, so its beat lights never show at a stale
            # brightness. Verdict flashes and responders have no gain lane.
            self._gain_owed.discard(dev)
            gain_at = when + self._light_delay()
            self._gain_when = max(self._gain_when, gain_at)
            out.append(LightCue(dev, CC, GAIN_CC, self._sent_gain,
                                when=gain_at))
        pulse = ending_pulse(b)
        if pulse is not None:
            out += self._ending_fires(*pulse, when)
        kind = beat_light(b)
        if kind is not None:
            out += self._fire_beat(kind, when)
        return out

    def _set_level(self, level: float, when: float) -> list:
        """The walk's level on beat `when`: the music's master on the beat,
        the gain on both devices with the beat's lights (plus the light
        delay). Always sent, so a tick and a stall give the same cues."""
        return (self._set_master(level, when)
                + self._gain_cues(round(level * 127),
                                  when + self._light_delay()))

    def _fire_beat(self, kind: str, when: float) -> list:
        """A beat light on the Dev Tower, or on the player with none."""
        at = when + self._light_delay()
        if self.devtower is not None:
            return [FireFunction(_DT_LIGHT[kind], self.devtower, at)]
        if self.player is not None:
            return [FireFunction(_PL_LIGHT[kind], self.player, at)]
        return []

    def _fire_dt(self, name: str, when: float) -> list:
        """A Dev Tower Function on its beat, if a Dev Tower is seated."""
        if self.devtower is None:
            return []
        return [FireFunction(name, self.devtower, when + self._light_delay())]

    def _fire_both(self, base: str, when: float) -> list:
        """`base`_dt on the Dev Tower and `base`_pl on the player, on their
        beat, each only if that device is seated."""
        out = self._fire_dt(f"{base}_dt", when)
        if self.player is not None:
            out.append(FireFunction(f"{base}_pl", self.player,
                                    when + self._light_delay()))
        return out

    def _ending_fires(self, r: int, n: int, when: float) -> list:
        """Pulse n of round r's ending on its beat `when`, on both devices:
        nothing while round r is open or when its ending is None."""
        if r >= len(self._endings) or self._endings[r] is None:
            return []
        return self._fire_both(f"end_{self._endings[r]}_p{n}", when)


def _usable_angle(angle) -> bool:
    """A real number, not a bool, not NaN or infinite. Any such number is
    usable, however far out of range: tilt_level folds and clamps it."""
    if isinstance(angle, bool) or not isinstance(angle, Real):
        return False
    return not (isinstance(angle, float) and not math.isfinite(angle))
