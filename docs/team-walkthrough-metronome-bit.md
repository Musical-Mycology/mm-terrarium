# Team walkthrough: a Metronome game

Audience: anyone on the team who wants to run MetronomeBit 2.0.0 locally
and play it end to end. Metronome is a single-player, unscored test Bit
for Lux Aeterna's effect presets: every light it shows is a preset fired
through a declared Function, so each one can also be fired by hand from
the Console. The full description is the MetronomeBit entry in
`docs/MM_TERRARIUM.md` (*`bits/`: the in-repo Bits*); the design is
`docs/superpowers/specs/2026-12-02-metronome-lux-test-bit-design.md`.

You need `mm-terrarium` with a sibling `arco` checkout and a `.venv`
(always `.venv/bin/python`, never a bare `python`), and a General MIDI
soundfont on the host to hear the music.

---

## Step 1: Stand it up

```
./smoke-test.sh --profile profiles/dev-metronome.toml --console-port 8772
```

The profile loads MetronomeBit on the MIDITEST Room with one simulated
Tuneshroom, `ie1`. The Bit's manifest makes that device a Tuneshroom and
keeps it quiet (`manual_devices`), so you drive it from the Console's
gesture panel. Console: **http://127.0.0.1:8772/**

`ie1` takes the `player` role; any `ie<N>` can, but only one at a time.

## Step 2: Optionally add a Dev Tower

Once the stack is up (Arco running), a simulated Dev Tower is one more
Testshroom carrying the `devtower` instrument under a `devtower<N>` name:

```
.venv/bin/python -m harness.o2_shroom --dev devtower1 --instrument devtower --manual
```

It takes the `devtower` role. With no Dev Tower the game still runs: the
shroom carries the beat pulse and every Dev Tower light is skipped. A Dev
Tower that joins mid-game is lit from its next beat, at the brightness in
force.

## Step 3: Play

The Bit starts as soon as it is loaded (`[start] when = "immediate"`).
Press the Bit's **Start** action on the Console's Bit status card. Before
Start, a gesture just plays the shroom's dim idle effect.

- **Count-in**: one measure of music and the dim pulse. Nothing is judged.
- **Each round** (8 in all) is 4 measures:
  1. **Presentation**: the whole Tower flashes white on each beat.
  2. **Answer**: the bar gives a dim pulse on each beat. Answer each beat
     with a tap, swing or squeeze. A gesture counts for the beat whose slot
     it falls in, half a beat either side, so one in the last half beat of
     the presentation counts for the first answer beat. Within 0.35 beat is
     a hit: the Tower flashes green and that beat's responder holds green,
     and the shroom plays the gesture's own effect. Otherwise, or with no
     gesture, it is a miss: red on the Tower. The shroom shows a dim red
     when you gestured and missed, and also for a beat you sat out when no
     Dev Tower is seated.
  3. and 4. **Ending**: half-time drums and four pulses. Four hits with
     the same gesture earn that gesture's reward; any other hits earn a
     generic celebration that grows with the hit count; no hits, nothing.
- **Tempo** starts at 80 BPM. Four hits raise it 20 (to at most 140) for
  the next round, two or more misses lower it 20 (to no less than 80).
- **Tilt** the shroom (the gesture panel's slider) to set brightness and
  Room volume: 0 degrees is 20 percent, 80 degrees is full, and past 90
  degrees it folds back (180 minus the angle), so 80 to 100 degrees is
  full and upside down is 20 percent again. It acts in the count-in,
  presentation and answer; endings always run at full.

**Driving a simulated player.** The Console's gesture panel sends Tap,
Double tap and tilt only. A swing comes from the simulated device's own
browser page (its `BROWSE_URL:`; the arrow keys swing). Nothing in this
repo simulates a squeeze yet, so the squeeze verdicts and reward need a
real Tuneshroom.

After round 8's ending the music stops, both devices go to rest and the
Bit completes one measure later. There is no score: `result()` logs each
round's hits, gestures and tempo, and the final tempo.

The Bit status card shows the round, phase, tempo, the four verdicts,
tilt angle and level, and the latest timing errors in ms.

## Step 4: Fire the effects by hand

Every light is in the Console's function list (`beat_dt`, `hit_dt`,
`tap_pl`, `end_swing_p1_dt`, `end_stop_pl` and the rest). Each is a
DEVICE-target Function, so pick the device to fire it at: names ending
`_dt` are for the Dev Tower, `_pl` for the player's shroom. `gain_20`,
`gain_60` and `gain_100` set the tilt brightness on either device.

## Good to know

- The music is three placeholder MIDI loops under `bits/metronome/assets/`
  until the real tracks replace them.
- Swapping the MIDI: loops are phased from grid beat 0, the count-in, so a
  multi-measure loop plays its second measure on each round's
  presentation. Use one-measure loops, or author them with that offset.
  Tests pinned to the placeholders need updating when real tracks land:
  `test_placeholder_midi_is_one_measure_of_what_the_brief_asks`
  (`tests/test_metronome_declarations.py`),
  `test_music_is_three_tracks_on_the_rooms_parts` and, if a file carries
  its own cc 7, `test_drums_go_half_time_for_the_ending_and_back`
  (`tests/test_metronome_grid.py`).
- Beat lights are held back by calibration's saved mean tap delay, so run
  CalibrationBit first in the same Terrarium process if you want light and
  sound to meet at the speaker.
