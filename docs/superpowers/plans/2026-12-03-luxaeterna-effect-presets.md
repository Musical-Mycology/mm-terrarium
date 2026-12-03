# Lux Aeterna Effect Presets Implementation Plan (plan 1 of 2)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add five presets to Lux Aeterna (`flash`, `fill`, `sweep`, `sparkle`, `chase`) that cover white, exact envelopes and movement within a zone, so a Bit no longer needs to hand-paint pixels.

**Architecture:** New control-rate and field-rate ugens in `luxaeterna/synth/ugens.py`, composed into presets in `luxaeterna/synth/presets.py` and registered by name. Every preset is triggered and coloured through `cc:` lanes into named params; none uses a note lane. Existing presets are untouched.

**Tech Stack:** Python 3.10+, numpy, pytest. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-12-02-metronome-lux-test-bit-design.md` in mm-terrarium (section 6). Plan 2, `2026-12-03-metronome-lux-test-bit.md`, consumes what this plan produces.

**Working repo:** `/Users/chris/projects/luxaeterna`, on a new branch `claude/effect-presets` in its own worktree. Run tests from that worktree with mm-terrarium's interpreter, which already has numpy and pytest:

```bash
/Users/chris/projects/mm-terrarium/.venv/bin/python -m pytest tests/synth -q
```

`pyproject.toml` sets `pythonpath = ["."]`, so pytest imports the worktree's own `luxaeterna`, not the editable install.

## Global Constraints

- Existing presets (`aurora`, `bloom`, `glow`, `rainbow`) and their tests are unchanged.
- Every preset rejects unknown params with `KeyError`, as the existing four do.
- Envelope times are exactly the params given: no `Smooth` on any level, trigger or gain path. A 0.2 s decay is exactly 0.0 at 0.2 s.
- Triggers are params set through `cc:` lanes. No new preset declares or needs a `note` lane.
- A lane value is 0.0 to 1.0 (`d2 / 127.0`, `synth/o2bridge.py`).
- White must reach the W channel on a 4-channel surface and fold into R, G and B on a 3-channel one.
- All output is clipped to 0.0 to 1.0 and has shape `(ctx.n, ctx.channels)`.
- No em dashes in any doc or comment.

## Review Focus

1. A trigger arriving mid-envelope: the envelope restarts from its attack at the new level, never adds to the old one. (Task 1)
2. The same trigger value sent twice in a row: the second one still fires. (Task 1)
3. A stalled frame (`dt` of several seconds): the envelope finishes at 0.0, never negative, never above 1.0. (Task 1)
4. A one-pixel zone (`n == 1`): `fill`, `sweep` and `chase` render without dividing by zero. (Task 2)
5. A 3-channel surface asked for white: the pixels light white through R, G and B instead of going dark. (Task 1, Task 3)

---

### Task 1: Control ugens `Shot`, `Product`, `ColorMix`

**Files:**
- Modify: `luxaeterna/synth/ugens.py`
- Test: `tests/synth/test_control_ugens.py`

**Interfaces:**
- Produces:
  - `Shot(attack: float, hold: float, decay: float)`, control rate. `set_target(level: float)`: a level above 0 restarts the shot at that peak; 0 moves it straight to decay from its current level. Output: linear 0 to peak over `attack`, peak for `hold`, linear to 0 over `decay`, then 0. `hold < 0` means hold until a 0 arrives. Properties `elapsed: float` (seconds since the last trigger above 0, 0.0 when never triggered) and `active: bool` (False once the output has returned to 0).
  - `Product(*sources)`, control rate: the product of its inputs, each passed through `as_ugen`.
  - `ColorMix(hue, white)`, control rate. Both inputs go through `as_ugen`. On `ctx.channels >= 4` returns `[r, g, b, w]` with `rgb = hsv_to_rgb(hue, 1, 1) * (1 - white)` and `w = white`. On 3 channels returns `clip(rgb + white, 0, 1)`.

Tests use a helper `_ctx(frame, dt, n=4, channels=4)` building a `RenderContext` like the one at the top of `tests/synth/test_presets.py`.

- [ ] **Step 1: Write the failing tests**

```python
def _run(ugen, dt, frames, channels=4):
    return [float(ugen.render(_ctx(f, dt, channels=channels))) for f in range(frames)]

