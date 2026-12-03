"""tests/test_metronome_declarations.py: MetronomeBit 2.0.0's package,
roles, Room manifest, Lux Aeterna light manifests and base Function table."""

from pathlib import Path

import pytest

from bits.metronome.lights import (
    DEVTOWER_LIGHT,
    DEVTOWER_ZONES,
    DT_RAINBOW_LEVEL,
    DT_RESP_TRIG,
    DT_VERDICT_TRIG,
    GAIN_CC,
    HUE,
    PL_RAINBOW_LEVEL,
    PLAYER_LIGHT,
)
from control.bit_registry import BitRegistry
from control.cues import TARGET
from control.engine import GameServer
from control.functions import ConditionSource, FunctionTarget, validate_function_table
from control.midifile import read_midi_file
from control.role_config import validate_role_declarations
from control.roles import RoleClass

NAME = "MetronomeBit"


def _bit():
    reg = BitRegistry.discover()
    assert NAME in reg.packages, reg.errors
    return reg.bit_class(NAME)(reg.resolve_config(NAME, {}))


def _resolve(manifest, cap):
    from luxaeterna.synth.binding import resolve
    from luxaeterna.synth.manifest import LightManifest
    from luxaeterna.synth.session import build_session

    parsed = LightManifest.from_dict(manifest)
    assert len(parsed.instruments) == len(manifest["instruments"])
    for decl in parsed.instruments:
        binding = resolve(decl, cap)
        # every lane routed: none refused as unknown, none shadowed
        assert set(binding.routes) == {lane.source for lane in decl.lanes}
        assert len(decl.lanes) == len(binding.routes)
    build_session(parsed, cap)


def _lane(manifest, target, instrument, dest, **params):
    """The cc number of the one `dest` lane on the one instrument matching."""
    found = [i for i in manifest["instruments"]
             if i["target"] == target and i["instrument"] == instrument
             and all(i.get("params", {}).get(k) == v for k, v in params.items())]
    assert len(found) == 1, found
    lanes = [lane["source"] for lane in found[0]["lanes"] if lane["dest"] == dest]
    assert len(lanes) == 1, found[0]
    return int(lanes[0].removeprefix("cc:"))


def _cc(x: float) -> int:
    return round(x * 127)


def test_manifest():
    reg = BitRegistry.discover()
    cfg = reg.resolve_config(NAME, {})
    assert cfg.identity.version == "2.0.0"
    assert cfg.identity.kind == "tool"
    assert cfg.launch.room_types == ("MIDITEST",)
    assert cfg.launch.default_room_type == "MIDITEST"
    assert cfg.launch.default_join_role == "player"
    assert cfg.node_for("player") == "METRO_PLAYER_NODE"
    assert cfg.node_for("devtower") == "METRO_DEVTOWER_NODE"
    assert cfg.start.when == "immediate"
    assert cfg.rhythm is None
    for key in ("drums", "drums_half", "bass"):
        assert cfg.asset_path(key).is_file()


def test_placeholder_midi_is_one_measure_of_what_the_brief_asks():
    cfg = BitRegistry.discover().resolve_config(NAME, {})

    def onsets(key):
        mf = read_midi_file(cfg.asset_path(key))
        assert mf.loop_beats() == 4.0
        return [(e.beat, e.data1) for e in mf.events
                if e.status & 0xF0 == 0x90 and e.data2 > 0]

    assert onsets("drums") == [(0.0, 36), (1.0, 36), (2.0, 36), (3.0, 36)]
    assert onsets("drums_half") == [(0.0, 36), (2.0, 36)]
    assert onsets("bass") == [(0.0, 36)]
    bass = read_midi_file(cfg.asset_path("bass"))
    assert [e.beat for e in bass.events if e.status & 0xF0 == 0x80] == [4.0]


def test_roles_are_unscored_single_seats_and_validate():
    table = _bit().role_table
    validate_role_declarations(table)
    assert set(table.roles) == {"player", "devtower"}
    for name in ("player", "devtower"):
        role = table.roles[name]
        assert role.role_class is RoleClass.JAM
        assert role.scored is False and role.capacity == 1
    player, devtower = table.roles["player"], table.roles["devtower"]
    assert player.uses == ["tap", "swing", "squeeze", "tilt"]
    assert player.breath is False
    assert player.light_manifest == PLAYER_LIGHT
    assert devtower.breath is False
    assert devtower.zones == DEVTOWER_ZONES
    assert devtower.light_manifest == DEVTOWER_LIGHT
    assert table.node_map == {"METRO_PLAYER_NODE": ["player"],
                              "METRO_DEVTOWER_NODE": ["devtower"]}


