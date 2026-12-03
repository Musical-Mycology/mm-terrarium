"""MushicaBit: a devtower and up to three tuneshrooms connect, then the Console's Test
button loops music0's three tracks together from the MIDITEST Room (bits/mushica/)."""
import pytest

from control.bit_registry import BitRegistry
from bits.mushica.mushica_bit import (BAR_PIXELS, BEATS_PER_MEASURE, MUSICS,
                                  PLAYER_LIGHT_PIXEL, STAGE_MUSICS,
                                  map_choices, ryb_to_rgb)
from control.cues import ROOM, MusicCue, MusicPurge, PixelFlashCue, PlayCue
from control.role_config import (validate_role_declarations,
                                 validate_ugen_manifest)
from control.terrarium_config import load_terrarium_config

NAME = "MushicaBit"
TICK = 1.0 / 44
BEAT_S = 60.0 / 105.0
LOOP_BEATS = 4                  # one call-and-response cycle: a measure
TAP_RGB = (64, 0, 0)
RESPONDER_FADE_S = 0.5
LIGHT_DELAY_S = 0.0


def _bit():
    reg = BitRegistry.discover()
    assert NAME in reg.packages, reg.errors
    return reg.bit_class(NAME)(reg.resolve_config(NAME, {}))


# The calls the tests play, as the Tap, Swing and Squeeze dropdowns' picks.
BEAT_MAPS = {"beats1": ("tap-1-1", "none", "none"),  # taps 0, 1.5, 3
         "beats2": ("tap-1-1", "swing-1-1", "none"),       # + a swing on 0
         "beats3": ("tap-1-1", "swing-1-1", "squeeze-1-1"),  # + squeezes 0, 3
         "beats4": ("tap-2-1", "swing-1-1", "squeeze-1-1")}  # taps 0,1,1.5,2,3


def _choose(bit, beats):
    for gesture, name in zip(("tap", "swing", "squeeze"), BEAT_MAPS[beats]):
        assert bit.actions()[gesture][1](9.0, name) == []


def _connected(beats="beats1"):
    bit = _bit()
    bit.on_join("devtower1", "tower")
    bit.on_join("ie1", "shroom")
    bit.on_join("ie2", "shroom")
    _choose(bit, beats)
    return bit


def _trio(beats="beats1"):
    """_connected with a third shroom: ie1 taps, ie2 swings, ie3 squeezes."""
    bit = _connected(beats)
    bit.on_join("ie3", "shroom")
    return bit


def _start(bit, at=10.0):
    return bit.actions()["test"][1](at)


def _note_ons(cues):
    return [c for c in cues if isinstance(c, MusicCue)
            and c.status & 0xF0 == 0x90 and c.data2 > 0]


def test_manifest():
    reg = BitRegistry.discover()
    cfg = reg.resolve_config(NAME, {})
    assert cfg.launch.room_types == ("MIDITEST",)
    assert cfg.console.display_name == "Mushica"
    for track in (t for tracks in MUSICS.values() for t in tracks):
        assert cfg.asset_path(track.asset).is_file()
    maps = map_choices(k for k, _ in cfg.assets)
    for gesture, folder in (("tap", "taps"), ("swing", "swings"),
                            ("squeeze", "squeezes")):
        assert maps[gesture], gesture
        for name in maps[gesture]:
            path = cfg.asset_path(name)
            assert path.is_file() and path.parent.name == folder, name
    assert cfg.start.when == "immediate"
    row = next(r for r in reg.list_view(include_hidden=False)
               if r["name"] == NAME)
    assert row["hidden"] is False


def test_role_table_validates():
    validate_role_declarations(_bit().role_table)


def test_console_dropdowns_choose_each_player_music_and_beats_then_start():
    bit = _bit()
    bit.on_join("ie1", "shroom")
    actions = bit.actions()
    assert {name: entry[0] for name, entry in actions.items()} == {
        "player1": "Player 1", "player2": "Player 2", "player3": "Player 3",
        "music": "Music", "tap": "Tap", "swing": "Swing",
        "squeeze": "Squeeze", "test": "Test", "start": "Start"}
    assert {name: tuple(entry[2:]) for name, entry in actions.items()} == {
        "player1": (["ie1"], "ie1"), "player2": (["ie1"], None),
        "player3": (["ie1"], None),
        "music": (["music0", "music1", "music2", "music3"], "music0"),
        "tap": (["none", "tap-1-1", "tap-2-1", "tap-3-1", "tap-3-2"],
                "tap-1-1"),
        "swing": (["none", "swing-1-1", "swing-1-2", "swing-2-1",
                   "swing-3-1", "swing-3-2"], "swing-1-1"),
        "squeeze": (["none", "squeeze-1-1", "squeeze-2-1", "squeeze-2-2",
                     "squeeze-3-1"], "squeeze-1-1"),
        "test": (), "start": ()}


def _three_seated():
    bit = _bit()
    for dev in ("ie3", "ie1", "ie2"):       # connection order, not id order
        bit.on_join(dev, "shroom")
    return bit


def _pick(bit, player, dev, at=9.0):
    return bit.actions()[f"player{player}"][1](at, dev)


def _players(bit):
    status = bit.status()
    return [status.get(f"player{n}") for n in (1, 2, 3)]


def _blinked(cues):
    return {c.dev for c in cues if isinstance(c, PixelFlashCue)}


def test_players_follow_connection_order_until_chosen():
    bit = _three_seated()
    assert _players(bit) == ["ie3", "ie1", "ie2"]
    assert [bit.actions()[f"player{n}"][3] for n in (1, 2, 3)] == [
        "ie3", "ie1", "ie2"]
    assert bit.actions()["player1"][2] == ["ie3", "ie1", "ie2"]
    assert _blinked(bit.verb_handlers()["tap"]("ie3", [], 9.0)) == {
        "ie3"}                              # player1's tap blinks player1


def test_picking_a_players_shroom_swaps_with_the_other_player():
    bit = _three_seated()
    assert _pick(bit, 1, "ie2") == []       # ie2 was player3
    assert _players(bit) == ["ie2", "ie1", "ie3"]
    assert bit.actions()["player1"][3] == "ie2"


def test_picking_a_players_own_shroom_changes_nothing():
    bit = _three_seated()
    assert _pick(bit, 2, "ie1") == []
    assert _players(bit) == ["ie3", "ie1", "ie2"]


def test_an_empty_player_takes_the_picked_shroom():
    bit = _bit()
    bit.on_join("ie1", "shroom")
    bit.on_join("ie2", "shroom")
    assert _players(bit) == ["ie1", "ie2", None]
    _pick(bit, 3, "ie1")
    assert _players(bit) == [None, "ie2", "ie1"]
    assert bit.actions()["player1"][3] is None


def test_picking_a_shroom_not_connected_is_refused():
    assert _pick(_bit(), 1, "ie1") == "ie1 is not connected"



def test_a_shroom_that_is_no_player_neither_taps_nor_blinks_until_chosen():
    bit = _three_seated()
    bit.on_join("ie4", "shroom")            # every player already taken
    tap = bit.verb_handlers()["tap"]
    assert tap("ie4", [], 9.0) == []
    _pick(bit, 3, "ie4")                    # ie2 -> ie4, who was no player
    assert _players(bit) == ["ie3", "ie1", "ie4"]
    assert tap("ie2", [], 9.0) == []
    assert "score ie4" in bit.status() and "score ie2" not in bit.status()
    _pick(bit, 1, "ie4")                    # player1 takes ie4
    assert _blinked(tap("ie4", [], 9.0)) == {"ie4"}


def test_a_reconnect_keeps_a_players_place():
    bit = _three_seated()
    _pick(bit, 1, "ie1")
    bit.on_join("ie1", "shroom")
    bit.on_join("ie3", "shroom")
    assert _players(bit) == ["ie1", "ie3", "ie2"]


def test_leaving_the_shroom_role_frees_the_player():
    bit = _three_seated()
    bit.on_join("ie1", "solo")
    assert _players(bit) == ["ie3", None, "ie2"]
    bit.on_join("ie4", "shroom")
    assert _players(bit) == ["ie3", "ie4", "ie2"]


def test_a_tap_prints_which_player_it_is_from(capsys):
    bit = _three_seated()
    _pick(bit, 1, "ie1")
    tap = bit.verb_handlers()["tap"]
    tap("ie1", [], 9.0)
    assert "tap player1 (ie1): received" in capsys.readouterr().out
    for dev in ("ie3", "ie2"):              # player2's, player3's: unprinted
        tap(dev, [], 9.0)
        assert capsys.readouterr().out == ""
    _start(bit)
    tap("ie1", [], 10.0 + 0.75 * BEAT_S)  # midway between beats 1 and 2.5
    out = capsys.readouterr().out
    assert "tap player1 (ie1): at measure 1" in out and "took no beat, BAD" in out


def test_start_fixes_the_players():
    bit = _three_seated()
    _start(bit)
    assert _pick(bit, 1, "ie1", at=11.0) == "already started"
    assert _players(bit) == ["ie3", "ie1", "ie2"]


@pytest.mark.parametrize("dev,role,admitted", [
    ("devtower1", "tower", True),
    ("ie1", "tower", False),
    ("ie1", "shroom", True),
    ("devtower1", "shroom", False),
    ("other", "shroom", False),
    ("other", "tower", False),
])
def test_admits_sorts_devices_by_id(dev, role, admitted):
    assert _bit().admits(dev, role) is admitted


@pytest.mark.parametrize("joins", [
    [],
    [("devtower1", "tower")],
    [("devtower1", "tower"), ("ie1", "shroom")],
    [("ie1", "shroom"), ("ie2", "shroom")],
])
def test_start_plays_with_any_devices_connected(joins):
    bit = _bit()
    for dev, role in joins:
        bit.on_join(dev, role)
    assert _note_ons(_start(bit))
    assert bit.status()["state"] == "playing"


def test_silent_before_start():
    bit = _connected()
    assert bit.fires(10.0) == []
    assert bit.fires(11.0) == []


def test_start_sets_the_program_and_strikes_beat_zero():
    cues = _start(_connected())
    music = [c for c in cues if isinstance(c, MusicCue)]
    assert all(c.dev == ROOM for c in music)
    assert (cues[0].status, cues[0].data1, cues[0].when) == (0xC0, 4, 10.0)
    ons = _note_ons(cues)
    assert ons and all(c.when == 10.0 for c in ons[:3])


# -- the music choice ------------------------------------------------------

# (asset, its part): each a 32-beat loop whose file ends on a note at beat 32.
MUSIC0_PARTS = {"baseline0": 2, "support0": 3, "keys0": 0}
MUSIC_LOOP = 32
# Every music's tracks: its own baseline, keys and support, then the drums of
# every music up to it.
MUSIC_TRACKS = {
    "music0": {"baseline0", "keys0", "support0"},
    "music1": {"baseline1", "keys1", "support1", "kick"},
    "music2": {"baseline2", "keys2", "support2", "kick", "hats"},
    "music3": {"baseline3", "keys3", "support3", "kick", "hats",
               "elektrokit"}}
PARTS = {"baseline": 2, "support": 3, "keys": 0}
DRUMS = ("kick", "hats", "elektrokit")


def _part(tag):
    return 1 if tag in DRUMS else PARTS[tag.rstrip("0123456789")]


def _music(bit, at=9.0, name="music0"):
    return bit.actions()["music"][1](at, name)


def test_the_music_dropdown_offers_the_four_musics():
    bit = _connected()
    assert bit.actions()["music"][2:] == (["music0", "music1", "music2", "music3"], "music0")
    assert _music(bit) == []
    assert _music(bit, name="music9") == "unknown music 'music9'"


def test_start_fixes_the_music():
    bit = _connected()
    _start(bit)
    assert _music(bit, 11.0) == "already started"
    assert bit.status()["music"] == "music0"


