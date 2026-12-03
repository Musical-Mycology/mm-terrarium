"""MetronomeBit's light declarations: every light is a Lux Aeterna preset
instance driven by cc lanes, and every effect a declared Function.

Two surfaces. The player's Tuneshroom: its role declares no Role.zones, so
DeviceLinkAgent builds its DeviceBridge with no capability of its own and
the bridge falls back to luxaeterna's shroom_capability() (12 px: `ring`
pixels 0 to 7, `stem` 8 to 11, `primary` all twelve). And the Dev Tower (196 px, DEVTOWER_ZONES: the 100-pixel `bar` then four
24-pixel responders, the whole Tower `primary`).

Lane numbers. Each trigger, hue, white, fraction, density, rate and level
lane has its own cc, unique on its device: the player's lanes are cc 21 to
31 and the Dev Tower's cc 32 to 56, so a Function fired at the wrong
surface lands on no lane. GAIN_CC (cc 20) is the one exception: it is the
`gain` lane of every flash, fill, sweep, sparkle and chase on both devices
(bar the Tower's verdict flash and responders), so one cc scales a whole
surface (Lux Aeterna keeps every instrument's route for the same cc). Every
number stays clear of what the device path already uses: cc 7 (volume), cc
11 (Control's breath), cc 64 (sustain) and cc 74 (the lobby's hue).

A cc value is d2 / 127 at the preset, so a level or hue x is sent as
round(x * 127). A trigger above 0 fires its envelope at that level; a 0
releases a latched one. A Function that colours then fires is two cc steps
in that order at the same offset. See luxaeterna docs/presets.md.
"""

from __future__ import annotations

from control.cues import TARGET
from control.functions import (
    Condition,
    ConditionSource,
    Function,
    FunctionTable,
    FunctionTarget,
    ScriptStep,
)

DEVTOWER_ZONES = (("bar", 0, 100), ("resp1", 100, 24), ("resp2", 124, 24),
                  ("resp3", 148, 24), ("resp4", 172, 24))
RESPONDERS = 4

# Hue per gesture and per verdict, 0 to 1 around the wheel.
HUE = {"tap": 0.83, "swing": 0.17, "squeeze": 0.50, "hit": 0.33, "miss": 0.0}

CC = 0xB0
FULL = 1.0          # a trigger at full level
DIM = 0.2           # the dim bar and shroom pulse
QUIET = 0.3         # a miss, or a gesture nobody judges

GAIN_CC = 20        # every surface's one gain lane

# The player's lanes.
PL_PULSE_TRIG = 21
PL_HIT_TRIG = 22
PL_HIT_HUE = 23
PL_SWELL_TRIG = 24
PL_SWELL_HUE = 25
PL_SWEEP_TRIG = 26
PL_SWEEP_HUE = 27
PL_SPARKLE_DENSITY = 28
PL_SPARKLE_HUE = 29
PL_SPARKLE_WHITE = 30
PL_RAINBOW_LEVEL = 31

# The Dev Tower's lanes.
DT_BEAT_TRIG = 32
DT_VERDICT_TRIG = 33
DT_VERDICT_HUE = 34
DT_BARPULSE_TRIG = 35
# Responder k (1..4): trigger DT_RESP_TRIG[k - 1], hue DT_RESP_HUE[k - 1].
DT_RESP_TRIG = (36, 38, 40, 42)
DT_RESP_HUE = (37, 39, 41, 43)
DT_BARFILL_FRACTION = 44
DT_BARFILL_HUE = 45
DT_BARFILL_WHITE = 46
DT_SWEEP_UP_TRIG = 47
DT_SWEEP_UP_HUE = 48
DT_SWEEP_DOWN_TRIG = 49
DT_SWEEP_DOWN_HUE = 50
DT_SPARKLE_DENSITY = 51
DT_SPARKLE_HUE = 52
DT_SPARKLE_WHITE = 53
DT_CHASE_TRIG = 54
DT_CHASE_HUE = 55
DT_RAINBOW_LEVEL = 56

