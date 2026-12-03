"""MetronomeBit 2.0.0: a single-player, unscored test Bit for Lux Aeterna's
effect presets.

One Tuneshroom player (an ie<N> device, the `player` role) and one Dev Tower
(a devtower<N> device, the `devtower` role), both unscored JAM roles of
capacity 1, sorted by dev id in admits() as BeatsBit does; anything else
falls through to its own solo role. The role is `devtower`, not `tower`,
because the MIDITEST Room's fixture is already called `tower`.

Every light is a Lux Aeterna preset instance (lights.py's PLAYER_LIGHT and
DEVTOWER_LIGHT) driven through a declared Function (lights.function_table).
The music plays from the MIDITEST Room's flsyn: three parts, the General
MIDI drum kit, synth bass 1 and a saw lead, each with a cc 7 volume lane.

This is the package skeleton: roles, manifests, lights and the base
Function table. The beat grid, judging, endings and tilt come later
(docs/superpowers/specs/2026-12-02-metronome-lux-test-bit-design.md).
"""

from __future__ import annotations

import re

from control.bit import Bit
from control.functions import FunctionTable
from control.roles import Role, RoleClass, RoleTable

from .lights import DEVTOWER_LIGHT, DEVTOWER_ZONES, PLAYER_LIGHT, function_table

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


class MetronomeBit(Bit):
    version = "2.0.0"
    room_types = {"MIDITEST"}

    def __init__(self, config=None) -> None:
        super().__init__(config)
        self.player: str | None = None      # the seated ie<N>
        self.devtower: str | None = None    # the seated devtower<N>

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
        # A device rejoining into another role gives up the seat it held.
        if self.player == dev:
            self.player = None
        if self.devtower == dev:
            self.devtower = None
        if role_name == "player":
            self.player = dev
        elif role_name == "devtower":
            self.devtower = dev