def test_start_plays_every_music0_track_together():
    bit = _connected()
    ons = _note_ons(_start(bit))
    assert {c.tag for c in ons if c.when == 10.0} == set(MUSIC0_PARTS)
    assert bit.status()["tracks"] == "3/3"


def test_scoring_brings_in_no_further_track():
    bit = _connected()
    _start(bit)
    _judged_tap(bit, 4.0)
    assert bit._progress == 1
    assert bit.status()["tracks"] == "3/3"


@pytest.mark.parametrize("music", list(MUSIC_TRACKS))
def test_each_music_plays_each_track_on_its_part(music):
    bit = _connected()
    assert _music(bit, name=music) == []
    cues = _run(bit, _start(bit), 10.0 + 2 * BEAT_S)
    assert {c.tag for c in _note_ons(cues)} == MUSIC_TRACKS[music]
    for c in _note_ons(cues):
        assert c.status == 0x90 | _part(c.tag), c.tag


@pytest.mark.parametrize("music", list(MUSIC_TRACKS))
def test_each_music_loops_each_track_on_32_beats(music):
    """Every track's beat-0 note comes back each loop, in step, never on the
    33 to 40 their files' trailing notes past beat 32 would round up to."""
    bit = _connected()
    assert _music(bit, name=music) == []
    end = 10.0 + 3 * MUSIC_LOOP * BEAT_S - TICK
    cues = _run(bit, _start(bit), end)
    for tag in MUSIC_TRACKS[music]:
        first = next(c.data1 for c in _note_ons(cues) if c.tag == tag)
        downbeats = sorted({round((c.when - 10.0) / BEAT_S, 6)
                            for c in _note_ons(cues)
                            if c.tag == tag and c.data1 == first
                            and round((c.when - 10.0) / BEAT_S, 6)
                            % MUSIC_LOOP == 0 and c.when < end})
        assert downbeats == [0, 32, 64], tag


def test_start_restores_every_melodic_program():
    cues = _start(_connected())
    programs = {(c.status, c.data1) for c in cues
                if isinstance(c, MusicCue) and c.status & 0xF0 == 0xC0}
    assert programs == {(0xC0, 4), (0xC2, 38), (0xC3, 39)}


def test_the_room_declares_one_part_per_program_and_one_drum_kit():
    _light, ugen = _bit().room_manifests()
    validate_ugen_manifest(ugen, "MushicaBit")
    assert [i.get("program", "drums" if i.get("drums") else None)
            for i in ugen["instruments"]] == [4, "drums", 38, 39]


def test_start_twice_refused_and_restarts_nothing():
    bit = _connected()
    _start(bit)
    assert _start(bit, 11.0) == "already started"


def test_status_tracks_devices_and_playing():
    bit = _connected()
    assert bit.status() == {"music": "music0", "tap": "tap-1-1",
                            "swing": "none", "squeeze": "none",
                            "state": "waiting",
                            "tower": ["devtower1"],
                            "shrooms": ["ie1", "ie2"],
                            "tracks": "0/3",
                            "light delay": "+0.0 ms",
                            "player1": "ie1", "player2": "ie2",
                            "progress": "0/50",
                            "score ie1": 0.0, "score ie2": 0.0,
                            "rating ie1": "GOOD 0 BAD 0",
                            "rating ie2": "GOOD 0 BAD 0"}
    _start(bit)
    assert bit.status()["state"] == "playing"


def test_music0_loops_without_duplicate_notes():
    bit = _connected()
    cues = _start(bit)
    at = 10.0
    end = 10.0 + 2 * MUSIC_LOOP * BEAT_S
    while at < end:
        at += TICK
        cues += bit.fires(at)
    ons = [(round((c.when - 10.0) / BEAT_S, 6), c.tag, c.data1)
           for c in _note_ons(cues)]
    ons = [(b, t, k) for b, t, k in ons if b < 2 * MUSIC_LOOP]
    assert len(ons) == len(set(ons))
    first = sorted((b, t, k) for b, t, k in ons if b < MUSIC_LOOP)
    second = sorted((b - MUSIC_LOOP, t, k) for b, t, k in ons
                    if b >= MUSIC_LOOP)
    assert first and first == second


