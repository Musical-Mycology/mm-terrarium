"""MushicaBit: a devtower and up to three tuneshrooms connect, a Console button
starts.

Devices are told apart by their dev id, as in MinigameBit: one devtower<N>
takes the `tower` role and three ie<N> take the `shroom` role. Anything else,
or one more than those capacities, falls through to its own solo role.

There are SHROOMS (3) players, and the Console has one dropdown per player
(Bit.actions) choosing which seated shroom it is, listing the seated shrooms
and showing "-" while none is. A shroom takes the first free player as it
connects and keeps it across a reconnect, so by default the first to connect
is player1. Picking a shroom makes it that player, and if it was another
player the two swap. Each tap's printed lines name its player, and status() shows
which device each player is. A seated shroom that is no player (one connecting
while every player is taken) stays seated, so a dropdown can bring it in with no
reconnect, but its taps do nothing and it neither blinks nor scores. The
players are fixed once Start is pressed, since a score is a mean over every
answer beat since Start.

The Console's Music dropdown (Bit.actions) chooses what Test plays, one of
MUSICS, music0 until picked, until Test or Start fixes it. Test brings in every
track of that music together, and each loops on the shared grid until the Bit
is unloaded, however many of those devices are connected. The game (Start)
picks its own: STAGE_MUSICS[stage], music0 in stage 0 up to music3 in stage 3.
A stage's music comes in on the downbeat of the stage's first measure (or as
soon after as the stage is decided), and only the tracks it does not share
with the last stage's are swapped. Each music has its own baseline, melody
keys and support, which a stage change swaps, but the drums are additive: a
music carries every earlier music's drums too, so music1's kick, once in at
stage 1, plays on unbroken to the end, music2's hats join it from stage 2
and music3's Elektrokit from stage 3. Each track repeats at its own length,
all on Start's beat 0, so a music that comes in mid-loop starts where its
loop has got to (Sequencer.enable chases its held notes). A MusicCue is Room audio only (DeviceLinkAgent._on_music_cue), so the
music sounds from the MIDITEST Room's flsyn, not from the devtower's own
speaker. Its parts are the same whichever music is chosen (PART_PROGRAMS),
since the Room's instruments are fixed when the Bit loads: the files carry no
programs of their own.

The Console's Tap, Swing and Squeeze dropdowns (Bit.actions) choose the call,
one beat map per gesture, until Start fixes them. A beat map is a one-measure
clip, assets/judging/taps/tap-X-Y.mid (swings/swing-X-Y.mid,
squeezes/squeeze-X-Y.mid), X its difficulty and Y its variation, declared in
bit.toml's [assets] under the name tap-X-Y (map_choices). Each dropdown lists
its gesture's maps by difficulty then variation, after NO_MAP, which asks for
none of that gesture; until picked, each is its gesture's first map. While the
music plays, every chosen map is the rhythm of every measure (CYCLE_BEATS
is one measure, its CALL_MEASURES and ANSWER_MEASURES both measure 1). Each beat of any of
them lights one of the tower's RESPONDERS (4), chosen by where the beat falls in
its measure: 1 to 1.99 the first responder, 2 to 2.99 the second, 3 to 3.99
the third and 4 to 4.99 the fourth. A responder starts at its gesture's
gesture's colour on its beat, red for a tap, yellow for a swing and blue for
a squeeze, and fades to dark over RESPONDER_FADE_S, stepped each tick by
fires() as in MinigameBit. Each gesture fades on its own and a responder mixes
them as paints do (RYB_MIX): red and yellow make orange, red and blue purple,
yellow and blue green, and all three white. A beat landing on a responder still
fading mixes with what is left of it; a beat of the same gesture restarts that
gesture's fade from full.
Every responder runs the light delay behind the grid, in seconds whatever the
tempo, so that its light meets the music coming out of the speaker: Arco takes
no timestamps, so the sound cannot be sent early, only the light held back.
The delay is the mean tap delay CalibrationBit last saved in Bit.carried, or
LIGHT_DELAY_S if nothing has been calibrated since the Terrarium started.

The tower's frame pixels are BAR_PIXELS (100) of bar, then the responders'
RESPONDER_PIXELS (24) each, bottom first, then the three player lights, one
RGB LED each (PLAYER_LIGHT_PIXEL, 196..198). The tower role declares no light of
its own, so the frame is dark under the PixelFlashCue paint.

The player lights show who is passing the measure under way: player1's red,
player2's yellow and player3's blue (PLAYER_LIGHT_RGB). From Start (or Test)
all three light up full as each measure begins, the light delay behind its
downbeat like the responders. A player who fails the level-passing standard
in that measure has their light dimmed off over PLAYER_LIGHT_DIM_S as soon as
it is known: a BAD gesture of theirs in it, or one of their gesture's answer
beats in it whose GOOD window (with the grace and the slack) closes without
their GOOD. A player whose gesture the measure does not ask for keeps their
light. A failure known only after the next measure has relit (an answer beat
on the "and of 4", say) leaves the new measure's light alone. The lights stop
with the game, cleared black at its end.

The bar is the players' shared progress, 0 to PROGRESS_FULL (50): a tap earning
more than PROGRESS_MIN_POINTS on its answer beat adds 1, whichever shroom made
it, painted at once. The bar's BAR_LIGHTS (100) one-LED lights fill white from
the bottom, two lights a point, the top one at a partial level if the
figures ever stop dividing evenly, so every point shows. PixelFlashCue
paint lapses, so fires() repaints it every BAR_REFRESH_S, which also picks up a
tower that joins late. Nothing happens at full: the bar stays full and the music
plays on.

Each gesture is recognized from one player only (GESTURE_SEATS): taps from
player1, swings from player2 and squeezes from player3. Any other player's
tap, swing or squeeze, or one from any other device, is ignored outright: not
judged, printed, sounded or blinked. Each answer beat is scored for
its gesture's player only, so a player's score and GOOD/BAD counts cover
just their own gesture.

Each gesture blinks its own player's shroom only, in its BLINK_RGB: player1's
tap magenta, player2's swing yellow and player3's squeeze cyan, at full on all
FLASH_PIXELS, fading to dark over FLASH_FADE_S, painted with PixelFlashCue and
stepped by fires() the same way. No other shroom sees it. It needs no Start,
and a blink mid-fade restarts from full.

Every recognized gesture is printed. A tilt, which a tuneshroom sends every few
tens of milliseconds whatever its role asks for, is accepted and ignored, so it
draws no "unknown verb" error back to the device.

Every recognized gesture sounds on that player's own tuneshroom as a PlayCue,
sent to the device as /<dev>/play <sample> "key=<key>": the key follows the
judgment and the sample the gesture. Judged GOOD it is the key
GOOD_KEY_TRACK (music0's Melody Keys) has sounding at the answer beat it
took (good_key), so a run of GOOD gestures plays the keys' line, a tap on
TAP_SAMPLE, a swing on SWING_SAMPLE and a squeeze on SQUEEZE_SAMPLE; judged
BAD, any gesture plays BAD_SAMPLE at BAD_TAP_KEY. Not judged (before Start, or taking no beat), a tap plays
TAP_SAMPLE at TAP_KEY, a swing SWING_SAMPLE at SWING_KEY and a squeeze
SQUEEZE_SAMPLE at SQUEEZE_KEY. It is
untimed, so the shroom sounds it as the cue arrives, with no cue_horizon. The
Room plays nothing for a gesture.

Call and response in the same measure: each beat the responders light is
also an answer beat, judged as it lights, so the players answer the call
as they see it, each answer beat asking for its clip's gesture. Each shroom answers for itself, and
each gesture is judged on its own, below as for a tap: a beat asking for a tap
and a swing is two answer beats. Its tap takes the nearest tap beat of the answer it has
not yet taken within TAP_WINDOW_BEATS either side, so the window in seconds
follows the tempo, and earns 1 dead on, falling linearly to 0 at the window's
edge. A late tap is forgiven LATE_GRACE_S first, in seconds whatever the tempo:
one that late counts as dead on, and the window's late edge moves out by as
much. The whole judgment runs JUDGE_DELAY_S behind the grid, in seconds whatever
the tempo: an answer beat's dead on is that long after the beat itself, and the
window, its grace and its closing all move with it. A beat with no tap earns 0,
and a tap that takes no beat earns nothing.
A player's score, 0 to 1, is the mean over every answer beat since Start whose
window has closed.

Every judged gesture is also rated, as it is judged: GOOD when it took an
answer beat within TAP_WINDOW_BEATS (and earned its points), else BAD,
whether it took a beat outside that but within BAD_WINDOW_BEATS (earning 0)
or took no beat at all (too far from every beat it could take, or one
already taken). There is no MISS: a beat no gesture took is not rated, only
scored 0. A gesture that no measure around it asks for at all (a swing while
the call is taps only) is not judged, as before Start. A tap takes the nearest beat it has not yet taken within
BAD_WINDOW_BEATS, with the same grace and slide, and the beat closes once
that wider window, its grace and the slack have passed. status() counts each
player's GOOD and BAD since Start.

The Console has two ways to begin. Test (the "test" action) plays the
dropdowns' call in every measure until the Bit is unloaded. Start runs the
game: GAME_MEASURES (80) measures, then the music, lights and judging stop.
The game is played in levels, each one call played again measure after
measure until LEVEL_MEASURES (2) of its measures have been right, in a row
or not; then the next level's call starts with the next measure. A measure
is right when every beat its call asked for was answered GOOD by that
gesture's player and nobody made a BAD gesture in it: a beat left alone, or
one stray gesture, keeps it from being right. A gesture that took no beat
counts in the measure its moment falls in. The game picks each measure's
call itself, shown on the dropdowns, and status() shows the stage, the
level, its right measures and the measure. Stage 0 teaches the signals one
gesture at a time (STAGE0_CALLS), a level each: tap-1-1 alone, then
swing-1-1 alone, then squeeze-1-1 alone. Stage 1 asks for two random
gestures at once, each a random map of difficulty 1, with a fresh random
pick (of both the gestures and the maps) for each level, until
STAGE_LEVELS[1] (5) levels are passed. Stage 2 asks for all three gestures
at once, each a random map of difficulty 1 or 2, until STAGE_LEVELS[2] (5)
levels. Stage 3 is the same with maps of difficulty 1 to 3, and lasts until
the game ends. Each measure's call is decided as soon as a GOOD gesture on
its first beat could be judged, TAP_WINDOW_BEATS before that beat (with
JUDGE_DELAY_S's slide), so a late gesture on the last half beat of the
measure before (an "and of 4") may be judged after that: it still rates and
scores but does not count towards that measure being right.

The music's timing lives in control.sequencer.Sequencer.
"""

