# Metronome as the Lux Aeterna test Bit: design

Date: 2026-12-02. Status: draft for Chris's approval.

## 1. Intent

Beats (Victor's BeatsBit, the built form of Mushica, on
`origin/beats-tuneshroom-play-squeeze`) now owns the judged rhythm game.
MetronomeBit stops being a second rhythm game and becomes a **single-player
test Bit for Lux Aeterna**: the place where light effects and
gesture-to-light interactions are tried cheaply on real hardware, on a
surface deliberately unlike Beats.

Why now: Beats and MinigameBit paint every light by hand with
`PixelFlashCue` and declare empty light manifests. The recorded reasons are
three Lux Aeterna gaps:

- No white. `control/cues.py`'s `PixelFlashCue` docstring: a `LightCue`
  feeds an instrument "and the lexicon has no white instrument".
- Fades too slow. `bits/minigame/minigame_bit.py`'s header: the aurora's
  level glides on a 0.15 s time constant (`_AURORA_LEVEL_GLIDE_TAU` in
  luxaeterna `synth/presets.py`), which stretched a 0.2 s flash to about a
  second.
- No preset that moves light within a surface. A role can already name
  zones on its own pixels (`Role.zones`) and point an instrument at one, so
  addressing is not the gap; what is missing is a preset that fills part of
  a zone or travels across it (inferred from the code, not a written note).

The cost in Beats: paint lapses and is repainted every 0.5 s, every fade is
stepped by hand each tick, and its function table is empty, so nothing is
fireable from the Console or reusable by another Bit.

Metronome closes those gaps in Lux Aeterna and proves each one in play.

## 2. Goals, non-goals, anti-goals

**Goals**

- New Lux Aeterna presets covering white, fast envelopes and partial-surface
  effects (section 6).
- A playable single-player Metronome (section 4) whose every light is a
  Lux Aeterna instrument driven through a declared Function.
- Every effect fireable by name from the Console onto a connected or
  simulated device, with no gesture needed.
- Tilt drives brightness and Room sound (section 4.5).

**Non-goals**

- Migrating Beats or MinigameBit off `PixelFlashCue`. They can adopt the
  presets later.
- Scoring. There is no score, no scored role and no handshake reservation.
- Manifest-authored effect graphs (approach B below).
- Multi-player play.
- Light on MIDITEST's 14-pixel Room fixture. Metronome's light is on the
  Tuneshroom and the Dev Tower device only, as Beats's is. *(call)*

**Anti-goals**

- Any `PixelFlashCue` or `SolidCue` in Metronome. Using one means a preset
  is missing; add the preset instead.
- An effect that exists only as inline cue-building in a handler. If the
  Console cannot fire it by name, it is not done.

## 3. Approaches

- **A. Parametric Lux Aeterna presets (chosen by Chris).** A small set of
  new presets; every Metronome effect is built from them and fired as a
  Function. Closes exactly the gaps that pushed Beats to hand painting.
  Costs a two-repo change and a Lux Aeterna pin bump, and puts several
  instruments on one Tower session, so render cost must be measured.
- **B. Effects described in the manifest.** A manifest declares its own
  ugen graph, so Bits invent effects with no Lux Aeterna release. Most
  powerful, several times the work, and Metronome would be testing a format
  rather than effects. Not chosen.
- **C. A helper kit over hand painting.** Quickest, no Lux Aeterna change,
  and leaves Lux Aeterna untested, the opposite of the intent. Not chosen.

Chris asked that the celebration effects be more varied than three presets
allow, so A carries five presets (section 6).

## 4. Gameplay

Everything in this section is as Chris stated it unless marked *(call)*,
which is a gap this document filled and Chris has not yet confirmed.

### 4.1 Who plays

One player with one Tuneshroom, and one Dev Tower. *(call)* The Tower is
optional: with none connected the game still runs and the shroom shows the
verdicts on its own pixels.

### 4.2 The round

A round is **4 measures of 4/4** at the round's tempo.

| Measure | Phase | What happens | Tilt active |
|---|---|---|---|
| 1 | Presentation | Four quarter-note beats. The whole Tower flashes white on each. | yes |
| 2 | Answer | The player makes four interactions, one per quarter-note beat. The Dev Tower's bar alone gives a dim white pulse on each beat; the responders stay free for the verdicts. | yes |
| 3 and 4 | Ending | Two half-note pulses per measure, four in all. Reward, generic celebration, or nothing (4.4). | no |