def _strikes(cues):
    """Each responder lit, in order, as (when, responder): a level that rises
    on the responder's first pixel, every one of its 24 painted alike. The
    tick that reaches a beat can be just past it, so not quite at full."""
    flashes = [c for c in cues if isinstance(c, PixelFlashCue)]
    assert all(c.dev == "devtower1" for c in flashes)
    out = []
    level = {}
    flashes = [c for c in flashes if c.pixel < PLAYER_LIGHT_PIXEL]
    for c in flashes:
        r, offset = divmod(c.pixel - BAR_PIXELS, 24)
        if offset:
            continue
        assert sorted(f.pixel for f in flashes
                      if f.when == c.when and f.rgb == c.rgb
                      and (f.pixel - BAR_PIXELS) // 24 == r) \
            == list(range(BAR_PIXELS + 24 * r, BAR_PIXELS + 24 * (r + 1)))
        if sum(c.rgb) > level.get(r, 0):
            out.append((c.when, r))
        level[r] = sum(c.rgb)
    return out


def _run(bit, cues, until):
    at = 10.0
    while at < until:
        at += TICK
        cues += bit.fires(at)
    return cues


def test_no_light_before_start():
    bit = _connected()
    assert not [c for c in bit.fires(10.0) if isinstance(c, PixelFlashCue)]


def test_first_beat_lights_the_first_responder_at_start():
    """With no light delay, Start's own cues light beat 1's responder."""
    bit = _connected()
    assert _strikes(_start(bit)) == [(10.0, 0)]


def test_the_light_runs_behind_the_music_and_the_note_stays_on_the_grid():
    """Beat 2.5's note (music2's hats) keeps its grid time; only its light
    is held back."""
    bit = _connected()
    assert _music(bit, name="music2") == []
    cues = _run(bit, _start(bit), 10.0 + 1.5 * BEAT_S + LIGHT_DELAY_S + TICK)
    beat = 10.0 + 1.5 * BEAT_S
    assert any(c.when == pytest.approx(beat) for c in _note_ons(cues))
    assert _strikes(cues)[-1][0] == pytest.approx(beat + LIGHT_DELAY_S, abs=TICK)


def test_tower_lights_nothing_with_no_tower_connected():
    bit = _bit()
    bit.on_join("ie1", "shroom")
    cues = _run(bit, _start(bit), 10.0 + LOOP_BEATS * BEAT_S)
    assert not [c for c in cues if isinstance(c, PixelFlashCue)]


def test_each_beat_lights_the_responder_of_its_place_in_the_measure():
    """beats1's taps on 1, 2.5 and 4 of measure 1 only, on every pass of
    the loop; measures 2 to 4 are the answer, and dark."""
    bit = _connected()
    until = 10.0 + 2 * LOOP_BEATS * BEAT_S + LIGHT_DELAY_S - TICK
    struck = _strikes(_run(bit, _start(bit), until))
    one_pass = [(0, 0), (1.5, 1), (3, 3)]
    expected = one_pass + [(LOOP_BEATS + b, r) for b, r in one_pass]
    assert [r for _when, r in struck] == [r for _b, r in expected]
    for (when, _r), (beat, _) in zip(struck, expected):
        assert 0 <= when - (10.0 + beat * BEAT_S + LIGHT_DELAY_S) <= TICK + 1e-9


def test_a_beat_lights_on_its_tick_not_ahead_of_it():
    """The music's notes go out on the Sequencer's look-ahead; a beat's light
    waits for the beat. Beat 2.5 is the first after beat 1's Start."""
    bit = _connected()
    _start(bit)
    before = 10.0 + 1.5 * BEAT_S + LIGHT_DELAY_S - 0.001
    assert not [c for c in bit.fires(before) if isinstance(c, PixelFlashCue)
                and BAR_PIXELS + 24 <= c.pixel]
    lit = [c for c in bit.fires(10.0 + 1.5 * BEAT_S + LIGHT_DELAY_S)
           if isinstance(c, PixelFlashCue) and c.pixel >= BAR_PIXELS + 24]
    assert sorted(c.pixel for c in lit) == list(range(BAR_PIXELS + 24, BAR_PIXELS + 48))


def test_a_responder_fades_to_dark_and_lapses_at_the_fades_end():
    bit = _connected()
    cues = _start(bit)
    at = 10.0
    # The next beat lights another.
    while at < 10.0 + 1.5 * BEAT_S + LIGHT_DELAY_S - TICK:
        at += TICK
        cues += bit.fires(at)
    first = sorted((c for c in cues if isinstance(c, PixelFlashCue)
                    and c.pixel == BAR_PIXELS), key=lambda c: c.when)
    reds = [c.rgb[0] for c in first]
    assert reds == sorted(reds, reverse=True)
    assert reds[0] >= TAP_RGB[0] * (1 - TICK / RESPONDER_FADE_S) - 1
    assert len(set(reds)) > 5
    for c in first:
        assert c.when + c.duration == pytest.approx(
            10.0 + LIGHT_DELAY_S + RESPONDER_FADE_S)
        assert c.rgb[3] == 0


def test_only_the_lit_responders_pixels_are_painted():
    bit = _connected()
    cues = _run(bit, _start(bit), 10.0 + 1.5 * BEAT_S - TICK)  # before 2.5
    flashes = [c for c in cues if isinstance(c, PixelFlashCue)
               and c.pixel < PLAYER_LIGHT_PIXEL]
    assert flashes and {c.pixel for c in flashes} == set(range(BAR_PIXELS, BAR_PIXELS + 24))


def _first_colour(bit, r, until_beat):
    """Responder r's first colour painted on the way to `until_beat`."""
    cues = _run(bit, _start(bit), 10.0 + until_beat * BEAT_S + LIGHT_DELAY_S)
    return next(c.rgb for c in cues if isinstance(c, PixelFlashCue)
                and c.pixel == BAR_PIXELS + 24 * r)


@pytest.mark.parametrize("beats, lit", [
    ("beats1", (64, 0, 0)),          # a tap: red
    ("beats2", (64, 16, 0)),         # a tap and a swing: red + yellow, orange
    ("beats3", (64, 64, 64)),        # a tap, a swing and a squeeze: white
])
def test_a_responder_lights_its_beats_gestures_mixed(beats, lit):
    """Beat 1 of the call asks for every gesture its beats has, each at the
    same level, mixed as paints; the tick can be just past the beat, so not
    quite at full."""
    rgb = _first_colour(_connected(beats), 0, 0.1)
    level = max(rgb[:3]) / 64
    assert 1 - 3 / 64 <= level <= 1
    assert rgb[3] == 0
    for got, full in zip(rgb[:3], lit):
        assert got == pytest.approx(full * level, abs=1)


@pytest.mark.parametrize("ryb, rgb", [
    ((1, 0, 0), (64, 0, 0)),         # red
    ((0, 1, 0), (64, 48, 0)),        # yellow
    ((0, 0, 1), (0, 0, 64)),         # blue
    ((1, 1, 0), (64, 16, 0)),        # orange
    ((1, 0, 1), (40, 0, 64)),        # purple
    ((0, 1, 1), (0, 64, 0)),         # green
    ((1, 1, 1), (64, 64, 64)),       # white
    ((0, 0, 0), (0, 0, 0)),          # dark
    ((0.5, 0, 0), (32, 0, 0)),       # half-faded red: dimmer, same hue
    ((0, 0.5, 0.5), (0, 32, 0)),     # green at half
])
def test_the_paints_mix_like_paints(ryb, rgb):
    assert ryb_to_rgb(ryb) == rgb


def test_a_beat_fading_under_another_gesture_mixes_with_it():
    """A squeeze's fade half done, then a swing on the same responder: the
    yellow comes in full and the blue carries on fading, not restarted, so
    the mix sits between yellow and green, then is yellow alone."""
    bit = _connected()
    bit._responders[(0, "squeeze")] = 10.0
    bit._responders[(0, "swing")] = 10.0 + RESPONDER_FADE_S / 2
    rgb = [c.rgb for c in bit._responder_steps(10.0 + RESPONDER_FADE_S / 2)
           if c.pixel == BAR_PIXELS][0]
    assert rgb[:3] == ryb_to_rgb((0, 1, 128 / 255)) == (32, 56, 0)
    later = [c for c in bit._responder_steps(10.0 + RESPONDER_FADE_S)
             if c.pixel == BAR_PIXELS]
    assert later[0].rgb[:3] == (32, 24, 0)      # the squeeze's done: yellow


def test_a_beat_on_a_fading_responder_restarts_it_from_full():
    """Beats 2 and 2.5 of beats4's taps land on the second responder, a
    third of a second apart, inside its half-second fade."""
    bit = _connected("beats4")
    cues = _run(bit, _start(bit), 10.0 + 1.75 * BEAT_S + LIGHT_DELAY_S)
    assert [r for _w, r in _strikes(cues)][-2:] == [1, 1]


def _tap(bit, dev, at):
    return bit.verb_handlers()["tap"](dev, [], at)


def _flashes(cues):
    return [c for c in cues if isinstance(c, PixelFlashCue)]


def test_shroom_role_uses_tap():
    assert _bit().role_table.roles["shroom"].uses == ["tap", "swing",
                                                      "squeeze"]


def test_shroom_role_declares_the_aaah_haaa_and_uuuu_samples():
    assert _bit().role_table.roles["shroom"].samples == ["aaah",
                                                         "haaa", "uuuu"]


MAGENTA, YELLOW, CYAN = (255, 0, 255, 0), (255, 200, 0, 0), (0, 255, 255, 0)


def test_a_tap_blinks_only_player1_magenta_at_full_on_all_its_leds():
    cues = _flashes(_tap(_trio(), "ie1", 10.0))
    assert {(c.dev, c.pixel) for c in cues} == {("ie1", px) for px in range(12)}
    assert all(c.rgb == MAGENTA and c.when == 10.0
               and c.duration == 0.4 for c in cues)


def test_the_blink_fades_to_dark_and_lapses_at_the_fades_end():
    bit = _connected()
    _tap(bit, "ie1", 10.0)
    at = 10.0
    steps = []
    while at < 10.5:
        at += TICK
        steps += [c for c in _flashes(bit.fires(at))
                  if (c.dev, c.pixel) == ("ie1", 0)]
    blues = [c.rgb[2] for c in steps]
    assert len(set(blues)) > 5 and blues == sorted(blues, reverse=True)
    assert blues[-1] > 0
    for c in steps:
        assert c.when + c.duration == pytest.approx(10.4)
    assert bit.fires(at + TICK) == []


def test_a_tap_mid_fade_restarts_the_blink_from_full():
    bit = _connected()
    _tap(bit, "ie1", 10.0)
    bit.fires(10.1)
    again = _flashes(_tap(bit, "ie1", 10.1))
    assert all(c.rgb == MAGENTA and c.duration == 0.4 for c in again)
    assert [c.rgb[2] for c in _flashes(bit.fires(10.1 + TICK))
            if (c.dev, c.pixel) == ("ie1", 0)][0] < 255


def _swing(bit, dev, at):
    return bit.verb_handlers()["swing"](dev, [dev, 2.0, 1], at)


def _squeeze(bit, dev, at):
    return bit.verb_handlers()["squeeze"](dev, [dev, 10.0], at)


@pytest.mark.parametrize("act, player, rgb", [
    (_tap, "ie1", MAGENTA), (_swing, "ie2", YELLOW), (_squeeze, "ie3", CYAN)])
def test_each_gesture_is_triggered_and_seen_by_its_own_player_only(
        act, player, rgb):
    bit = _trio()                           # player1 ie1, 2 ie2, 3 ie3
    for other in {"ie1", "ie2", "ie3"} - {player}:
        assert act(bit, other, 10.0) == []
    assert bit.fires(10.0 + TICK) == []
    cues = _flashes(act(bit, player, 10.5))
    assert {(c.dev, c.pixel) for c in cues} \
        == {(player, px) for px in range(12)}
    assert all(c.rgb == rgb and c.when == 10.5
               and c.duration == 0.4 for c in cues)
    faded = _flashes(bit.fires(10.5 + 0.1))
    assert faded and {c.dev for c in faded} == {player}


def test_two_players_blink_at_once_each_in_their_own_colour():
    bit = _trio()
    _tap(bit, "ie1", 10.0)
    _squeeze(bit, "ie3", 10.05)
    steps = _flashes(bit.fires(10.1))
    assert {c.dev for c in steps} == {"ie1", "ie3"}
    assert {c.rgb[0] > 0 for c in steps if c.dev == "ie1"} == {True}
    assert {c.rgb[0] for c in steps if c.dev == "ie3"} == {0}


@pytest.mark.parametrize("started", [False, True])
def test_a_players_squeeze_is_printed_and_plays_uuuu_on_its_shroom(started,
                                                                    capsys):
    bit = _trio()
    if started:
        _start(bit)
    capsys.readouterr()
    squeeze = bit.verb_handlers()["squeeze"]
    cues = squeeze("ie3", ["ie3", 10.0], 10.5)
    assert [c for c in cues if isinstance(c, PlayCue)] == [
        PlayCue("ie3", "uuuu", "key=75")]
    assert "squeeze player3 (ie3)" in capsys.readouterr().out
    for dev in ("ie1", "ie2", "ie9"):       # not player3: ignored
        assert squeeze(dev, [dev, 10.0], 10.5) == []
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("started", [False, True])
def test_player2s_swing_plays_haaa_69_on_its_shroom(started, capsys):
    bit = _trio()                           # beats1: swings are never judged
    if started:
        _start(bit)
    capsys.readouterr()
    assert [c for c in _swing(bit, "ie2", 10.5) if isinstance(c, PlayCue)] \
        == [PlayCue("ie2", "haaa", "key=69")]
    assert "swing player2 (ie2)" in capsys.readouterr().out
    for dev in ("ie1", "ie3", "ie9"):       # not player2: ignored
        assert _swing(bit, dev, 10.5) == []


@pytest.mark.parametrize("dev", ["ie1", "ie9"])  # a player, and not one
def test_a_tilt_is_accepted_quietly(dev, capsys):
    bit = _connected()
    capsys.readouterr()
    assert bit.verb_handlers()["tilt"](dev, [dev, 12.5, 10.0], 10.5) == []
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("verb, owner", [("tap", "ie1"), ("swing", "ie2"),
                                         ("squeeze", "ie3")])
def test_each_gesture_counts_only_from_its_player(verb, owner, capsys):
    """beats3 asks for all three on beat 1 of measure 2: only the gesture's
    own player is judged, sounded, printed or blinked."""
    bit = _trio("beats3")
    _start(bit)
    capsys.readouterr()
    for dev in ("ie1", "ie2", "ie3"):
        cues = bit.verb_handlers()[verb](dev, [], _judged(4.0))
        if dev == owner:
            assert cues and bit._progress == 1
        else:
            assert cues == [], dev
    assert set(bit._open_ratings[(4.0, verb)]) == {owner}
    out = capsys.readouterr().out
    assert f"{verb} player" in out
    assert all(f"({dev})" not in out for dev in ("ie1", "ie2", "ie3")
               if dev != owner)


@pytest.mark.parametrize("dev", ["devtower1", "other"])
def test_a_tap_from_anything_but_a_shroom_blinks_nothing(dev):
    bit = _connected()
    assert _tap(bit, dev, 10.0) == []
    assert bit.fires(10.0 + TICK) == []


def test_a_tap_leaves_the_tower_dark_and_the_music_playing():
    bit = _connected()
    _start(bit)
    # Between beats, so no GOOD repaints the bar either.
    assert not [c for c in _tap(bit, "ie1", 10.0 + 0.75 * BEAT_S + 0.2)
                if c.dev == "devtower1"]
    assert _note_ons(_run(bit, [], 10.0 + 8 * BEAT_S))


# beats1's taps on 0, 1.5 and 3, called and answered in the same measure:
# measures 1 and 2's answer beats, all closed by AFTER_ONE_PASS.
ANSWERS = (0, 1.5, 3, 4, 5.5, 7)
CALLS = (0, 1.5, 3)
AFTER_ONE_PASS = 8.5
GRACE_BEATS = 0.020 / BEAT_S
JUDGE_DELAY_S = 0.050


def _when(beat, t0=10.0):
    return t0 + beat * BEAT_S


def _judged(beat, t0=10.0):
    """The moment judged as `beat`: JUDGE_DELAY_S behind the grid."""
    return _when(beat, t0) + JUDGE_DELAY_S


def _play(bit, taps, until_beat=AFTER_ONE_PASS, t0=10.0):
    """Start at t0, then deliver (dev, beat) taps in time order between ticks."""
    bit.actions()["test"][1](t0)
    at = t0
    pending = sorted(taps, key=lambda tap: tap[1])
    while at < _when(until_beat, t0):
        at += TICK
        while pending and _judged(pending[0][1], t0) <= at:
            dev, beat = pending.pop(0)
            bit.verb_handlers()["tap"](dev, [], _judged(beat, t0))
        bit.fires(at)
    return bit


def test_every_answer_beat_dead_on_scores_one():
    bit = _play(_connected(), [("ie1", b) for b in ANSWERS])
    assert bit.score("ie1") == pytest.approx(1.0)
    assert bit.status()["score ie1"] == 1.0


def test_no_taps_score_zero():
    assert _play(_connected(), []).score("ie1") == 0.0


@pytest.mark.parametrize("error,points", [
    (0.0, 1.0), (-0.07, 0.8), (-0.175, 0.5), (-0.28, 0.2), (-0.35, 0.0),
    (-0.36, 0.0),
    # Late, each `error` beats past the grace, which is forgiven first.
    (GRACE_BEATS, 1.0), (GRACE_BEATS + 0.07, 0.8), (GRACE_BEATS + 0.175, 0.5),
    (GRACE_BEATS + 0.28, 0.2), (GRACE_BEATS + 0.36, 0.0),
])
def test_points_fall_linearly_to_the_good_window_edge(error, points):
    """Only the first answer beat is tapped; the others earn 0."""
    bit = _play(_connected(), [("ie1", 4 + error)])
    assert bit.score("ie1") == pytest.approx(points / len(ANSWERS))


def test_a_tap_20_ms_late_counts_as_dead_on():
    bit = _connected()
    bit.actions()["test"][1](10.0)
    bit.verb_handlers()["tap"]("ie1", [], _judged(4.0) + 0.020)
    bit._close_answers(_when(30.0))
    assert bit._earned["ie1"] == pytest.approx(1.0)


def test_the_grace_moves_the_late_edge_out_by_20_ms():
    """0.35 beat late took no points before the grace, and now takes
    some, GOOD; just past the moved edge is BAD, the beat taken for nothing."""
    inside = _connected()
    inside.actions()["test"][1](10.0)
    inside.verb_handlers()["tap"]("ie1", [], _judged(4.35) + 0.010)
    assert inside._open_taps[(4.0, "tap")]["ie1"] > 0.0
    assert inside._open_ratings[(4.0, "tap")]["ie1"] == "GOOD"

    outside = _connected()
    outside.actions()["test"][1](10.0)
    outside.verb_handlers()["tap"]("ie1", [], _judged(4.35) + 0.030)
    assert outside._open_taps[(4.0, "tap")]["ie1"] == 0.0
    assert outside._open_ratings[(4.0, "tap")]["ie1"] == "BAD"


def test_a_tap_50_ms_after_the_beat_is_dead_on():
    """Dead on is JUDGE_DELAY_S (50 ms) behind the grid beat."""
    bit = _connected()
    bit.actions()["test"][1](10.0)
    bit.verb_handlers()["tap"]("ie1", [], _when(4.0) + 0.050)
    assert bit._open_taps[(4.0, "tap")]["ie1"] == pytest.approx(1.0)
    assert bit._open_ratings[(4.0, "tap")]["ie1"] == "GOOD"


def test_a_tap_on_the_grid_beat_is_50_ms_early():
    """50 ms is 0.0875 beat at 105 BPM: early, so it loses points, but well
    inside the GOOD window."""
    bit = _connected()
    bit.actions()["test"][1](10.0)
    bit.verb_handlers()["tap"]("ie1", [], _when(4.0))
    early = 0.050 / BEAT_S
    assert bit._open_taps[(4.0, "tap")]["ie1"] == pytest.approx(1 - early / 0.35)
    assert bit._open_ratings[(4.0, "tap")]["ie1"] == "GOOD"


def test_a_tap_200_ms_after_the_beat_is_no_longer_dead_on():
    """200 ms after the beat is 150 ms past the slid moment, 130 ms past
    the 20 ms grace (about 0.23 beat at 105 BPM): fewer points, still GOOD."""
    bit = _connected()
    bit.actions()["test"][1](10.0)
    bit.verb_handlers()["tap"]("ie1", [], _when(4.0) + 0.200)
    late = (0.200 - 0.050 - 0.020) / BEAT_S
    assert bit._open_taps[(4.0, "tap")]["ie1"] == pytest.approx(1 - late / 0.35)
    assert bit._open_ratings[(4.0, "tap")]["ie1"] == "GOOD"


def test_the_window_opens_0_35_beat_before_the_slid_moment():
    inside = _connected()
    inside.actions()["test"][1](10.0)
    inside.verb_handlers()["tap"]("ie1", [], _judged(3.65) + 0.005)
    assert inside._open_taps[(4.0, "tap")]["ie1"] > 0.0
    assert inside._open_ratings[(4.0, "tap")]["ie1"] == "GOOD"

    outside = _connected()
    outside.actions()["test"][1](10.0)
    outside.verb_handlers()["tap"]("ie1", [], _judged(3.65) - 0.005)
    assert outside._open_ratings[(4.0, "tap")]["ie1"] == "BAD"


def test_the_grace_does_not_widen_the_early_edge():
    bit = _connected()
    bit.actions()["test"][1](10.0)
    bit.verb_handlers()["tap"]("ie1", [], _judged(3.65) - 0.010)
    assert bit._open_taps[(4.0, "tap")]["ie1"] == 0.0
    assert bit._open_ratings[(4.0, "tap")]["ie1"] == "BAD"


def test_the_grace_pushes_the_beats_closing_out_too():
    """A tap at the moved BAD edge keeps its whole slack to arrive in."""
    bit = _connected()
    bit.actions()["test"][1](10.0)
    bit._close_answers(_judged(4.6) + 0.060)
    assert bit._answers_closed == 3                 # measure 1's
    bit._close_answers(_judged(4.6) + 0.071)
    assert bit._answers_closed == 4


@pytest.mark.parametrize("error,rating", [
    (0.0, "GOOD"), (-0.34, "GOOD"), (-0.36, "BAD"), (-0.59, "BAD"),
    (GRACE_BEATS + 0.34, "GOOD"), (GRACE_BEATS + 0.36, "BAD"),
    (GRACE_BEATS + 0.59, "BAD"),
])
def test_a_tap_inside_the_bad_window_is_good_or_bad(error, rating):
    """Beat 2.5 of measure 2 (grid 5.5), its neighbours 1.5 beats off,
    tapped; the beats left alone are not rated."""
    bit = _play(_connected(), [("ie1", 5.5 + error)])
    expected = {"GOOD": 0, "BAD": 0}
    expected[rating] += 1
    assert bit.ratings("ie1") == expected


@pytest.mark.parametrize("error", [-0.61, GRACE_BEATS + 0.61])
def test_a_tap_past_the_bad_window_takes_no_beat_and_is_bad(error, capsys):
    bit = _play(_connected(), [("ie1", 5.5 + error)])
    assert "took no beat, BAD" in capsys.readouterr().out
    assert bit.ratings("ie1") == {"GOOD": 0, "BAD": 1}
    assert bit.score("ie1") == 0.0


def test_a_beat_with_no_tap_is_not_rated_and_scores_zero(capsys):
    """No MISS: a beat left alone only scores 0 for player1, and beats1 asks
    player2 for nothing."""
    bit = _play(_connected(), [])
    assert bit.ratings("ie1") == {"GOOD": 0, "BAD": 0}
    assert bit.ratings("ie2") == {"GOOD": 0, "BAD": 0}
    assert bit._owed["ie1"] == len(ANSWERS) and bit.score("ie1") == 0.0
    assert "MISS" not in capsys.readouterr().out


def test_every_judged_tap_is_good_or_bad():
    taps = ([("ie1", 4.0)]                  # GOOD
            + [("ie1", 5.5 - 0.4)]          # BAD: took beat 5.5 too early
            + [("ie1", 4.1)]                # BAD: its beat already taken
            + [("ie1", 6.25)]               # BAD: between beats, took none
            + [("ie2", 4.0)])               # not player1: ignored
    bit = _play(_connected(), taps)
    assert bit.ratings("ie1") == {"GOOD": 1, "BAD": 3}
    assert bit.ratings("ie2") == {"GOOD": 0, "BAD": 0}
    assert bit.status()["rating ie1"] == "GOOD 1 BAD 3"


def test_a_bad_tap_earns_nothing_and_adds_no_progress():
    bit = _play(_connected(), [("ie1", 4 - 0.4)])
    assert bit.score("ie1") == 0.0
    assert bit._progress == 0


def test_the_window_is_in_beats_so_it_follows_the_tempo():
    """0.35 of a beat is 200 ms at 105 BPM and 350 ms at 60: the
    same 0.3 s late is out of the window at one and inside it at the other."""
    bit = _connected()
    bit._seq.bpm = 60.0
    bit.actions()["test"][1](10.0)
    bit.verb_handlers()["tap"]("ie1", [], 10.0 + 4 + 0.3 + JUDGE_DELAY_S)
    bit._close_answers(10.0 + 100.0)
    assert bit._earned["ie1"] == pytest.approx(1 - 0.28 / 0.35)  # 0.28 late, after grace

    fast = _connected()
    fast.actions()["test"][1](10.0)
    fast.verb_handlers()["tap"]("ie1", [], 10.0 + 4 * BEAT_S + 0.3 + JUDGE_DELAY_S)
    fast._close_answers(10.0 + 100.0)
    assert fast._earned["ie1"] == 0.0
    assert fast.ratings("ie1")["BAD"] == 1


@pytest.mark.parametrize("beat", CALLS)
def test_tapping_along_with_the_call_is_the_answer(beat):
    """The responders' call and the answer share the measure."""
    bit = _play(_connected(), [("ie1", beat)])
    assert bit.ratings("ie1") == {"GOOD": 1, "BAD": 0}
    assert bit.score("ie1") == pytest.approx(1 / len(ANSWERS))


@pytest.mark.parametrize("beat", [0.75, 2.25, 6.25])
def test_a_tap_away_from_every_answer_beat_earns_nothing_and_is_bad(beat):
    bit = _play(_connected(), [("ie1", beat)])
    assert bit.score("ie1") == 0.0
    assert bit.ratings("ie1") == {"GOOD": 0, "BAD": 1}


def test_another_players_tap_neither_scores_nor_counts():
    bit = _play(_connected(), [("ie1", b) for b in ANSWERS]
                + [("ie2", 3.875)])
    assert bit.score("ie1") == pytest.approx(1.0)
    assert bit.score("ie2") == 0.0 and "ie2" not in bit._earned


def test_a_second_tap_cannot_improve_or_repeat_a_beat():
    bit = _play(_connected(), [("ie1", 3.875), ("ie1", 4.0), ("ie1", 4.1)])
    assert bit.score("ie1") == pytest.approx((1 - 0.125 / 0.35) / len(ANSWERS))
    assert bit.ratings("ie1") == {"GOOD": 1, "BAD": 2}


def test_close_beats_half_a_beat_apart_are_scored_separately():
    """beats4's taps answer on 2 and 2.5 of measure 2."""
    bit = _play(_connected("beats4"), [("ie1", 5.0), ("ie1", 5.5)])
    assert bit.ratings("ie1") == {"GOOD": 2, "BAD": 0}
    taps = 2 * sum(1 for _b, g in bit._answers if g == "tap")  # 2 measures
    assert bit._owed["ie1"] == taps
    assert bit.score("ie1") == pytest.approx(2 / taps)


def test_the_answer_repeats_on_every_pass_of_the_loop():
    answers = [("ie1", b + p * LOOP_BEATS) for p in range(4) for b in CALLS]
    bit = _play(_connected(), answers, until_beat=4 * LOOP_BEATS + 0.5)
    assert bit.score("ie1") == pytest.approx(1.0)
    assert bit._answers_closed == 4 * len(CALLS)


def test_score_is_the_mean_over_closed_beats_only():
    """Early in measure 2, only the closed beats count."""
    bit = _play(_connected(), [("ie1", 4.0)], until_beat=5.2)
    assert bit._answers_closed == 4
    assert bit.score("ie1") == pytest.approx(1 / 4)
    at = _when(5.2)
    while at < _when(8.2):
        at += TICK
        bit.fires(at)
    assert bit._answers_closed == 6
    assert bit.score("ie1") == pytest.approx(1 / 6)


def test_an_open_beats_tap_does_not_count_until_it_closes():
    bit = _play(_connected(), [("ie1", 4.0)], until_beat=4.6)
    assert bit._answers_closed == 3                 # measure 1's only
    assert bit.score("ie1") == 0.0


def test_a_tap_delayed_on_the_wire_still_lands_inside_the_slack():
    """Stamped in the window but delivered just after it, inside the slack."""
    bit = _connected()
    bit.actions()["test"][1](10.0)
    at = 10.0
    while at < _judged(4.25) + 0.03:
        at += TICK
        bit.fires(at)
    assert bit._answers_closed == 3                 # measure 1's only
    bit.verb_handlers()["tap"]("ie1", [], _judged(3.875))
    bit._close_answers(at + 1.0)
    assert bit._earned["ie1"] == pytest.approx(1 - 0.125 / 0.35)


def test_a_tap_arriving_after_its_beat_closed_earns_nothing():
    bit = _connected()
    bit.actions()["test"][1](10.0)
    bit.fires(_when(5.2))
    assert bit._answers_closed == 4
    bit.verb_handlers()["tap"]("ie1", [], _judged(4.0))
    bit._close_answers(_when(30.0))
    assert "ie1" not in bit._earned


@pytest.mark.parametrize("started", [False, True])
def test_a_tap_plays_aaah_on_its_own_shroom_and_nothing_in_the_room(started):
    bit = _connected()
    if started:
        _start(bit)
    # GOOD on beat 2.5 of measure 2 once started, so the melody keys' note
    # there, 60; between beats, BAD once started, so 36.
    for beat, key in ((5.3, 60 if started else 69),
                      (6.25, 36 if started else 69)):
        cues = _tap(bit, "ie1", _judged(beat))
        assert [c for c in cues if isinstance(c, PlayCue)] == [
            PlayCue("ie1", "aaah", f"key={key}")]
        assert not [c for c in cues if isinstance(c, MusicCue)]
    assert _tap(bit, "ie2", _judged(1.0)) == []     # not player1


@pytest.mark.parametrize("error, key", [
    (0.0, "key=60"),        # GOOD: the melody keys' C4 on beat 4
    (-0.4, "key=36"),       # BAD
])
def test_a_judged_tap_plays_the_melody_keys_note_when_good_and_36_when_bad(
        error, key):
    bit = _connected()
    _start(bit)
    cues = _tap(bit, "ie1", _judged(4.0 + error))
    assert bit._open_ratings[(4.0, "tap")]["ie1"] == ("GOOD" if error == 0.0 else "BAD")
    assert [c for c in cues if isinstance(c, PlayCue)] == [
        PlayCue("ie1", "aaah", key)]


@pytest.mark.parametrize("gesture", ["tap", "swing", "squeeze"])
def test_each_gesture_dropdown_picks_any_of_its_maps_until_start(gesture):
    bit = _connected()
    pick = bit.actions()[gesture][1]
    for name in (f"{gesture}-3-1", "none", f"{gesture}-2-1"):
        assert pick(9.0, name) == []
        assert bit.actions()[gesture][3] == name
        assert bit.status()[gesture] == name
    assert pick(9.0, f"{gesture}-9-9") == f"unknown {gesture} map '{gesture}-9-9'"
    other = "swing-1-1" if gesture == "tap" else "tap-1-1"
    assert pick(9.0, other) == f"unknown {gesture} map {other!r}"
    _start(bit)
    assert pick(11.0, f"{gesture}-1-1") == "already started"
    assert bit.status()[gesture] == f"{gesture}-2-1"


def test_each_call_asks_only_for_the_gestures_not_on_none():
    gestures = {name: {g for _b, g in _connected(name)._answers}
                for name in BEAT_MAPS}
    assert gestures == {"beats1": {"tap"}, "beats2": {"tap", "swing"},
                        "beats3": {"tap", "swing", "squeeze"},
                        "beats4": {"tap", "swing", "squeeze"}}


def test_a_chosen_map_is_that_gestures_rhythm_in_every_answer_measure():
    """tap-3-2's taps on 0, 0.5, 1.5, 2 and 2.5, swing-3-1's swings on
    0, 1.5 and 3, answered in the same measure they are called in."""
    bit = _connected()
    assert bit.actions()["tap"][1](9.0, "tap-3-2") == []
    assert bit.actions()["swing"][1](9.0, "swing-3-1") == []
    expected = sorted(
        (m * BEATS_PER_MEASURE + b, g)
        for m in (0,)
        for g, beats in (("tap", (0, 0.5, 1.5, 2, 2.5)),
                         ("swing", (0, 1.5, 3)))
        for b in beats)
    assert sorted(bit._answers) == expected


def test_all_none_asks_for_nothing_and_still_plays():
    bit = _connected()
    assert bit.actions()["tap"][1](9.0, "none") == []
    assert bit._answers == [] and bit._beats == []
    _start(bit)
    _run(bit, [], 10.0 + LOOP_BEATS * BEAT_S)
    assert bit.status()["state"] == "playing"


def test_maps_sort_by_difficulty_then_variation():
    assert map_choices(["tap-10-1", "tap-2-2", "swing-1-1", "tap-2-1",
                        "sine_keys", "tap-1-10", "tap-1-9"]) == {
        "tap": ["tap-1-9", "tap-1-10", "tap-2-1", "tap-2-2", "tap-10-1"],
        "swing": ["swing-1-1"], "squeeze": []}


@pytest.mark.parametrize("verb, good_sample", [("swing", "haaa"),
                                               ("squeeze", "uuuu")])
@pytest.mark.parametrize("error, key", [(0.0, "key=60"), (-0.4, "key=36")])
def test_a_judged_swing_or_squeeze_plays_the_melody_keys_note_or_aaah_36(
        verb, good_sample, error, key):
    """beats3 asks for a tap, a swing and a squeeze on beat 1 of measure 2,
    each judged on its own: a swing from player2, a squeeze from player3.
    GOOD plays the gesture's own sample; BAD plays aaah, whatever the
    gesture."""
    sample = good_sample if error == 0.0 else "aaah"
    dev = {"swing": "ie2", "squeeze": "ie3"}[verb]
    bit = _trio("beats3")
    _start(bit)
    cues = bit.verb_handlers()[verb](dev, [], _judged(4.0 + error))
    assert bit._open_ratings[(4.0, verb)][dev] == (
        "GOOD" if error == 0.0 else "BAD")
    assert (4.0, "tap") not in bit._open_ratings
    assert [c for c in cues if isinstance(c, PlayCue)] == [
        PlayCue(dev, sample, key)]


def test_a_gesture_the_beats_does_not_ask_for_is_not_judged():
    """beats1 asks only for taps: a swing plays its haaa 69, a squeeze
    its uuuu 75."""
    bit = _trio()
    _start(bit)
    h = bit.verb_handlers()
    assert [c for c in h["swing"]("ie2", [], _judged(4.0))
            if isinstance(c, PlayCue)] == [PlayCue("ie2", "haaa", "key=69")]
    assert [c for c in h["squeeze"]("ie3", [], _judged(4.0))
            if isinstance(c, PlayCue)] == [PlayCue("ie3", "uuuu", "key=75")]
    assert not bit._open_ratings


def test_each_gesture_of_a_beat_is_rated_for_its_own_player():
    """beats3, each player doing their gesture on beat 1 of measure 2 and
    nothing else: one GOOD each and no BAD, the rest of their own gesture's
    beats scoring 0 unrated, the other gestures' beats not theirs at all."""
    bit = _trio("beats3")
    _start(bit)
    for verb, dev in (("tap", "ie1"), ("swing", "ie2"), ("squeeze", "ie3")):
        bit.verb_handlers()[verb](dev, [], _judged(4.0))
    bit._close_answers(_when(30.0))
    for verb, dev in (("tap", "ie1"), ("swing", "ie2"), ("squeeze", "ie3")):
        n = bit._owed[dev]
        assert n > 1, dev
        assert bit.ratings(dev) == {"GOOD": 1, "BAD": 0}, dev
        assert bit.score(dev) == pytest.approx(1 / n), dev


@pytest.mark.parametrize("beat, key", [
    (0.0, 48), (2.0, 55), (4.0, 60),        # measures 1-2: the C chord
    (5.5, 60), (6.0, 55), (7.0, 55),        # held: the last begun
    (8.0, 47), (10.0, 52), (12.0, 59),      # measures 3-4: down to B
    (16.0, 41), (17.0, 41), (18.0, 48),     # measure 5: F
    (4.25, 60),                             # between notes: the last begun
    (32.0 + 2.0, 55),                       # the next pass of its 32-beat loop
])
def test_a_good_gesture_plays_the_melody_keys_note_at_its_beat(beat, key):
    assert _connected().good_key(beat) == key


def test_good_keys_follow_the_melody_keys_through_a_whole_answer():
    """Every answer beat of a pass tapped dead on: each plays its own note."""
    bit = _connected()
    _start(bit)
    keys = []
    for b in ANSWERS:
        cues = _tap(bit, "ie1", _judged(b))
        keys += [c.params for c in cues if isinstance(c, PlayCue)]
    assert keys == [f"key={bit.good_key(b)}" for b in ANSWERS]
    assert keys[:3] == ["key=48", "key=48", "key=55"]


def test_a_tap_from_an_unseated_device_plays_nothing():
    assert _tap(_connected(), "ie9", 3.0) == []


def test_tap_timing_takes_the_cue_horizon_off():
    """`at` is presentation time, a horizon after the tap's own moment. A tap
    dead on the beat arrives one horizon late and still earns full points."""
    bit = _connected()
    bit.cue_horizon = 0.06
    bit.actions()["test"][1](10.0)
    bit.verb_handlers()["tap"]("ie1", [], _judged(4.0) + 0.06)
    bit._close_answers(_when(30.0))
    assert bit._earned["ie1"] == pytest.approx(1.0)


def test_taps_before_start_are_not_judged():
    bit = _connected()
    bit.verb_handlers()["tap"]("ie1", [], 5.0)
    _play(bit, [])
    assert bit.score("ie1") == 0.0


def test_a_scored_tap_still_blinks_the_shrooms():
    bit = _connected()
    bit.actions()["test"][1](10.0)
    assert _flashes(bit.verb_handlers()["tap"]("ie1", [], _when(4.0)))


def test_live_stack_a_tap_on_the_beat_scores_through_the_real_stack():
    """A real /game/tap, stamped on an answer beat, reaches the score with the
    GameServer's own cue horizon taken off."""
    pytest.importorskip("luxaeterna")
    from pathlib import Path

    from control.catalog import load_catalog
    from control.engine import GameServer
    from control.room_binding import RoomBindingRegistry
    from control.rooms import Room
    from devicelink.agent import DeviceLinkAgent
    from tests.test_devicelink_agent import FakeServer, _Clock

    root = Path(__file__).resolve().parents[1]
    reg = BitRegistry.discover()
    clk = _Clock(100.0)
    catalog = load_catalog(root / "instruments")
    gs = GameServer({NAME: reg.bit_class(NAME)}, cue_horizon=0.06, clock=clk,
                    carried_instruments={
                        "tuneshroom": catalog.get("published",
                                                  "tuneshroom").instrument},
                    room_binding=RoomBindingRegistry())
    gs.room = Room(name="MIDITEST",
                   profile=load_terrarium_config("terrarium.toml")
                   .rooms["MIDITEST"].profile,
                   node_id="ROOM_MIDITEST_NODE")
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=clk, horizon=0.06)
    gs.load_bit(NAME, config=reg.resolve_config(NAME, {}))
    gs.run()
    server.arrive("c1")
    server.deliver("c1", "/game/hello", "ssss",
                   ["ie1", "sim", "1", "tuneshroom"])
    agent.poll()

    def step():
        clk.advance(TICK)
        agent.poll()
        gs.tick(TICK)

    assert gs.run_action("test") is None
    grid = gs.bit._seq
    while clk() < grid.time_at(4.0) + JUDGE_DELAY_S:
        step()
    server.deliver("c1", "/game/tap", "sffi", ["ie1", 0.0, 80.0, 1],
                   timestamp=grid.time_at(4.0) + JUDGE_DELAY_S)
    agent.poll()
    while gs.bit._last_closed < (4.0, 0):      # until beat 4's tap closes
        step()
    assert gs.bit._earned["ie1"] == pytest.approx(1.0)
    assert gs.bit.ratings("ie1") == {"GOOD": 1, "BAD": 0}