from __future__ import annotations

import random
import re
from bisect import bisect_right
from itertools import combinations, product
from typing import NamedTuple

from control.bit import MEAN_TAP_DELAY_S, Bit
from control.cues import ROOM, MusicCue, PixelFlashCue, PlayCue
from control.functions import FunctionTable
from control.midifile import read_midi_file
from control.roles import Role, RoleClass, RoleTable
from control.sequencer import Sequencer

MUSHICA_SHROOM_NODE = "MUSHICA_SHROOM_NODE"
MUSHICA_TOWER_NODE = "MUSHICA_TOWER_NODE"

# The devices that take part: ie1, ie2, ... and devtower1, devtower2, ...
SHROOM_DEV_RE = re.compile(r"ie\d+")
TOWER_DEV_RE = re.compile(r"devtower\d+")
SHROOMS = 3                     # seats, and players
TOWERS = 1

# The music files carry no tempo, so every music plays at this.
BPM = 105.0

# The Room's flsyn parts, list index = part, for every music. A track's notes
# go out on its part whatever channel the file used. The drum part is the
# General MIDI kit, which takes no program.
KEYS_PART = 0
DRUM_PART = 1
SUB_BASS_PART = 2
BASS_PART = 3
# General MIDI programs, numbered from 0, or None for the drum kit, chosen
# from the files' names.
PART_PROGRAMS = (4,             # electric piano 1, for "Melody Keys"
                 None,          # the drum kit, for every "Drum"
                 38,            # synth bass 1, for "Baseline" (808 Pure)
                 39)            # synth bass 2, for "Support" (Abel Bass)


class Track(NamedTuple):
    """One file of a music: its asset, its part, and how many beats it loops
    on, when its last note-off runs past its final bar line (otherwise the
    Sequencer rounds its end up to a bar)."""
    asset: str
    part: int
    loop_beats: float | None = None


# The musics: the Console's choices for Test, the first until picked, and
# each stage's in the game (STAGE_MUSICS). Every track of a music comes in
# together. The asset names are bit.toml's [assets]. Most files end on a note
# at beat 32 that restarts the loop, which loop_beats drops (otherwise the loop
# would round up to 36 or 40); the Elektrokit is a one-measure loop of its own.
# Each music's baseline, keys and support are its own, but its drums are
# additive: each drum Track is one shared by every later music, so a stage
# change leaves the drums already in playing and only adds its own.
LOOP = 32.0
KICK = Track("kick", DRUM_PART, loop_beats=LOOP)
HATS = Track("hats", DRUM_PART, loop_beats=LOOP)
ELEKTROKIT = Track("elektrokit", DRUM_PART)


def _music(n: int, *drums: Track) -> tuple[Track, ...]:
    """musicN: its baseline, melody keys and support, then `drums`."""
    return (Track(f"baseline{n}", SUB_BASS_PART, loop_beats=LOOP),
            Track(f"keys{n}", KEYS_PART, loop_beats=LOOP),
            Track(f"support{n}", BASS_PART, loop_beats=LOOP),
            *drums)


MUSICS = {
    "music0": _music(0),
    "music1": _music(1, KICK),
    "music2": _music(2, KICK, HATS),
    "music3": _music(3, KICK, HATS, ELEKTROKIT),
}

BEATS_PER_MEASURE = 4
# The call and the answer share every measure, whatever the music: the
# responders light each beat as the players are judged on it.
CYCLE_BEATS = BEATS_PER_MEASURE
# The cycle's measures, counted from 1: the call is shown in CALL_MEASURES and
# the players answer it in each of ANSWER_MEASURES, every one judged.
CALL_MEASURES = (1,)
ANSWER_MEASURES = (1,)
TAP, SWING, SQUEEZE = "tap", "swing", "squeeze"
GESTURES = (TAP, SWING, SQUEEZE)    # also the order a beat's gestures close in
# A gesture's beat maps are bit.toml's [assets] named <gesture>-<X>-<Y>, X the
# difficulty and Y the variation. A map is one measure long, played in every
# call measure, and its own tempo is ignored: it runs on BPM. A gesture whose
# dropdown is on NO_MAP is not asked for.
MAP_RE = re.compile(r"(tap|swing|squeeze)-(\d+)-(\d+)")
NO_MAP = "none"


# The game (Start): its length, and what passes a level.
GAME_MEASURES = 80
GAME_CYCLES = GAME_MEASURES * BEATS_PER_MEASURE // CYCLE_BEATS     # 80
# A measure is right when every beat it asks for was answered GOOD by its
# gesture's player and no player made a BAD gesture in it. A level, one call
# played measure after measure, is passed by this many right measures, in a
# row or not.
LEVEL_MEASURES = 2
# Stage 0's calls, in order, each a level of its own.
STAGE0_CALLS = ({TAP: "tap-1-1"}, {SWING: "swing-1-1"},
                {SQUEEZE: "squeeze-1-1"})
# The random stages, 1 on: how many gestures each level's call asks for,
# the hardest difficulty its maps are picked from, and the levels it takes
# to move on to the next stage (the last lasts until the game ends).
STAGE_GESTURES = {1: 2, 2: 3, 3: 3}
STAGE_DIFFICULTY = {1: 1, 2: 2, 3: 3}
STAGE_LEVELS = {1: 5, 2: 5}
LAST_STAGE = max(STAGE_GESTURES)
# Each stage's music, one of MUSICS.
STAGE_MUSICS = {0: "music0", 1: "music1", 2: "music2", 3: "music3"}


