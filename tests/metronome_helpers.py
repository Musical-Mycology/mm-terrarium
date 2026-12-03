"""Shared helpers for the MetronomeBit 2.0.0 tests: build the Bit from the
registry, seat its devices, press Start and tick fires() as the engine does."""

from control.bit_registry import BitRegistry
from control.cues import FireFunction

NAME = "MetronomeBit"
TICK = 1.0 / 44
START_AT = 10.0                 # when the tests press Start
BEAT0 = START_AT + 0.5          # grid beat 0, half a second after Start
DEVTOWER = "devtower1"
PLAYER = "ie1"


def build():
    """A MetronomeBit built from the registry, as the engine loads it."""
    reg = BitRegistry.discover()
    assert NAME in reg.packages, reg.errors
    return reg.bit_class(NAME)(reg.resolve_config(NAME, {}))


def joined(devtower=True, player=True):
    """A built Bit with devtower1 and ie1 seated (either can be left out)."""
    bit = build()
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
