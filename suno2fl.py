#!/usr/bin/env python3
"""suno2fl - bring a Suno Studio Multitrack export into FL Studio.

  suno2fl.py prep  <export.zip | folder> --song "Name" [--bpm 108]
      Unzips the export into ~/Music/Suno Projects/<Name>/stems, names the
      stems "01 Piano.wav", "02 Drums.wav" ..., checks that every stem has the
      same sample rate and starts at bar 1, pads them all to the same length,
      writes stems.json and opens the folder in Finder.

  suno2fl.py build --song "Name" [--zip export.zip --bpm 108] [--no-open]
      Writes a brand-new FL Studio project ~/Music/Suno Projects/<Name>/<Name>.flp
      with every stem already on the playlist (stem N on track N from bar 1),
      tempo set, channels/tracks/mixer inserts named and coloured, and each
      stem routed to its own mixer insert, then opens it in FL Studio.
      With --zip it runs prep first. Never touches existing FL projects.

  suno2fl.py setup --song "Name"
      Through the Claude Bridge: sets the tempo, names and colours playlist
      tracks 1..N and mixer inserts 1..N after the stems, and routes each
      stem's audio channel to its own mixer insert.

FL's scripting API cannot create projects or place clips, so build writes the
.flp itself (flp/flpgen.py, event-level, templates captured from FL 2026.1.3).
setup is only needed for projects where the stems were dragged in by hand.
"""
import argparse, json, os, re, shutil, subprocess, sys, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.expanduser("~/Music/Suno Projects")
AUDIO = (".wav", ".aif", ".aiff", ".flac", ".mp3")
# Dark-to-warm palette so the playlist reads well; cycles if there are more stems.
PALETTE = ["#C9A227", "#C2185B", "#1E88E5", "#43A047", "#8E24AA", "#F4511E",
           "#00897B", "#6D4C41", "#3949AB", "#7CB342", "#D81B60", "#546E7A"]
# Usual mix order: music bed first, then drums, bass, extras, vocals last.
ORDER = ["piano", "keys", "rhodes", "chord", "pad", "string", "guitar", "synth",
         "lead", "kick", "snare", "clap", "hat", "perc", "drum", "808", "bass",
         "fx", "texture", "vinyl", "vocal", "vox"]


def die(msg):
    print("error: %s" % msg, file=sys.stderr)
    sys.exit(1)


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0",
                          "-show_entries", "stream=sample_rate,channels:format=duration",
                          "-of", "json", path], capture_output=True, text=True).stdout
    j = json.loads(out or "{}")
    st = (j.get("streams") or [{}])[0]
    return {"sr": int(st.get("sample_rate", 0) or 0), "ch": int(st.get("channels", 0) or 0),
            "dur": float(j.get("format", {}).get("duration", 0) or 0)}


SILENT_DB = -60.0   # a stem whose loudest sample is below this is treated as silent


def peak_db(path):
    """Loudest sample in dBFS (ffmpeg volumedetect); -inf for digital silence."""
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", path, "-af", "volumedetect",
                        "-f", "null", "-"], capture_output=True, text=True).stderr
    m = re.search(r"max_volume:\s*(-?[\d.]+|-inf) dB", r)
    if not m:
        return None
    return float("-inf") if m.group(1) == "-inf" else float(m.group(1))


def warn_silent(paths):
    """Suno Studio renders uploaded audio as silence in Multitrack exports, so flag it."""
    bad = []
    for pth in paths:
        pk = peak_db(pth)
        if pk is not None and pk < SILENT_DB:
            bad.append((os.path.basename(pth), pk))
    for fn, pk in bad:
        print("WARNING   : %s is silent (peak %s dBFS). Suno Studio exports uploaded audio as "
              "silence: replace it with your own bounce of that part." % (fn, "-inf" if pk == float("-inf") else "%.0f" % pk))
    return bad


def clean_name(fn):
    base = os.path.splitext(os.path.basename(fn))[0]
    base = re.sub(r"^\s*\d+\s*[-_. ]\s*", "", base)          # leading "01 - "
    base = re.sub(r"(?i)\b(stem|track|untitled project)\b", "", base)
    base = re.sub(r"[_]+", " ", base)
    base = re.sub(r"\s+", " ", base).strip(" -_.")
    return base or "Stem"