def test_shot_is_exactly_dark_after_attack_hold_decay():
    s = Shot(attack=0.0, hold=0.0, decay=0.2)
    s.set_target(1.0)
    out = _run(s, dt=0.05, frames=6)          # t = 0.05 .. 0.30
    assert out[0] == pytest.approx(0.75)
    assert out[3] == 0.0 and out[4] == 0.0    # dark at 0.20 s, stays dark
    assert s.active is False

def test_shot_holds_until_released_when_hold_is_negative():
    s = Shot(attack=0.0, hold=-1.0, decay=0.1)
    s.set_target(0.5)
    assert _run(s, dt=1.0, frames=5)[-1] == pytest.approx(0.5)
    s.set_target(0.0)
    assert float(s.render(_ctx(5, 0.05))) == pytest.approx(0.25)
    assert float(s.render(_ctx(6, 0.05))) == 0.0

def test_shot_retrigger_restarts_and_same_value_fires_again():
    s = Shot(attack=0.0, hold=0.0, decay=0.2)
    s.set_target(1.0)
    _run(s, dt=0.05, frames=2)
    s.set_target(1.0)                          # same value, mid-envelope
    assert float(s.render(_ctx(2, 0.05))) == pytest.approx(0.75)
    assert s.elapsed == pytest.approx(0.05)

def test_shot_survives_a_stalled_frame():
    s = Shot(attack=0.1, hold=0.1, decay=0.1)
    s.set_target(1.0)
    assert float(s.render(_ctx(0, 30.0))) == 0.0

def test_shot_untriggered_is_dark_and_elapsed_zero():
    s = Shot(0.0, 0.0, 0.2)
    assert float(s.render(_ctx(0, 0.05))) == 0.0 and s.elapsed == 0.0

def test_product_multiplies():
    assert float(Product(Const(0.5), Const(0.4)).render(_ctx(0, 0.05))) == pytest.approx(0.2)

def test_colormix_white_goes_to_w_on_rgbw():
    out = ColorMix(Const(0.0), Const(1.0)).render(_ctx(0, 0.05, channels=4))
    np.testing.assert_allclose(out, [0.0, 0.0, 0.0, 1.0])

def test_colormix_white_folds_into_rgb_on_three_channels():
    out = ColorMix(Const(0.0), Const(1.0)).render(_ctx(0, 0.05, channels=3))
    np.testing.assert_allclose(out, [1.0, 1.0, 1.0])

def test_colormix_hue_only_is_saturated_colour():
    out = ColorMix(Const(1 / 3), Const(0.0)).render(_ctx(0, 0.05, channels=4))
    np.testing.assert_allclose(out, [0.0, 1.0, 0.0, 0.0], atol=1e-6)
```

- [ ] **Step 2: Run and confirm they fail**

Run: `pytest tests/synth/test_control_ugens.py -q`. Expected: ImportError on `Shot`.

- [ ] **Step 3: Implement the three ugens in `ugens.py`**

`Shot` advances local time by `ctx.dt` in `_compute`, as `Envelope` does, and invalidates its memo in `set_target`.

- [ ] **Step 4: Run the tests and the whole synth suite**

Run: `pytest tests/synth -q`. Expected: all pass.

- [ ] **Step 5: Commit**

`git commit -m "feat(synth): Shot, Product and ColorMix control ugens"`

---

### Task 2: Field ugens `Span`, `Band`, `Sparkle`, `Steps`

**Files:**
- Modify: `luxaeterna/synth/ugens.py`
- Test: `tests/synth/test_field_ugens.py`

**Interfaces:**
- Consumes: `Shot`, `ColorMix` from Task 1.
- Produces (all field rate, output `(n, channels)`, colour inputs take any control ugen yielding 3 or 4 values, padded as `_broadcast_color` does):
  - `Span(fraction, color, origin: str = "start")`: pixels lit from one end. Pixel `i` of `n` has level `clip(fraction * n - i, 0, 1)` for `"start"`, mirrored for `"end"`. Any other origin raises `ValueError` at construction.
  - `Band(shot: Shot, color, width: float, duration: float, direction: str = "up")`: a band of triangular profile, `width` wide in zone fractions, whose centre travels from `-width / 2` to `1 + width / 2` over `duration` seconds of `shot.elapsed`, brightness scaled by the shot's output. `"down"` travels the other way. Dark when the shot is not active.
  - `Sparkle(density, color, seed: int = 0, rate: float = 8.0, decay: float = 0.15)`: each frame each dark pixel ignites to 1.0 with probability `density * rate * ctx.dt` (capped at 1), then falls linearly to 0 over `decay`. Uses `np.random.default_rng(seed)`.
  - `Steps(shot: Shot, color, segments: int, rate)`: the zone split into `segments` equal runs; the lit run is `floor(shot.elapsed * rate) % segments`, at the shot's output level. `segments < 1` raises `ValueError`.

- [ ] **Step 1: Write the failing tests**

```python
WHITE = Const([0.0, 0.0, 0.0, 1.0])