def test_live_stack_seats_devices_and_plays_through_the_room():
    """A real GameServer and DeviceLinkAgent in the MIDITEST Room: hellos
    seat the devices, a fourth shroom goes solo, and Start's notes reach the
    Room's music sink."""
    pytest.importorskip("luxaeterna")
    from pathlib import Path

    from control.catalog import load_catalog
    from control.engine import GameServer
    from control.room_binding import RoomBindingRegistry
    from control.rooms import Room
    from control.state import State
    from devicelink.agent import DeviceLinkAgent
    from tests.test_devicelink_agent import FakeServer, _Clock

    root = Path(__file__).resolve().parents[1]
    reg = BitRegistry.discover()
    clk = _Clock(100.0)
    catalog = load_catalog(root / "instruments")
    carried = {name: catalog.get("published", name).instrument
               for name in ("devtower", "tuneshroom")}
    gs = GameServer({NAME: reg.bit_class(NAME)}, cue_horizon=0.06, clock=clk,
                    carried_instruments=carried,
                    room_binding=RoomBindingRegistry())
    gs.room = Room(name="MIDITEST",
                   profile=load_terrarium_config("terrarium.toml")
                   .rooms["MIDITEST"].profile,
                   node_id="ROOM_MIDITEST_NODE")
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=clk, horizon=0.06)
    gs.load_bit(NAME, config=reg.resolve_config(NAME, {}))
    gs.run()
    assert gs.state is State.RUNNING

    devices =(("c1", "devtower1", "devtower"), ("c2", "ie1", "tuneshroom"),
               ("c3", "ie2", "tuneshroom"), ("c4", "ie3", "tuneshroom"),
               ("c5", "ie4", "tuneshroom"))
    for client, dev, instrument in devices:
        server.arrive(client)
        server.deliver(client, "/game/hello", "ssss",
                       [dev, "sim", "1", instrument])
        agent.poll()
    assert gs.bit.status()["tower"] == ["devtower1"]
    assert gs.bit.status()["shrooms"] == ["ie1", "ie2", "ie3"]
    assert gs.run_action("player1") == "choose one of ie1, ie2, ie3"
    assert gs.run_action("player1", "ie9") == "unknown choice 'ie9'"
    assert gs.run_action("player1", "ie2") is None
    assert [gs.bit.status()[f"player{n}"] for n in (1, 2, 3)] == [
        "ie2", "ie1", "ie3"]

    played = []
    gs.on_music_cue = lambda dev, status, d1, d2, when, tag: played.append(
        (status, d1, d2, tag))
    assert gs.run_action("test") is None
    for _ in range(int(BEAT_S * 8 / TICK)):
        clk.advance(TICK)
        agent.poll()
        gs.tick(TICK)
    assert any(s == 0xC0 for s, _d1, _d2, _tag in played)
    assert sum(1 for s, _d1, d2, tag in played
               if s == 0x90 and d2 > 0 and tag == "keys0") > 3