def test_bit_loads_in_a_game_server():
    # load_bit validates the role table and the function table together.
    gs = GameServer({NAME: type(_bit())})
    gs.load_bit(NAME)


def test_constructs_with_no_config():
    bit = type(_bit())()
    assert bit.config is None
    assert set(bit.role_table.roles) == {"player", "devtower"}


def test_admits_sorts_by_device_id():
    bit = _bit()
    assert bit.admits("ie3", "player") and not bit.admits("ie3", "devtower")
    assert bit.admits("devtower1", "devtower") and not bit.admits("devtower1", "player")
    assert not bit.admits("sim-room-1", "player")
    assert not bit.admits("sim-room-1", "devtower")


def test_on_join_remembers_the_devices_by_role():
    bit = _bit()
    bit.on_join("ie2", "player")
    bit.on_join("devtower1", "devtower")
    assert bit.player == "ie2" and bit.devtower == "devtower1"
    bit.on_join("ie2", "solo")      # rejoined into another role
    assert bit.player is None and bit.devtower == "devtower1"


def test_room_manifests_are_three_flsyn_parts_with_volume():
    light, ugen = _bit().room_manifests()
    assert light == {}
    volume = [{"source": "cc:7", "dest": "cc:7"}]
    assert ugen == {"instruments": [
        {"instrument": "flsyn", "drums": True, "lanes": volume},
        {"instrument": "flsyn", "program": 38, "lanes": volume},
        {"instrument": "flsyn", "program": 81, "lanes": volume},
    ]}


def test_both_light_manifests_resolve_in_luxaeterna():
    pytest.importorskip("luxaeterna")
    from harness.device_bridge import zoned_capability
    from luxaeterna.synth.capability import shroom_capability
    # The Tower's surface is its Role.zones on its 196 px frame; the
    # player's role has no zones, so it gets DeviceBridge's default surface,
    # shroom_capability() (ring, stem, primary), as in production.
    _resolve(DEVTOWER_LIGHT, zoned_capability("devtower1", DEVTOWER_ZONES, 196))
    _resolve(PLAYER_LIGHT, shroom_capability("ie1"))


def test_devtower_zones_tile_the_tower():
    assert DEVTOWER_ZONES == (("bar", 0, 100), ("resp1", 100, 24),
                              ("resp2", 124, 24), ("resp3", 148, 24),
                              ("resp4", 172, 24))


def test_lane_numbers_are_unique_per_device_except_gain():
    for manifest in (PLAYER_LIGHT, DEVTOWER_LIGHT):
        lanes = [lane for i in manifest["instruments"] for lane in i["lanes"]]
        sources = [lane["source"] for lane in lanes
                   if lane["source"] != f"cc:{GAIN_CC}"]
        assert len(sources) == len(set(sources))
        # the gain cc drives gain and nothing else
        assert all(lane["dest"] == "gain" for lane in lanes
                   if lane["source"] == f"cc:{GAIN_CC}")


def test_lanes_avoid_the_reserved_controllers():
    # cc 7 is the music's volume, cc 11 Control's breath, cc 74 the lobby hue.
    for manifest in (PLAYER_LIGHT, DEVTOWER_LIGHT):
        for i in manifest["instruments"]:
            for lane in i["lanes"]:
                assert lane["source"] not in ("cc:7", "cc:11", "cc:74")


def _owning(manifest, cc):
    """The one instrument in `manifest` with a lane on `cc`."""
    found = [i for i in manifest["instruments"]
             if any(lane["source"] == f"cc:{cc}" for lane in i["lanes"])]
    assert len(found) == 1, (cc, found)
    return found[0]


def test_gain_lane_on_every_effect_but_rainbow_verdict_and_responders():
    # Named by their own lanes: the Tower's verdict, resp1..resp4 and
    # rainbow, and the player's rainbow.
    ungained = {
        id(PLAYER_LIGHT): [_owning(PLAYER_LIGHT, PL_RAINBOW_LEVEL)],
        id(DEVTOWER_LIGHT): [_owning(DEVTOWER_LIGHT, cc) for cc in
                             (DT_VERDICT_TRIG, *DT_RESP_TRIG, DT_RAINBOW_LEVEL)],
    }
    for manifest in (PLAYER_LIGHT, DEVTOWER_LIGHT):
        bare = ungained[id(manifest)]
        for i in manifest["instruments"]:
            gain = [lane for lane in i["lanes"] if lane["dest"] == "gain"]
            if any(i is b for b in bare):
                assert gain == [], i
            else:
                assert gain == [{"source": f"cc:{GAIN_CC}", "dest": "gain"}], i


