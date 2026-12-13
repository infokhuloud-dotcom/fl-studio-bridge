# FL Coach

A teacher that watches your FL Studio session and corrects you as you work.

Start it: build the panel once with `coach/app/build.sh`, then run `./fl-coach` from the repo root.
A panel floats above FL Studio.

## What it does
- **Watches live.** After each edit it re-reads the open piano roll (real notes, not a
  screenshot) and the step sequencer, detects the key, and lists what is wrong and why.
  New errors also show in FL's own hint bar.
- **Fixes with one button**, changing only the wrong notes (pitch snapped to the key,
  duplicates removed, overlaps trimmed, starts quantised). One Cmd+Z in FL undoes a fix.
- **Lays patterns down**: genre drum steps, 808 line, melody idea, chord progression, tempo.
- **Answers questions** with your session attached ("what BPM for drill?", "fix my melody").
  Tick "see screen" to attach a screenshot so it can see plugins, mixer and playlist.

## Once per FL session
Open any piano roll, click the wrench (Tools) top-left, Scripts > Claude Coach.
After that the coach re-runs it by itself (Cmd+Opt+Y).

## Once ever
System Settings > Privacy & Security > Accessibility: switch on FL Coach.
(For "see screen": Screen Recording too.)

## Limits (FL's scripting API, not the coach)
- It cannot create channels or load instruments. Drum steps go onto channels whose
  names look like Kick / Clap / Snare / Hat / 808, so name your channels.
- Notes go into whichever piano roll is open.
- It reads notes only while the piano roll is focused and FL is the front app.

## Files
- `coach.py` server + watcher, `theory.py` rules and generators, `flio.py` FL link,
  `brain.py` claude CLI, `ui.html` panel, `Claude Coach.pyscript` piano roll script
  (auto-installed into FL's Piano roll scripts folder), `app/` the floating panel.
- The FL controller script (`Hardware/Claude Bridge`) gained one op, `undo_if`, which
  hides the coach's read-only script runs from your undo history.
