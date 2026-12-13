# FL Studio Bridge

Control FL Studio 2026 on macOS from the command line, through Image-Line's
**official MIDI Scripting API**, plus a Suno-to-FL project builder, a note
generator and an AI music coach (via the `claude` CLI). No patching, no reverse
engineering, nothing touching licensing. No API keys are needed.

## Install

1. **MIDI port:** open *Audio MIDI Setup → Window → Show MIDI Studio → IAC Driver*,
   tick *Device is online*, and add a bus named `Claude Bridge`.
2. **Controller script:** copy `fl_scripts/hardware/device_Claude Bridge.py` to
   `~/Documents/Image-Line/FL Studio/Settings/Hardware/Claude Bridge/`, then restart FL.
   In *Options → MIDI settings*, enable the `Claude Bridge Bus 1` input.
3. **Piano roll script:** copy `fl_scripts/piano_roll/Claude Inject.pyscript` to
   `~/Documents/Image-Line/FL Studio/Settings/Piano roll scripts/`.
4. Check it works: `python3 flctl.py ping`
5. Optional, the coach: `coach/app/build.sh`, then `./fl-coach`. It needs the
   [Claude Code](https://claude.com/claude-code) CLI signed in.

Python 3.10+; `notegen.py from-midi` and some coach features use `mido` / `numpy`.

## Layout

| Piece | Path |
|---|---|
| Controller script | `~/Documents/Image-Line/FL Studio/Settings/Hardware/Claude Bridge/device_Claude Bridge.py` |
| Mailbox | `.../Claude Bridge/_bridge/{inbox,outbox}` |
| Client CLI | `flctl.py` (this repo) |

Carrier MIDI port: an **IAC Driver** bus named `Claude Bridge`, which CoreMIDI
exposes as `Claude Bridge Bus 1`. FL auto-assigns the script to it via the
`# supportedDevices=Claude Bridge Bus 1` header.

## Usage

```bash
python3 flctl.py ping
python3 flctl.py snapshot
python3 flctl.py hint "message in FL's hint panel"
python3 flctl.py call transport start
python3 flctl.py call mixer getTrackName 1
python3 flctl.py call channels setChannelVolume 0 0.9
```

`call <module> <fn> [args...]` reaches any function on the whitelisted modules:
`transport, mixer, ui, device, playlist, channels, patterns, plugins, general,
midi, utils`. Args are JSON-parsed (so `0.9` is a float, `"x"` a string).
Anything else — `os`, `sys`, `socket` — is refused by the script.

## FL's Python sandbox (learned the hard way)

FL 2026 embeds CPython 3.12 but hardens it. Failures surface as
`SystemError: ... returned NULL without setting an exception`, **not** as
`PermissionError`, and they are easy to swallow in a `try/except`:

| Operation | Allowed? |
|---|---|
| Reads (`open(r)`, `os.listdir`) | ✅ anywhere |
| Writes (`open(w)`) | ✅ **only inside the script's own folder** |
| Writes elsewhere (`/tmp`, `~`) | ❌ blocked |
| `os.replace`, `os.remove` | ❌ blocked |
| `socket` | ❌ blocked |

Consequences baked into the design:
- The mailbox lives in `_bridge/` **inside the script folder** — the only writable spot.
- No tmp+rename. The script writes responses directly; the client retries the
  JSON parse if it catches a half-written file.
- The script can't delete anything, so it dedupes consumed commands via an
  in-memory `seen` set and **the client deletes both mailbox files**.

## Operational notes

- **FL scans the Hardware folder only at startup.** After adding or renaming a
  script, restart FL. "Refresh device list" and "Update MIDI scripts" do *not*
  rescan it (the latter checks Image-Line's server for updates).
- After *editing* an existing script, no restart is needed: use
  **View → Script output → [device tab] → Reload script**.
- `OnInit` may not run when the port is first enabled — a Reload fires it.
- That same Script output window has a **live Python interpreter** running in the
  script's namespace. It is by far the fastest way to debug (`print(bridge.last_poll)`).
- `general.getVersion()` returns the *scripting API* version (44), not the app version.

---

# Deep integration: writing notes into the project

FL has a **second, separate scripting surface** — *piano roll scripts* — that the
MIDI controller API knows nothing about. It can create real notes.

| Piece | Path |
|---|---|
| Piano roll script | `~/Documents/Image-Line/FL Studio/Settings/Piano roll scripts/Claude Inject.pyscript` |
| Payload | `.../Piano roll scripts/_claude/payload.json` |
| Generator | `notegen.py` |

## The loop

```bash
python3 notegen.py melody --key B --scale minor --bars 8 --style lead --seed 7
python3 notegen.py chords --key B --scale minor --bars 8
python3 notegen.py bass   --key B --scale minor --bars 8
python3 notegen.py from-midi path/to/bass.mid --bars 16
```

Then in FL: **piano roll menu (▶ top-left) → Tools → Scripts → Claude Inject**.
After the first run, `Cmd+Opt+Y` ("Run last script again") re-runs it with whatever
payload was written last — so iterating is one keystroke.

The dialog offers live **Preview**, plus Transpose / Shift / Velocity scale /
Length scale / Replace existing.

## Payload format

Times are in **beats** (float), so the payload is PPQ-independent:

```json
{"name":"lead B minor","notes":[{"t":0.0,"len":0.95,"num":62,"vel":0.88,
                                 "pan":0.5,"color":0}]}
```

## Gotchas found the hard way

- **`__file__` does not exist** in piano roll scripts — they are exec'd from a
  string. Hardcode paths.
- FL picks up a **new piano roll script without a restart** (unlike controller
  scripts in Hardware/, which need one).
- Script errors surface in a proper dialog with a traceback — much friendlier
  than the controller-script sandbox, which fails silently.
- Menu navigation needs real **hover steps**; teleporting the pointer straight to
  a submenu item closes it and the click lands on the piano roll canvas (drawing
  a stray note).

## Still not possible

- **Creating channels / loading instruments.** No API for it. Notes land in
  whichever channel's piano roll is open — if that is an audio-clip channel, they
  pitch-shift the sample instead of playing an instrument. Add an instrument
  channel by hand first, then inject into it.

---

# `fl` — the unified CLI

```bash
./fl caps          # capability matrix: what works, what cannot, and why
./fl status
./fl snapshot [--json]
./fl play | stop | rec | pos [BEATS] | tempo [BPM]
./fl ch  list | name I N | vol I V | pan I V | mute I | solo I | color I HEX | route I TRK
./fl ch  steps I "x...x...x...x..."        # write; omit pattern to read
./fl mix list | name I N | vol I V | pan I V | eq I BAND gain|freq|width V
./fl pat list | select I | name I N | len I BARS
./fl notes melody --key B --scale minor --bars 8
./fl api [MODULE]          # every callable this FL build exposes (336 total)
./fl call MOD FN [ARGS...] # escape hatch to any of them
```

## Prior art (checked 2026-09-12)

| Project | Stars | Notes |
|---|---|---|
| [karl-andres/fl-studio-mcp](https://github.com/karl-andres/fl-studio-mcp) | 141 | Most active. 55 MCP tools over MIDI script + piano roll. |
| [rosasynthesiz/flstudio-mcp](https://github.com/rosasynthesiz/flstudio-mcp) | 39 | 67 tools, mixing-focused. **Windows only.** |
| [calvinw/MacFLStudioMCP](https://github.com/calvinw/MacFLStudioMCP) | 4 | macOS port; independently arrived at the same IAC + file-bus design. |
| [demberto/PyFLP](https://github.com/demberto/PyFLP) | — | `.flp` parser. **Breaks on FL 2026** (see below). |

**None of them can create a channel or load a plugin.** Grepped all three for
`addChannel` / `loadPlugin` / `showPicker` / `navigateBrowser` — zero hits. Their
`plugins` tools only read and set parameters on plugins that already exist. The
ceiling is FL's API, not anyone's implementation.

**PyFLP on FL 2026:** parses the header (`version 26.1.3.5336`), then
`len(project.channels)` returns 9 but iterating throws `IndexError`, and it warns
`Cannot parse event 233`. `save()` returns without error, which makes it worse —
it would silently write a damaged project. Fine on the FL 25 demo project
(45 channels read cleanly), so this is a version gap, not a broken install.

---

# Suno Studio -> new FL project (`suno2fl.py build`)

```bash
python3 suno2fl.py prep "~/Downloads/Untitled Project (N).zip" --song "Name" --bpm 114
python3 suno2fl.py build --song "Name"          # or: build --song "Name" --zip <zip> --bpm 114
```

`build` writes `~/Music/Suno Projects/<Name>/<Name>.flp` (never overwrites: makes
`<Name> (2).flp` unless `--force`; refuses to write under ~/Documents/Image-Line)
with stem N as an audio clip on playlist track N from bar 1, tempo set, channel /
track / mixer insert N named and coloured, channel N routed to insert N. Then it
opens it in FL, unless FL's current project has unsaved changes (checked through
the bridge with `general.getChangedFlag`), in which case it prints the `open` command.
`prep` and `build` both warn about silent stems (peak < -60 dBFS): Suno Studio
renders *uploaded* audio as silence in Multitrack exports.

How: `flp/flpgen.py` writes the .flp at event level. PyFLP can't parse FL 2026, but
the event stream itself is the classic format (one quirk: event 172 has 3 bytes).
The reader/writer round-trips every FL 2026 project it was tested on byte-exact.
Templates (`flp/templates/`) were captured from real FL 2026.1.3 saves: the default
new project, and the audio-clip channel FL creates when a WAV is dropped on the
playlist. The default kit channels (808 kick/clap/hat/snare, FLEX) are dropped so
stem N = channel N = insert N. Event ids: see the flpgen.py docstring.

# Notes on the mailbox

The controller script ignores command files older than 30 s, and `flctl.send`
deletes its own command on timeout, so a stale backlog can't starve new commands.

## License

MIT. FL Studio is a trademark of Image-Line; this project is not affiliated with Image-Line or Suno.