def test_instrument_table():
    def rows(manifest):
        return sorted((i["instrument"], i["target"],
                       tuple(sorted((k, v) for k, v in i.get("params", {}).items()
                                    if k != "seed")),
                       tuple(sorted(lane["dest"] for lane in i["lanes"])))
                      for i in manifest["instruments"])

    assert rows(DEVTOWER_LIGHT) == sorted([
        ("flash", "primary", (("decay", 0.15), ("white", 1.0)), ("gain", "trigger")),
        ("flash", "primary", (("decay", 0.25),), ("hue", "trigger")),
        ("flash", "bar", (("decay", 0.15), ("white", 1.0)), ("gain", "trigger")),
        *[("flash", f"resp{k}", (("decay", 0.3), ("hold", -1)), ("hue", "trigger"))
          for k in range(1, 5)],
        ("fill", "bar", (), ("fraction", "gain", "hue", "white")),
        ("sweep", "bar", (("direction", "up"), ("duration", 0.5)), ("gain", "hue", "trigger")),
        ("sweep", "bar", (("direction", "down"), ("duration", 0.5)), ("gain", "hue", "trigger")),
        ("sparkle", "primary", (), ("density", "gain", "hue", "white")),
        ("chase", "primary", (("rate", 8.0), ("segments", 8)), ("gain", "hue", "trigger")),
        ("rainbow", "primary", (("level", 0.0),), ("level",)),
    ])
    assert rows(PLAYER_LIGHT) == sorted([
        ("flash", "primary", (("decay", 0.15), ("white", 1.0)), ("gain", "trigger")),
        ("flash", "primary", (("decay", 0.3),), ("gain", "hue", "trigger")),
        ("flash", "primary", (("attack", 0.4), ("decay", 0.6), ("hold", 0.2)),
         ("gain", "hue", "trigger")),
        ("sweep", "ring", (("duration", 0.4),), ("gain", "hue", "trigger")),
        ("sparkle", "primary", (), ("density", "gain", "hue", "white")),
        ("rainbow", "primary", (("level", 0.0),), ("level",)),
    ])


def test_each_sparkle_has_its_own_seed():
    seeds = [i["params"]["seed"] for m in (PLAYER_LIGHT, DEVTOWER_LIGHT)
             for i in m["instruments"] if i["instrument"] == "sparkle"]
    assert len(seeds) == 2 and len(set(seeds)) == 2


def test_no_note_lanes_and_no_hand_painting():
    for manifest in (PLAYER_LIGHT, DEVTOWER_LIGHT):
        assert all(lane["source"] != "note"
                   for i in manifest["instruments"] for lane in i["lanes"])
    src = "".join(p.read_text() for p in Path("bits/metronome").glob("*.py"))
    assert "PixelFlashCue" not in src and "SolidCue" not in src


def test_hues():
    assert HUE == {"tap": 0.83, "swing": 0.17, "squeeze": 0.50,
                   "hit": 0.33, "miss": 0.0}


def test_function_table_has_the_base_effects_and_validates():
    bit = _bit()
    table = bit.function_table
    names = set(table.functions)
    assert {"beat_dt", "barpulse_dt", "pulse_pl", "beat_pl", "hit_dt", "miss_dt", "resp_clear_dt",
            "tap_pl", "swing_pl", "squeeze_pl", "miss_pl",
            "idle_tap_pl", "idle_swing_pl", "idle_squeeze_pl"} <= names
    assert {f"resp{k}_{v}_dt" for k in range(1, 5) for v in ("hit", "miss")} <= names
    validate_function_table(table, set(bit.verb_handlers()))
    for fn in table.functions.values():
        assert fn.target is FunctionTarget.DEVICE
        assert fn.condition.source is ConditionSource.BIT_ADJUDICATED
        assert fn.script, fn.name
        for step in fn.script:
            assert step.offset == 0.0
            dev, status, _, _ = step.cue
            assert dev == TARGET and status == 0xB0


def _steps(name):
    fn = _bit().function_table.functions[name]
    return [step.cue[2:] for step in fn.script]