def map_choices(asset_names) -> dict[str, list[str]]:
    """Each gesture's beat maps among `asset_names`, by difficulty then
    variation: {"tap": ["tap-1-1", "tap-1-2", "tap-2-1"], ...}."""
    found = {gesture: [] for gesture in GESTURES}
    for name in asset_names:
        m = MAP_RE.fullmatch(name)
        if m:
            found[m[1]].append((int(m[2]), int(m[3]), name))
    return {gesture: [name for *_, name in sorted(maps)]
            for gesture, maps in found.items()}


BAR_PIXELS = 100                # the Dev Tower's bar LEDs, ahead of the responders
BAR_LIGHT_PIXELS = 1            # LEDs that light up as one
BAR_LIGHTS = BAR_PIXELS // BAR_LIGHT_PIXELS     # 100
BAR_REFRESH_S = 0.5             # how often the bar's paint is renewed
BAR_HOLD_S = 1.0                # the paint outlasts the gap to its renewal
PROGRESS_FULL = 50              # the bar's full score
PROGRESS_MIN_POINTS = 0.1       # a tap must earn more than this to add 1
RESPONDERS = BEATS_PER_MEASURE  # one per beat of the measure, bottom first
RESPONDER_PIXELS = 24           # LEDs a responder light
RESPONDER_FADE_S = 0.5          # a responder's fade, full to dark
# The tower's three player lights, one RGB LED each, after the responders:
# pixel PLAYER_LIGHT_PIXEL + seat, player1's red, player2's yellow and
# player3's blue. Each lights up full as every measure begins (the light
# delay behind its downbeat, like the responders) and dims off over
# PLAYER_LIGHT_DIM_S once its player has failed that measure.
PLAYER_LIGHT_PIXEL = BAR_PIXELS + RESPONDERS * RESPONDER_PIXELS     # 196
PLAYER_LIGHT_RGB = ((255, 0, 0),        # player1: red
                    (255, 200, 0),      # player2: yellow
                    (0, 0, 255))        # player3: blue
PLAYER_LIGHT_DIM_S = 0.3        # a failed player's light, full to dark
PLAYER_LIGHT_REFRESH_S = 0.5    # how often a lit light's paint is renewed
PLAYER_LIGHT_HOLD_S = 1.0       # the paint outlasts the gap to its renewal
PLAYER_LIGHT_CLEAR_S = 0.05     # the black paint the game's end clears with
# Each gesture is one paint primary on a responder: a tap red, a swing yellow
# and a squeeze blue.
GESTURE_RYB = {"tap": 0, "swing": 1, "squeeze": 2}
# A responder's colour, at half bright, for each mix of the primaries, keyed
# by (red, yellow, blue) present; mixes between these corners (one paint
# fading under another) are blended across them (ryb_to_rgb).
RYB_MIX = {(0, 0, 0): (0, 0, 0),           # nothing: dark
           (1, 0, 0): (64, 0, 0),          # red
           (0, 1, 0): (64, 48, 0),         # yellow
           (0, 0, 1): (0, 0, 64),          # blue
           (1, 1, 0): (64, 16, 0),         # red + yellow: orange
           (1, 0, 1): (40, 0, 64),         # red + blue: purple
           (0, 1, 1): (0, 64, 0),          # yellow + blue: green
           (1, 1, 1): (64, 64, 64)}        # all three: white
# How far a responder's light is held behind its beat until CalibrationBit has
# measured it. Raise it if the light still leads the sound, lower it if the
# light trails. Not measured: hand-set to 0, so an uncalibrated light goes out
# on its grid beat. It depends on the box's audio output, so tune it on the
# machine that plays the Room.
LIGHT_DELAY_S = 0.0

TAP_WINDOW_BEATS = 0.35         # either side of an answer beat: GOOD
BAD_WINDOW_BEATS = 0.6          # either side, past TAP_WINDOW_BEATS: BAD
LATE_GRACE_S = 0.020            # how late a tap still counts as dead on
JUDGE_DELAY_S = 0.050           # the judgment's slide behind the grid
JUDGE_SLACK_S = 0.050           # a late tap's trip, before a beat closes

FLASH_PIXELS = 12               # a tuneshroom's LEDs (8 ring + 4 stem)
FLASH_FADE_S = 0.4              # a tap's blink, full to dark
# Each gesture's blink, on its own player's shroom only.
BLINK_RGB = {"tap": (255, 0, 255),        # magenta
             "swing": (255, 200, 0),      # yellow
             "squeeze": (0, 255, 255)}    # cyan
# Each gesture is recognized from one player only, its seat here (0 is
# player1): another player's tap, swing or squeeze is ignored outright.
TAP_SEAT = 0                    # taps: player1's only
SWING_SEAT = 1                  # swings: player2's only
SQUEEZE_SEAT = 2                # squeezes: player3's only
GESTURE_SEATS = {TAP: TAP_SEAT, SWING: SWING_SEAT, SQUEEZE: SQUEEZE_SEAT}

TAP_SAMPLE = "aaah"             # the tuneshroom's own instrument for a tap
TAP_KEY = 69                    # A4: an unjudged tap
BAD_TAP_KEY = 36                # C2: any BAD gesture
BAD_SAMPLE = "aaah"             # any BAD gesture, whatever the gesture
# A GOOD gesture plays the key this track (music0's "Melody Keys", the same
# file as music1's) has sounding at the answer beat it took, on its own loop.
GOOD_KEY_TRACK = "keys0"
SQUEEZE_SAMPLE = "uuuu"         # the tuneshroom's own instrument for a squeeze
SQUEEZE_KEY = 75                # D#5/Eb5, as a MIDI note number
SWING_SAMPLE = "haaa"           # the tuneshroom's own instrument for a swing
SWING_KEY = 69                  # A4: an unjudged swing


def responder_pixels(r: int) -> range:
    """Responder r's pixels, after the bar: 100 + 24r..100 + 24r + 23."""
    start = BAR_PIXELS + r * RESPONDER_PIXELS
    return range(start, start + RESPONDER_PIXELS)


def bar_light_value(light: int, progress: int) -> int:
    """Bar light `light`'s W level, 0..255, at `progress`, bottom first."""
    filled = progress * BAR_LIGHTS / PROGRESS_FULL - light
    return round(min(max(filled, 0.0), 1.0) * 255)


GOOD, BAD = "GOOD", "BAD"
RATINGS = (GOOD, BAD)


def tap_rating(error_beats: float) -> str:
    """A tap's rating `error_beats` from the beat it took: GOOD inside
    TAP_WINDOW_BEATS, else BAD. (A tap that took no beat is BAD too.)"""
    return GOOD if abs(error_beats) <= TAP_WINDOW_BEATS else BAD


def tap_points(error_beats: float) -> float:
    """What a tap `error_beats` from its beat earns: 1 dead on, 0 at or past
    the window's edge."""
    return max(1.0 - abs(error_beats) / TAP_WINDOW_BEATS, 0.0)


def forgive_late(error_beats: float, grace_beats: float) -> float:
    """A tap's error with a late tap's grace taken off: a late tap no later
    than the grace is dead on, and an early tap is unchanged."""
    return max(error_beats - grace_beats, 0.0) if error_beats > 0 else error_beats


def measure_and_beat(grid_beat: float) -> tuple[int, float]:
    """A grid beat as (measure since Start, beat within it), both from 1."""
    measure, beat = divmod(grid_beat, BEATS_PER_MEASURE)
    return int(measure) + 1, beat + 1


def ryb_to_rgb(ryb: tuple[float, float, float]) -> tuple[int, int, int]:
    """A responder's RGB for paint amounts `ryb`, each 0..1: the mix's hue
    from the amounts relative to the strongest, blended across RYB_MIX's
    corners, at the strongest's brightness."""
    peak = max(ryb)
    if peak <= 0:
        return (0, 0, 0)
    r, y, b = (v / peak for v in ryb)
    out = [0.0, 0.0, 0.0]
    for corner, rgb in RYB_MIX.items():
        weight = 1.0
        for on, v in zip(corner, (r, y, b)):
            weight *= v if on else 1.0 - v
        for ch in range(3):
            out[ch] += weight * rgb[ch]
    return tuple(min(round(c * peak), 255) for c in out)