def test_span_lights_a_fraction_from_the_start_with_a_partial_edge():
    out = Span(Const(0.375), WHITE).render(_ctx(0, 0.05, n=8))
    np.testing.assert_allclose(out[:, 3], [1, 1, 1, 0, 0, 0, 0, 0])
    out = Span(Const(0.3125), WHITE).render(_ctx(0, 0.05, n=8))
    assert out[2, 3] == pytest.approx(0.5)

def test_span_from_the_end_is_mirrored():
    out = Span(Const(0.25), WHITE, origin="end").render(_ctx(0, 0.05, n=8))
    np.testing.assert_allclose(out[:, 3], [0, 0, 0, 0, 0, 0, 1, 1])

def test_span_full_and_empty_and_one_pixel():
    assert Span(Const(1.0), WHITE).render(_ctx(0, 0.05, n=8))[:, 3].min() == 1.0
    assert Span(Const(0.0), WHITE).render(_ctx(0, 0.05, n=8)).max() == 0.0
    assert Span(Const(0.5), WHITE).render(_ctx(0, 0.05, n=1))[0, 3] == pytest.approx(0.5)

def test_band_travels_up_and_is_dark_before_and_after():
    shot = Shot(0.0, 1.0, 0.0)
    band = Band(shot, WHITE, width=0.25, duration=1.0)
    assert band.render(_ctx(0, 0.05, n=16)).max() == 0.0      # never triggered
    shot.set_target(1.0)
    early = band.render(_ctx(1, 0.25, n=16))[:, 3].argmax()
    late = band.render(_ctx(2, 0.5, n=16))[:, 3].argmax()
    assert late > early
    assert band.render(_ctx(3, 0.5, n=16)).max() == 0.0       # past duration

def test_band_down_travels_the_other_way():
    shot = Shot(0.0, 1.0, 0.0)
    band = Band(shot, WHITE, width=0.25, duration=1.0, direction="down")
    shot.set_target(1.0)
    a = band.render(_ctx(1, 0.25, n=16))[:, 3].argmax()
    b = band.render(_ctx(2, 0.5, n=16))[:, 3].argmax()
    assert b < a

def test_sparkle_is_repeatable_dark_at_zero_density_and_bounded():
    def frames(seed):
        s = Sparkle(Const(0.5), WHITE, seed=seed)
        return np.stack([s.render(_ctx(f, 1 / 44, n=32)) for f in range(40)])
    np.testing.assert_array_equal(frames(7), frames(7))
    assert not np.array_equal(frames(7), frames(8))
    assert frames(7).max() <= 1.0 and frames(7).max() > 0.0
    dark = Sparkle(Const(0.0), WHITE)
    assert max(dark.render(_ctx(f, 1 / 44, n=32)).max() for f in range(40)) == 0.0

def test_steps_walks_the_segments_and_wraps():
    shot = Shot(0.0, -1.0, 0.0)
    steps = Steps(shot, WHITE, segments=4, rate=Const(4.0))
    shot.set_target(1.0)
    lit = [steps.render(_ctx(f, 0.25, n=8))[:, 3].nonzero()[0].tolist() for f in range(5)]
    assert lit == [[2, 3], [4, 5], [6, 7], [0, 1], [2, 3]]