def test_tower_functions_drive_their_lanes():
    t = DEVTOWER_LIGHT
    assert _steps("beat_dt") == [(_lane(t, "primary", "flash", "trigger", decay=0.15), 127)]
    assert _steps("barpulse_dt") == [(_lane(t, "bar", "flash", "trigger"), _cc(0.2))]
    vhue = _lane(t, "primary", "flash", "hue", decay=0.25)
    vtrig = _lane(t, "primary", "flash", "trigger", decay=0.25)
    assert _steps("hit_dt") == [(vhue, _cc(0.33)), (vtrig, 127)]
    assert _steps("miss_dt") == [(vhue, 0), (vtrig, 127)]
    clear = []
    for k in range(1, 5):
        rhue = _lane(t, f"resp{k}", "flash", "hue")
        rtrig = _lane(t, f"resp{k}", "flash", "trigger")
        assert _steps(f"resp{k}_hit_dt") == [(rhue, _cc(0.33)), (rtrig, 127)]
        assert _steps(f"resp{k}_miss_dt") == [(rhue, 0), (rtrig, 127)]
        clear.append((rtrig, 0))
    assert _steps("resp_clear_dt") == clear


def test_player_functions_drive_their_lanes():
    p = PLAYER_LIGHT
    assert _steps("pulse_pl") == [
        (_lane(p, "primary", "flash", "trigger", decay=0.15), _cc(0.2))]
    assert _steps("beat_pl") == [
        (_lane(p, "primary", "flash", "trigger", decay=0.15), 127)]
    hit_hue = _lane(p, "primary", "flash", "hue", decay=0.3)
    hit = _lane(p, "primary", "flash", "trigger", decay=0.3)
    sweep_hue = _lane(p, "ring", "sweep", "hue")
    sweep = _lane(p, "ring", "sweep", "trigger")
    swell_hue = _lane(p, "primary", "flash", "hue", decay=0.6)
    swell = _lane(p, "primary", "flash", "trigger", decay=0.6)
    for prefix, level in (("", 127), ("idle_", _cc(0.3))):
        assert _steps(f"{prefix}tap_pl") == [(hit_hue, _cc(0.83)), (hit, level)]
        assert _steps(f"{prefix}swing_pl") == [(sweep_hue, _cc(0.17)), (sweep, level)]
        assert _steps(f"{prefix}squeeze_pl") == [(swell_hue, _cc(0.50)), (swell, level)]
    assert _steps("miss_pl") == [(hit_hue, 0), (hit, _cc(0.3))]


GAIN_FUNCTIONS = {"gain_20": 25, "gain_60": 76, "gain_100": 127}


def test_every_function_writes_only_its_own_surfaces_lanes():
    """Over the whole table, so every Function added later is covered: a
    `_dt` step's cc is a lane on the Dev Tower, a `_pl` step's a lane on the
    player, and no Function writes the gain lane but the three tilt-level
    Functions, which write it and nothing else."""
    def sources(manifest):
        return {int(lane["source"].removeprefix("cc:"))
                for i in manifest["instruments"] for lane in i["lanes"]}

    surfaces = {"_dt": sources(DEVTOWER_LIGHT), "_pl": sources(PLAYER_LIGHT)}
    for fn in _bit().function_table.functions.values():
        if fn.name in GAIN_FUNCTIONS:
            assert [step.cue[2] for step in fn.script] == [GAIN_CC], fn.name
            continue
        suffix = fn.name[-3:]
        assert suffix in surfaces, fn.name
        for step in fn.script:
            cc = step.cue[2]
            assert cc in surfaces[suffix], (fn.name, cc)
            assert cc != GAIN_CC, fn.name


def test_the_tilt_levels_fire_as_functions_on_either_device():
    """Spec section 5: the tilt level is a Function. Each writes the 7-bit
    gain round(level * 127) gives, on the gain lane both devices carry."""
    table = _bit().function_table.functions
    assert {n for n in table if n.startswith("gain_")} == set(GAIN_FUNCTIONS)
    for name, value in GAIN_FUNCTIONS.items():
        assert _steps(name) == [(GAIN_CC, value)]
        assert table[name].target is FunctionTarget.DEVICE
    from bits.metronome.rounds import tilt_level
    assert [round(tilt_level(a) * 127) for a in (0, 40, 80)] == [25, 76, 127]
    for manifest in (PLAYER_LIGHT, DEVTOWER_LIGHT):
        assert any(lane == {"source": f"cc:{GAIN_CC}", "dest": "gain"}
                   for i in manifest["instruments"] for lane in i["lanes"])


def test_no_dev_tower_lane_is_outside_cc_32_to_56():
    for i in DEVTOWER_LIGHT["instruments"]:
        for lane in i["lanes"]:
            cc = int(lane["source"].removeprefix("cc:"))
            assert cc == GAIN_CC or 32 <= cc <= 56, (i, lane)