def rank(name):
    n = name.lower()
    for i, k in enumerate(ORDER):
        if k in n:
            return i
    return len(ORDER)


def song_dir(song):
    return os.path.join(ROOT, re.sub(r'[/:*?"<>|]', "-", song).strip())


def cmd_prep(a):
    src = os.path.expanduser(a.source)
    d = song_dir(a.song)
    raw, stems = os.path.join(d, "_export"), os.path.join(d, "stems")
    if os.path.exists(stems) and os.listdir(stems) and not a.force:
        die("%s already has stems; pass --force to rebuild them" % stems)
    shutil.rmtree(raw, ignore_errors=True); shutil.rmtree(stems, ignore_errors=True)
    os.makedirs(raw); os.makedirs(stems)
    if zipfile.is_zipfile(src):
        with zipfile.ZipFile(src) as z:
            for m in z.infolist():
                if m.is_dir() or not m.filename.lower().endswith(AUDIO):
                    continue
                if os.path.basename(m.filename).startswith("._"):
                    continue
                out = os.path.join(raw, os.path.basename(m.filename))
                with z.open(m) as fi, open(out, "wb") as fo:
                    shutil.copyfileobj(fi, fo)
    elif os.path.isdir(src):
        for fn in os.listdir(src):
            if fn.lower().endswith(AUDIO) and not fn.startswith("._"):
                shutil.copy2(os.path.join(src, fn), raw)
    else:
        die("not a zip or folder: %s" % src)

    files = sorted(f for f in os.listdir(raw) if f.lower().endswith(AUDIO))
    if not files:
        die("no audio files found in the export")
    info = [(f, clean_name(f), probe(os.path.join(raw, f))) for f in files]
    # Drop the full mix if the export includes one alongside the stems.
    if len(info) > 1:
        info = [x for x in info if not re.search(r"(?i)\b(main|master|mix|full song)\b", x[1])] or info
    info.sort(key=lambda x: (rank(x[1]), x[1].lower()))
    srs = {x[2]["sr"] for x in info}
    longest = max(x[2]["dur"] for x in info)
    sr = max(srs)

    meta = {"song": a.song, "bpm": a.bpm, "sample_rate": sr, "length_s": round(longest, 3),
            "bars": round(longest / (240.0 / a.bpm), 2) if a.bpm else None, "stems": []}
    seen = {}
    for i, (f, name, p) in enumerate(info, 1):
        seen[name] = seen.get(name, 0) + 1
        if seen[name] > 1:
            name = "%s %d" % (name, seen[name])
        out = "%02d %s.wav" % (i, name)
        # Same rate, 24-bit WAV, padded with silence to the longest stem so every
        # file is the same length and lines up from bar 1.
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", os.path.join(raw, f),
                        "-af", "apad=whole_dur=%.6f" % longest, "-ar", str(sr),
                        "-c:a", "pcm_s24le", os.path.join(stems, out)], check=True)
        meta["stems"].append({"index": i, "name": name, "file": out,
                              "source": f, "color": PALETTE[(i - 1) % len(PALETTE)],
                              "orig_length_s": round(p["dur"], 3)})
    with open(os.path.join(d, "stems.json"), "w") as fh:
        json.dump(meta, fh, indent=2)

    print("Song      : %s" % a.song)
    print("Folder    : %s" % stems)
    print("Length    : %.2f s%s, %d Hz" % (longest, (" (%.2f bars at %s BPM)" % (meta["bars"], a.bpm)) if a.bpm else "", sr))
    if len(srs) > 1:
        print("note      : stems had different sample rates %s; all converted to %d Hz" % (sorted(srs), sr))
    for s in meta["stems"]:
        short = longest - s["orig_length_s"]
        print("  %s%s" % (s["file"], ("   (padded +%.2fs)" % short) if short > 0.01 else ""))
    meta["silent"] = [fn for fn, _ in warn_silent([os.path.join(stems, x["file"]) for x in meta["stems"]])]
    with open(os.path.join(d, "stems.json"), "w") as fh:
        json.dump(meta, fh, indent=2)
    if getattr(a, "from_build", False):
        return
    if not a.no_open:
        subprocess.run(["open", stems])
    print('\nNext: suno2fl.py build --song "%s"   (new FL project with every stem placed)' % a.song)