def test_one_pixel_zone_never_divides_by_zero():
    shot = Shot(0.0, -1.0, 0.0); shot.set_target(1.0)
    for u in (Band(shot, WHITE, 0.25, 1.0), Steps(shot, WHITE, 4, Const(4.0))):
        assert np.isfinite(u.render(_ctx(0, 0.05, n=1))).all()
```

- [ ] **Step 2: Run and confirm they fail** (`pytest tests/synth/test_field_ugens.py -q`, ImportError on `Span`)

- [ ] **Step 3: Implement the four ugens in `ugens.py`**

Work from pixel index `np.arange(ctx.n)` and pixel centres `(i + 0.5) / n`, not from `ctx.positions`, so `n == 1` is defined.

- [ ] **Step 4: Run `pytest tests/synth -q`.** Expected: all pass.

- [ ] **Step 5: Commit** `feat(synth): Span, Band, Sparkle and Steps field ugens`

---

### Task 3: Presets `flash` and `fill`

**Files:**
- Modify: `luxaeterna/synth/presets.py`
- Test: `tests/synth/test_presets.py`

**Interfaces:**
- Consumes: Task 1 and Task 2 ugens.
- Produces, registered by name, each a `LightInstrument`:

| Preset | Build params (defaults) | Settable params (cc lane dests) |
|---|---|---|
| `flash` | `hue` 0.0, `white` 0.0, `attack` 0.0, `hold` 0.0, `decay` 0.2, `gain` 1.0 | `trigger`, `hue`, `white`, `gain` |
| `fill` | `hue` 0.0, `white` 0.0, `origin` "start", `fraction` 0.0, `gain` 1.0 | `fraction`, `hue`, `white`, `gain` |

`flash` output is `Fill(Product(shot, gain), ColorMix(hue, white))`. `fill` output is `Span(fraction, colour)` scaled by `gain`. `hue`, `white`, `gain` and `fraction` are plain `Const`s behind `Param`s. `trigger` is a `Param` whose ugen is the `Shot`.

- [ ] **Step 1: Write the failing tests**

```python
def _c(frame, dt=0.05, n=8, channels=4):
    return RenderContext(time=frame * dt, frame=frame, dt=dt,
                         positions=np.linspace(0, 1, n), n=n, channels=channels)

def test_flash_is_dark_until_triggered_then_white_on_w():
    f = registry.build("flash", white=1.0, decay=0.2)
    assert f.render(_c(0)).max() == 0.0
    f.set("trigger", 1.0)
    out = f.render(_c(1))
    assert out[:, 3].min() == pytest.approx(0.75) and out[:, :3].max() == 0.0

def test_flash_has_no_glide():
    f = registry.build("flash", decay=0.2)
    f.set("trigger", 1.0)
    frames = [f.render(_c(i)).max() for i in range(1, 6)]
    assert frames[3] == 0.0 and frames[4] == 0.0

def test_flash_trigger_value_is_the_level_and_gain_scales_it():
    f = registry.build("flash", hue=0.0, hold=1.0)
    f.set("trigger", 0.5); f.set("gain", 0.4)
    assert f.render(_c(1))[0, 0] == pytest.approx(0.2)

def test_flash_hold_latches_and_zero_releases():
    f = registry.build("flash", hue=1 / 3, hold=-1.0, decay=0.1)
    f.set("trigger", 1.0)
    assert f.render(_c(1, dt=5.0))[0, 1] == pytest.approx(1.0)
    f.set("trigger", 0.0)
    assert f.render(_c(2, dt=0.1)).max() == 0.0

def test_flash_white_on_a_three_channel_surface_lights_rgb():
    f = registry.build("flash", white=1.0, hold=1.0)
    f.set("trigger", 1.0)
    np.testing.assert_allclose(f.render(_c(1, channels=3))[0], [1.0, 1.0, 1.0])