# Each sparkle its own seed, so the two surfaces never twinkle alike.
PL_SPARKLE_SEED = 1
DT_SPARKLE_SEED = 2


def _lane(cc: int, dest: str) -> dict:
    return {"source": f"cc:{cc}", "dest": dest}


def _inst(instrument: str, target: str, params: dict, lanes: dict,
          gain: bool = True) -> dict:
    """One manifest instrument; `lanes` is {dest: cc}, plus the shared gain
    lane unless `gain` is False."""
    out = [_lane(cc, dest) for dest, cc in lanes.items()]
    if gain:
        out.append(_lane(GAIN_CC, "gain"))
    return {"instrument": instrument, "target": target, "params": params,
            "lanes": out}


PLAYER_LIGHT: dict = {"instruments": [
    _inst("flash", "primary", {"white": 1.0, "decay": 0.15},
          {"trigger": PL_PULSE_TRIG}),                              # pulse
    _inst("flash", "primary", {"decay": 0.3},
          {"trigger": PL_HIT_TRIG, "hue": PL_HIT_HUE}),             # hit
    _inst("flash", "primary", {"attack": 0.4, "hold": 0.2, "decay": 0.6},
          {"trigger": PL_SWELL_TRIG, "hue": PL_SWELL_HUE}),         # swell
    _inst("sweep", "ring", {"duration": 0.4},
          {"trigger": PL_SWEEP_TRIG, "hue": PL_SWEEP_HUE}),         # sweep
    _inst("sparkle", "primary", {"seed": PL_SPARKLE_SEED},
          {"density": PL_SPARKLE_DENSITY, "hue": PL_SPARKLE_HUE,
           "white": PL_SPARKLE_WHITE}),                             # sparkle
    _inst("rainbow", "primary", {"level": 0.0},
          {"level": PL_RAINBOW_LEVEL}, gain=False),                 # rainbow
]}

DEVTOWER_LIGHT: dict = {"instruments": [
    _inst("flash", "primary", {"white": 1.0, "decay": 0.15},
          {"trigger": DT_BEAT_TRIG}),                               # beat
    _inst("flash", "primary", {"decay": 0.25},
          {"trigger": DT_VERDICT_TRIG, "hue": DT_VERDICT_HUE},
          gain=False),                                              # verdict
    _inst("flash", "bar", {"white": 1.0, "decay": 0.15},
          {"trigger": DT_BARPULSE_TRIG}),                           # barpulse
    *[_inst("flash", f"resp{k}", {"hold": -1, "decay": 0.3},
            {"trigger": DT_RESP_TRIG[k - 1], "hue": DT_RESP_HUE[k - 1]},
            gain=False)                                             # resp1..4
      for k in range(1, RESPONDERS + 1)],
    _inst("fill", "bar", {},
          {"fraction": DT_BARFILL_FRACTION, "hue": DT_BARFILL_HUE,
           "white": DT_BARFILL_WHITE}),                             # barfill
    _inst("sweep", "bar", {"duration": 0.5, "direction": "up"},
          {"trigger": DT_SWEEP_UP_TRIG, "hue": DT_SWEEP_UP_HUE}),   # sweep_up
    _inst("sweep", "bar", {"duration": 0.5, "direction": "down"},
          {"trigger": DT_SWEEP_DOWN_TRIG, "hue": DT_SWEEP_DOWN_HUE}),  # sweep_down
    _inst("sparkle", "primary", {"seed": DT_SPARKLE_SEED},
          {"density": DT_SPARKLE_DENSITY, "hue": DT_SPARKLE_HUE,
           "white": DT_SPARKLE_WHITE}),                             # sparkle
    _inst("chase", "bar", {"segments": 4},
          {"trigger": DT_CHASE_TRIG, "hue": DT_CHASE_HUE}),         # chase
    _inst("rainbow", "primary", {"level": 0.0},
          {"level": DT_RAINBOW_LEVEL}, gain=False),                 # rainbow
]}


