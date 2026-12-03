# Metronome Lux Aeterna Test Bit Implementation Plan (plan 2 of 2)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace MetronomeBit 1.0.0 with a single-player, unscored test Bit whose every light is a Lux Aeterna preset fired through a declared Function.

**Architecture:** `bits/metronome/` splits into pure modules (`rounds.py` for outcomes, tempo and tilt; `lights.py` for manifests, lanes and the function table) and `metronome_bit.py`, which owns the beat grid, judging and cue emission. Two small shared additions land in `control/`: a beat judge and a tempo map on `Sequencer`.

**Tech Stack:** Python 3.14 in `.venv`, pytest, Lux Aeterna (sibling checkout, editable install), `node --test` for Console JS.

**Spec:** `docs/superpowers/specs/2026-12-02-metronome-lux-test-bit-design.md`. Read sections 4 and 5 before any task.

**Depends on:** plan 1 (`2026-12-03-luxaeterna-effect-presets.md`) merged to luxaeterna `main` and pulled into `/Users/chris/projects/luxaeterna`. Its `docs/presets.md` is the preset reference.

**Branch:** create `claude/metronome-lux-test-bit` from `origin/beats-tuneshroom-play-squeeze` (Victor's unmerged Beats branch: squeeze, `sensed_at`, Console dropdowns and the 196-pixel Dev Tower exist only there), then cherry-pick the spec and both plan docs onto it. Before opening a PR, re-check whether that branch has merged to `main` and rebase onto `main` if so.

**Run tests with:** `.venv/bin/python -m pytest tests -q` (never bare `python3`; a fresh worktree needs `ln -s "$HOME/projects/mm-terrarium/.venv" .venv`).

## Global Constraints

- No `PixelFlashCue` and no `SolidCue` anywhere under `bits/metronome/`.
- Every light effect is a `Function` in the Bit's function table; handlers and `fires()` emit `FireFunction`, never a bare light tuple, except the tilt gain (Task 8).
- A Bit imports only the stdlib and mm-terrarium. Venue code never imports `contract_kit/`.
- `bits/beats/` is not edited.
- Roles are unscored JAM roles. No scored role, no handshake reservation.
- Round shape: 4 measures of 4/4; measure 1 presentation, measure 2 answer, measures 3 and 4 ending on half notes. 8 rounds. One count-in measure first.
- Tempo: starts 80 BPM, steps of 20, floor 80, cap 140, changes only on a round's first downbeat.
- Judge values: hit window 0.35 beat, late grace 20 ms, judge delay 50 ms, slack 50 ms.
- Tilt: 0 degrees is 0.20, 80 degrees and beyond is 1.00, linear between; absolute value; past 90 folds as `180 - angle`.
- Gesture colours (hue): tap magenta 0.83, swing yellow 0.17, squeeze cyan 0.50. Hit green 0.33, miss red 0.0.
- `__init__` takes `config` first.
- No em dashes in any doc or comment.

## Review Focus

1. A gesture stamped before clock sync (`sensed_at` of -1) or with a non-numeric arg: judged on Control's clock, never raises. (Task 6)
2. The Dev Tower joins late or rejoins mid-game: effects reach it from the next beat; with none seated, the shroom shows them. (Task 9)
3. A stalled tick, `fires(at)` jumping a whole round: every beat, verdict and ending is still emitted exactly once and the tempo still changes once. (Task 5, Task 6)
4. Tilt garbage (missing arg, NaN, 500, -30): clamped to a level between 0.20 and 1.00, never raises. (Task 8)
5. A gesture exactly on the boundary between the answer measure's fourth slot and the ending, or two gestures in one slot: one verdict per beat, the late one not judged. (Task 6)

## File Structure

| File | Responsibility |
|---|---|
| `control/beat_judge.py` (new) | Window arithmetic shared by rhythm Bits |
| `control/sequencer.py` (modify) | Tempo map: `set_bpm` |
| `bits/metronome/rounds.py` (new) | Pure: outcome table, tempo ladder, tilt curve |
| `bits/metronome/lights.py` (new) | Lane constants, role light manifests, zones, the function table |
| `bits/metronome/metronome_bit.py` (rewrite) | Grid, phases, judging, music, status |
| `bits/metronome/bit.toml` (rewrite) | Manifest 2.0.0 |
| `bits/metronome/assets/*.mid` (new) | Placeholder loops |
| `tests/test_metronome_*.py` | Old seven deleted in Task 3; new ones per task |

---

### Task 1: `control/beat_judge.py`

**Files:** Create `control/beat_judge.py`; Test `tests/test_beat_judge.py`

**Interfaces:**
- Produces:
  - Constants `HIT_WINDOW_BEATS = 0.35`, `LATE_GRACE_S = 0.020`, `JUDGE_DELAY_S = 0.050`, `JUDGE_SLACK_S = 0.050`.
  - `beat_error(t: float, beat_time: float, beat_s: float, *, late_grace_s: float = LATE_GRACE_S, judge_delay_s: float = JUDGE_DELAY_S) -> float`: the gesture's signed error in beats from `beat_time + judge_delay_s`, late positive, with up to `late_grace_s` of lateness forgiven.
  - `is_hit(error_beats: float, window: float = HIT_WINDOW_BEATS) -> bool`.
  - `slot_index(t: float, first_beat_time: float, beat_s: float, *, judge_delay_s: float = JUDGE_DELAY_S) -> int`: which beat's slot `t` falls in, slot `k` covering half a beat either side of beat `k`'s delayed time; may be negative or past the last beat.
  - `slot_close(beat_time: float, beat_s: float, *, judge_delay_s: float = JUDGE_DELAY_S, slack_s: float = JUDGE_SLACK_S) -> float`: when a silent slot may be called a miss: `beat_time + judge_delay_s + 0.5 * beat_s + slack_s`.

- [ ] **Step 1: Write the failing tests**

```python
B = 0.75   # 80 BPM

def test_dead_on_is_the_delayed_beat():
    assert beat_error(10.050, 10.0, B) == pytest.approx(0.0)

def test_late_within_grace_is_dead_on_and_past_grace_counts_from_it():
    assert beat_error(10.070, 10.0, B) == pytest.approx(0.0)
    assert beat_error(10.070 + 0.075, 10.0, B) == pytest.approx(0.1)

def test_early_is_negative_and_ungraced():
    assert beat_error(10.050 - 0.075, 10.0, B) == pytest.approx(-0.1)

def test_hit_window_edges():
    assert is_hit(0.35) and is_hit(-0.35) and not is_hit(0.3501)

def test_slot_index_and_close():
    assert slot_index(10.05, 10.0, B) == 0
    assert slot_index(10.05 + 0.374, 10.0, B) == 0
    assert slot_index(10.05 + 0.376, 10.0, B) == 1
    assert slot_index(9.0, 10.0, B) == -1
    assert slot_close(10.0, B) == pytest.approx(10.475)
```

- [ ] **Step 2: Run** `pytest tests/test_beat_judge.py -q`. Expected: ImportError.
- [ ] **Step 3: Implement the module**
- [ ] **Step 4: Run it again.** Expected: pass.
- [ ] **Step 5: Commit** `feat(control): beat_judge, the shared on-the-beat window`

---

### Task 2: Tempo map on `Sequencer`

**Files:** Modify `control/sequencer.py`; Test `tests/test_sequencer.py`

**Interfaces:**
- Produces: `Sequencer.set_bpm(bpm: float, from_beat: float) -> None`. From grid beat `from_beat` onward the tempo is `bpm`; every beat before it keeps the time it had. `time_at` and `beat_at` become piecewise over the tempo segments and stay inverses. `self.bpm` reads the latest tempo. `from_beat` earlier than the last change's beat raises `ValueError`. `start()` clears all changes back to the constructor's tempo.

- [ ] **Step 1: Write the failing tests** (build a `Sequencer` the way the existing tests in this file do)

```python
def test_set_bpm_keeps_earlier_beats_and_bends_later_ones():
    seq = Sequencer(80.0); seq.start(100.0)
    seq.set_bpm(100.0, from_beat=16.0)
    assert seq.time_at(8.0) == pytest.approx(106.0)          # 0.75 s a beat
    assert seq.time_at(16.0) == pytest.approx(112.0)
    assert seq.time_at(20.0) == pytest.approx(112.0 + 4 * 0.6)
    assert seq.beat_at(seq.time_at(19.5)) == pytest.approx(19.5)
    assert seq.beat_at(105.25) == pytest.approx(7.0)
    assert seq.bpm == 100.0

def test_two_changes_stack_and_an_earlier_one_is_refused():
    seq = Sequencer(80.0); seq.start(0.0)
    seq.set_bpm(100.0, 16.0); seq.set_bpm(120.0, 32.0)
    assert seq.time_at(36.0) == pytest.approx(12.0 + 9.6 + 2.0)
    with pytest.raises(ValueError):
        seq.set_bpm(80.0, 20.0)

def test_start_clears_tempo_changes():
    seq = Sequencer(80.0); seq.start(0.0); seq.set_bpm(140.0, 4.0)
    seq.start(50.0)
    assert seq.time_at(8.0) == pytest.approx(56.0)

def test_a_loop_keeps_its_grid_across_a_tempo_change():
    # a one-beat loop with a note-on at beat 0: enable it, advance tick by
    # tick across the change at beat 4, and collect every note-on's `when`
    whens = _note_on_times(bpm=80.0, change_to=100.0, at_beat=4.0, beats=8)
    assert whens == pytest.approx([0.0, 0.75, 1.5, 2.25, 3.0, 3.6, 4.2, 4.8])
```

- [ ] **Step 2: Run and confirm they fail** (`AttributeError: set_bpm`)
- [ ] **Step 3: Implement the tempo segments.** Keep a list of `(from_beat, time_at_from_beat, bpm)`; `time_at` and `beat_at` pick the segment by beat and by time. Every existing call site that reads `self.bpm` for arithmetic goes through these two methods.
- [ ] **Step 4: Run** `pytest tests/test_sequencer.py tests/test_beats_bit.py tests/test_deux_ara_drop_bit.py tests/test_calibration_bit.py -q`. Expected: all pass, the three Bits unchanged.
- [ ] **Step 5: Commit** `feat(sequencer): tempo changes on the grid with set_bpm`

---

### Task 3: Package skeleton, manifest and light declarations

**Files:**
- Rewrite: `bits/metronome/bit.toml`, `bits/metronome/metronome_bit.py`
- Create: `bits/metronome/lights.py`, `bits/metronome/assets/drums.mid`, `drums_half.mid`, `bass.mid`
- Delete: `tests/test_metronome_bit_cycle_length.py`, `_declarations.py`, `_engine.py`, `_finale.py`, `_grid.py`, `_judgment.py`, `_live_frames.py`
- Test: `tests/test_metronome_declarations.py`

**Interfaces:**
- Produces in `lights.py`:
  - `DEVTOWER_ZONES = (("bar", 0, 100), ("resp1", 100, 24), ("resp2", 124, 24), ("resp3", 148, 24), ("resp4", 172, 24))`.
  - `GAIN_CC: int`: the one gain lane number, the same on both devices.
  - `PLAYER_LIGHT: dict`, `DEVTOWER_LIGHT: dict`: v2 light manifests per the instrument table below.
  - `function_table() -> FunctionTable` with the Function names listed below (endings are added in Task 7).
  - `HUE = {"tap": 0.83, "swing": 0.17, "squeeze": 0.50, "hit": 0.33, "miss": 0.0}`.
- Produces in `metronome_bit.py`: `MetronomeBit(config=None)` with `role_table`, `room_manifests()`, `function_table`, `admits`, `on_join`; no gameplay yet. Module constants `PLAYER_NODE = "METRO_PLAYER_NODE"`, `DEVTOWER_NODE = "METRO_DEVTOWER_NODE"`.

**Instruments** (every `flash`, `fill`, `sweep`, `sparkle`, `chase` carries a `gain` lane on `GAIN_CC` unless marked; each trigger, hue, white, fraction, density and rate lane gets its own cc number, unique within its device, as named constants in `lights.py`):

| Device | Name | Preset | Zone | Build params |
|---|---|---|---|---|
| devtower | `beat` | flash | primary | white 1.0, decay 0.15 |
| devtower | `verdict` | flash | primary | decay 0.25; hue lane; **no gain lane** |
| devtower | `barpulse` | flash | bar | white 1.0, decay 0.15 |
| devtower | `resp1`..`resp4` | flash | resp1..resp4 | hold -1, decay 0.3; hue lane; **no gain lane** |
| devtower | `barfill` | fill | bar | hue and white lanes |
| devtower | `sweep_up`, `sweep_down` | sweep | bar | duration 0.5; hue lane |
| devtower | `sparkle` | sparkle | primary | hue and white lanes |
| devtower | `chase` | chase | bar | segments 4; hue lane |
| devtower | `rainbow` | rainbow | primary | level 0.0; level lane |
| player | `pulse` | flash | primary | white 1.0, decay 0.15 |
| player | `hit` | flash | primary | decay 0.3; hue lane |
| player | `swell` | flash | primary | attack 0.4, hold 0.2, decay 0.6; hue lane |
| player | `sweep` | sweep | ring | duration 0.4; hue lane |
| player | `sparkle` | sparkle | primary | hue and white lanes |
| player | `rainbow` | rainbow | primary | level 0.0; level lane |

**Functions in this task** (all `FunctionTarget.DEVICE`, `ConditionSource.BIT_ADJUDICATED`; `_dt` fire at the Dev Tower, `_pl` at the player):

`beat_dt` (trigger `beat` at 1.0), `barpulse_dt` (trigger `barpulse` at 0.2), `pulse_pl` (trigger `pulse` at 0.2), `hit_dt` and `miss_dt` (set `verdict` hue then trigger at 1.0), `resp<k>_hit_dt` and `resp<k>_miss_dt` for k in 1..4 (hue then latch), `resp_clear_dt` (trigger 0 on all four), `tap_pl` (hue 0.83, trigger `hit`), `swing_pl` (hue 0.17, trigger `sweep`), `squeeze_pl` (hue 0.50, trigger `swell`), `miss_pl` (hue 0.0, trigger `hit` at 0.3), `idle_tap_pl`, `idle_swing_pl`, `idle_squeeze_pl` (the same three at trigger 0.3).

**Manifest** (`bit.toml`): name `MetronomeBit`, version `2.0.0`, kind `tool`, `room_types = ["MIDITEST"]`, `default_room_type = "MIDITEST"`, `default_devices = 0`, `default_join_role = "player"`, `device_instrument = "tuneshroom"`, `manual_devices = true`, nodes `player = "METRO_PLAYER_NODE"` and `devtower = "METRO_DEVTOWER_NODE"`, `[start] when = "immediate"`, display name `Metronome`, `[assets]` keys `drums`, `drums_half`, `bass`, `[results] keys = ["rounds", "final_bpm"]`. No `[rhythm]` table.

**Roles:** `player` (`RoleClass.JAM`, capacity 1, unscored, `uses=["tap", "swing", "squeeze", "tilt"]`, `breath=False`, `light_manifest=PLAYER_LIGHT`) and `devtower` (JAM, capacity 1, unscored, `zones=DEVTOWER_ZONES`, `light_manifest=DEVTOWER_LIGHT`). `admits`: `ie<N>` only for `player`, `devtower<N>` only for `devtower`. `room_manifests()` returns `({}, ugen)` with three flsyn parts: the GM drum kit, program 38, program 81, each with a `cc:7` volume lane, as `bits/beats/beats_bit.py` builds its own.

**Placeholder MIDI**, generated by a throwaway script and committed as files: `drums.mid` one measure, kick (key 36) on beats 0, 1, 2, 3; `drums_half.mid` one measure, kick on beats 0 and 2; `bass.mid` one measure, key 36 held for the measure.

- [ ] **Step 1: Write the failing tests**

```python
NAME = "MetronomeBit"

def _bit():
    reg = BitRegistry.discover()
    assert NAME in reg.packages, reg.errors
    return reg.bit_class(NAME)(reg.resolve_config(NAME, {}))

def test_manifest():
    reg = BitRegistry.discover(); cfg = reg.resolve_config(NAME, {})
    assert cfg.launch.room_types == ("MIDITEST",)
    assert cfg.start.when == "immediate"
    for key in ("drums", "drums_half", "bass"):
        assert cfg.asset_path(key).is_file()

def test_roles_are_unscored_single_seats_and_validate():
    table = _bit().role_table
    validate_role_declarations(table)
    for name in ("player", "devtower"):
        assert table.roles[name].scored is False and table.roles[name].capacity == 1
    assert table.roles["devtower"].zones == DEVTOWER_ZONES

def test_admits_sorts_by_device_id():
    bit = _bit()
    assert bit.admits("ie3", "player") and not bit.admits("ie3", "devtower")
    assert bit.admits("devtower1", "devtower") and not bit.admits("devtower1", "player")
    assert not bit.admits("sim-room-1", "player")

def test_both_light_manifests_resolve_in_luxaeterna():
    pytest.importorskip("luxaeterna")
    # zoned_capability(dev, zones, pixel_count) from harness/device_bridge.py,
    # LightManifest.from_dict, then resolve every instrument against it
    _resolve(DEVTOWER_LIGHT, zones=DEVTOWER_ZONES, pixels=196)
    _resolve(PLAYER_LIGHT, zones=(), pixels=12)

def test_lane_numbers_are_unique_per_device_except_gain():
    for manifest in (PLAYER_LIGHT, DEVTOWER_LIGHT):
        sources = [l["source"] for i in manifest["instruments"] for l in i["lanes"]
                   if l["source"] != f"cc:{GAIN_CC}"]
        assert len(sources) == len(set(sources))

def test_no_note_lanes_and_no_hand_painting():
    for manifest in (PLAYER_LIGHT, DEVTOWER_LIGHT):
        assert all(l["source"] != "note" for i in manifest["instruments"] for l in i["lanes"])
    src = "".join(p.read_text() for p in Path("bits/metronome").glob("*.py"))
    assert "PixelFlashCue" not in src and "SolidCue" not in src

def test_function_table_has_the_base_effects_and_validates():
    names = set(_bit().function_table.functions)
    assert {"beat_dt", "barpulse_dt", "pulse_pl", "hit_dt", "miss_dt", "resp_clear_dt",
            "tap_pl", "swing_pl", "squeeze_pl", "miss_pl"} <= names
    assert {f"resp{k}_{v}_dt" for k in range(1, 5) for v in ("hit", "miss")} <= names
```

- [ ] **Step 2: Delete the seven old test files, run the new one.** Expected: fails on import of `lights`.
- [ ] **Step 3: Write `lights.py`, the manifest, the placeholder MIDI and the skeleton Bit**
- [ ] **Step 4: Run** `pytest tests/test_metronome_declarations.py tests/test_bit_packages.py tests/test_bit_registry.py tests/test_bit_config.py -q`. Fix any registry test that pinned Metronome's old manifest values to the new ones.
- [ ] **Step 5: Commit** `feat(metronome)!: 2.0.0 skeleton, Lux Aeterna light declarations`

---

### Task 4: `rounds.py`, the pure rules

**Files:** Create `bits/metronome/rounds.py`; Test `tests/test_metronome_rounds.py`

**Interfaces:**
- Produces:
  - `START_BPM = 80`, `BPM_STEP = 20`, `MIN_BPM = 80`, `MAX_BPM = 140`, `ROUNDS = 8`, `BEATS_PER_MEASURE = 4`, `ROUND_MEASURES = 4`.
  - `Verdict = tuple[bool, str | None]`: (hit, gesture or None for a silent beat).
  - `ending_for(verdicts: list[Verdict]) -> str | None`: `"tap"`, `"swing"` or `"squeeze"` for four hits of one gesture; `"g4"` for four mixed hits; `"g3"`, `"g2"`, `"g1"` for that many hits; `None` for zero.
  - `next_bpm(bpm: int, verdicts: list[Verdict]) -> int`.
  - `tilt_level(gamma) -> float`.

- [ ] **Step 1: Write the failing tests**

```python
H = lambda g: (True, g)
M = (False, None)

@pytest.mark.parametrize("verdicts, ending", [
    ([H("tap")] * 4, "tap"), ([H("swing")] * 4, "swing"), ([H("squeeze")] * 4, "squeeze"),
    ([H("tap"), H("tap"), H("swing"), H("tap")], "g4"),
    ([H("tap"), H("tap"), H("tap"), (False, "tap")], "g3"),
    ([H("tap"), M, H("swing"), M], "g2"),
    ([M, M, H("squeeze"), M], "g1"),
    ([M, M, M, M], None),
])
def test_ending_for(verdicts, ending):
    assert ending_for(verdicts) == ending

@pytest.mark.parametrize("bpm, hits, expected", [
    (80, 4, 100), (120, 4, 140), (140, 4, 140),
    (100, 3, 100),
    (100, 2, 80), (80, 2, 80), (120, 1, 100), (100, 0, 80),
])
def test_next_bpm(bpm, hits, expected):
    verdicts = [H("tap")] * hits + [M] * (4 - hits)
    assert next_bpm(bpm, verdicts) == expected

def test_mixed_four_hits_still_raise_the_tempo():
    assert next_bpm(80, [H("tap"), H("swing"), H("tap"), H("squeeze")]) == 100

@pytest.mark.parametrize("gamma, level", [
    (0, 0.20), (40, 0.60), (80, 1.00), (90, 1.00), (-40, 0.60),
    (100, 1.00), (135, 0.65), (180, 0.20), (500, 0.20), (-30, 0.50),
    (float("nan"), 0.20), (None, 0.20), ("x", 0.20),
])
def test_tilt_level(gamma, level):
    assert tilt_level(gamma) == pytest.approx(level)
```

`tilt_level`: non-numeric or NaN is 0 degrees; take the absolute value; clamp to 0..180; fold above 90 as `180 - angle`; then `0.2 + 0.8 * min(angle, 80) / 80`.

- [ ] **Step 2: Run and confirm failure.** - [ ] **Step 3: Implement.** - [ ] **Step 4: Run, expect pass.**
- [ ] **Step 5: Commit** `feat(metronome): outcome table, tempo ladder and tilt curve`

---

### Task 5: The beat grid, phases and music

**Files:** Modify `bits/metronome/metronome_bit.py`; Test `tests/test_metronome_grid.py`

**Interfaces:**
- Consumes: `Sequencer.set_bpm`, `rounds`, the Task 3 Functions.
- Produces on `MetronomeBit`:
  - `actions()` with `"start": ("Start", handler)`; `handler(at) -> list | str`, refused with `"already started"` on a second press.
  - Grid: beat 0 is `at + 0.5` s at Start. Beats 0 to 3 are the count-in. Round `r` (0 to 7) occupies beats `4 + 16r` to `19 + 16r`: presentation `+0..+3`, answer `+4..+7`, ending `+8..+15` with pulses at `+8, +10, +12, +14`.
  - `phase_at(beat: float) -> tuple[str, int]`: (`"idle" | "countin" | "presentation" | "answer" | "ending" | "done"`, round index).
  - `status()` keys `state`, `round` (1 to 8), `phase`, `bpm`, `verdicts`, `tilt`, `level`, `errors_ms`.
  - `_close_round(r: int, verdicts: list[Verdict]) -> None`: records round `r`'s result, its ending (`ending_for`) and the next round's tempo (`next_bpm`). Task 6 calls it when the fourth verdict lands; until then `fires(at)` calls it with four silent misses for any round whose answer measure has fully passed unclosed.
  - `update(dt)` returns True one measure after round 8's ending.
  - `result()` returns `{"rounds": [{"hits": int, "gestures": [...], "bpm": int}], "final_bpm": int}`.
- `fires(at)` emits, each exactly once, stamped with its own grid time via `FireFunction.at`:
  - count-in and answer beats: `barpulse_dt` (or `pulse_pl` with no Dev Tower);
  - presentation beats: `beat_dt` (or `pulse_pl` at trigger 1.0 through a `beat_pl` Function added here);
  - at each ending's first beat: `resp_clear_dt`;
  - the music: `drums` and `bass` enabled at beat 0; at each ending's first beat `drums` disabled and `drums_half` enabled; at the next round's first beat the reverse;
  - at the first beat of round `r + 1`: `Sequencer.set_bpm(next_bpm, that beat)`, called on the tick the look-ahead reaches that beat, before `advance`;
  - after round 8's ending: every track disabled.
- The beat flash is held back by `self.carried.get(MEAN_TAP_DELAY_S, 0.0)`, as `BeatsBit._light_delay` does.

- [ ] **Step 1: Write the failing tests.** Drive the Bit as `tests/test_beats_bit.py` does: build it from the registry, `on_join("devtower1", "devtower")`, `on_join("ie1", "player")`, press Start at `at=10.0`, then call `fires(at)` every 1/44 s and collect.

```python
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
```

- [ ] **Step 2: Run and confirm failure.**
- [ ] **Step 3: Implement.** Silent rounds (no gestures) take the tempo ladder's failed-round path, so a run with no player stays at 80.
- [ ] **Step 4: Run** `pytest tests/test_metronome_grid.py -q`. Expected: pass.
- [ ] **Step 5: Commit** `feat(metronome): beat grid, phases, tempo ladder and music`

---

### Task 6: Judging gestures

**Files:** Modify `bits/metronome/metronome_bit.py`; Test `tests/test_metronome_judging.py`

**Interfaces:**
- Consumes: `control.beat_judge`, Task 5's grid.
- Produces: `verb_handlers()` returning handlers for `tap`, `swing`, `squeeze` (and `tilt`, a no-op until Task 8). Each handler is `(dev, args, at) -> list`. The gesture's moment is `at - self.cue_horizon`.
- Behaviour, in order:
  1. A gesture from any device but the seated player is ignored (empty list).
  2. Before Start, in the count-in, presentation, ending or after the end: fire `idle_<gesture>_pl`, judge nothing.
  3. In the answer measure: find the slot with `slot_index`. A slot outside 0..3, or one that already has a verdict, fires `idle_<gesture>_pl` and judges nothing.
  4. Otherwise record `(is_hit(error), gesture)` for that slot and fire, at the handler's `at`: `hit_dt` and `resp<k>_hit_dt` and `<gesture>_pl` on a hit; `miss_dt`, `resp<k>_miss_dt` and `miss_pl` on a miss.
  5. `fires(at)` closes each answer slot still empty once `at - cue_horizon >= slot_close(...)`: verdict `(False, None)`, firing `miss_dt` and `resp<k>_miss_dt`.
  6. When slot 3 has its verdict (or closes), the round's ending and next tempo are decided with `ending_for` and `next_bpm`.
- `status()["verdicts"]` is the current round's list, `"hit"`, `"miss"` or `"-"`; `errors_ms` the last 8 signed errors.

- [ ] **Step 1: Write the failing tests** (`HORIZON = 0.060`, set on the Bit as `bit.cue_horizon`; `_gesture(bit, verb, moment)` calls the handler with `at = moment + HORIZON`; answer beat `k` of round 0 is at `10.5 + (8 + k) * 0.75`)

```python
def test_a_tap_on_the_beat_is_a_hit_on_tower_responder_and_shroom():
    bit = _at_answer(); out = _gesture(bit, "tap", _beat(8) + 0.050)
    assert _names(out) == {("hit_dt", "devtower1"), ("resp1_hit_dt", "devtower1"), ("tap_pl", "ie1")}
    assert bit.status()["verdicts"] == ["hit", "-", "-", "-"]

def test_off_the_beat_inside_the_slot_is_a_miss_whatever_the_gesture():
    for verb in ("tap", "swing", "squeeze"):
        bit = _at_answer(); out = _gesture(bit, verb, _beat(9) + 0.050 + 0.40 * 0.75)
        assert _names(out) == {("miss_dt", "devtower1"), ("resp2_miss_dt", "devtower1"), ("miss_pl", "ie1")}

def test_each_gesture_fires_its_own_shroom_effect_on_a_hit():
    for verb in ("tap", "swing", "squeeze"):
        bit = _at_answer()
        assert (f"{verb}_pl", "ie1") in _names(_gesture(bit, verb, _beat(8) + 0.050))

def test_a_second_gesture_in_a_slot_is_not_judged():
    bit = _at_answer(); _gesture(bit, "tap", _beat(8) + 0.050)
    assert _names(_gesture(bit, "tap", _beat(8) + 0.150)) == {("idle_tap_pl", "ie1")}
    assert bit.status()["verdicts"] == ["hit", "-", "-", "-"]

def test_a_silent_slot_closes_as_a_miss_once():
    bit = _at_answer()
    fired = _run_until(bit, _beat(8) + 0.050 + 0.375 + 0.050 + HORIZON + 0.03)
    assert _count(fired, "miss_dt") == 1 and _count(fired, "resp1_miss_dt") == 1
    assert bit.status()["verdicts"][0] == "miss"

def test_gestures_outside_the_answer_measure_are_idle():
    bit = _started()
    assert _names(_gesture(bit, "swing", _beat(5))) == {("idle_swing_pl", "ie1")}   # presentation
    assert _names(_gesture(bit, "tap", _beat(13))) == {("idle_tap_pl", "ie1")}      # ending
    assert _names(_gesture(_joined(), "tap", 5.0)) == {("idle_tap_pl", "ie1")}      # before Start

def test_a_gesture_on_the_last_slots_far_edge_belongs_to_the_ending():
    bit = _at_answer()
    out = _gesture(bit, "tap", _beat(11) + 0.050 + 0.376)
    assert _names(out) == {("idle_tap_pl", "ie1")}

def test_a_gesture_from_another_device_is_ignored():
    assert _at_answer().verb_handlers()["tap"]("ie9", ["ie9", 0.0, 1.0], _beat(8)) == []

def test_bad_args_and_an_unsynced_stamp_never_raise():
    bit = _at_answer(); h = bit.verb_handlers()["tap"]
    for args in ([], ["ie1"], ["ie1", "x", -1.0], ["ie1", None, None]):
        assert isinstance(h("ie1", args, _beat(8) + 0.050 + HORIZON), list)

def test_four_same_gesture_hits_pick_that_reward_and_raise_the_tempo():
    bit = _at_answer()
    for k in range(4): _gesture(bit, "squeeze", _beat(8 + k) + 0.050)
    assert bit.result()["rounds"][0] == {"hits": 4, "gestures": ["squeeze"] * 4, "bpm": 80}
    _run_until(bit, _beat(21)); assert bit.status()["bpm"] == 100

def test_a_whole_round_skipped_by_one_stalled_tick_still_closes_four_misses():
    bit = _at_answer(); fired = bit.fires(_beat(20) + HORIZON)
    assert _count(fired, "miss_dt") == 4 and bit.result()["rounds"][0]["hits"] == 0
```

- [ ] **Step 2: Run and confirm failure.** - [ ] **Step 3: Implement.** - [ ] **Step 4: Run** `pytest tests/test_metronome_judging.py tests/test_metronome_grid.py -q`.
- [ ] **Step 5: Commit** `feat(metronome): judge tap, swing and squeeze against the answer beats`

---

### Task 7: The seven endings

**Files:** Modify `bits/metronome/lights.py`, `bits/metronome/metronome_bit.py`; Test `tests/test_metronome_endings.py`

**Interfaces:**
- Produces Functions `end_<key>_p<n>_dt` and `end_<key>_p<n>_pl` for `key` in `tap`, `swing`, `squeeze`, `g4`, `g3`, `g2`, `g1` and `n` in 1..4, plus `end_stop_dt` and `end_stop_pl`. `fires(at)` fires pulse `n` of the round's ending at ending beat `2 * (n - 1)`, on both devices, and both `end_stop` Functions at the ending's last beat plus one (the next round's downbeat, or one measure before done after round 8). A round with ending `None` fires only `end_stop`.
- What each pulse does, from spec section 4.6. Levels are trigger values.

| Key | Dev Tower | Player |
|---|---|---|
| `tap` | p1 sets `sparkle` density 0.8, white 1.0; every pulse triggers `beat` at 1.0 | p1 sparkle density 0.8 white; every pulse `hit` white at 1.0 |
| `swing` | p1 and p3 trigger `sweep_up`, p2 and p4 `sweep_down`, hue 0.17; each pulse also latches the next responder yellow and releases the previous one | every pulse `sweep`, hue 0.17 |
| `squeeze` | `barfill` hue 0.50, fraction 0.33, 0.67, 1.0 on p1 to p3; p4 sets it to 0.0 and triggers `verdict` hue 0.50 | every pulse `swell`, hue 0.50 |
| `g4` | p1 `rainbow` level 1.0; every pulse `verdict` at 1.0 with hue 0.0, 0.25, 0.5, 0.75 | p1 `rainbow` level 1.0 |
| `g3` | p1 `rainbow` level 0.7 | p1 `rainbow` level 0.7 |
| `g2` | every pulse `verdict` hue 0.6 at 0.4 | every pulse `hit` hue 0.6 at 0.3 |
| `g1` | nothing | p1 `hit` hue 0.6 at 0.3 |

`end_stop` returns everything an ending may have left on to rest: sparkle density 0, rainbow level 0, `barfill` fraction 0, `chase` and every responder trigger 0.

- [ ] **Step 1: Write the failing tests**

```python
KEYS = ("tap", "swing", "squeeze", "g4", "g3", "g2", "g1")

def test_every_ending_function_is_declared():
    names = set(_bit().function_table.functions)
    for key in KEYS:
        for n in range(1, 5):
            assert {f"end_{key}_p{n}_dt", f"end_{key}_p{n}_pl"} <= names
    assert {"end_stop_dt", "end_stop_pl"} <= names

@pytest.mark.parametrize("gestures, key", [(["tap"] * 4, "tap"), (["swing"] * 4, "swing"),
                                           (["squeeze"] * 4, "squeeze"), (["tap", "swing", "tap", "tap"], "g4")])
def test_the_rounds_ending_fires_four_pulses_on_the_half_notes(gestures, key):
    bit = _at_answer(); _answer_on_beat(bit, gestures)
    fired = _run_until(bit, _beat(21))
    assert _times(fired, f"end_{key}_p1_dt") == pytest.approx([_beat(12)])
    assert [_times(fired, f"end_{key}_p{n}_pl")[0] for n in range(1, 5)] == \
        pytest.approx([_beat(12), _beat(14), _beat(16), _beat(18)])
    assert _times(fired, "end_stop_dt") == pytest.approx([_beat(20)])
    assert not [f for f in fired if f[0].startswith("end_") and key not in f[0] and "stop" not in f[0]]

def test_a_round_with_no_hits_has_no_celebration():
    bit = _at_answer(); fired = _run_until(bit, _beat(21))
    assert not [f for f in fired if f[0].startswith("end_") and "stop" not in f[0]]
    assert _count(fired, "end_stop_dt") == 1

def test_the_three_rewards_render_differently_from_each_other_and_from_g4():
    pytest.importorskip("luxaeterna")
    # fire each ending's four pulses into a real Dev Tower LightSession
    # (196 px, DEVTOWER_ZONES), 0.75 s apart, and sample 24 frames across them
    looks = {key: _render_ending(key) for key in ("tap", "swing", "squeeze", "g4")}
    for a, b in itertools.combinations(looks, 2):
        assert np.abs(looks[a] - looks[b]).mean() > 0.02, (a, b)

def test_generic_levels_get_dimmer():
    pytest.importorskip("luxaeterna")
    energy = [_render_ending(k).sum() for k in ("g4", "g3", "g2", "g1")]
    assert energy == sorted(energy, reverse=True) and energy[3] == 0.0

def test_end_stop_leaves_the_tower_dark():
    pytest.importorskip("luxaeterna")
    for key in KEYS:
        assert _render_after_stop(key).max() == 0.0
```

- [ ] **Step 2: Run and confirm failure.** - [ ] **Step 3: Implement.** - [ ] **Step 4: Run all `tests/test_metronome_*.py`.**
- [ ] **Step 5: Commit** `feat(metronome): three rewards and four generic celebrations`

---

### Task 8: Tilt

**Files:** Modify `bits/metronome/metronome_bit.py`; Test `tests/test_metronome_tilt.py`

**Interfaces:**
- Consumes: `rounds.tilt_level`, `GAIN_CC`, `Sequencer.set_master`.
- Produces: the `tilt` handler `(dev, args, at) -> list`. `args[1]` is the angle. In the count-in, presentation and answer phases it returns `LightCue(dev, 0xB0, GAIN_CC, round(level * 127), when=at)` for the player and for the Dev Tower if seated, plus `self._seq.set_master(level, at)`. It returns `[]` when the 7-bit value is unchanged from the last one sent. This is the one place the Bit emits a light cue directly: a gain is a continuous control, not an effect.
- At each ending's first beat `fires(at)` sends gain 127 and master 1.0. At the next round's first beat it sends the level for the last angle received.
- Before Start, tilt still sets the light gain (no music to scale).
- `status()` shows `tilt` (degrees, rounded) and `level`.

- [ ] **Step 1: Write the failing tests**

```python
def test_tilt_sets_gain_on_both_devices_and_the_music():
    bit = _at_answer(); out = _tilt(bit, 40.0)
    gains = {(c.dev, c.data1, c.data2) for c in out if isinstance(c, LightCue)}
    assert gains == {("ie1", GAIN_CC, 76), ("devtower1", GAIN_CC, 76)}
    assert [c.data2 for c in out if isinstance(c, MusicCue) and c.data1 == 7]
    assert bit.status()["level"] == pytest.approx(0.6)

def test_upright_is_twenty_percent_and_eighty_degrees_is_full():
    bit = _at_answer()
    assert _gain(_tilt(bit, 0.0)) == 25 and _gain(_tilt(bit, 80.0)) == 127

def test_an_unchanged_level_sends_nothing():
    bit = _at_answer(); _tilt(bit, 40.0); assert _tilt(bit, 40.1) == []

def test_tilt_is_ignored_in_the_ending_which_runs_at_full():
    bit = _at_answer(); _tilt(bit, 0.0)
    fired = _run_cues_until(bit, _beat(12) + 0.1)
    assert _gain(fired) == 127
    assert _tilt(bit, 10.0, moment=_beat(13)) == []

def test_the_next_round_returns_to_the_last_tilt():
    bit = _at_answer(); _tilt(bit, 0.0); _run_cues_until(bit, _beat(13))
    _tilt(bit, 40.0, moment=_beat(14))
    assert _gain(_run_cues_between(bit, _beat(19), _beat(20) + 0.1)) == 76

@pytest.mark.parametrize("args", [["ie1"], ["ie1", float("nan")], ["ie1", 500.0], ["ie1", -30.0], []])
def test_tilt_garbage_never_raises(args):
    out = _at_answer().verb_handlers()["tilt"]("ie1", args, _beat(8))
    assert isinstance(out, list)
```

- [ ] **Step 2: Run and confirm failure.** - [ ] **Step 3: Implement.** - [ ] **Step 4: Run all `tests/test_metronome_*.py`.**
- [ ] **Step 5: Commit** `feat(metronome): tilt drives brightness and Room sound`

---

### Task 9: With no Dev Tower, late joins, and live frames

**Files:** Modify `bits/metronome/metronome_bit.py`, `bits/metronome/lights.py`; Test `tests/test_metronome_live_frames.py`

**Interfaces:**
- Produces: every `_dt` fire is skipped while no Dev Tower is seated; in its place the player gets `pulse_pl` (dim pulse) and `beat_pl` (presentation). The verdict already shows on the shroom through `<gesture>_pl` and `miss_pl`. `on_join` seats a Dev Tower at any time, and a later `on_join` of a devtower replaces the seat; the next beat's fires reach it.
- The live-frames rig copies `tests/test_minigame_bit_live_frames.py`'s `_Rig`: a real `GameServer`, `DeviceLinkAgent`, real `LightSession`s, a hand-advanced clock at 44 Hz, devices `devtower1` (instrument `devtower`) and `ie1` (instrument `testshroom`), Bit loaded from `MetronomeBit`.

- [ ] **Step 1: Write the failing tests**

```python
def test_with_no_tower_the_shroom_carries_the_pulse_and_nothing_fires_at_a_tower():
    bit = _bit(); bit.on_join("ie1", "player"); _start(bit)
    fired = _run(bit, beats=12)
    assert not [f for f in fired if f[0].endswith("_dt")]
    assert _count(fired, "pulse_pl") == 8 and _count(fired, "beat_pl") == 4

def test_a_tower_joining_mid_game_is_lit_from_the_next_beat():
    bit = _bit(); bit.on_join("ie1", "player"); _start(bit); _run(bit, beats=5)
    bit.on_join("devtower1", "devtower")
    assert _count(_run(bit, beats=3, start_beat=5), "beat_dt") == 3

def test_live_presentation_beat_is_white_on_the_whole_tower():
    rig = _Rig(); rig.start(); frame = rig.tower_frame_at(rig.beat(4) + 0.02)
    assert _white(frame, range(0, 196)).min() > 0        # bar and responders

def test_live_answer_pulse_is_dim_and_on_the_bar_only():
    rig = _Rig(); rig.start(); frame = rig.tower_frame_at(rig.beat(8) + 0.02)
    assert 0 < _white(frame, range(0, 100)).max() < _FULL * 0.4
    assert _lit(frame, range(100, 196)) == 0

def test_live_hit_latches_the_responder_green_until_the_ending():
    rig = _Rig(); rig.start(); rig.tap(rig.beat(8) + 0.050)
    held = rig.tower_frame_at(rig.beat(11))
    assert _is_green(held, range(100, 124)) and _lit(held, range(124, 196)) == 0
    assert _lit(rig.tower_frame_at(rig.beat(12) + 0.5), range(100, 124)) != _GREEN_LATCH

def test_live_a_flash_is_dark_within_its_decay():
    rig = _Rig(); rig.start()
    assert _lit(rig.tower_frame_at(rig.beat(4) + 0.15 + 2 / 44), range(0, 100)) == 0

def test_live_frame_lateness_is_recorded():
    rig = _Rig(); rig.start(); rig.run_rounds(2)
    p50, p95 = rig.lateness_ms()
    print(f"METRONOME_FRAME_LATENESS_MS p50={p50:.1f} p95={p95:.1f}")
```

- [ ] **Step 2: Run and confirm failure.** - [ ] **Step 3: Implement.** - [ ] **Step 4: Run the whole suite** `.venv/bin/python -m pytest tests -q`.
- [ ] **Step 5: Commit** `feat(metronome): shroom-only play, late Dev Tower, live-frame coverage`

---

### Task 10: What 1.0.0 left behind, the pin and the docs

**Files (find each with grep before editing; these are the known ones):**
- `profiles/dev-metronome.toml`: rewrite for 2.0.0 (Bit, Room MIDITEST, no `[bit.overrides.rhythm]`).
- `harness/beat_tapper.py` and its callers in `harness/o2_shroom.py` and `harness/run_stack.py`: the tapper locked onto 1.0.0's every-beat pulse. Retire it if nothing else uses it; otherwise leave it and remove only Metronome-specific wiring.
- `control/instrument.py`: remove the copied Metronome constants and whatever only they fed.
- `harness/markers.py`, `smoke-test.sh`, `control/lobby.py`, `control/roles.py`, `instruments/*.toml`: update comments and examples that describe 1.0.0's behaviour.
- `tests/js/*.test.js`, `tests/test_console_agent.py`, `tests/test_devicelink_agent.py`, `tests/test_fire_ladder.py`, `tests/test_instrument_scripted.py`, `tests/test_join_info.py`, `tests/conftest.py`: where a test uses Metronome only as a convenient Bit name, keep it passing against 2.0.0 or move it to TestBit; where it tests 1.0.0 behaviour, delete it.
- `docker/` : set `LUXAETERNA_SHA` to plan 1's merge commit.
- `docs/MM_TERRARIUM.md`: rewrite the MetronomeBit entry, the status paragraph that calls it "the first production game Bit", the `Sequencer` note on tempo, and add `control/beat_judge.py`.
- `docs/team-walkthrough-metronome-bit.md`: replace with a short walkthrough of 2.0.0, or delete and remove links to it.
- `docs/superpowers/specs/2026-08-20-metronome-bit-design.md` and `2026-09-08-metronome-bit-on-o2lite-design.md`: add one line at the top, "Superseded 2026-12-02 by 2026-12-02-metronome-lux-test-bit-design.md".
- `docs/light-lexicon.md`, `docs/carried-instrument-schema.md`, `docs/console-frontend-audit.md`: fix references to 1.0.0 behaviour.

- [ ] **Step 1: List every remaining reference**

Run: `git grep -n -i -E "metronome|metro_" -- . ':!docs/superpowers' ':!bits/metronome' ':!tests/test_metronome_*'`

- [ ] **Step 2: Work through the list file by file as above**
- [ ] **Step 3: Run both suites**

Run: `.venv/bin/python -m pytest tests -q` and `node --test tests/js/*.test.js`. Expected: all pass.

- [ ] **Step 4: Stand it up with simulated devices**

Stand the Bit up with one simulated Tuneshroom and one simulated Dev Tower, the way `docs/MM_TERRARIUM.md` describes for BeatsBit and MinigameBit (check first that no other stack is running on this machine; never start a second). From the Console: press Start, drive tap, swing and squeeze from the gesture panel through one round, and fire three effects by name from the function list onto the simulated device. Record what was seen in the PR description.

- [ ] **Step 5: Commit** `chore(metronome): retire 1.0.0 leftovers; docs and Lux Aeterna pin for 2.0.0`

---

## After the last task

- Record `TOWER_RENDER_MEAN_MS` (plan 1) and `METRONOME_FRAME_LATENESS_MS` in the PR description beside the baseline in `docs/MM_TERRARIUM.md` *Host platform*.
- Chris's check on real hardware (spec section 11): eight rounds on a real Tuneshroom and Dev Tower, every ending reached and told apart by eye. That check, and his MIDI tracks replacing the placeholders, are his to do.