def test_fill_fraction_lights_from_the_start_and_end():
    f = registry.build("fill", white=1.0)
    f.set("fraction", 0.5)
    np.testing.assert_allclose(f.render(_c(0))[:, 3], [1, 1, 1, 1, 0, 0, 0, 0])
    g = registry.build("fill", white=1.0, origin="end", fraction=0.25)
    np.testing.assert_allclose(g.render(_c(0))[:, 3], [0, 0, 0, 0, 0, 0, 1, 1])

@pytest.mark.parametrize("name", ["flash", "fill"])
def test_new_presets_reject_unknown_params(name):
    with pytest.raises(KeyError):
        registry.build(name, huue=0.5)

def test_param_names_are_the_lane_dests():
    assert registry.build("flash").param_names() == {"trigger", "hue", "white", "gain"}
    assert registry.build("fill").param_names() == {"fraction", "hue", "white", "gain"}
```

- [ ] **Step 2: Run and confirm they fail** (`KeyError: unknown instrument type 'flash'`)
- [ ] **Step 3: Implement `_make_flash` and `_make_fill` and register them**
- [ ] **Step 4: Run `pytest tests/synth -q`.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(synth): flash and fill presets`

---

### Task 4: Presets `sweep`, `sparkle`, `chase`

**Files:**
- Modify: `luxaeterna/synth/presets.py`
- Test: `tests/synth/test_presets.py`

**Interfaces:**
- Produces:

| Preset | Build params (defaults) | Settable params |
|---|---|---|
| `sweep` | `hue` 0.0, `white` 0.0, `width` 0.25, `duration` 0.5, `direction` "up", `gain` 1.0 | `trigger`, `hue`, `white`, `gain` |
| `sparkle` | `hue` 0.0, `white` 0.0, `seed` 0, `rate` 8.0, `decay` 0.15, `density` 0.0, `gain` 1.0 | `density`, `hue`, `white`, `gain` |
| `chase` | `hue` 0.0, `white` 0.0, `segments` 4, `rate` 4.0, `gain` 1.0 | `trigger`, `rate`, `hue`, `white`, `gain` |

`sweep`'s shot is `Shot(0, duration, 0)`. `chase`'s shot is `Shot(0, -1, 0)`: a trigger above 0 starts it running, 0 stops it. A bad `direction` raises `ValueError`.

- [ ] **Step 1: Write the failing tests**

```python
def test_sweep_moves_across_and_ends_dark():
    s = registry.build("sweep", white=1.0, duration=0.4, width=0.25)
    assert s.render(_c(0, n=16)).max() == 0.0
    s.set("trigger", 1.0)
    a = s.render(_c(1, dt=0.1, n=16))[:, 3].argmax()
    b = s.render(_c(2, dt=0.2, n=16))[:, 3].argmax()
    assert b > a
    assert s.render(_c(3, dt=0.2, n=16)).max() == 0.0

def test_sweep_down_and_bad_direction():
    s = registry.build("sweep", white=1.0, duration=0.4, direction="down")
    s.set("trigger", 1.0)
    a = s.render(_c(1, dt=0.1, n=16))[:, 3].argmax()
    b = s.render(_c(2, dt=0.2, n=16))[:, 3].argmax()
    assert b < a
    with pytest.raises(ValueError):
        registry.build("sweep", direction="sideways")

def test_sparkle_follows_density_and_is_seeded():
    def lit(density, seed=3):
        s = registry.build("sparkle", white=1.0, seed=seed)
        s.set("density", density)
        return sum(s.render(_c(f, dt=1 / 44, n=32))[:, 3].sum() for f in range(60))
    assert lit(0.0) == 0.0
    assert lit(1.0) > lit(0.2) > 0.0
    assert lit(0.5, seed=3) == lit(0.5, seed=3)

def test_chase_runs_while_triggered_and_stops_on_zero():
    c = registry.build("chase", white=1.0, segments=4, rate=4.0)
    assert c.render(_c(0)).max() == 0.0
    c.set("trigger", 1.0)
    first = c.render(_c(1, dt=0.25))[:, 3].nonzero()[0].tolist()
    second = c.render(_c(2, dt=0.25))[:, 3].nonzero()[0].tolist()
    assert first != second and len(first) == 2
    c.set("trigger", 0.0)
    assert c.render(_c(3, dt=0.25)).max() == 0.0

@pytest.mark.parametrize("name", ["sweep", "sparkle", "chase"])
def test_more_presets_reject_unknown_params(name):
    with pytest.raises(KeyError):
        registry.build(name, huue=0.5)
```