def test_live_stack_starts_with_no_devices_connected():
    """Start needs no device at all: the Room's music sink gets the notes."""
    from control.engine import GameServer
    from control.room_binding import RoomBindingRegistry
    from control.rooms import Room

    reg = BitRegistry.discover()
    gs = GameServer({NAME: reg.bit_class(NAME)},
                    room_binding=RoomBindingRegistry())
    gs.room = Room(name="MIDITEST",
                   profile=load_terrarium_config("terrarium.toml")
                   .rooms["MIDITEST"].profile,
                   node_id="ROOM_MIDITEST_NODE")
    gs.load_bit(NAME, config=reg.resolve_config(NAME, {}))
    gs.run()
    played = []
    gs.on_music_cue = lambda dev, status, d1, d2, when, tag: played.append(
        (dev, status, tag))
    assert gs.run_action("test") is None
    assert any(s == 0x90 and tag == "keys0" for _dev, s, tag in played)


def test_live_stack_paints_the_responders_on_the_towers_frame():
    """The beats reach devtower1's own 196 px frame through a real GameServer
    and DeviceLinkAgent: the responder of each beat lit, the bar left dark."""
    pytest.importorskip("luxaeterna")
    from pathlib import Path

    from control.catalog import load_catalog
    from control.engine import GameServer
    from control.room_binding import RoomBindingRegistry
    from control.rooms import Room
    from devicelink.agent import DeviceLinkAgent
    from tests.test_devicelink_agent import FakeServer, _Clock

    root = Path(__file__).resolve().parents[1]
    reg = BitRegistry.discover()
    clk = _Clock(100.0)
    catalog = load_catalog(root / "instruments")
    gs = GameServer({NAME: reg.bit_class(NAME)}, cue_horizon=0.06, clock=clk,
                    carried_instruments={
                        "devtower": catalog.get("published",
                                                "devtower").instrument},
                    room_binding=RoomBindingRegistry())
    gs.room = Room(name="MIDITEST",
                   profile=load_terrarium_config("terrarium.toml")
                   .rooms["MIDITEST"].profile,
                   node_id="ROOM_MIDITEST_NODE")
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=clk, horizon=0.06)
    gs.load_bit(NAME, config=reg.resolve_config(NAME, {}))
    gs.run()
    server.arrive("c1")
    server.deliver("c1", "/game/hello", "ssss",
                   ["devtower1", "sim", "1", "devtower"])
    agent.poll()
    assert gs.bit.status()["tower"] == ["devtower1"]
    for _ in range(int(3.0 / TICK)):    # a new session's status glow settles
        clk.advance(TICK)
        agent.poll()
        gs.tick(TICK)
    seen = len(server.sent)
    assert gs.run_action("test") is None

    lit_order = []
    was = set()
    for _ in range(int(BEAT_S * 12 / TICK)):
        clk.advance(TICK)
        agent.poll()
        gs.tick(TICK)
        for _dev, msg in server.sent[seen:]:
            if msg["address"] != "/devtower1/leds":
                continue
            frame = bytes(msg["args"][0])
            assert len(frame) == (BAR_PIXELS + 4 * 24 + 3) * 3
            assert not any(frame[:BAR_PIXELS * 3])
            lit = set()
            for r in range(4):
                lo = (BAR_PIXELS + r * 24) * 3
                pixels = {frame[i:i + 3]
                          for i in range(lo, lo + 24 * 3, 3)}
                assert len(pixels) == 1, (r, pixels)
                if pixels != {bytes(3)}:
                    lit.add(r)
            lit_order += sorted(lit - was)
            was = lit
        seen = len(server.sent)
    # The default call (taps 0, 1.5, 3; a swing on 0; squeezes 0, 3) lights
    # responders 0, 1 and 3 in every measure, three measures in 12 beats.
    assert lit_order == [0, 1, 3] * 3


