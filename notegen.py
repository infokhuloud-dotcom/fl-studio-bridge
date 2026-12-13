#!/usr/bin/env python3
"""notegen - build note payloads for the "Claude Inject" piano roll script.

Subcommands:
  from-midi <file.mid> [--track N] [--bars N] [--offset BEATS]
  melody  --key B --scale minor [--bars 8] [--style lead|arp|pad] [--seed N]
  chords  --key B --scale minor [--bars 8]
  bass    --key B --scale minor [--bars 8]
  show

Times are in BEATS, so the payload is PPQ-independent.
"""
import argparse, json, os, random, sys

PAYLOAD_DIR = os.path.expanduser(
    "~/Documents/Image-Line/FL Studio/Settings/Piano roll scripts/_claude")
PAYLOAD = os.path.join(PAYLOAD_DIR, "payload.json")

NOTE_NAMES = ['C','C#','D','D#','E','F','F#','G','G#','A','A#','B']
SCALES = {
    "major":            [0,2,4,5,7,9,11],
    "minor":            [0,2,3,5,7,8,10],
    "harmonic_minor":   [0,2,3,5,7,8,11],
    "dorian":           [0,2,3,5,7,9,10],
    "mixolydian":       [0,2,4,5,7,9,10],
    "pentatonic_minor": [0,3,5,7,10],
    "pentatonic_major": [0,2,4,7,9],
}
# diatonic triads by scale degree (semitone offsets from the root of the chord)
TRIAD = {"maj": [0,4,7], "min": [0,3,7], "dim": [0,3,6]}
DEGREE_QUALITY = {
    "major": ["maj","min","min","maj","maj","min","dim"],
    "minor": ["min","dim","maj","min","min","maj","maj"],
}
# common progressions as scale degrees (1-indexed)
PROGRESSIONS = {
    "minor": [[1,6,3,7],[1,4,6,5],[1,7,6,7],[1,3,7,6]],
    "major": [[1,5,6,4],[1,6,4,5],[1,4,5,4],[6,4,1,5]],
}


def parse_key(k):
    k = k.strip().upper().replace("B#","C")
    if k in NOTE_NAMES: return NOTE_NAMES.index(k)
    alt = {"DB":1,"EB":3,"GB":6,"AB":8,"BB":10}
    if k in alt: return alt[k]
    raise SystemExit("unknown key: %s" % k)


def scale_pitches(root, scale, lo, hi):
    ivs = SCALES[scale]
    out = []
    for octv in range(0, 11):
        for iv in ivs:
            p = root + iv + 12 * octv
            if lo <= p <= hi: out.append(p)
    return sorted(out)


def chord_pitches(root_pc, scale, degree, octave):
    """Diatonic triad on `degree` (1-indexed) of root_pc/scale."""
    ivs = SCALES[scale if scale in DEGREE_QUALITY else "minor"]
    quality = DEGREE_QUALITY[scale if scale in DEGREE_QUALITY else "minor"][(degree-1) % 7]
    chord_root = root_pc + ivs[(degree-1) % 7] + 12 * octave
    return [chord_root + i for i in TRIAD[quality]], quality


def note(t, length, num, vel=0.8, color=0, pan=0.5):
    return {"t": round(t,5), "len": round(length,5), "num": int(num),
            "vel": round(vel,3), "pan": pan, "color": color}


# ------------------------------------------------------------------ MIDI in

def read_midi(path):
    """Minimal SMF reader -> (notes_in_beats, ppq). No dependencies."""
    d = open(path, "rb").read()
    if d[:4] != b"MThd": raise SystemExit("not a MIDI file")
    import struct
    _, fmt, ntrk, div = struct.unpack(">IHHH", d[4:14])
    if div & 0x8000: raise SystemExit("SMPTE time division unsupported")
    ppq = div
    pos = 14
    tracks = []
    for _ in range(ntrk):
        if d[pos:pos+4] != b"MTrk": break
        ln = struct.unpack(">I", d[pos+4:pos+8])[0]
        tracks.append(d[pos+8:pos+8+ln]); pos += 8 + ln

    def vlq(buf, i):
        v = 0
        while True:
            b = buf[i]; i += 1; v = (v << 7) | (b & 0x7F)
            if not b & 0x80: return v, i

    all_notes = []
    for tno, trk in enumerate(tracks):
        i, t, status = 0, 0, None
        on = {}
        notes = []
        while i < len(trk):
            dt, i = vlq(trk, i); t += dt
            if i >= len(trk): break
            b = trk[i]
            if b & 0x80: status = b; i += 1
            if status is None: break
            ev, ch = status & 0xF0, status & 0x0F
            if ev in (0x80, 0x90):
                n, v = trk[i], trk[i+1]; i += 2
                if ev == 0x90 and v > 0:
                    on.setdefault((ch,n), []).append((t, v))
                else:
                    q = on.get((ch,n))
                    if q:
                        st, vv = q.pop(0)
                        notes.append((st, t - st, n, vv))
            elif ev in (0xA0, 0xB0, 0xE0): i += 2
            elif ev in (0xC0, 0xD0): i += 1
            elif status == 0xFF:
                i += 1; ln, i = vlq(trk, i); i += ln
            elif status in (0xF0, 0xF7):
                ln, i = vlq(trk, i); i += ln
            else: i += 1
        if notes: all_notes.append((tno, notes))
    return all_notes, ppq