def fl(*args):
    r = subprocess.run([sys.executable, os.path.join(HERE, "fl")] + [str(x) for x in args],
                       capture_output=True, text=True)
    if r.returncode != 0:
        die("fl %s failed: %s" % (" ".join(map(str, args)), (r.stderr or r.stdout).strip()))
    return r.stdout.strip()


def cmd_setup(a):
    path = os.path.join(song_dir(a.song), "stems.json")
    if not os.path.exists(path):
        die("no stems.json for %r; run prep first" % a.song)
    meta = json.load(open(path))
    sys.path.insert(0, HERE)
    import flctl

    def call(mod, fn, *args):
        r = flctl.send({"op": "call", "module": mod, "fn": fn, "args": list(args)})
        if not r.get("ok"):
            die("%s.%s: %s" % (mod, fn, r.get("error")))
        return r["result"]

    if meta.get("bpm"):
        fl("tempo", meta["bpm"])
        print("tempo -> %s BPM" % meta["bpm"])

    # Map FL channels (named after the dropped files) to stems.
    chans = {}
    for c in range(call("channels", "channelCount")):
        chans[call("channels", "getChannelName", c).lower()] = c

    def find_channel(s):
        stem = os.path.splitext(s["file"])[0].lower()
        for nm, c in chans.items():
            if nm == stem or nm.startswith(stem) or stem.startswith(nm):
                return c
        for nm, c in chans.items():
            if s["name"].lower() in nm:
                return c
        return None

    missing = []
    for s in meta["stems"]:
        i, name, col = s["index"], s["name"], int(s["color"].lstrip("#"), 16)
        call("playlist", "setTrackName", i, name)
        call("playlist", "setTrackColor", i, col)
        call("mixer", "setTrackName", i, name)
        call("mixer", "setTrackColor", i, col)
        c = find_channel(s)
        if c is None:
            missing.append(s["file"])
            print("  %02d %-18s playlist + mixer named (no audio channel found)" % (i, name))
            continue
        call("channels", "setChannelName", c, name)
        call("channels", "setChannelColor", c, col)
        call("channels", "setTargetFxTrack", c, i)
        print("  %02d %-18s playlist %d, channel %d -> mixer insert %d" % (i, name, i, c, i))
    if missing:
        print("\nNot found in FL's channel rack: %s\nDrag those into the playlist, then run setup again." % ", ".join(missing))
    else:
        print("\nDone: %d stems named, coloured and routed." % len(meta["stems"]))


def fl_app():
    for p in ("/Applications/FL Studio 2026.app", "/Applications/FL Studio 2025.app",
              "/Applications/FL Studio 2024.app", "/Applications/FL Studio 21.app"):
        if os.path.isdir(p):
            return p
    return None


def bridge_call(mod, fn, *args, timeout=4.0):
    """Call FL through the Claude Bridge; None if the bridge is not answering."""
    sys.path.insert(0, HERE)
    import flctl
    try:
        r = flctl.send({"op": "call", "module": mod, "fn": fn, "args": list(args)}, timeout=timeout)
    except Exception:
        return None
    return r.get("result") if r.get("ok") else None