def test_live_stack_a_tap_blinks_both_tuneshrooms_frames():
    """A real /game/tap from ie1 reaches only player1's 12 px frame, with
    or without Start: magenta, fading out, then dark."""
    pytest.importorskip("luxaeterna")
    from pathlib import Path

    from control.catalog import load_catalog
    from control.engine import GameServer
    from control.room_binding import RoomBindingRegistry
    from control.rooms import Room
    from devicelink.agent import DeviceLinkAgent
    from tests.test_devicelink_agent import FakeServer, _Clock

    root = Path(__file__).resolve().parents[1]
    reg = BitRegistry.discover()
    clk = _Clock(100.0)
    catalog = load_catalog(root / "instruments")
    gs = GameServer({NAME: reg.bit_class(NAME)}, cue_horizon=0.06, clock=clk,
                    carried_instruments={
                        "tuneshroom": catalog.get("published",
                                                  "tuneshroom").instrument},
                    room_binding=RoomBindingRegistry())
    gs.room = Room(name="MIDITEST",
                   profile=load_terrarium_config("terrarium.toml")
                   .rooms["MIDITEST"].profile,
                   node_id="ROOM_MIDITEST_NODE")
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=clk, horizon=0.06)
    gs.load_bit(NAME, config=reg.resolve_config(NAME, {}))
    gs.run()
    for client, dev in (("c1", "ie1"), ("c2", "ie2")):
        server.arrive(client)
        server.deliver(client, "/game/hello", "ssss",
                       [dev, "sim", "1", "tuneshroom"])
        agent.poll()
    assert gs.bit.status()["shrooms"] == ["ie1", "ie2"]

    def run(seconds):
        for _ in range(int(seconds / TICK)):
            clk.advance(TICK)
            agent.poll()
            gs.tick(TICK)

    run(3.0)                            # a new session's status glow settles
    seen = len(server.sent)
    server.deliver("c1", "/game/tap", "sffi", ["ie1", 0.0, 80.0, 1],
                   timestamp=clk())
    run(0.5)
    frames = {"ie1": [], "ie2": []}
    for _dev, msg in server.sent[seen:]:
        for dev, out in frames.items():
            if msg["address"] == f"/{dev}/leds":
                out.append(bytes(msg["args"][0]))
    out = frames["ie1"]
    assert out
    assert all(len(f) == 12 * 3 for f in out)
    assert all(len({f[i:i + 3] for i in range(0, 36, 3)}) == 1 for f in out)
    assert out[0][:3] == bytes((255, 0, 255))
    assert out[-1] == bytes(36)
    assert not any(f[:3] == bytes((255, 0, 255)) for f in frames["ie2"])


def _answer_lines(capsys):
    return [line for line in capsys.readouterr().out.splitlines()
            if line.startswith(("answer ", "====== Judging"))]


def test_judging_prints_each_correct_answer_beat_at_its_o2_time(capsys):
    bit = _play(_connected(), [], until_beat=7.9)  # before measure 3
    assert _answer_lines(capsys) == [
        line for measure, beats in ((1, (0, 1.5, 3)), (2, (4, 5.5, 7)))
        for line in (f"====== Judging {measure} Start ======", *(
            f"answer tap measure {measure} beat {b % 4 + 1:g}: "
            f"o2 t={bit._seq.time_at(b) + JUDGE_DELAY_S:.3f} s" for b in beats))]


def test_an_answer_beat_prints_only_once_its_time_arrives(capsys):
    """Lines come beat by beat, not all together when judging starts."""
    bit = _play(_connected(), [], until_beat=6.5)
    lines = _answer_lines(capsys)
    assert [line.split(":")[0] for line in lines][-3:] == [
        "====== Judging 2 Start ======",
        "answer tap measure 2 beat 1",
        "answer tap measure 2 beat 2.5"]
    bit.fires(_judged(7.0) + TICK)
    assert _answer_lines(capsys) == [
        f"answer tap measure 2 beat 4: o2 t={_judged(7.0):.3f} s"]


def test_an_answer_beats_print_waits_out_the_cue_horizon(capsys):
    """`at` is a horizon ahead of the real time the beat is printed at."""
    bit = _connected()
    bit.cue_horizon = 0.06
    bit.actions()["test"][1](10.0)
    bit.fires(_judged(4.0) + 0.05)
    assert not [line for line in _answer_lines(capsys)
                if line.startswith("answer tap measure 2")]
    bit.fires(_judged(4.0) + 0.07)
    assert _answer_lines(capsys)[-1] == (
        f"answer tap measure 2 beat 1: o2 t={_judged(4.0):.3f} s")


def test_answer_beats_keep_printing_on_later_passes(capsys):
    _play(_connected(), [], until_beat=4 * LOOP_BEATS)
    lines = _answer_lines(capsys)
    assert [line.split(":")[0] for line in lines
            if "measure 4" in line] == [
        "answer tap measure 4 beat 1", "answer tap measure 4 beat 2.5",
        "answer tap measure 4 beat 4"]


def _bar_paint(cues, dev="devtower1"):
    """pixel -> W level, for the bar pixels painted on `dev`."""
    return {c.pixel: c.rgb[3] for c in cues
            if isinstance(c, PixelFlashCue) and c.dev == dev and c.pixel < BAR_PIXELS}


def _judged_tap(bit, beat, dev="ie1", error=0.0):
    return bit.verb_handlers()["tap"](dev, [], _judged(beat + error))


def test_a_tap_earning_over_a_tenth_adds_one_to_progress():
    bit = _connected()
    _start(bit)
    _judged_tap(bit, 4.0)
    assert bit._progress == 1
    assert bit.status()["progress"] == "1/50"


@pytest.mark.parametrize("points,adds", [(0.11, 1), (0.09, 0)])
def test_progress_needs_more_than_a_tenth_of_a_point(points, adds):
    bit = _connected()
    _start(bit)
    _judged_tap(bit, 4.0, error=-(1 - points) * 0.35)
    assert bit._open_taps[(4.0, "tap")]["ie1"] == pytest.approx(points)
    assert bit._progress == adds


def test_a_tap_that_takes_no_beat_adds_no_progress():
    bit = _connected()
    _start(bit)
    _judged_tap(bit, 1.0)
    assert bit._progress == 0


def test_a_second_tap_on_a_taken_beat_adds_no_progress():
    bit = _connected()
    _start(bit)
    _judged_tap(bit, 4.0)
    _judged_tap(bit, 4.0, error=0.05)
    assert bit._progress == 1


def test_every_player_adds_to_one_shared_progress():
    bit = _trio("beats3")
    _start(bit)
    h = bit.verb_handlers()
    for verb, dev in (("tap", "ie1"), ("swing", "ie2"), ("squeeze", "ie3")):
        h[verb](dev, [], _judged(4.0))
    assert bit._progress == 3