def cc_value(x: float) -> int:
    """A 0..1 level or hue as the cc value the preset reads back as x."""
    return round(min(max(x, 0.0), 1.0) * 127)


def _set(cc: int, x: float) -> ScriptStep:
    return ScriptStep(0.0, (TARGET, CC, cc, cc_value(x)))


def _fn(name: str, description: str, *steps: ScriptStep) -> Function:
    return Function(
        name=name, description=description, target=FunctionTarget.DEVICE,
        condition=Condition(name=name, description=description,
                            source=ConditionSource.BIT_ADJUDICATED),
        script=tuple(steps))


def _functions():
    yield _fn("beat_dt", "Dev Tower: the whole Tower flashes white on a "
              "presentation beat", _set(DT_BEAT_TRIG, FULL))
    yield _fn("barpulse_dt", "Dev Tower: the bar alone gives a dim white "
              "pulse on an answer beat", _set(DT_BARPULSE_TRIG, DIM))
    yield _fn("pulse_pl", "Player: a dim white pulse on the shroom, for the "
              "beat when no Dev Tower is connected", _set(PL_PULSE_TRIG, DIM))
    yield _fn("beat_pl", "Player: a full white pulse on the shroom, for a "
              "presentation beat when no Dev Tower is connected",
              _set(PL_PULSE_TRIG, FULL))
    for verdict, colour in (("hit", "green"), ("miss", "red")):
        yield _fn(f"{verdict}_dt", f"Dev Tower: the whole Tower flashes "
                  f"{colour} for a {verdict}",
                  _set(DT_VERDICT_HUE, HUE[verdict]),
                  _set(DT_VERDICT_TRIG, FULL))
    for k in range(1, RESPONDERS + 1):
        for verdict, colour in (("hit", "green"), ("miss", "red")):
            yield _fn(f"resp{k}_{verdict}_dt", f"Dev Tower: responder {k} "
                      f"holds {colour} for beat {k}'s {verdict} until cleared",
                      _set(DT_RESP_HUE[k - 1], HUE[verdict]),
                      _set(DT_RESP_TRIG[k - 1], FULL))
    yield _fn("resp_clear_dt", "Dev Tower: all four responders release their "
              "verdict colour and fade to dark",
              *[_set(DT_RESP_TRIG[k], 0.0) for k in range(RESPONDERS)])
    gestures = (("tap", "magenta flash", PL_HIT_HUE, PL_HIT_TRIG),
                ("swing", "yellow sweep", PL_SWEEP_HUE, PL_SWEEP_TRIG),
                ("squeeze", "cyan swell", PL_SWELL_HUE, PL_SWELL_TRIG))
    for gesture, effect, hue_cc, trig_cc in gestures:
        yield _fn(f"{gesture}_pl", f"Player: a {gesture} judged a hit plays a "
                  f"full {effect} on the shroom",
                  _set(hue_cc, HUE[gesture]), _set(trig_cc, FULL))
    yield _fn("miss_pl", "Player: a short dim red flash on the shroom for a "
              "miss", _set(PL_HIT_HUE, HUE["miss"]), _set(PL_HIT_TRIG, QUIET))
    for gesture, effect, hue_cc, trig_cc in gestures:
        yield _fn(f"idle_{gesture}_pl", f"Player: a {gesture} nobody judges "
                  f"plays a dim {effect} on the shroom",
                  _set(hue_cc, HUE[gesture]), _set(trig_cc, QUIET))


def function_table() -> FunctionTable:
    """The Bit's declared Functions: every light effect, each a DEVICE-target
    script of cc steps fired by the Bit with FireFunction."""
    return FunctionTable(functions={fn.name: fn for fn in _functions()})