- A techno soundtrack (MIDI, supplied by Chris, section 7) plays throughout.
  In the ending the drums play half time: half as many drum hits per
  measure as in measures 1 and 2.
- The game is **8 rounds**, 32 measures, then the Bit completes.
- *(call)* One count-in measure comes before round 1: the music and the
  dim bar pulse only, nothing judged. With no Dev Tower connected, the dim
  pulse shows on the shroom's own pixels instead.
- *(call)* A hit or miss flash on the whole Tower plays over the dim bar
  pulse on the same beat; the verdict flash wins.
- Tempo starts at **80 BPM** and moves in steps of 20 between 80 and 140.
  *(call)* A tempo change takes effect on the first downbeat of the next
  round, never inside a round.

*(call, to confirm)* This reads Chris's "beat measures are 4 quarter notes,
celebration measures are 2 half notes each, for 4 measures per round" as
one presentation measure, one answer measure and two ending measures, with
rewards and generic celebrations the same length.

### 4.3 Judging a beat

- An interaction is a **tap**, **squeeze** or **swing**.
- A hit is an interaction on the beat. The whole Tower flashes **green**.
- A miss flashes the whole Tower **red**, whatever the gesture.
- *(call)* Each of the four answer beats gets exactly one verdict. A beat's
  slot is half a beat either side of it. The first interaction in the slot
  is judged and later ones in the same slot are ignored. A slot with no
  interaction is a miss and flashes red as the slot closes.
- *(call)* "On the beat" is Beats's judgment, with the same numbers: within
  0.35 of a beat either side, a late interaction forgiven 20 ms first, the
  whole judgment running 50 ms behind the grid, and the gesture's own
  moment taken from `at - cue_horizon`.
- *(call)* After the green or red flash, that beat's responder (responder 1
  for beat 1, and so on) holds the verdict colour until the ending starts.
- *(call)* The shroom answers each interaction on its own pixels: a hit
  plays that gesture's full effect in its colour (tap magenta, swing
  yellow, squeeze cyan, Beats's `BLINK_RGB`), a miss a short dim red one.
- An interaction outside the answer measure is not judged. *(call)* It
  still plays the shroom's dim effect, so the device never feels dead.

### 4.4 Outcomes

| Round result | Ending | Tempo for the next round |
|---|---|---|
| 4 hits, all the same gesture | That gesture's reward | +20, cap 140 |
| 4 hits, mixed gestures | Generic celebration, level 4 | +20, cap 140 |
| 3 hits | Generic celebration, level 3 | unchanged |
| 2 hits | Generic celebration, level 2 *(call)* | -20, floor 80 |
| 1 hit | Generic celebration, level 1 *(call)* | -20, floor 80 |
| 0 hits | No celebration: two quiet, dim measures *(call)* | -20, floor 80 |

- The three rewards (tap, squeeze, swing) are significantly different
  visualizations from each other and from every generic level.
- The four generic levels get less interesting and less bright with each
  miss.
- A failed round is two or more misses out of four.

### 4.5 Tilt

- The angle is the unsigned tilt from the resting pose. *(call)* The Rev 1
  firmware already sends that (`Imu::read_tilt_deg`, 0 upright); a phone
  sends a signed -90 to 90, so Control takes the absolute value, and folds
  an angle past 90 back as `180 - angle`, as the firmware's solo mode does.
- **0 degrees is 20% light and 80 degrees is 100% light.** *(call)* Linear
  between, held at 100% past 80.
- The level scales the shroom's light, the Tower's light and the Room
  sound. *(call)* Sound uses the same curve as light, 20% to 100% of the
  music's master level.
- Tilt acts during measures 1 and 2 only. *(call)* During the ending the
  level is held at 100% and tilt messages are accepted and ignored.

### 4.6 Ending visualizations

All *(call)*: starting points for Chris to judge by eye, each a declared
Function, on the four half-note pulses.

