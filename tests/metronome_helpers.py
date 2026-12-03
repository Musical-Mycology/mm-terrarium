"""Shared helpers for the MetronomeBit 2.0.0 tests: build the Bit from the
registry, seat its devices, press Start, tick fires() as the engine does and
send the player's gestures as Control does."""

from bits.metronome.lights import GAIN_CC
from bits.metronome.metronome_bit import ANSWER_OFF, round_start
from control.beat_judge import JUDGE_DELAY_S
from control.bit_registry import BitRegistry
from control.cues import FireFunction, LightCue

NAME = "MetronomeBit"
TICK = 1.0 / 44
START_AT = 10.0                 # when the tests press Start
BEAT0 = START_AT + 0.5          # grid beat 0, half a second after Start
DEVTOWER = "devtower1"
PLAYER = "ie1"
BEAT_S0 = 0.75                  # one beat at the starting 80 BPM
HORIZON = 0.060                 # the cue horizon the judging tests run with


def build():
    """A MetronomeBit built from the registry, as the engine loads it."""
    reg = BitRegistry.discover()
    assert NAME in reg.packages, reg.errors
    return reg.bit_class(NAME)(reg.resolve_config(NAME, {}))


def joined(devtower=True, player=True, horizon=0.0):
    """A built Bit with devtower1 and ie1 seated (either can be left out),
    its cue horizon `horizon`."""
    bit = build()
    bit.cue_horizon = horizon
    if devtower:
        bit.on_join(DEVTOWER, "devtower")
    if player:
        bit.on_join(PLAYER, "player")
    return bit


def press_start(bit, at=START_AT):
    """Press the Console's Start; the handler's list, or its refusal."""
    return bit.actions()["start"][1](at)


def started(**seats):
    """joined(**seats) with Start pressed at START_AT."""
    bit = joined(**seats)
    out = press_start(bit)
    assert isinstance(out, list), out
    return bit


def time_of(bit, beat):
    """Grid beat `beat`'s time on the Bit's own sequencer."""
    return bit._seq.time_at(beat)


def tick(bit, beats, start_beat=0.0):
    """Call fires(at) every TICK from `start_beat`'s time until `beats`
    beats past it; everything returned, in order."""
    t0 = time_of(bit, start_beat)
    out, i = [], 0
    while bit._seq.beat_at(t0 + i * TICK) <= start_beat + beats:
        out += bit.fires(t0 + i * TICK)
        i += 1
    return out


def fired(cues):
    """The FireFunctions among `cues`, as (name, dev, at)."""
    return [(c.name, c.dev, c.at) for c in cues if isinstance(c, FireFunction)]


# -- judging ------------------------------------------------------------------

def beat80(b):
    """Grid beat b's time while the tempo is still the starting 80 BPM."""
    return BEAT0 + b * BEAT_S0


def names(cues):
    """The FireFunctions among `cues`, as a set of (name, dev)."""
    return {(n, d) for n, d, _ in fired(cues)}


def count(cues, name):
    """How many FireFunctions named `name` are among `cues`."""
    return sum(1 for n, _, _ in fired(cues) if n == name)


def times(cues, name):
    """The `at` of every FireFunction named `name` among `cues`, in order."""
    return [at for n, _, at in fired(cues) if n == name]


def run_until(bit, t):
    """Tick fires() every TICK from the last tick (or Start) up to and
    including `t`; everything returned, in order."""
    at = max(bit._now, START_AT) + TICK
    out = []
    while at < t:
        out += bit.fires(at)
        at += TICK
    return out + bit.fires(t)


def at_answer(horizon=HORIZON, **seats):
    """started(**seats) with cue horizon `horizon`, ticked to half a beat
    before round 0's answer measure."""
    bit = joined(horizon=horizon, **seats)
    assert isinstance(press_start(bit), list)
    run_until(bit, beat80(round_start(0) + ANSWER_OFF - 0.5))
    return bit


def gesture(bit, verb, moment, dev=PLAYER):
    """`dev`'s `verb` made at `moment`, as Control hands it to the Bit: at
    the moment plus the Bit's cue horizon."""
    return bit.verb_handlers()[verb](dev, [dev], moment + bit.cue_horizon)


def answer_time(bit, r, k):
    """Round r's answer beat k (0 to 3) as judged: its grid time plus the
    judge delay. Round r's first downbeat must have been walked."""
    return time_of(bit, round_start(r) + ANSWER_OFF + k) + JUDGE_DELAY_S


def answer_on_beat(bit, verbs, r=0):
    """Make verbs[k] dead on round r's answer beat k (None leaves beat k
    silent), with no ticking: round r's first downbeat must have been
    walked. The handlers' cues, in order."""
    out = []
    for k, verb in enumerate(verbs):
        if verb is not None:
            out += gesture(bit, verb, answer_time(bit, r, k))
    return out


def play_round(bit, r, verbs):
    """Tick to round r's first downbeat, then make verbs[k] dead on answer
    beat k (None leaves beat k silent); the handlers' cues, in order."""
    run_until(bit, time_of(bit, round_start(r)))
    return answer_on_beat(bit, verbs, r)


# -- tilt ---------------------------------------------------------------------

def tilt(bit, angle, moment=None, dev=PLAYER):
    """`dev`'s tilt of `angle` degrees made at `moment` (by default the last
    tick), as Control hands it to the Bit: at the moment plus the Bit's cue
    horizon. The handler's cues."""
    if moment is None:
        moment = bit._now
    return bit.verb_handlers()["tilt"](dev, [dev, angle],
                                       moment + bit.cue_horizon)


def gains(cues):
    """The gain lane LightCues among `cues`, as (dev, value, when)."""
    return [(c.dev, c.data2, c.when) for c in cues
            if isinstance(c, LightCue) and c.data1 == GAIN_CC]


def gain(cues):
    """The one gain value the gain LightCues among `cues` send (every one
    must agree), or None with none."""
    values = {v for _, v, _ in gains(cues)}
    assert len(values) <= 1, values
    return next(iter(values), None)


def run_cues_until(bit, t):
    """run_until under the name the tilt tests use."""
    return run_until(bit, t)


def run_cues_between(bit, t0, t1):
    """Tick up to `t0`, dropping what comes out, then on to `t1`; what the
    second stretch returned, in order."""
    run_until(bit, t0)
    return run_until(bit, t1)