- [ ] **Step 2: Run and confirm they fail**
- [ ] **Step 3: Implement and register the three presets**
- [ ] **Step 4: Run `pytest tests/synth -q`.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(synth): sweep, sparkle and chase presets`

---

### Task 5: Many instances on one zoned surface, cost, and docs

**Files:**
- Test: `tests/synth/test_end_to_end.py`
- Modify: `README.md` (the presets list), and add `docs/presets.md`

**Interfaces:**
- Consumes: all five presets.
- Produces: `docs/presets.md`, the reference plan 2's author reads: one table per preset with build params, settable params and one manifest example.

Follow the session-building pattern already in `tests/synth/test_session_feed_midi.py`: a `LightManifest.from_dict`, a `SurfaceCapability` with zones, a `LightSession`, `feed_midi(status, d1, d2)`, then a render.

The surface for these tests: 196 pixels, `color_order="RGBW"`, zones `bar` (0, 100), `resp1` (100, 24), `resp2` (124, 24), `resp3` (148, 24), `resp4` (172, 24) plus `primary`.

- [ ] **Step 1: Write the failing tests**

```python
def test_a_cc_trigger_fires_only_its_own_instance():
    # four `flash` instruments, one per responder zone, triggers on cc 31..34
    session = _tower_session()
    session.feed_midi(0xB0, 32, 127)
    frame = _render(session)                     # (196, 4)
    assert frame[124:148].max() > 0.0            # resp2 lit
    assert frame[:124].max() == 0.0 and frame[148:].max() == 0.0

def test_a_note_on_fires_none_of_the_new_presets():
    session = _tower_session()
    session.feed_midi(0x90, 60, 127)
    assert _render(session).max() == 0.0

def test_primary_and_zone_instruments_add():
    # a white `flash` on primary (trigger cc 20) over a green one on resp1
    session = _tower_session()
    session.feed_midi(0xB0, 20, 127); session.feed_midi(0xB0, 31, 127)
    frame = _render(session)
    assert frame[0, 3] > 0.0                     # bar pixel: white only
    assert frame[100, 3] > 0.0 and frame[100, 1] > 0.0

def test_render_cost_of_a_full_tower_session():
    # 14 instruments (primary flash, 4 responder flashes, bar fill, 2 sweeps,
    # sparkle, chase, bar flash, rainbow, 2 spare flashes), everything lit
    session = _tower_session(full=True)
    mean_ms = _time_renders(session, frames=200)
    print(f"TOWER_RENDER_MEAN_MS {mean_ms:.3f}")
    assert mean_ms < 8.0     # a 44 Hz tick is 22.7 ms and renders two devices
```

- [ ] **Step 2: Run and confirm the first three fail for the right reason** (the helper `_tower_session` does not exist yet; write it, then the tests should pass against Tasks 1 to 4 with no production change). If any fails, the defect is in an earlier task: fix it there.
- [ ] **Step 3: Record the printed `TOWER_RENDER_MEAN_MS` in `docs/presets.md`** under a "Cost" heading with the machine it was measured on. If it is above 8 ms, stop and report: the per-pixel Python loop in `Rainbow._compute` is the first suspect, and vectorising it is in scope.
- [ ] **Step 4: Write `docs/presets.md` and add the five names to `README.md`**
- [ ] **Step 5: Run the full suite** `pytest -q`. Expected: all pass.
- [ ] **Step 6: Commit** `test(synth): zoned multi-instance session; docs: preset reference`

---

## Handoff

Open a PR on `Musical-Mycology/luxaeterna` from `claude/effect-presets`. Plan 2 starts only after it is merged to `main` and `/Users/chris/projects/luxaeterna` is pulled, because mm-terrarium's `.venv` installs that checkout in editable mode. Record the merge commit's full SHA: plan 2 Task 10 pins it.