| Ending | Tower | Shroom |
|---|---|---|
| Tap reward | White `sparkle` over the whole Tower, a full white `flash` on each pulse | White flash and sparkle |
| Swing reward | Colour bands `sweep` up then down the bar, alternating each pulse; the responders `chase` in a circle | Sweep around the ring |
| Squeeze reward | The bar `fill`s from the bottom to full across the first three pulses in cyan, a slow swell, then releases on the fourth | Slow cyan swell and release |
| Generic 4 | Rainbow at full level with a colour `flash` on each pulse | Rainbow |
| Generic 3 | Rainbow at 70%, no flash | Rainbow at 70% |
| Generic 2 | One colour, a 40% pulse on each half note | Dim pulse |
| Generic 1 | Dark | One dim pulse |

## 5. The Bit

- **Package:** `bits/metronome/`, class `MetronomeBit`, version 2.0.0. The
  1.0.0 call-and-response game is replaced outright, not kept beside it.
- **Base:** built on `origin/beats-tuneshroom-play-squeeze`, rebased when
  it merges to main. Squeeze, the `sensed_at` tap shape, Console dropdowns
  and the 196-pixel Dev Tower exist only there. *(call)*
- **Room:** MIDITEST, as Beats, for the multi-part MIDI Room. Consequence:
  DEMO and VENUE no longer have Metronome. *(call, to confirm)*
- **Roles** *(call)*, sorted by `admits` as in Beats: `player` takes one
  `ie<N>` and `devtower` takes one `devtower<N>`, both unscored JAM roles of
  capacity 1; anything else gets solo. The role is named `devtower`, not
  `tower`, because MIDITEST's Room fixture is already called `tower`. `player` uses tap, swing, squeeze
  and tilt, with `breath=False`.
- **Dev Tower zones** (`Role.zones`): `bar` is pixels 0 to 99; `resp1` to
  `resp4` are 24 pixels each from pixel 100. The whole Tower is `primary`.
- **Start** *(call)*: `[start] when = "immediate"` and a Console Start
  action, as Beats. Before Start, gestures play the shroom's dim effect.
- **Console:** `status()` shows round, phase, tempo, the four verdicts,
  tilt angle and level, and the last timing errors in ms. The function
  table lists every effect so each can be fired by hand.
- **Functions:** one per effect, at least: the beat flash; hit and miss on
  the Tower; hit per gesture and miss on the shroom; three rewards; four
  generic levels; the tilt level. Fired from `fires(at)` and the verb
  handlers with each beat's own grid time, as 1.0.0 does. A shroom gesture
  lights the Dev Tower by firing a DEVICE-target Function with
  `FireFunction(name, dev=<the devtower>)`; the Bit learns that device in
  `on_join`, as Beats does. A script step cannot name another device.
- **Console firing:** a DEVICE-target Function is refused when no device is
  given, so the operator picks the surface. The check is made against
  simulated devices from the harness.
- **Completion** *(call)*: after round 8's ending the music stops, both
  devices fade to dark over one measure, and `update()` returns True.
- **The judge** *(call)*: the window arithmetic goes in a small shared
  module, `control/beat_judge.py`, with Beats's values as defaults.
  Metronome uses it. Beats is not edited here; moving Beats onto it is a
  follow-up, so that this work does not collide with Victor's branch.
- **Light delay:** the beat flash is held back by CalibrationBit's saved
  mean delay (`Bit.carried`), as Beats's responders are, so light meets
  sound at the speaker. *(call)*
- **`result()`:** per-round hits, gestures and tempo, and the final tempo,
  for the log. Not a score.

## 6. Lux Aeterna presets

Five new presets in luxaeterna `synth/presets.py`, each rejecting unknown
params as the existing four do.

| Preset | What it does | Driven by |
|---|---|---|
| `flash` | The zone at one colour, white included, on an envelope with `attack`, `hold` and `decay` params | a trigger lane (value is level); hue and white lanes |
| `fill` | Lights a fraction of the zone from one end | a control lane for the fraction; colour param |
| `sweep` | A band travelling across the zone, with `direction`, `width` and `duration` params | a trigger lane |
| `sparkle` | Random pixels twinkling, seeded so a build is repeatable | a control lane for density |
| `chase` | A lit step moving across the zone at a rate | a trigger lane or a rate lane |