def test_a_tap_before_start_adds_no_progress():
    bit = _connected()
    bit.verb_handlers()["tap"]("ie1", [], _judged(4.0))
    assert bit._progress == 0


def test_progress_stops_at_fifty_and_paints_no_more():
    bit = _connected()
    _start(bit)
    bit._progress = 49
    assert _bar_paint(_judged_tap(bit, 4.0))
    assert bit._progress == 50
    assert not _bar_paint(_judged_tap(bit, 6.0))
    assert bit._progress == 50


@pytest.mark.parametrize("progress,lit", [
    (0, {}),
    (1, {0: 255, 1: 255}),
    (25, {px: 255 for px in range(50)}),
    (50, {px: 255 for px in range(100)}),
])
def test_the_bar_fills_from_the_bottom_two_leds_a_point(progress, lit):
    from bits.mushica.mushica_bit import bar_light_value
    painted = {px: bar_light_value(px, progress) for px in range(BAR_PIXELS)}
    assert {px: v for px, v in painted.items() if v} == lit


def test_a_scoring_tap_paints_the_bar_at_once_and_blinks_too():
    bit = _connected()
    _start(bit)
    cues = _judged_tap(bit, 4.0)
    assert _bar_paint(cues) == {0: 255, 1: 255}
    assert {c.dev for c in cues} == {"devtower1", "ie1"}
    assert {c.when for c in cues if c.dev == "devtower1"} == {_judged(4.0)}


def test_a_tap_that_scores_nothing_does_not_paint_the_bar():
    bit = _connected()
    _start(bit)
    assert not _bar_paint(_judged_tap(bit, 1.0))


def test_fires_renews_the_bar_before_its_paint_lapses():
    bit = _connected()
    _start(bit)
    bit._progress = 25
    at, renewals = 10.0, []
    while at < 13.0:
        at += TICK
        if _bar_paint(bit.fires(at)):
            renewals.append(at)
    assert len(renewals) >= 5
    gaps = [b - a for a, b in zip(renewals, renewals[1:])]
    assert max(gaps) < 1.0        # BAR_HOLD_S: the paint never goes out


def test_a_tower_joining_late_gets_the_bar_on_the_next_renewal():
    bit = _bit()
    bit.on_join("ie1", "shroom")
    _start(bit)
    _judged_tap(bit, 4.0)
    bit.fires(_judged(4.0))
    bit.on_join("devtower1", "tower")
    assert _bar_paint(bit.fires(_judged(4.0) + 0.6)) == {0: 255, 1: 255}


# -- the game (Start) ---------------------------------------------------------

GAME_END_BEAT = 80 * BEATS_PER_MEASURE
OWNER = {"tap": "ie1", "swing": "ie2", "squeeze": "ie3"}


def _run_game(bit, answers=lambda measure, i, gesture: True,
              until_beat=GAME_END_BEAT + 8, t0=10.0, seed=1, extra=()):
    """Start the game at t0 with ie1, ie2 and ie3 seated, and tick to
    `until_beat`. Each measure's i-th answer beat for `gesture` (measures
    from 0) is answered dead on by its player when answers(measure, i,
    gesture) says so; each (grid beat, gesture) of `extra` is made by that
    gesture's player at that beat too."""
    bit._rng.seed(seed)
    out = bit.actions()["start"][1](t0)
    done = set()
    pending = sorted(extra)
    at = t0
    while at < _when(until_beat, t0):
        at += TICK
        for measure, call in list(bit._measure_calls.items()):
            for i, (beat, gesture) in enumerate(bit._layout(call)[1]):
                target = measure * LOOP_BEATS + beat
                when = _judged(target, t0)
                if (measure, i) in done or when > at:
                    continue
                done.add((measure, i))
                if answers(measure, i, gesture):
                    out += bit.verb_handlers()[gesture](
                        OWNER[gesture], [], when)
        while pending and _judged(pending[0][0], t0) <= at:
            beat, gesture = pending.pop(0)
            out += bit.verb_handlers()[gesture](
                OWNER[gesture], [], _judged(beat, t0))
        out += bit.fires(at)
    return out


def _calls(bit):
    """Each measure's call, in order."""
    return [bit._measure_calls[m] for m in sorted(bit._measure_calls)]


TAP_LEVEL, SWING_LEVEL = {"tap": "tap-1-1"}, {"swing": "swing-1-1"}


def test_test_loops_the_dropdowns_call_and_start_runs_the_game():
    test, game = _trio(), _trio()
    _start(test)
    assert "stage" not in test.status() and "level" not in test.status()
    assert game.actions()["start"][1](10.0) != "already started"
    assert game.status()["stage"] == 0
    assert game.status()["level"] == 1
    assert game.status()["level right"] == "0/2"
    assert game.status()["measure"] == "1/80"
    assert (game.status()["tap"], game.status()["swing"],
            game.status()["squeeze"]) == ("tap-1-1", "none", "none")
    assert game.actions()["test"][1](11.0) == "already started"
    assert game.actions()["start"][1](11.0) == "already started"


def test_the_game_is_eighty_measures_then_everything_stops():
    bit = _trio()
    cues = _run_game(bit)
    end = _when(GAME_END_BEAT)
    assert bit.status()["state"] == "over"
    assert bit.status()["measure"] == "80/80"
    assert len(bit._measure_calls) == 80
    assert bit._measures_begun == 80
    # The music stops at the end: every track of music3, its drums and the
    # ones before them, purged, nothing after.
    purged = [c.tag for c in cues if isinstance(c, MusicPurge)]
    assert sorted(purged[-6:]) == sorted(MUSIC_TRACKS["music3"])
    later = _run(bit, [], _when(GAME_END_BEAT + 40))
    assert not _note_ons(later)
    assert not [c for c in later if isinstance(c, PixelFlashCue)
                and c.dev == "devtower1" and c.pixel >= BAR_PIXELS]


def test_a_tap_after_the_game_is_over_is_not_judged():
    bit = _trio()
    _run_game(bit)
    ratings = bit.ratings("ie1")
    cues = _tap(bit, "ie1", _judged(GAME_END_BEAT + 8.75))
    assert [c for c in cues if isinstance(c, PlayCue)] == [
        PlayCue("ie1", "aaah", "key=69")]
    assert bit.ratings("ie1") == ratings


def test_eighty_measures_at_105_bpm_is_about_three_minutes():
    assert GAME_END_BEAT * BEAT_S == pytest.approx(182.86, abs=0.01)


def test_stage_zero_teaches_tap_then_swing_then_squeeze():
    """Played perfectly, each level takes its two right measures."""
    bit = _trio()
    _run_game(bit, until_beat=6 * LOOP_BEATS + 1)
    assert bit._level_calls[:3] == [TAP_LEVEL, SWING_LEVEL,
                                    {"squeeze": "squeeze-1-1"}]
    assert _calls(bit)[:6] == [TAP_LEVEL] * 2 + [SWING_LEVEL] * 2 + [
        {"squeeze": "squeeze-1-1"}] * 2
    assert len(bit._level_calls[3]) == 2
    assert bit.status()["stage"] == 1


def test_a_level_plays_its_call_until_two_measures_are_right():
    """player1 taps nothing in the first two measures of tap-1-1, then
    gets two right."""
    bit = _trio()
    _run_game(bit, answers=lambda m, i, g: m >= 2,
              until_beat=5 * LOOP_BEATS + 1)
    assert _calls(bit)[:5] == [TAP_LEVEL] * 4 + [SWING_LEVEL]


def test_the_two_right_measures_need_not_be_in_a_row():
    bit = _trio()
    _run_game(bit, answers=lambda m, i, g: m in (0, 2),
              until_beat=4 * LOOP_BEATS + 1)
    assert _calls(bit)[:4] == [TAP_LEVEL] * 3 + [SWING_LEVEL]


@pytest.mark.parametrize("good", [0, 1, 2])
def test_a_measure_is_right_only_with_every_beat_good(good):
    """tap-1-1 asks for 3 taps a measure: fewer GOOD, never right."""
    bit = _trio()
    _run_game(bit, answers=lambda m, i, g: i < good,
              until_beat=4 * LOOP_BEATS + 1)
    assert len(bit._layout(TAP_LEVEL)[1]) == 3
    assert _calls(bit)[:4] == [TAP_LEVEL] * 4
    assert bit.status()["level right"] == "0/2"


def test_one_bad_gesture_keeps_a_measure_from_being_right():
    """Every beat GOOD in each measure, but a stray tap between beats in
    the first two: only measures 3 and 4 are right."""
    bit = _trio()
    _run_game(bit, extra=[(0.75, "tap"), (4.75, "tap")],
              until_beat=5 * LOOP_BEATS + 1)
    assert bit.ratings("ie1")["BAD"] == 2
    assert _calls(bit)[:5] == [TAP_LEVEL] * 4 + [SWING_LEVEL]


def test_a_gesture_the_level_does_not_ask_for_spoils_nothing():
    """player2's swing in tap-1-1 is not judged, so not BAD."""
    bit = _trio()
    _run_game(bit, extra=[(0.75, "swing"), (4.75, "swing")],
              until_beat=2 * LOOP_BEATS + 1)
    assert bit.ratings("ie2")["BAD"] == 0
    assert _calls(bit)[:3] == [TAP_LEVEL] * 2 + [SWING_LEVEL]


@pytest.mark.parametrize("seed", range(5))
def test_the_random_stages_pair_then_trio_then_harder_trio(seed):
    """Stage 1: two gestures at difficulty 1 for 5 levels; stage 2: all
    three at difficulty 1 or 2 for 5 levels; stage 3: all three, difficulty
    1 to 3, to the end."""
    bit = _trio()
    _run_game(bit, seed=seed)
    levels = bit._level_calls
    assert len(levels) == 40                # 80 measures, 2 each
    stage1, stage2, stage3 = levels[3:8], levels[8:13], levels[13:]
    for call in stage1:
        assert len(call) == 2
        assert all(m.split("-")[1] == "1" for m in call.values()), call
    for call in stage2:
        assert set(call) == {"tap", "swing", "squeeze"}
        assert all(m.split("-")[1] in ("1", "2") for m in call.values()), call
    for call in stage3:
        assert set(call) == {"tap", "swing", "squeeze"}
        assert all(m.split("-")[1] in ("1", "2", "3")
                   for m in call.values())
    # every level picks a different call
    for before, after in zip(levels[3:], levels[4:]):
        assert before != after
    assert bit.status()["stage"] == 3


def test_stage_one_picks_every_pair_of_gestures():
    bit = _trio()
    pairs = {frozenset(bit._random_call(1, None)) for _ in range(200)}
    assert pairs == {frozenset(p) for p in (("tap", "swing"),
                                            ("tap", "squeeze"),
                                            ("swing", "squeeze"))}


@pytest.mark.parametrize("stage", [2, 3])
def test_each_random_stage_reaches_its_own_difficulty(stage):
    """Stage 2's calls reach difficulty 2 and stage 3's difficulty 3."""
    bit = _trio()
    assert any(m.split("-")[1] == str(stage)
               for _ in range(50)
               for m in bit._random_call(stage, None).values())


def test_in_the_random_stages_every_asked_player_must_pass():
    """After stage 0, player3 squeezes nothing: once a level asks for a
    squeeze it repeats to the end, still in stage 1."""
    bit = _trio()
    _run_game(bit, answers=lambda m, i, g: m < 6 or g != "squeeze")
    levels, calls = bit._level_calls, _calls(bit)
    assert "squeeze" in levels[-1]
    assert all("squeeze" not in c for c in levels[3:-1])
    first = calls.index(levels[-1], 6)
    assert all(c == levels[-1] for c in calls[first:])
    assert all(len(c) == 2 for c in levels[3:])
    assert bit.status()["stage"] == 1