def cmd_build(a):
    if a.zip:
        if not a.bpm:
            die("--zip needs --bpm (the song's tempo)")
        cmd_prep(argparse.Namespace(source=a.zip, song=a.song, bpm=a.bpm, force=a.force_stems,
                                    no_open=True, from_build=True))
    d = song_dir(a.song)
    path = os.path.join(d, "stems.json")
    if not os.path.exists(path):
        die('no stems.json for %r; run: suno2fl.py prep <export.zip> --song "%s" --bpm X' % (a.song, a.song))
    meta = json.load(open(path))
    bpm = a.bpm or meta.get("bpm")
    if not bpm:
        die("no tempo: pass --bpm")
    stems = []
    for st in meta["stems"]:
        f = os.path.join(d, "stems", st["file"])
        if not os.path.exists(f):
            die("missing stem %s" % f)
        p = probe(f)
        stems.append({"name": st["name"], "path": f, "color": st.get("color") or PALETTE[(st["index"] - 1) % len(PALETTE)],
                      "seconds": p["dur"]})
    silent = warn_silent([x["path"] for x in stems])

    # Output: never overwrite anything we did not write; FL's own project folder is off limits.
    out = os.path.join(d, (a.out or meta.get("song") or a.song) + ".flp") if not (a.out and os.path.isabs(a.out)) else a.out
    if os.path.realpath(out).startswith(os.path.realpath(os.path.expanduser("~/Documents/Image-Line"))):
        die("refusing to write inside ~/Documents/Image-Line (your own FL projects)")
    if os.path.exists(out) and not a.force:
        base, n = out[:-4], 2
        while os.path.exists("%s (%d).flp" % (base, n)):
            n += 1
        out = "%s (%d).flp" % (base, n)

    sys.path.insert(0, os.path.join(HERE, "flp"))
    import flpgen
    flpgen.build(stems, float(bpm), out, data_dir=d)
    info = flpgen.describe(out)
    print("Project   : %s" % out)
    print("Tempo     : %s BPM, %d stems" % (info["tempo"], len(stems)))
    for c, clip in zip(info["chans"], info["clips"]):
        print("  track %d  %-18s clip at bar %d, %.2f bars  -> mixer insert %d" % (
            clip["track"], c["name"], clip["pos"] // (info["ppq"] * 4) + 1, clip["len"] / (info["ppq"] * 4.0), c["insert"]))
    if silent:
        print("(%d silent stem(s) placed anyway; see warnings above)" % len(silent))
    if a.no_open:
        return
    app = fl_app()
    if not app:
        die("FL Studio not found in /Applications; open %s yourself" % out)
    running = subprocess.run(["pgrep", "-f", "FL Studio.*OsxFL"], capture_output=True).returncode == 0
    if running and not a.force_open:
        changed = bridge_call("general", "getChangedFlag")
        if changed is None:
            print("\nFL is running and the Claude Bridge is not answering, so I can't tell whether the open")
            print("project has unsaved changes. Save it in FL, then run:  open %s" % shquote(out))
            print("(or pass --force-open)")
            return
        if changed:
            print("\nFL's current project has UNSAVED changes, so I did not open the new one (FL would ask")
            print("to save or discard). Save in FL, then run:  open %s" % shquote(out))
            return
    subprocess.run(["open", "-a", app, out])
    print("\nOpening in FL Studio...")
    if running or a.wait:
        import time
        want = os.path.splitext(os.path.basename(out))[0]
        for _ in range(40):
            time.sleep(0.5)
            if bridge_call("channels", "channelCount", timeout=2.0) == len(stems) and \
               bridge_call("channels", "getChannelName", 0, timeout=2.0) == stems[0]["name"]:
                print("FL loaded it: %d channels, tempo %s BPM." % (len(stems), (bridge_call("mixer", "getCurrentTempo") or 0) / 1000))
                return
        print("(could not confirm through the bridge that FL loaded it; check the FL window)")


def shquote(p):
    import shlex
    return shlex.quote(p)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = p.add_subparsers(dest="cmd", required=True)
    q = s.add_parser("prep"); q.add_argument("source"); q.add_argument("--song", required=True)
    q.add_argument("--bpm", type=float); q.add_argument("--force", action="store_true")
    q.add_argument("--no-open", action="store_true"); q.set_defaults(fn=cmd_prep)
    q = s.add_parser("setup"); q.add_argument("--song", required=True); q.set_defaults(fn=cmd_setup)
    q = s.add_parser("build", help="new FL project with every stem placed, then open it")
    q.add_argument("--song", required=True); q.add_argument("--zip", help="Suno Multitrack export: run prep first")
    q.add_argument("--bpm", type=float); q.add_argument("--out", help="project file name (default <song>.flp)")
    q.add_argument("--force", action="store_true", help="overwrite <song>.flp if it exists")
    q.add_argument("--force-stems", action="store_true", help="with --zip: rebuild existing stems")
    q.add_argument("--no-open", action="store_true"); q.add_argument("--force-open", action="store_true")
    q.add_argument("--wait", action="store_true"); q.set_defaults(fn=cmd_build)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