def cmd_from_midi(a):
    tracks, ppq = read_midi(a.file)
    if not tracks: raise SystemExit("no notes found")
    if a.track is None:
        tno, notes = max(tracks, key=lambda t: len(t[1]))
    else:
        match = [t for t in tracks if t[0] == a.track]
        if not match: raise SystemExit("track %d has no notes" % a.track)
        tno, notes = match[0]
    notes.sort(key=lambda n: n[0])
    t0 = notes[0][0] if a.trim else 0
    out = []
    for st, ln, num, vel in notes:
        b = (st - t0) / ppq
        if a.bars and b >= a.bars * 4: break
        if b < 0: continue
        out.append(note(b + a.offset, max(ln / ppq, 1/64), num, vel / 127.0))
    return {"name": "%s (track %d)" % (os.path.basename(a.file), tno), "notes": out}


# ------------------------------------------------------------------ generators

def cmd_chords(a):
    root = parse_key(a.key); rng = random.Random(a.seed)
    prog = PROGRESSIONS[a.scale if a.scale in PROGRESSIONS else "minor"]
    prog = prog[rng.randrange(len(prog))]
    out = []
    for bar in range(a.bars):
        deg = prog[bar % len(prog)]
        pitches, _ = chord_pitches(root, a.scale, deg, a.octave)
        for p in pitches:
            out.append(note(bar * 4, 4.0, p, 0.62, color=2))
    return {"name": "chords %s %s" % (a.key, a.scale), "notes": out}


def cmd_bass(a):
    root = parse_key(a.key); rng = random.Random(a.seed)
    prog = PROGRESSIONS[a.scale if a.scale in PROGRESSIONS else "minor"]
    prog = prog[rng.randrange(len(prog))]
    # a simple, groove-forward eighth pattern per bar
    patterns = [[0,1.5,2,3],[0,0.75,2,2.5,3.5],[0,1,2,3,3.5],[0,2,2.75,3.5]]
    out = []
    for bar in range(a.bars):
        deg = prog[bar % len(prog)]
        pitches, _ = chord_pitches(root, a.scale, deg, a.octave)
        rootn = pitches[0]
        pat = patterns[rng.randrange(len(patterns))]
        for k, off in enumerate(pat):
            p = rootn if k == 0 or rng.random() < 0.7 else rng.choice(pitches)
            out.append(note(bar*4 + off, 0.45, p, 0.85 if k == 0 else 0.7, color=1))
    return {"name": "bass %s %s" % (a.key, a.scale), "notes": out}