def fade_value(t: float, fade_s: float) -> int:
    """A fade's level, 255..0, `t` seconds into a fade lasting `fade_s`."""
    return round(min(max(1.0 - t / fade_s, 0.0), 1.0) * 255)


class MushicaBit(Bit):
    version = "0.1"
    room_types = {"MIDITEST"}

    def __init__(self, config=None) -> None:
        super().__init__(config)
        self._seq = Sequencer(BPM)
        tracks = {t.asset: t for ts in MUSICS.values() for t in ts}
        for track in tracks.values():
            self._seq.add_track(
                track.asset,
                read_midi_file(self.config.asset_path(track.asset)),
                part=track.part, loop=True, loop_beats=track.loop_beats)
        self._music = next(iter(MUSICS))    # what plays, or Test will
        # GOOD_KEY_TRACK's note-ons over one loop, (beat, key), in order.
        track = next(t for tracks in MUSICS.values() for t in tracks
                     if t.asset == GOOD_KEY_TRACK)
        self._good_loop = track.loop_beats
        self._good_notes = sorted(
            (e.beat, e.data1)
            for e in read_midi_file(self.config.asset_path(track.asset)).events
            if e.status & 0xF0 == 0x90 and e.data2 > 0
            and e.beat < track.loop_beats)
        # Each gesture's beat maps, read once: gesture -> {map: its beats}.
        self._maps = {gesture: {name: self._clip_beats(name) for name in names}
                      for gesture, names in map_choices(
                          k for k, _ in self.config.assets).items()}
        # The map chosen for each gesture, or NO_MAP.
        self._chosen = {gesture: next(iter(maps), NO_MAP)
                        for gesture, maps in self._maps.items()}
        # Each map's difficulty, the X of its name.
        self._difficulty = {name: int(MAP_RE.fullmatch(name)[2])
                            for maps in self._maps.values() for name in maps}
        self._layouts: dict[tuple, tuple[list, list]] = {}  # call -> layout
        self._measures_begun = 0        # measures announced since Start
        self._answers_announced = 0     # answer beats printed since Start
        self._answers_closed = 0        # answer beats judged since Start
        # How far each walk through the cycles has got: (cycle, index into
        # that cycle's lights or answers).
        self._strike_pos = (0, 0)
        self._announce_pos = (0, 0)
        self._close_pos = (0, 0)
        # The last answer beat closed, (grid beat, gesture rank).
        self._last_closed = (float("-inf"), 0)
        self._choose_beats()
        # The game (Start): "test" or "game" once begun.
        self._mode: str | None = None
        self._rng = random.Random()
        # Each measure's call, by cycle (measure since Start, from 0).
        self._measure_calls: dict[int, dict[str, str]] = {}
        self._measures_decided = 0
        self._stage = 0
        # A stage's music waiting to come in: (measure, music), or None.
        self._music_due: tuple[int, str] | None = None
        self._stage0_step = 0           # STAGE0_CALLS' call under way
        self._stage_levels = 0          # levels passed in the random stage
        self._level = 0                 # the level under way, from 1
        self._level_calls: list[dict[str, str]] = []    # each level's call
        self._level_right = 0           # its right measures so far
        # GOOD answers in each measure: (cycle, gesture) -> count.
        self._measure_good: dict[tuple[int, str], int] = {}
        self._measure_bad: set[int] = set()     # cycles with a BAD gesture
        self._over = False
        # Open answer beats' points: (grid beat, gesture) -> {shroom: points}.
        self._open_taps: dict[tuple[float, str], dict[str, float]] = {}
        self._earned: dict[str, float] = {}     # shroom -> points, closed beats
        self._owed: dict[str, int] = {}         # shroom -> its closed beats
        # Open answer beats' ratings: (grid beat, gesture) -> {shroom: rating}.
        self._open_ratings: dict[tuple[float, str], dict[str, str]] = {}
        # Every judged gesture's rating: shroom -> {GOOD/BAD: count}.
        self._ratings: dict[str, dict[str, int]] = {}
        self._progress = 0              # the players' shared bar score
        self._tracks_in = 0             # the chosen music's tracks playing
        self._bar_refresh_at = 0.0      # when fires() next repaints the bar
        # Responders' fades under way: (r, gesture) -> when it started.
        self._responders: dict[tuple[int, str], float] = {}
        # The (R, G, B) last sent for each responder still lit.
        self._responder_sent: dict[int, tuple[int, int, int]] = {}
        # The player lights: the measure (cycle) they show, -1 before the
        # first; the (cycle, seat)s whose player failed that measure; each
        # failed seat's dim, seat -> when it started; each light's level
        # last sent; and when fires() next renews the lit ones' paint.
        self._light_cycle = -1
        self._failed: set[tuple[int, int]] = set()
        self._light_dims: dict[int, float] = {}
        self._light_sent: dict[int, int] = {}
        self._light_refresh_at = 0.0
        # How far the walk spotting answer beats left without a GOOD has got.
        self._miss_pos = (0, 0)
        # Each shroom's blink under way: dev -> (its start, last level
        # sent, its colour).
        self._flashes: dict[str, tuple[float, int, tuple]] = {}
        self._shrooms: list[str] = []   # seated, in the order they connected
        # Player n's shroom at index n - 1, or None while it has none.
        self._seats: list[str | None] = [None] * SHROOMS
        self._towers: set[str] = set()
        self._started = False

    # -- declarations -----------------------------------------------------

    @property
    def role_table(self) -> RoleTable:
        shroom = Role(name="shroom", role_class=RoleClass.JAM,
                      capacity=SHROOMS, scored=False, uses=["tap", "swing", "squeeze"],
                      samples=[TAP_SAMPLE, SWING_SAMPLE, SQUEEZE_SAMPLE],
                      light_manifest={})
        tower = Role(name="tower", role_class=RoleClass.JAM,
                     capacity=TOWERS, scored=False, light_manifest={})
        return RoleTable(roles={"shroom": shroom, "tower": tower},
                         node_map={MUSHICA_SHROOM_NODE: ["shroom"],
                                   MUSHICA_TOWER_NODE: ["tower"]})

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
        return FunctionTable(functions={})

    def verb_handlers(self) -> dict:
        return {"tap": self._on_tap, "swing": self._on_swing,
                "squeeze": self._on_squeeze, "tilt": self._on_tilt}

    def actions(self) -> dict:
        players = {f"player{n}": (
                       f"Player {n}",
                       lambda at, dev, seat=n - 1: self._on_player(seat, dev),
                       list(self._shrooms), dev)
                   for n, dev in enumerate(self._seats, start=1)}
        return {**players,
                "music": ("Music", self._on_music, list(MUSICS), self._music),
                **{gesture: (gesture.capitalize(),
                             lambda at, name, g=gesture: self._on_map(g, name),
                             [NO_MAP, *self._maps[gesture]],
                             self._chosen[gesture])
                   for gesture in GESTURES},
                "test": ("Test", lambda at: self._on_start(at, "test")),
                "start": ("Start", lambda at: self._on_start(at, "game"))}

    def admits(self, dev: str, role_name: str) -> bool:
        if role_name == "shroom":
            return SHROOM_DEV_RE.fullmatch(dev) is not None
        if role_name == "tower":
            return TOWER_DEV_RE.fullmatch(dev) is not None
        return True

    def on_join(self, dev: str, role_name: str) -> None:
        self._towers.discard(dev)
        if role_name == "shroom":
            if dev not in self._shrooms:
                self._shrooms.append(dev)
            if dev not in self._seats and None in self._seats:
                self._seats[self._seats.index(None)] = dev
            return
        if dev in self._shrooms:
            self._shrooms.remove(dev)
            self._seats = [None if d == dev else d for d in self._seats]
        if role_name == "tower":
            self._towers.add(dev)

    def _playing(self) -> list[str]:
        """The shrooms that play, player1 first."""
        return [dev for dev in self._seats if dev is not None]

    def _at_seat(self, dev: str, seat: int) -> bool:
        """Whether `dev` is the player at `seat` (0 is player1)."""
        return seat < len(self._seats) and self._seats[seat] == dev

    def _tap_source(self, dev: str) -> str:
        """Who a playing shroom's tap is from, as printed: "player1 (ie3)"."""
        return f"player{self._seats.index(dev) + 1} ({dev})"

    # -- the tick ---------------------------------------------------------

    def update(self, dt: float) -> bool:
        return False   # plays until unloaded from the Console

    def fires(self, at: float) -> list:
        out = self._flash_step(at)
        if not self._started:
            return out
        out += self._game_end(at)
        self._announce_measures(at)
        self._announce_answers(at)
        self._spot_misses(at)           # before _close_answers drops ratings
        self._close_answers(at)
        out += self._decide_measures(at)
        self._strike_due_beats(at)
        return (out + self._seq.advance(at) + self._responder_steps(at)
                + self._bar_refresh(at) + self._player_light_steps(at))

    # -- the controls -----------------------------------------------------

    def _on_player(self, seat: int, chosen: str) -> list | str:
        """Make seated shroom `chosen` player seat + 1, swapping with
        whichever player it was, until Start fixes the players."""
        if self._started:
            return "already started"
        if chosen not in self._shrooms:
            return f"{chosen} is not connected"
        current = self._seats[seat]
        if chosen in self._seats:
            self._seats[self._seats.index(chosen)] = current
        self._seats[seat] = chosen
        return []

    def _on_music(self, at: float, name: str) -> list | str:
        """Choose `name`, one of MUSICS, for Test, until Test or Start
        fixes it (the game plays STAGE_MUSICS instead)."""
        if self._started:
            return "already started"
        if name not in MUSICS:
            return f"unknown music {name!r}"
        self._music = name
        return []

    def _on_map(self, gesture: str, name: str) -> list | str:
        """Choose `name`, one of `gesture`'s beat maps or NO_MAP, as its call
        until Start fixes it."""
        if self._started:
            return "already started"
        if name != NO_MAP and name not in self._maps[gesture]:
            return f"unknown {gesture} map {name!r}"
        self._chosen[gesture] = name
        self._choose_beats()
        return []

    def _on_start(self, at: float, mode: str) -> list | str:
        """Begin `mode`: "test" plays the dropdowns' call until unloaded,
        "game" runs the staged game for GAME_MEASURES. Grid beat 0 at `at`,
        the melodic programs restored (the lobby reprograms part 0), every
        track of the chosen music in. Its first notes go out here rather
        than on the next tick, as does any light already due; beat 0's light
        comes the light delay later, from fires()."""
        if self._started:
            return "already started"
        self._started = True
        self._mode = mode
        self._seq.start(at)
        if mode == "game":
            self._music = STAGE_MUSICS[0]
            self._decide(0)
            self._measures_decided = 1
        out: list = [MusicCue(ROOM, 0xC0 | part, program, 0, when=at)
                     for part, program in enumerate(PART_PROGRAMS)
                     if program is not None]
        for track in MUSICS[self._music]:
            print(f"track in: {track.asset}", flush=True)
            out += self._seq.enable(track.asset, at)
        self._tracks_in = len(MUSICS[self._music])
        out += self._seq.advance(at)
        self._strike_due_beats(at)
        out += self._responder_steps(at)
        out += self._player_light_steps(at)
        return out

    # -- the measures -----------------------------------------------------

    def _announce_measures(self, at: float) -> None:
        """Print each measure as it reaches the real time behind presentation
        time `at`, so the line comes with the sound. A measure of
        ANSWER_MEASURES is also the players' answer, and so is judged."""
        while not (self._mode == "game"
                   and self._measures_begun >= GAME_MEASURES):
            start = self._seq.time_at(self._measures_begun * BEATS_PER_MEASURE)
            if start > at - self.cue_horizon:
                return
            self._measures_begun += 1
            measure = self._measures_begun
            print(f"====== Measure {measure} Playing ======", flush=True)
            if (measure - 1) % (CYCLE_BEATS // BEATS_PER_MEASURE) + 1 \
                    in ANSWER_MEASURES:
                print(f"====== Judging {measure} Start ======", flush=True)

    def _announce_answers(self, at: float) -> None:
        """Print each correct answer's O2 time, the moment a tap is judged
        against (its grid beat plus JUDGE_DELAY_S), as it reaches the real time
        behind presentation time `at`, so the line comes on that moment."""
        for cycle, (beat, gesture) in self._due(
                "_announce_pos", self._cycle_answers,
                lambda b: self._seq.time_at(b) + JUDGE_DELAY_S,
                at - self.cue_horizon):
            target = cycle * CYCLE_BEATS + beat
            beat_at = self._seq.time_at(target) + JUDGE_DELAY_S
            self._answers_announced += 1
            measure, in_measure = measure_and_beat(target)
            print(f"answer {gesture} measure {measure} beat {in_measure:g}: "
                  f"o2 t={beat_at:.3f} s", flush=True)

    # -- the beats --------------------------------------------------------

    def _clip_beats(self, asset: str) -> list[float]:
        """A clip's note-on beats, from 0 at its measure's start."""
        return [e.beat
                for e in read_midi_file(self.config.asset_path(asset)).events
                if e.status & 0xF0 == 0x90 and e.data2 > 0]

    def _choose_beats(self) -> None:
        """Make the dropdowns' maps Test's call, in every cycle: `_beats`
        and `_answers` are its _layout."""
        self._beats, self._answers = self._layout(
            {g: name for g, name in self._chosen.items() if name != NO_MAP})

    def _layout(self, call: dict[str, str]) -> tuple[list, list]:
        """One cycle of `call`, gesture -> map: each map in every one of
        CALL_MEASURES, answered in each of ANSWER_MEASURES. The first is the
        cycle's lights, in order, (cycle beat, the responder it lights, the
        gestures it asks for), one per beat however many gestures share it;
        a clip's beats count from 0, so the whole part of one names its
        responder. The second is the cycle's answer, (cycle beat, gesture),
        in closing order."""
        key = tuple(sorted(call.items()))
        if key in self._layouts:
            return self._layouts[key]
        clips = {gesture: self._maps[gesture][name]
                 for gesture, name in call.items()}
        calls = [((measure - 1) * BEATS_PER_MEASURE + beat, gesture, beat)
                 for measure in CALL_MEASURES
                 for gesture, beats in clips.items()
                 for beat in beats]
        lights: dict[tuple[float, int], set[str]] = {}
        for cycle_beat, gesture, beat in calls:
            lights.setdefault((cycle_beat, int(beat)), set()).add(gesture)
        beats = sorted((cycle_beat, r, tuple(sorted(gestures)))
                       for (cycle_beat, r), gestures in lights.items())
        answers = sorted(
            (((measure - 1) * BEATS_PER_MEASURE + beat, gesture)
             for measure in ANSWER_MEASURES
             for gesture, beats_ in clips.items()
             for beat in beats_),
            key=lambda a: (a[0], GESTURES.index(a[1])))
        self._layouts[key] = (beats, answers)
        return beats, answers

    def _cycle_layout(self, cycle: int) -> tuple[list, list] | None:
        """Cycle `cycle`'s _layout: Test's call in every cycle, the game's
        measure's own, or None for a measure not yet decided or past the end."""
        if self._mode == "game":
            call = self._measure_calls.get(cycle)
            return None if call is None else self._layout(call)
        return self._beats, self._answers

    def _cycle_lights(self, cycle: int) -> list | None:
        layout = self._cycle_layout(cycle)
        return None if layout is None else layout[0]

    def _cycle_answers(self, cycle: int) -> list | None:
        layout = self._cycle_layout(cycle)
        return None if layout is None else layout[1]

    def _due(self, pos: str, entries_of, when, now: float):
        """Walk the cycles from the position named `pos`, yielding (cycle,
        entry) for each of `entries_of(cycle)` (lights or answers, each
        starting with its cycle beat) whose `when(grid beat)` is reached by
        `now`, and leaving the position after the last. It waits at a cycle
        whose entries_of is None."""
        cycle, i = getattr(self, pos)
        while (entries := entries_of(cycle)) is not None:
            if i >= len(entries):
                if when((cycle + 1) * CYCLE_BEATS) > now:
                    break
                cycle, i = cycle + 1, 0
                continue
            if when(cycle * CYCLE_BEATS + entries[i][0]) > now:
                break
            i += 1
            setattr(self, pos, (cycle, i))
            yield cycle, entries[i - 1]
        setattr(self, pos, (cycle, i))

    def _light_delay(self) -> float:
        """Seconds a responder's light is held behind its beat: calibration's
        saved mean, else LIGHT_DELAY_S."""
        return self.carried.get(MEAN_TAP_DELAY_S, LIGHT_DELAY_S)

    def _strike_due_beats(self, at: float) -> None:
        """Start the fade of every beat's responder whose light, the light
        delay behind the beat, is reached by `at`."""
        delay = self._light_delay()
        for cycle, (loop_beat, responder, gestures) in self._due(
                "_strike_pos", self._cycle_lights,
                lambda b: self._seq.time_at(b) + delay, at):
            beat_at = (self._seq.time_at(cycle * CYCLE_BEATS + loop_beat)
                       + delay)
            for gesture in gestures:
                self._responders[(responder, gesture)] = beat_at

    def _responder_steps(self, at: float) -> list:
        """Each lit responder at its colour `at`: its gestures' paints
        (GESTURE_RYB), each as much as its own fade's level, mixed by
        ryb_to_rgb, so gestures sharing a beat, or one beat fading under the
        next, mix. Sent only when the colour moved, and held until the last
        of its fades ends."""
        out = []
        towers = sorted(self._towers)
        lit: dict[int, list[tuple[str, float]]] = {}
        for (r, gesture), start in list(self._responders.items()):
            if fade_value(at - start, RESPONDER_FADE_S) == 0:
                del self._responders[(r, gesture)]
            else:
                lit.setdefault(r, []).append((gesture, at - start))
        for r in list(self._responder_sent):
            if r not in lit:
                del self._responder_sent[r]
        for r, fades in sorted(lit.items()):
            ryb = [0.0, 0.0, 0.0]
            for g, t in fades:
                ryb[GESTURE_RYB[g]] = max(ryb[GESTURE_RYB[g]],
                                          fade_value(t, RESPONDER_FADE_S) / 255)
            rgb = ryb_to_rgb(tuple(ryb))
            if rgb == self._responder_sent.get(r):
                continue
            self._responder_sent[r] = rgb
            hold = RESPONDER_FADE_S - min(t for _g, t in fades)
            out.extend(PixelFlashCue(tower, px, rgb + (0,), hold, when=at)
                       for tower in towers
                       for px in responder_pixels(r))
        return out

    # -- the answer -------------------------------------------------------

    def _owns(self, dev: str, gesture: str) -> bool:
        """Whether `dev` is the player whose `gesture` counts (GESTURE_SEATS):
        player1's taps, player2's swings, player3's squeezes."""
        return self._at_seat(dev, GESTURE_SEATS[gesture])

    def _prints(self, dev: str, gesture: str) -> bool:
        """Whether `dev`'s `gesture` is printed: whenever it counts."""
        return self._owns(dev, gesture)

    def _judge(self, dev: str, gesture: str,
               at: float) -> tuple[str, float | None] | None:
        """Give `dev` the points of the nearest open answer beat for
        `gesture` it has not taken, returning (the rating, that beat's grid
        beat), or (BAD, None) if it took no beat: a gesture that is not
        GOOD is BAD. Either way the rating counts for `dev`, and a BAD
        spoils the measure it falls in. A gesture no measure within
        BAD_WINDOW_BEATS asks for at all is not judged: None. `at` is presentation time, a horizon ahead of the gesture's
        own moment, while the grid is what is presented. `beat` is that
        moment with JUDGE_DELAY_S off, so the grid can be judged as it
        stands."""
        grid_beat = self._seq.beat_at(at - self.cue_horizon)
        beat = self._seq.beat_at(at - self.cue_horizon - JUDGE_DELAY_S)
        rank = GESTURES.index(gesture)
        closed_to = self._last_closed
        grace = LATE_GRACE_S * self._seq.bpm / 60.0

        def error(target: float) -> float:
            return forgive_late(beat - target, grace)

        cycles = range(max(int((beat - BAD_WINDOW_BEATS) // CYCLE_BEATS), 0),
                       int((beat + BAD_WINDOW_BEATS) // CYCLE_BEATS) + 1)
        asked = [cycle * CYCLE_BEATS + a for cycle in cycles
                 for a, g in self._cycle_answers(cycle) or ()
                 if g == gesture]
        if not asked:
            return None
        candidates = [
            target for target in asked
            if (target, rank) > closed_to
            and abs(error(target)) <= BAD_WINDOW_BEATS
            and dev not in self._open_taps.get((target, gesture), {})]
        prints = self._prints(dev, gesture)
        counts = self._ratings.setdefault(dev, dict.fromkeys(RATINGS, 0))
        seat = GESTURE_SEATS[gesture]
        if not candidates:
            counts[BAD] += 1
            self._measure_bad.add(max(int(beat // CYCLE_BEATS), 0))
            self._failed.add((max(int(beat // CYCLE_BEATS), 0), seat))
            if prints:
                measure, in_measure = measure_and_beat(grid_beat)
                print(f"{gesture} {self._tap_source(dev)}: "
                      f"at measure {measure} beat {in_measure:.3f}, "
                      f"took no beat, BAD", flush=True)
            return BAD, None
        target = min(candidates, key=lambda t: abs(error(t)))
        rating = tap_rating(error(target))
        points = tap_points(error(target))
        self._open_taps.setdefault((target, gesture), {})[dev] = points
        self._open_ratings.setdefault((target, gesture), {})[dev] = rating
        counts[rating] += 1
        cycle = int(target // CYCLE_BEATS)
        if rating == GOOD:
            key = (cycle, gesture)
            self._measure_good[key] = self._measure_good.get(key, 0) + 1
        else:
            self._measure_bad.add(cycle)
            self._failed.add((cycle, seat))
        if prints:
            measure, in_measure = measure_and_beat(target)
            print(f"{gesture} {self._tap_source(dev)}: "
                  f"measure {measure} beat {in_measure:g}, "
                  f"error {beat - target:+.3f} beats, "
                  f"{rating}, points {points:.3f}", flush=True)
        if points > PROGRESS_MIN_POINTS and self._progress < PROGRESS_FULL:
            self._progress += 1
            print(f"progress {self._progress}/{PROGRESS_FULL}", flush=True)
        return rating, target

    def _close_answers(self, at: float) -> None:
        """Bank every answer beat whose BAD window, with a late gesture's
        slack, has passed by the real time behind presentation time `at`:
        its gesture's player owes it, earning the points of the gesture that
        took it, if any. A beat no gesture took is not rated."""
        def deadline(b: float) -> float:
            return (self._seq.time_at(b + BAD_WINDOW_BEATS)
                    + JUDGE_DELAY_S + LATE_GRACE_S + JUDGE_SLACK_S)

        for cycle, (beat, gesture) in self._due(
                "_close_pos", self._cycle_answers, deadline,
                at - self.cue_horizon):
            target = cycle * CYCLE_BEATS + beat
            key = (target, gesture)
            for dev, points in self._open_taps.pop(key, {}).items():
                self._earned[dev] = self._earned.get(dev, 0.0) + points
            self._open_ratings.pop(key, None)
            owner = self._seats[GESTURE_SEATS[gesture]]
            if owner is not None:
                self._owed[owner] = self._owed.get(owner, 0) + 1
            self._last_closed = (target, GESTURES.index(gesture))
            self._answers_closed += 1

    # -- the game ---------------------------------------------------------

    def _decide_measures(self, at: float) -> list:
        """In the game, pick each measure's call by the moment a GOOD gesture
        on its first beat could first be judged (TAP_WINDOW_BEATS early,
        JUDGE_DELAY_S behind the grid, less JUDGE_SLACK_S for the tick), and
        by its first light at the latest, so the measure before it has been
        judged as far as it can be. Returns the cues of a stage's music
        coming in."""
        out: list = []
        if self._mode != "game":
            return out
        while self._measures_decided < GAME_CYCLES:
            start = self._measures_decided * CYCLE_BEATS
            judged = (self._seq.time_at(start - TAP_WINDOW_BEATS)
                      + JUDGE_DELAY_S - JUDGE_SLACK_S)
            lit = self._seq.time_at(start) + self._light_delay()
            if judged > at - self.cue_horizon and lit > at:
                break
            self._decide(self._measures_decided)
            self._measures_decided += 1
            if self._music_due is not None:
                cycle, music = self._music_due
                self._music_due = None
                out += self._switch_music(
                    music, max(self._seq.time_at(cycle * CYCLE_BEATS), at))
        return out

    def _switch_music(self, music: str, when: float) -> list:
        """Bring `music` in at `when` in place of the one playing: the
        tracks it shares with that one (the drums) play on untouched, the
        rest of the old are dropped and the rest of the new come in, chasing
        any of their notes already under way. The drops go first, so a key
        both released and struck at `when` is struck after it is released."""
        old = {t.asset for t in MUSICS[self._music]}
        new = {t.asset for t in MUSICS[music]}
        out: list = []
        for track in MUSICS[self._music]:
            if track.asset not in new:
                out += self._seq.disable(track.asset, when)
        for track in MUSICS[music]:
            if track.asset not in old:
                print(f"track in: {track.asset}", flush=True)
                out += self._seq.enable(track.asset, when)
        print(f"====== Music {music} (stage {self._stage}) ======", flush=True)
        self._music = music
        self._tracks_in = len(MUSICS[music])
        return out

    def _right(self, cycle: int) -> bool:
        """Whether measure `cycle` was right: every beat its call asked for
        answered GOOD by its gesture's player, and no BAD gesture in it."""
        if cycle in self._measure_bad:
            return False
        call = self._measure_calls[cycle]
        answers = self._layout(call)[1]
        for gesture in call:
            total = sum(1 for _b, g in answers if g == gesture)
            good = self._measure_good.get((cycle, gesture), 0)
            if not total or good < total:
                return False
        return True

    def _random_call(self, stage: int,
                     previous: dict[str, str] | None) -> dict[str, str]:
        """A random call for random stage `stage`: STAGE_GESTURES[stage]
        of the gestures, each a map of STAGE_DIFFICULTY[stage] or easier,
        other than `previous` as a whole whenever another can be had. Every
        such call is equally likely, whichever gestures it asks for."""
        difficulty = STAGE_DIFFICULTY[stage]
        pools = {g: [m for m in self._maps[g]
                     if self._difficulty[m] <= difficulty]
                 for g in GESTURES}
        calls = [dict(zip(gestures, combo))
                 for gestures in combinations(GESTURES, STAGE_GESTURES[stage])
                 for combo in product(*(pools[g] for g in gestures))]
        others = [c for c in calls if c != previous]
        return self._rng.choice(others or calls)

    def _decide(self, cycle: int) -> None:
        """Pick measure `cycle`'s call from how the measure before it went:
        the level's call again until LEVEL_MEASURES of its measures have been
        right, then the stage's next level."""
        previous = self._measure_calls.get(cycle - 1)
        passed = False
        if previous is not None:
            right = self._right(cycle - 1)
            self._level_right += right
            passed = self._level_right >= LEVEL_MEASURES
            print(f"measure {cycle}: {'right' if right else 'not right'}, "
                  f"level {self._level} {self._level_right}/{LEVEL_MEASURES}",
                  flush=True)
        if previous is None:
            call = STAGE0_CALLS[0]
        elif not passed:
            call = previous
        elif self._stage == 0:
            self._stage0_step += 1
            if self._stage0_step < len(STAGE0_CALLS):
                call = STAGE0_CALLS[self._stage0_step]
            else:
                self._stage = 1
                call = self._random_call(self._stage, previous)
        else:
            if self._stage < LAST_STAGE:
                self._stage_levels += 1
                if self._stage_levels >= STAGE_LEVELS[self._stage]:
                    self._stage += 1
                    self._stage_levels = 0
            call = self._random_call(self._stage, previous)
        call = dict(call)
        if STAGE_MUSICS[self._stage] != self._music:
            self._music_due = (cycle, STAGE_MUSICS[self._stage])
        self._measure_calls[cycle] = call
        self._chosen = {g: call.get(g, NO_MAP) for g in GESTURES}
        if previous is None or passed:
            if passed:
                print(f"level {self._level}: passed", flush=True)
            self._level += 1
            self._level_right = 0
            self._level_calls.append(call)
            print(f"====== Level {self._level}, stage {self._stage}: "
                  f"{' '.join(call.values())} (from measure {cycle + 1}/"
                  f"{GAME_CYCLES}) ======", flush=True)

    def _game_end(self, at: float) -> list:
        """At the end of GAME_MEASURES, the music stops; the lights and the
        judging stop with the last measure."""
        if (self._mode != "game" or self._over
                or at < self._seq.time_at(GAME_CYCLES * CYCLE_BEATS)):
            return []
        self._over = True
        print("====== Game Over ======", flush=True)
        out: list = []
        for track in MUSICS[self._music]:
            out += self._seq.disable(track.asset, at)
        self._tracks_in = 0
        out += self._player_lights_clear(at)
        return out

    # -- the tap ----------------------------------------------------------

    def good_key(self, grid_beat: float) -> int:
        """The key GOOD_KEY_TRACK has sounding at `grid_beat`: its latest
        note-on at or before that point of its loop, wrapping round to the
        loop's last note before its first."""
        beat = grid_beat % self._good_loop
        i = bisect_right(self._good_notes, (beat + 1e-9, 128))
        return self._good_notes[i - 1][1]

    def _judged_sound(self, dev: str, gesture: str, at: float,
                      sample: str, key: int) -> list:
        """Judge `dev`'s `gesture` once started, and sound it on its own
        shroom: `sample` at the good_key of the beat it took if GOOD,
        BAD_SAMPLE at BAD_TAP_KEY if BAD, else (before Start, or once the game is over)
        at `key`. The bar is repainted if it moved."""
        progress = self._progress
        judged = (self._judge(dev, gesture, at)
                  if self._started and not self._over else None)
        if judged is not None:
            rating, target = judged
            if rating == BAD:
                sample, key = BAD_SAMPLE, BAD_TAP_KEY
            else:
                key = self.good_key(target)
        out: list = [PlayCue(dev, sample, f"key={key}")]
        if self._progress != progress:
            out += self._bar_cues(at)
        return out

    def _on_tap(self, dev: str, args: list, at: float) -> list:
        """player1's tap is printed, judged once started, plays TAP_SAMPLE
        on its own shroom (_judged_sound; TAP_KEY when not judged) and
        blinks its own shroom magenta, on this tap's own time rather than
        the next tick. A tap from anyone else does nothing."""
        if not self._owns(dev, TAP):
            return []
        print(f"tap {self._tap_source(dev)}: "
              f"received at o2 t={at - self.cue_horizon:.3f} s", flush=True)
        out = self._judged_sound(dev, TAP, at, TAP_SAMPLE, TAP_KEY)
        return out + self._blink(dev, TAP, at)

    def _on_swing(self, dev: str, args: list, at: float) -> list:
        """player2's swing is printed, judged once started, plays
        SWING_SAMPLE on its own shroom (_judged_sound; SWING_KEY when not
        judged) and blinks its own shroom yellow. A swing from anyone else
        does nothing."""
        if not self._owns(dev, SWING):
            return []
        print(f"swing {self._tap_source(dev)}: "
              f"received at o2 t={at - self.cue_horizon:.3f} s", flush=True)
        out = self._judged_sound(dev, SWING, at, SWING_SAMPLE,
                                SWING_KEY)
        return out + self._blink(dev, SWING, at)

    def _on_squeeze(self, dev: str, args: list, at: float) -> list:
        """player3's squeeze is printed, judged once started, and plays
        SQUEEZE_SAMPLE on its own shroom (_judged_sound; SQUEEZE_KEY when not
        judged) and blinks its own shroom cyan. A squeeze from anyone else
        does nothing."""
        if not self._owns(dev, SQUEEZE):
            return []
        print(f"squeeze {self._tap_source(dev)}: "
              f"received at o2 t={at - self.cue_horizon:.3f} s",
              flush=True)
        out = self._judged_sound(dev, SQUEEZE, at, SQUEEZE_SAMPLE,
                                 SQUEEZE_KEY)
        return out + self._blink(dev, SQUEEZE, at)

    def _on_tilt(self, dev: str, args: list, at: float) -> list:
        """A tilt does nothing here; handled only so Control accepts it
        instead of answering every one with an "unknown verb" error. Not
        printed: it streams."""
        return []

    # -- the bar ----------------------------------------------------------

    def _bar_cues(self, at: float) -> list:
        """Every lit bar pixel on every tower at its level for the progress."""
        return [PixelFlashCue(tower, px, (0, 0, 0, value), BAR_HOLD_S, when=at)
                for tower in sorted(self._towers)
                for light in range(BAR_LIGHTS)
                if (value := bar_light_value(light, self._progress))
                for px in range(light * BAR_LIGHT_PIXELS,
                                (light + 1) * BAR_LIGHT_PIXELS)]

    def _bar_refresh(self, at: float) -> list:
        """The bar's paint renewed every BAR_REFRESH_S, before it lapses."""
        if at < self._bar_refresh_at:
            return []
        self._bar_refresh_at = at + BAR_REFRESH_S
        return self._bar_cues(at)

    # -- the player lights ------------------------------------------------

    def _spot_misses(self, at: float) -> None:
        """Fail the player of every answer beat whose GOOD window, with a
        late gesture's grace and the slack, has passed by the real time
        behind presentation time `at` without that player's GOOD on it.
        Runs ahead of _close_answers, which drops the beat's ratings."""
        def deadline(b: float) -> float:
            return (self._seq.time_at(b + TAP_WINDOW_BEATS)
                    + JUDGE_DELAY_S + LATE_GRACE_S + JUDGE_SLACK_S)

        for cycle, (beat, gesture) in self._due(
                "_miss_pos", self._cycle_answers, deadline,
                at - self.cue_horizon):
            seat = GESTURE_SEATS[gesture]
            owner = self._seats[seat]
            ratings = self._open_ratings.get(
                (cycle * CYCLE_BEATS + beat, gesture), {})
            if owner is None or ratings.get(owner) != GOOD:
                self._failed.add((cycle, seat))

    def _player_light_cues(self, seat: int, level: int, hold: float,
                           at: float) -> list:
        """`seat`'s player light at `level` (0..255) on every tower."""
        rgb = tuple(round(c * level / 255) for c in PLAYER_LIGHT_RGB[seat])
        return [PixelFlashCue(tower, PLAYER_LIGHT_PIXEL + seat, rgb + (0,),
                              hold, when=at)
                for tower in sorted(self._towers)]

    def _player_light_steps(self, at: float) -> list:
        """The player lights at `at`: all three relit full as each measure
        begins, the light delay behind its downbeat; a light whose player
        has failed the measure shown dims off over PLAYER_LIGHT_DIM_S, the
        last step lapsing dark at the dim's end. A lit light is sent when
        its level moved, and renewed every PLAYER_LIGHT_REFRESH_S, which
        also picks up a tower that joins late. Nothing once the game is over."""
        if self._over:
            return []
        delay = self._light_delay()
        cycle = self._light_cycle
        while ((self._mode != "game" or cycle + 1 < GAME_CYCLES)
               and self._seq.time_at((cycle + 1) * CYCLE_BEATS) + delay <= at):
            cycle += 1
        if cycle != self._light_cycle:
            self._light_cycle = cycle
            self._light_dims.clear()
            self._light_sent.clear()
            self._failed = {f for f in self._failed if f[0] >= cycle}
        if cycle < 0:
            return []
        refresh = at >= self._light_refresh_at
        if refresh:
            self._light_refresh_at = at + PLAYER_LIGHT_REFRESH_S
        out: list = []
        for seat in range(len(PLAYER_LIGHT_RGB)):
            if (cycle, seat) in self._failed and seat not in self._light_dims:
                self._light_dims[seat] = at
            start = self._light_dims.get(seat)
            if start is None:
                level, hold = 255, PLAYER_LIGHT_HOLD_S
            else:
                t = at - start
                level = fade_value(t, PLAYER_LIGHT_DIM_S)
                hold = PLAYER_LIGHT_DIM_S - t
            if level == 0:
                self._light_sent[seat] = 0
                continue
            if level == self._light_sent.get(seat) and not (
                    refresh and start is None):
                continue
            self._light_sent[seat] = level
            out += self._player_light_cues(seat, level, hold, at)
        return out

    def _player_lights_clear(self, at: float) -> list:
        """Every player light black for PLAYER_LIGHT_CLEAR_S, so none waits
        for its paint to lapse when the game ends."""
        return [cue for seat in range(len(PLAYER_LIGHT_RGB))
                for cue in self._player_light_cues(seat, 0,
                                                   PLAYER_LIGHT_CLEAR_S, at)]

    def _blink(self, dev: str, gesture: str, at: float) -> list:
        """Start `dev`'s blink in `gesture`'s BLINK_RGB at `at`, from full."""
        rgb = BLINK_RGB[gesture]
        self._flashes[dev] = (at, 255, rgb)
        return self._flash_cues(dev, 255, 0.0, at, rgb)

    def _flash_step(self, at: float) -> list:
        """Each shroom's blink at its fade's level `at`, sent only when the
        level moved; the last step lapses dark at the fade's end."""
        out: list = []
        for dev, (start, sent, rgb) in sorted(self._flashes.items()):
            t = at - start
            value = fade_value(t, FLASH_FADE_S)
            if value == 0:
                del self._flashes[dev]
            elif value != sent:
                self._flashes[dev] = (start, value, rgb)
                out += self._flash_cues(dev, value, t, at, rgb)
        return out

    def _flash_cues(self, dev: str, value: int, t: float, at: float,
                    colour: tuple) -> list:
        """Every LED of `dev` at `colour` scaled to `value`, held to the
        fade's end."""
        rgb = tuple(c * value // 255 for c in colour) + (0,)
        return [PixelFlashCue(dev, px, rgb, FLASH_FADE_S - t, when=at)
                for px in range(FLASH_PIXELS)]

    # -- read-outs --------------------------------------------------------

    def score(self, dev: str) -> float:
        """`dev`'s mean points over the answer beats for its own gesture
        closed since Start."""
        if not self._owed.get(dev):
            return 0.0
        return self._earned.get(dev, 0.0) / self._owed[dev]

    def ratings(self, dev: str) -> dict[str, int]:
        """`dev`'s GOOD and BAD counts over its gestures judged since
        Start."""
        return dict(self._ratings.get(dev, dict.fromkeys(RATINGS, 0)))

    def status(self) -> dict:
        return {"music": self._music,
                **self._chosen,
                "state": ("over" if self._over else
                          "playing" if self._started else "waiting"),
                **({"stage": self._stage,
                    "level": self._level,
                    "level right": f"{self._level_right}/{LEVEL_MEASURES}",
                    "measure": f"{self._measures_decided}/{GAME_CYCLES}"}
                   if self._mode == "game" else {}),
                "tracks": f"{self._tracks_in}/{len(MUSICS[self._music])}",
                "tower": sorted(self._towers),
                "shrooms": sorted(self._shrooms),
                "light delay": f"{self._light_delay() * 1000:+.1f} ms",
                **{f"player{n}": dev
                   for n, dev in enumerate(self._seats, start=1)
                   if dev is not None},
                "progress": f"{self._progress}/{PROGRESS_FULL}",
                **{f"score {dev}": round(self.score(dev), 3)
                   for dev in sorted(self._playing())},
                **{f"rating {dev}": " ".join(
                       f"{r} {n}" for r, n in self.ratings(dev).items())
                   for dev in sorted(self._playing())}}