def test_the_dropdowns_and_status_show_the_levels_call():
    bit = _trio()
    _run_game(bit, until_beat=2 * LOOP_BEATS + 1)
    status = bit.status()
    assert (status["tap"], status["swing"], status["squeeze"]) == (
        "none", "swing-1-1", "none")
    assert status["stage"] == 0 and status["level"] == 2
    assert status["level right"] == "0/2" and status["measure"] == "3/80"
    assert bit.actions()["swing"][3] == "swing-1-1"


# -- each stage's music ------------------------------------------------------

def test_each_stage_has_its_own_music_and_the_drums_add_up():
    assert STAGE_MUSICS == {0: "music0", 1: "music1", 2: "music2",
                            3: "music3"}
    tags = {name: {t.asset for t in tracks} for name, tracks in MUSICS.items()}
    assert tags == MUSIC_TRACKS


def test_the_game_starts_on_music0_whatever_the_dropdown():
    bit = _trio()
    assert _music(bit, name="music3") == []
    cues = bit.actions()["start"][1](10.0)
    assert {c.tag for c in _note_ons(cues)} <= set(MUSIC0_PARTS)
    assert bit.status()["music"] == "music0"
    assert bit.status()["tracks"] == "3/3"


def test_test_plays_the_dropdowns_music():
    bit = _trio()
    assert _music(bit, name="music2") == []
    cues = _run(bit, _start(bit), 10.0 + 4 * BEAT_S)
    assert {c.tag for c in _note_ons(cues)} == MUSIC_TRACKS["music2"]


# Played perfectly, the first measure (from 0) of each stage: stage 0 is 3
# levels, stages 1 and 2 are 5 each, every level 2 measures.
STAGE_FIRST_MEASURE = {0: 0, 1: 6, 2: 16, 3: 26}
# The beat each drum comes in on: its music's first downbeat.
DRUM_START = {"kick": 24, "hats": 64, "elektrokit": 104}


def test_each_stage_brings_its_music_in_on_its_first_downbeat():
    """Played perfectly, stage 1 starts at measure 7 (beat 24), stage 2 at
    measure 17 (beat 64), stage 3 at measure 27 (beat 104): each stage's
    new tracks come in on that downbeat, the last stage's baseline, keys and
    support are dropped there, and nothing of a music sounds before its
    stage."""
    bit = _trio()
    cues = _run_game(bit, until_beat=30 * LOOP_BEATS)
    first_stage = {}
    for stage, music in sorted(STAGE_MUSICS.items()):
        for track in MUSICS[music]:
            first_stage.setdefault(track.asset, stage)
    for tag, stage in first_stage.items():
        start = STAGE_FIRST_MEASURE[stage] * LOOP_BEATS
        ons = [round((c.when - 10.0) / BEAT_S, 6) for c in _note_ons(cues)
               if c.tag == tag]
        assert ons and min(ons) >= start, tag
    assert bit.status()["stage"] == 3
    assert bit.status()["music"] == "music3"
    assert bit.status()["tracks"] == "6/6"
    # Each switch drops the baseline, keys and support, never a drum.
    purged = [c.tag for c in cues if isinstance(c, MusicPurge)]
    assert purged == ["baseline0", "keys0", "support0",
                      "baseline1", "keys1", "support1",
                      "baseline2", "keys2", "support2"]
    # Nothing of a dropped track sounds from its stage's end: a note the
    # look-ahead already sent for then is queued ahead of the track's purge,
    # which drops it, and none comes after the purge.
    ends = {f"{part}{n}": end for n, end in ((0, 24), (1, 64), (2, 104))
            for part in ("baseline", "keys", "support")}
    purge_at = {c.tag: i for i, c in enumerate(cues)
                if isinstance(c, MusicPurge)}
    for i, c in enumerate(cues):
        if (c in _note_ons([c]) and c.tag in ends
                and round((c.when - 10.0) / BEAT_S, 6) >= ends[c.tag]):
            assert i < purge_at[c.tag], c.tag


def test_a_stage_switch_releases_the_old_tracks_on_the_downbeat_first():
    """At stage 1's downbeat (beat 24) every dropped track's keys are
    released, ahead of any new track's note at that moment."""
    bit = _trio()
    cues = _run_game(bit, until_beat=7 * LOOP_BEATS)
    at = _when(24)
    moment = [c for c in cues if isinstance(c, MusicCue)
              and c.when == pytest.approx(at)]
    offs = [i for i, c in enumerate(moment) if c.tag in MUSIC0_PARTS
            and c.status & 0xF0 == 0x80]
    ons = [i for i, c in enumerate(moment) if c.tag not in MUSIC0_PARTS
           and c.status & 0xF0 == 0x90 and c.data2 > 0]
    assert offs and ons and max(offs) < min(ons)


@pytest.mark.parametrize("tag, loop", [("kick", 32), ("hats", 32),
                                       ("elektrokit", 4)])
def test_each_drum_plays_on_unbroken_from_its_stage_to_the_end(tag, loop):
    """Every note of every loop of a drum, from its stage's downbeat to the
    game's end, each exactly once, never purged: the drums add up."""
    bit = _trio()
    cues = _run_game(bit, until_beat=GAME_END_BEAT - 1)
    start = DRUM_START[tag]
    hits = [(round((c.when - 10.0) / BEAT_S, 6), c.data1)
            for c in _note_ons(cues) if c.tag == tag]
    assert tag not in [c.tag for c in cues if isinstance(c, MusicPurge)]
    assert len(hits) == len(set(hits))
    assert min(hits)[0] >= start
    first = -(-start // loop) * loop        # the first whole loop's start
    ref = sorted((b - first, key) for b, key in hits
                 if first <= b < first + loop)
    assert ref
    k = first
    while k + loop <= GAME_END_BEAT - 2:
        assert sorted((b - k, key) for b, key in hits
                      if k <= b < k + loop) == ref, k
        k += loop
    # a drum coming in mid-loop comes in at that point of its loop
    assert sorted((b - (first - loop), key) for b, key in hits
                  if b < first) == [
        (r, key) for r, key in ref if r >= start - (first - loop)]


def test_a_game_held_in_stage_zero_never_leaves_music0():
    bit = _trio()
    cues = _run_game(bit, answers=lambda m, i, g: g != "squeeze",
                     until_beat=40 * LOOP_BEATS)
    assert bit.status()["stage"] == 0
    assert {c.tag for c in _note_ons(cues)} == set(MUSIC0_PARTS)


# -- the player lights ------------------------------------------------------

RED, YELLOW_LIGHT, BLUE = (255, 0, 0), (255, 200, 0), (0, 0, 255)
PLAYER_LIGHTS = (RED, YELLOW_LIGHT, BLUE)
TAP_WINDOW_BEATS = 0.35
MISS_SPOTTED_S = 0.020 + JUDGE_DELAY_S + 0.050  # grace, slide and slack
TAP_1_1 = (0, 2, 4, 6)          # tap-1-1's beats, two measures of it


def _light(cues, seat, dev="devtower1"):
    """(when, colour, duration) for every paint of `seat`'s player light."""
    return [(c.when, c.rgb[:3], c.duration) for c in cues
            if isinstance(c, PixelFlashCue) and c.dev == dev
            and c.pixel == PLAYER_LIGHT_PIXEL + seat]


def _lights_run(bit, taps, until_beat, t0=10.0):
    """Test at t0 with ie1 tapping each (dev, beat) of `taps`; every cue."""
    cues = bit.actions()["test"][1](t0)
    at = t0
    pending = sorted(taps, key=lambda tap: tap[1])
    while at < _when(until_beat, t0):
        at += TICK
        while pending and _judged(pending[0][1], t0) <= at:
            dev, beat = pending.pop(0)
            cues += bit.verb_handlers()["tap"](dev, [], _judged(beat, t0))
        cues += bit.fires(at)
    return cues


def test_the_player_lights_follow_the_responders_in_the_towers_frame():
    from control.catalog import load_catalog
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    tower = load_catalog(root / "instruments").get(
        "published", "devtower").instrument
    assert PLAYER_LIGHT_PIXEL == BAR_PIXELS + 4 * 24 == 196
    assert tower.pixels == PLAYER_LIGHT_PIXEL + 3


def test_no_player_light_before_start():
    bit = _trio()
    assert not _light(bit.fires(10.0), 0)


def test_start_lights_red_yellow_and_blue_full():
    cues = _start(_trio())
    for seat, rgb in enumerate(PLAYER_LIGHTS):
        assert _light(cues, seat) == [(10.0, rgb, 1.0)]


def test_a_player_answering_every_beat_keeps_their_light_full():
    cues = _lights_run(_trio(), [("ie1", b) for b in TAP_1_1], AFTER_ONE_PASS)
    assert {rgb for _w, rgb, _d in _light(cues, 0)} == {RED}


def test_a_missed_beat_dims_the_players_light_until_the_next_measure():
    """Beat 1 of measure 1 left alone: red dims off once its GOOD window has
    closed, and lights up full again as measure 2 begins."""
    taps = [("ie1", b) for b in TAP_1_1 if b != 0]
    paints = _light(_lights_run(_trio(), taps, AFTER_ONE_PASS), 0)
    dims = [(w, rgb, d) for w, rgb, d in paints if rgb != RED]
    spotted = _when(TAP_WINDOW_BEATS) + MISS_SPOTTED_S
    # Spotted on the first tick past it, its first dimmer step the next.
    assert dims and spotted < dims[0][0] <= spotted + 2 * TICK
    levels = [rgb[0] for _w, rgb, _d in dims]
    assert levels == sorted(levels, reverse=True)
    ends = {round(w + d, 6) for w, _rgb, d in dims}    # one dim, one end
    assert len(ends) == 1
    assert dims[0][0] - TICK - 1e-6 <= min(ends) - 0.3 < dims[0][0]
    after = [(w, rgb) for w, rgb, _d in paints if w > dims[-1][0]]
    assert after[0] == (pytest.approx(_when(4), abs=TICK), RED)
    assert all(rgb == RED for _w, rgb in after)


def test_a_bad_gesture_dims_the_players_light_at_once():
    """A tap halfway between beats 1 and 3 takes no beat: BAD."""
    taps = [("ie1", b) for b in TAP_1_1] + [("ie1", 1.0)]
    paints = _light(_lights_run(_trio(), taps, 3.5), 0)
    dims = [w for w, rgb, _d in paints if rgb != RED]
    assert _judged(1.0) < dims[0] <= _judged(1.0) + 2 * TICK


def test_only_the_failing_players_light_dims():
    """beats1 asks for taps only: yellow and blue stay full whatever ie1 does."""
    cues = _lights_run(_trio(), [], AFTER_ONE_PASS)
    assert any(rgb != RED for _w, rgb, _d in _light(cues, 0))
    assert {rgb for _w, rgb, _d in _light(cues, 1)} == {YELLOW_LIGHT}
    assert {rgb for _w, rgb, _d in _light(cues, 2)} == {BLUE}


def test_a_lit_player_light_is_renewed_before_its_paint_lapses():
    cues = _lights_run(_trio(), [("ie1", b) for b in TAP_1_1], AFTER_ONE_PASS)
    whens = [w for w, _rgb, _d in _light(cues, 1)]
    assert all(b - a <= 0.5 + TICK for a, b in zip(whens, whens[1:]))
    assert whens[-1] > _when(AFTER_ONE_PASS) - 0.5 - TICK


def test_the_game_clears_the_player_lights_at_its_end():
    bit = _trio()
    cues = _run_game(bit, until_beat=GAME_END_BEAT + 4)
    end = _when(GAME_END_BEAT)
    for seat in range(3):
        paints = _light(cues, seat)
        assert paints[-1][1:] == ((0, 0, 0), 0.05)
        assert paints[-1][0] == pytest.approx(end, abs=TICK)
        assert all(w + d <= end + 1.0 for w, _rgb, d in paints)