**Triggers are control lanes, not notes.** Lux Aeterna sends every note-on
to every instrument in a session that has a note lane
(`dispatch_midi`, luxaeterna `synth/o2bridge.py`), with no channel or pitch
routing. A Dev Tower session holds many instruments (one or more per zone),
so a note would fire them all. Each instance therefore takes its trigger on
its own `cc:<n>` lane: a value above zero starts the envelope at that
level. A `hold` of 0 on `flash` is a plain flash; a long `hold` is how a
responder keeps its verdict colour (4.3), released by a trigger of 0.
A control lane has 127 steps, so colour is a hue lane plus a separate
white lane, not one packed value.

Requirements on all five:

- **White.** `flash`, `sparkle` and `fill` must be able to drive the W
  channel of an RGBW surface. How a ugen frame carries W is for the builder
  to establish in luxaeterna `synth/engine.py`.
- **No hidden glide.** Envelope times are exactly the params given. A
  0.2 s decay is dark at 0.2 s.
- **A gain lane.** Each takes a `gain` control lane with no smoothing, so
  one tilt control scales a whole surface.
- **Zones.** Each works on any zone, including a 24-pixel responder and
  the 100-pixel bar.

Existing presets are unchanged.

## 7. Music

- MIDI through the Room's flsyn with a `Sequencer`, as Beats.
- **Needed from Chris:** the techno tracks as MIDI loops on a 4/4 grid.
  At minimum a full-time drum loop, a half-time drum loop for the ending,
  and one or more pitched parts. One `[assets]` key per file.
- Until they arrive the builder commits a plain placeholder set (kick on
  every quarter note, kick on half notes, one bass note) so the Bit runs.
- **Tempo changes.** `Sequencer` holds one fixed `bpm` today. The game
  needs the tempo to change on a round's first downbeat with the loops
  staying on the grid. The builder adds that to `control/sequencer.py`;
  how is theirs to decide. Two facts to design around: `beat_at` and
  `time_at` work from one fixed start time, so changing `bpm` alone remaps
  every past and future beat; and cues already queued inside the
  sequencer's look-ahead keep the old tempo.

## 8. Constraints

- A Bit may use only the stdlib and mm-terrarium.
- Venue code never imports `contract_kit/`.
- Only Control writes to `/arco`; device sound stays `/<dev>/play`.
- Lux Aeterna lands first, then mm-terrarium bumps its pin (including the
  docker `LUXAETERNA_SHA`).
- A Tower session will carry several instruments on a 196-pixel frame at
  44 Hz. Measure LED frame lateness (p50 and p95) against the figures in
  `docs/MM_TERRARIUM.md` *Host platform* before calling it done.

## 9. What this replaces

- `bits/metronome/` 1.0.0 and its seven `tests/test_metronome_bit_*.py`.
- `profiles/dev-metronome.toml` (its `[rhythm]` overrides change meaning).
- `harness/beat_tapper.py`, the synthetic player that locks onto the old
  pulse: updated to answer in the answer measure, or retired.
- `control/instrument.py`'s copies of Metronome constants, the Console JS
  tests that name Metronome, `docs/team-walkthrough-metronome-bit.md`, and
  the MetronomeBit entry in `docs/MM_TERRARIUM.md`.
- The two earlier Metronome specs (2026-08-20, 2026-09-08) are superseded
  by this one; each gets a one-line pointer.

## 10. Left to the builder

- Each preset's internal ugen graph and exact param names.
- Tilt is a verb handler, not a STREAM Function: a stream cannot fold an
  angle past 90, cannot be held during the ending, and cannot address the
  Dev Tower. The handler computes the level and sends it to each device's
  `gain` lane and to the music through `Sequencer.set_master`. How it is
  exposed as a declared Function for the Console is the builder's.
- The exact look of each ending in 4.6, within what the table says.
- The Sequencer tempo-change mechanism.
- Test layout. Every rule in section 4 gets a test; every preset gets a
  rendered-frame test in luxaeterna.

## 11. Done means

- Chris plays eight rounds on a real Tuneshroom and Dev Tower and every
  ending in 4.4 can be reached and told apart by eye.
- Every effect fires by name from the Console onto a simulated device.
- No `PixelFlashCue` or `SolidCue` in `bits/metronome/`.
- Both test suites pass, and frame lateness is recorded.