def cmd_melody(a):
    root = parse_key(a.key); rng = random.Random(a.seed)
    prog = PROGRESSIONS[a.scale if a.scale in PROGRESSIONS else "minor"]
    prog = prog[rng.randrange(len(prog))]
    lo, hi = 12*(a.octave+1), 12*(a.octave+1) + 24
    sc = scale_pitches(root, a.scale, lo, hi)

    if a.style == "arp":
        out = []
        step = 0.25
        for bar in range(a.bars):
            deg = prog[bar % len(prog)]
            pit, _ = chord_pitches(root, a.scale, deg, a.octave + 1)
            seq = pit + [pit[1], pit[2], pit[1]]
            for k in range(int(4/step)):
                p = seq[k % len(seq)] + (12 if (k//len(seq)) % 2 else 0)
                out.append(note(bar*4 + k*step, step*0.9, p,
                                0.55 + 0.25*(k % 4 == 0), color=3))
        return {"name": "arp %s %s" % (a.key, a.scale), "notes": out}

    if a.style == "pad":
        out = []
        for bar in range(0, a.bars, 2):
            deg = prog[bar % len(prog)]
            pit, _ = chord_pitches(root, a.scale, deg, a.octave)
            for p in pit + [pit[0] + 12]:
                out.append(note(bar*4, 8.0, p, 0.5, color=4))
        return {"name": "pad %s %s" % (a.key, a.scale), "notes": out}

    # lead: build a real motif in scale-degree space, then develop it.
    # (An earlier version drifted note-by-note and collapsed onto the tonic -
    #  half the notes came out as the root. Motif + phrase arc fixes that.)
    rhythms = [[(0,1),(1,0.5),(1.5,0.5),(2,1),(3,1)],
               [(0,0.75),(0.75,0.75),(1.5,0.5),(2,1.5),(3.5,0.5)],
               [(0,0.5),(0.5,0.5),(1,1),(2.5,0.75),(3.25,0.75)],
               [(0,1.5),(1.5,0.5),(2,0.5),(2.5,0.5),(3,1)]]
    motif_rhythm = rhythms[rng.randrange(len(rhythms))]
    # contour as steps in scale degrees, relative to the phrase's starting degree
    shapes = [[0,2,1,3,2],[0,-1,1,2,4],[0,1,3,2,0],[0,3,2,4,1]]
    motif = shapes[rng.randrange(len(shapes))][:len(motif_rhythm)]

    # phrase arc over 4 bars: rise then resolve
    arcs = [0, 2, 4, 1]
    base_idx = sc.index(min(sc, key=lambda p: abs(p - (lo + hi)//2)))

    out = []
    for bar in range(a.bars):
        deg = prog[bar % len(prog)]
        chord, _ = chord_pitches(root, a.scale, deg, a.octave + 1)
        chord_pcs = set(p % 12 for p in chord)
        phrase = bar % 4

        rh = motif_rhythm
        shape = list(motif)
        if phrase == 1:                       # answer: invert the contour
            shape = [-v for v in shape]
        elif phrase == 2:                     # develop: new rhythm, same shape
            rh = rhythms[(rng.randrange(len(rhythms)))]
        elif phrase == 3:                     # resolve: descend to a chord tone
            shape = sorted(shape, reverse=True)

        start_idx = base_idx + arcs[phrase]
        for k, (off, ln) in enumerate(rh):
            if k >= len(shape):
                break
            idx = max(0, min(len(sc) - 1, start_idx + shape[k]))
            pitch = sc[idx]
            # strong beats and the final note land on chord tones
            if off in (0.0, 2.0) or k == len(shape) - 1:
                near = [p for p in sc if p % 12 in chord_pcs]
                if near:
                    pitch = min(near, key=lambda p: abs(p - pitch))
            vel = 0.88 if off == 0 else (0.72 if off % 1 == 0 else 0.62)
            out.append(note(bar*4 + off, ln*0.95, pitch, vel, color=0))
    return {"name": "lead %s %s (seed %d)" % (a.key, a.scale, a.seed), "notes": out}


# ------------------------------------------------------------------ main

def save(payload):
    os.makedirs(PAYLOAD_DIR, exist_ok=True)
    with open(PAYLOAD, "w") as f:
        json.dump(payload, f)
    ns = payload["notes"]
    span = max((n["t"] + n["len"]) for n in ns) if ns else 0
    print("payload: %-34s %4d notes, %.1f beats (%.1f bars)"
          % (payload["name"], len(ns), span, span/4))
    print("  -> %s" % PAYLOAD)
    print("  run 'Claude Inject' from the piano roll's script menu")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("from-midi"); m.add_argument("file")
    m.add_argument("--track", type=int); m.add_argument("--bars", type=int)
    m.add_argument("--offset", type=float, default=0.0)
    m.add_argument("--trim", action="store_true", default=True)
    m.set_defaults(fn=cmd_from_midi)

    for name, fn in (("melody", cmd_melody), ("chords", cmd_chords), ("bass", cmd_bass)):
        p = sub.add_parser(name)
        p.add_argument("--key", default="B")
        p.add_argument("--scale", default="minor", choices=sorted(SCALES))
        p.add_argument("--bars", type=int, default=8)
        p.add_argument("--octave", type=int, default=3 if name != "bass" else 1)
        p.add_argument("--seed", type=int, default=0)
        p.add_argument("--style", default="lead", choices=["lead","arp","pad"])
        p.set_defaults(fn=fn)

    s = sub.add_parser("show"); s.set_defaults(fn=None)
    a = ap.parse_args()
    if a.cmd == "show":
        print(open(PAYLOAD).read()[:400] if os.path.exists(PAYLOAD) else "no payload yet")
        return
    save(a.fn(a))


if __name__ == "__main__":
    main()
