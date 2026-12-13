"""Music theory engine for the FL Coach. Pure functions, no I/O.

Notes are dicts as the piano roll script reports them:
    {"i": index, "num": midi, "t": ticks, "len": ticks, "vel": 0..1, ...}
FL Studio names MIDI 60 "C5" (one octave above the usual convention), and so
does everything printed from here, so what the coach says matches the screen.
"""
import random

SHARPS = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
FLATS = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]

SCALES = {
    "major": [0, 2, 4, 5, 7, 9, 11],
    "minor": [0, 2, 3, 5, 7, 8, 10],
}
# Kept separate: these are colours the coach can explain or generate with,
# but key detection only chooses between major and natural minor.
MODES = {
    "harmonic minor": [0, 2, 3, 5, 7, 8, 11],
    "dorian": [0, 2, 3, 5, 7, 9, 10],
    "phrygian": [0, 1, 3, 5, 7, 8, 10],
    "minor pentatonic": [0, 3, 5, 7, 10],
    "major pentatonic": [0, 2, 4, 7, 9],
}

# Krumhansl-Kessler key profiles.
_KS = {
    "major": [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88],
    "minor": [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17],
}
_FLAT_KEYS = {("major", 5), ("major", 10), ("major", 3), ("major", 8), ("major", 1),
              ("minor", 2), ("minor", 7), ("minor", 0), ("minor", 5), ("minor", 10),
              ("minor", 3)}


def pc_name(pc, key=None):
    names = FLATS if key and (key["mode"], key["tonic"]) in _FLAT_KEYS else SHARPS
    return names[pc % 12]


def note_name(num, key=None):
    """FL-style name: 60 -> C5."""
    return "%s%d" % (pc_name(num, key), num // 12)


def key_name(key):
    return "%s %s" % (pc_name(key["tonic"], key), key["mode"])


def parse_key(text):
    """'F# minor' / 'Bbm' / 'c major' -> key dict, or None."""
    if not text:
        return None
    s = text.strip().replace("♯", "#").replace("♭", "b")
    if not s:
        return None
    low = s.lower()
    mode = "minor" if ("min" in low or (low.endswith("m") and "maj" not in low)) else "major"
    root = s[0].upper() + (s[1] if len(s) > 1 and s[1] in "#b" else "")
    for names in (SHARPS, FLATS):
        if root in names:
            return {"tonic": names.index(root), "mode": mode}
    return None


def scale_pcs(key):
    return set((key["tonic"] + d) % 12 for d in SCALES[key["mode"]])


def _corr(a, b):
    n = len(a)
    ma, mb = sum(a) / n, sum(b) / n
    num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    da = sum((x - ma) ** 2 for x in a) ** 0.5
    db = sum((y - mb) ** 2 for y in b) ** 0.5
    return num / (da * db) if da and db else 0.0


def _weights(notes, ppq):
    w = [0.0] * 12
    for n in notes:
        if n.get("muted"):
            continue
        beats = min(n["len"] / float(ppq), 2.0)
        w[n["num"] % 12] += 0.25 + beats
    return w


def detect_key(notes, ppq=96, prefer_minor=False):
    """Rank all 24 keys. Returns {"best", "candidates", "confidence", "distinct"}.

    Score = how much of the music sits inside the scale (dominant term), plus
    the Krumhansl profile match, plus small tonic cues (first note, last note,
    lowest note, most-played pitch) that separate relative major from minor.
    """
    live = [n for n in notes if not n.get("muted")]
    if not live:
        return None
    w = _weights(live, ppq)
    total = sum(w) or 1.0
    ordered = sorted(live, key=lambda n: (n["t"], n["num"]))
    first, last = ordered[0]["num"] % 12, ordered[-1]["num"] % 12
    lowest = min(live, key=lambda n: n["num"])["num"] % 12
    top_pc = max(range(12), key=lambda p: w[p])
    distinct = sum(1 for x in w if x > 0)

    cands = []
    for mode in ("major", "minor"):
        for tonic in range(12):
            key = {"tonic": tonic, "mode": mode}
            pcs = scale_pcs(key)
            fit = sum(w[p] for p in pcs) / total
            ks = _corr(w, _KS[mode][-tonic:] + _KS[mode][:-tonic] if tonic else _KS[mode])
            score = fit + 0.15 * ks
            score += 0.04 * (first == tonic) + 0.06 * (last == tonic)
            score += 0.03 * (lowest == tonic) + 0.04 * (top_pc == tonic)
            if prefer_minor and mode == "minor":
                score += 0.03
            cands.append({"tonic": tonic, "mode": mode, "fit": round(fit, 3),
                          "score": round(score, 4)})
    cands.sort(key=lambda c: -c["score"])
    best = cands[0]
    # Confidence: needs enough distinct pitches, and a gap to the best key
    # that is not simply its relative major/minor (those share every note).
    rel = ((best["tonic"] + (9 if best["mode"] == "major" else 3)) % 12,
           "minor" if best["mode"] == "major" else "major")
    rivals = [c for c in cands[1:] if (c["tonic"], c["mode"]) != rel]
    gap = best["score"] - rivals[0]["score"] if rivals else 1.0
    conf = min(1.0, distinct / 7.0) * min(1.0, 0.35 + gap * 6.0) * best["fit"]
    return {"best": {"tonic": best["tonic"], "mode": best["mode"]},
            "fit": best["fit"], "candidates": cands[:5],
            "confidence": round(conf, 2), "distinct": distinct}


def nearest_in_scale(num, key, prev_num=None, next_num=None):
    """Closest scale tone to `num`. On a tie (a semitone either way) prefer the
    one that does not just repeat a neighbouring note, then the one that keeps
    the line smoothest from the previous note."""
    pcs = scale_pcs(key)
    if num % 12 in pcs:
        return num
    for d in range(1, 7):
        opts = [num + s * d for s in (-1, 1) if (num + s * d) % 12 in pcs]
        if len(opts) == 1:
            return opts[0]
        if len(opts) == 2:
            fresh = [o for o in opts if o not in (prev_num, next_num)]
            if len(fresh) == 1:
                return fresh[0]
            if prev_num is not None:
                return min(opts, key=lambda o: (abs(o - prev_num), o))
            return opts[0]
    return num


def _colour(num, key):
    """Out-of-scale notes that are a recognised colour rather than a mistake."""
    if key["mode"] != "minor":
        d = (num - key["tonic"]) % 12
        return {10: "flat 7 - a bluesy/mixolydian colour",
                3: "flat 3 - a blues note",
                6: "sharp 4 - lydian colour"}.get(d)
    d = (num - key["tonic"]) % 12
    return {11: "raised 7th - harmonic minor, gives a strong pull back to the root",
            9: "raised 6th - dorian colour, brighter minor",
            1: "flat 2nd - phrygian colour, the dark sound drill and trap lean on",
            6: "flat 5th - the blues note / tritone, tense on purpose"}.get(d)


def analyse_melody(notes, ppq, key, key_locked, role="melody"):
    """Findings for one piano roll. Each finding:
       {id, sev: error|warn|info|good, title, why, edits?: [...], fix_label?}
    `edits` are minimal, in the piano roll script's format, so a fix changes
    only the notes that are wrong and leaves rhythm, length and velocity alone.
    """
    out = []
    live = sorted([n for n in notes if not n.get("muted")],
                  key=lambda n: (n["t"], n["num"]))
    if not live or not key:
        return out
    pcs = scale_pcs(key)
    kn = key_name(key)

    # ---- out of key ------------------------------------------------------
    off = [n for n in live if n["num"] % 12 not in pcs]
    in_distinct = len(set(n["num"] % 12 for n in live if n["num"] % 12 in pcs))
    trust = key_locked or (in_distinct >= 4 and len(off) <= max(2, 0.3 * len(live)))
    if off and trust:
        edits, lines, colours = [], [], []
        for n in off:
            idx = live.index(n)
            prev = live[idx - 1]["num"] if idx else None
            nxt = live[idx + 1]["num"] if idx + 1 < len(live) else None
            tgt = nearest_in_scale(n["num"], key, prev, nxt)
            where = "bar %d beat %.2g" % (n["t"] // (ppq * 4) + 1,
                                          (n["t"] % (ppq * 4)) / float(ppq) + 1)
            col = _colour(n["num"], key)
            if col:
                colours.append("%s at %s (%s)" % (note_name(n["num"], key), where, col))
            lines.append("%s at %s -> %s" % (note_name(n["num"], key), where,
                                             note_name(tgt, key)))
            edits.append({"i": n["i"], "num": n["num"], "t": n["t"],
                          "set": {"num": tgt}})
        why = ("%s uses %s. " % (kn, " ".join(pc_name(p, key) for p in
               [(key["tonic"] + d) % 12 for d in SCALES[key["mode"]]])))
        why += "These notes sit outside it: " + "; ".join(lines) + "."
        if colours:
            why += (" Not every outside note is wrong - " + "; ".join(colours) +
                    ". Keep it if you put it there on purpose, especially as a "
                    "short passing note; fix it if it just sounds sour.")
        out.append({"id": "offkey", "sev": "warn" if colours and len(colours) == len(off) else "error",
                    "title": "%d note%s out of key (%s)" % (len(off), "" if len(off) == 1 else "s", kn),
                    "why": why, "edits": edits,
                    "fix_label": "Snap to %s" % kn, "notes": [n["i"] for n in off]})
    elif off and not trust:
        out.append({"id": "key-unsure", "sev": "info",
                    "title": "Key is still ambiguous",
                    "why": "Too few notes to be sure of the key yet, so I am not "
                           "flagging anything. Lock the key at the top of the panel "
                           "and I will check every note against it as you place it."})

    # ---- stacked duplicates / overlaps on the same pitch -----------------
    edits, dupes = [], 0
    by_pitch = {}
    for n in live:
        by_pitch.setdefault(n["num"], []).append(n)
    dele = []
    for num, grp in by_pitch.items():
        for a, b in zip(grp, grp[1:]):
            if b["t"] == a["t"]:
                dupes += 1
                dele.append({"i": b["i"], "num": b["num"], "t": b["t"]})
            elif b["t"] < a["t"] + a["len"]:
                edits.append({"i": a["i"], "num": a["num"], "t": a["t"],
                              "set": {"len": max(1, b["t"] - a["t"])}})
    if dupes:
        out.append({"id": "dupes", "sev": "warn",
                    "title": "%d duplicate note%s stacked on the same spot" % (dupes, "" if dupes == 1 else "s"),
                    "why": "Two identical notes at the same time just double the "
                           "volume and can cause phasing. Usually a copy-paste slip.",
                    "delete": dele, "fix_label": "Remove duplicates"})
    if edits:
        out.append({"id": "overlap", "sev": "info",
                    "title": "%d note%s overlap the next note on the same key" % (len(edits), "" if len(edits) == 1 else "s"),
                    "why": "A note that is still held when the same key is hit "
                           "again gets cut or retriggered oddly on most instruments. "
                           "Trimming it to end where the next one starts keeps the rhythm identical.",
                    "edits": edits, "fix_label": "Trim overlaps"})

    # ---- slightly off-grid (not quantised) -------------------------------
    grid = ppq // 4
    tol = max(2, ppq // 16)
    loose = []
    for n in live:
        r = n["t"] % grid
        d = r if r <= grid // 2 else r - grid
        # triplets are legitimate: do not call them off-grid
        r3 = n["t"] % (ppq // 3) if ppq % 3 == 0 else 1
        if d and abs(d) <= tol * 3 and r3 not in (0,):
            loose.append((n, d))
    if len(loose) >= 2 and len(loose) >= 0.3 * len(live):
        out.append({"id": "loose", "sev": "info",
                    "title": "%d notes sit slightly off the grid" % len(loose),
                    "why": "They start a hair before or after the 1/16 line. Fine if "
                           "you played it in and like the feel; if it sounds sloppy "
                           "against the drums, snap the starts. Lengths are kept.",
                    "edits": [{"i": n["i"], "num": n["num"], "t": n["t"],
                               "set": {"t": n["t"] - d}} for n, d in loose],
                    "fix_label": "Quantise starts to 1/16"})

    # ---- register --------------------------------------------------------
    nums = [n["num"] for n in live]
    avg = sum(nums) / float(len(nums))
    if role == "melody" and avg < 48:
        out.append({"id": "low", "sev": "info",
                    "title": "Melody sits very low (around %s)" % note_name(int(round(avg)), key),
                    "why": "Down here it fights the 808 and kick for the same space "
                           "and turns to mud. Melodies usually live around C5-C7 in "
                           "FL's naming. Try it an octave up (select all, Cmd+Up).",
                    "edits": [{"i": n["i"], "num": n["num"], "t": n["t"],
                               "set": {"num": n["num"] + 12}} for n in live],
                    "fix_label": "Move up one octave"})
    if role == "bass" and avg > 55:
        out.append({"id": "high-bass", "sev": "info",
                    "title": "808/bass sits high (around %s)" % note_name(int(round(avg)), key),
                    "why": "An 808 loses its weight above roughly F4-G4 (FL naming). "
                           "Most sub notes live between C3 and G4."})

    # ---- big leaps -------------------------------------------------------
    mono = [n for i, n in enumerate(live) if i == 0 or n["t"] != live[i - 1]["t"]]
    leaps = [(a, b) for a, b in zip(mono, mono[1:]) if abs(b["num"] - a["num"]) > 12]
    if role == "melody" and max(nums) - min(nums) > 30 and min(nums) < 48:
        leaps = []
        out.append({"id": "layers", "sev": "info",
                    "title": "A bass part and a lead share this one channel",
                    "why": "Notes down at %s and up at %s are playing the same sound. "
                           "Put the low part on its own 808/bass channel so each can "
                           "have the right instrument, level and mixer track."
                           % (note_name(min(nums), key), note_name(max(nums), key))})
    if role == "melody" and leaps:
        a, b = leaps[0]
        out.append({"id": "leap", "sev": "info",
                    "title": "Jump of more than an octave (%s -> %s)" % (note_name(a["num"], key), note_name(b["num"], key)),
                    "why": "Leaps this wide are hard to sing back, so the melody is "
                           "less catchy. Not a mistake - but if it feels random, "
                           "bring one of the two notes an octave closer."})

    # ---- dynamics --------------------------------------------------------
    vels = set(round(n["vel"], 2) for n in live)
    if len(live) >= 8 and len(vels) == 1:
        out.append({"id": "flatvel", "sev": "info",
                    "title": "Every note has the same velocity",
                    "why": "That is what makes a part sound programmed. Pull the "
                           "off-beat notes down 10-20% in the velocity lane at the "
                           "bottom of the piano roll, and keep the notes on the beat loud."})

    # ---- tonal centre ----------------------------------------------------
    if len(live) >= 6 and role == "melody":
        ends_on = live[-1]["num"] % 12
        stable = {key["tonic"], (key["tonic"] + 7) % 12,
                  (key["tonic"] + (4 if key["mode"] == "major" else 3)) % 12}
        if ends_on in pcs and ends_on not in stable:
            out.append({"id": "resolve", "sev": "info",
                        "title": "Phrase ends on %s, which leaves it hanging" % pc_name(ends_on, key),
                        "why": "Ending on the root (%s), the third or the fifth makes a "
                               "loop feel finished. Ending elsewhere is a real choice "
                               "(it pulls into the repeat) - just make sure it is one."
                               % pc_name(key["tonic"], key)})
    return out


# =========================================================== genres / drums

GENRES = {
    "trap": {
        "label": "Trap", "bpm": (130, 160), "bpm_default": 140, "minor": True,
        "feel": "Half-time: the snare/clap lands on beat 3 of every bar, so 140 BPM feels like 70.",
        "drums": {
            "kick": ["x.....x...x.....x..x......x.....", "x......x..x.....x.....x...x.....",
                     "x..x......x.....x.....x..x......"],
            "clap": ["........x...............x......."],
            "hat": ["x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x."],
            "openhat": ["..............x...............x.", "......................x........."],
        },
        "tips": ["Hi-hats: straight 1/8 steps, then add rolls (1/16, 1/32 or triplet bursts) in the hat's piano roll at the end of bars.",
                 "808 follows the kick and plays the root of the key; tune the 808 sample first or every note will be wrong.",
                 "Leave the 808 mono and cut it when the next one starts (channel settings > Cut itself).",
                 "Melody: minor key, few notes, lots of repetition. A 2-bar idea repeated with one change is enough."],
    },
    "drill": {
        "label": "Drill", "bpm": (138, 146), "bpm_default": 142, "minor": True,
        "feel": "2-bar pattern. Snare on beat 3 of bar one and beat 4 of bar two - that late second snare is the drill signature.",
        "drums": {
            "kick": ["x......x..x.....x..x......x.....", "x..x......x.....x......x..x.....",
                     "x.....x...x.....x..x.....x......"],
            "snare": ["........x...................x..."],
            "hat": ["x..x..x.x..x..x.x..x..x.x..x..x."],
            "perc": ["......x.......x.......x......x.."],
        },
        "tips": ["Hi-hats use the 3-3-2 grouping (steps 1, 4, 7 then 9, 12, 15), not straight eighths. Add triplet rolls and pitch them down in the piano roll.",
                 "The 808 is the lead instrument: give it its own rhythm and SLIDE between notes (slide notes in the piano roll, up or down an octave or a fifth).",
                 "Dark minor keys; the flat 2nd (phrygian) is the classic drill tension note.",
                 "Counter-snare or rim on the off-beats keeps the bounce between the main snares."],
    },
    "boombap": {
        "label": "Boom bap", "bpm": (82, 98), "bpm_default": 90, "minor": True,
        "feel": "Snare on beats 2 and 4, kick dancing around it, swung hats.",
        "drums": {
            "kick": ["x......x..x.....x......x.x......", "x.........x.....x..x......x....."],
            "snare": ["....x.......x.......x.......x..."],
            "hat": ["x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x."],
        },
        "tips": ["Turn the channel rack Swing knob to 40-60% - straight hats kill this style.",
                 "Layer the snare with a clap slightly late for width.",
                 "Chop a sample or play jazzy 7th chords; keep the kick a little behind the grid."],
    },
    "lofi": {
        "label": "Lo-fi", "bpm": (70, 90), "bpm_default": 80, "minor": False,
        "feel": "Lazy boom-bap drums, soft and swung, jazzy 7th chords.",
        "drums": {
            "kick": ["x.....x...x.....x.....x..x......"],
            "snare": ["....x.......x.......x.......x..."],
            "hat": ["x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x."],
        },
        "tips": ["Swing 50%+, low velocities, nothing perfectly on the grid.",
                 "Use 7th and 9th chords (maj7, min7); roll off the highs with a low-pass.",
                 "Leave space - lo-fi is about what you do not play."],
    },
    "rnb": {
        "label": "R&B / Trap-soul", "bpm": (60, 80), "bpm_default": 70, "minor": True,
        "feel": "Slow half-time, snare on beat 3, sparse kick, rich chords.",
        "drums": {
            "kick": ["x.........x.....x......x........", "x......x........x.........x....."],
            "clap": ["........x...............x......."],
            "hat": ["x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x."],
        },
        "tips": ["Chords carry the song: min7, maj7, add9. Voice them wide and let them ring.",
                 "Program at double tempo (120-160) if you want finer hat rolls.",
                 "Keep the 808 long and soft; fewer notes than trap."],
    },
    "house": {
        "label": "House", "bpm": (120, 128), "bpm_default": 124, "minor": True,
        "feel": "Four on the floor: kick on every beat, clap on 2 and 4, open hat on the off-beats.",
        "drums": {
            "kick": ["x...x...x...x...x...x...x...x..."],
            "clap": ["....x.......x.......x.......x..."],
            "hat": ["..x...x...x...x...x...x...x...x."],
            "openhat": ["..x...x...x...x...x...x...x...x."],
        },
        "tips": ["Sidechain the bass and pads to the kick - that pump is the genre.",
                 "Off-beat bass notes between the kicks give the groove.",
                 "Build with 8/16-bar sections; add or remove one element at a time."],
    },
    "afrobeats": {
        "label": "Afrobeats", "bpm": (98, 112), "bpm_default": 104, "minor": False,
        "feel": "Syncopated kick, rim/snare on a 3-2 clave feel, constant shaker.",
        "drums": {
            "kick": ["x..x..x...x.x...x..x..x...x.x..."],
            "snare": ["...x..x....x..x....x..x....x..x.", "..x..x....x.x.....x..x....x.x..."],
            "hat": ["x.xxx.xxx.xxx.xxx.xxx.xxx.xxx.xx"],
            "perc": ["....x.......x..x....x.......x..x"],
        },
        "tips": ["The groove lives in the percussion - shakers, rims, congas, log drums.",
                 "Major or mixolydian keys, sunny chord loops (I-V-vi-IV style).",
                 "Bass plays short, bouncy notes that answer the kick."],
    },
    "reggaeton": {
        "label": "Reggaeton", "bpm": (88, 100), "bpm_default": 94, "minor": True,
        "feel": "Dembow: kick on every beat, snare on the 'a' of 1 and the 'and' of 2, repeating.",
        "drums": {
            "kick": ["x...x...x...x...x...x...x...x..."],
            "snare": ["...x..x....x..x....x..x....x..x."],
            "hat": ["x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x."],
        },
        "tips": ["Never change the dembow - variation comes from fills and dropping the kick out.",
                 "Minor keys, simple 4-chord loops.", "Bass follows the kick with a long note on beat 1."],
    },
    "jerseyclub": {
        "label": "Jersey club", "bpm": (130, 142), "bpm_default": 136, "minor": True,
        "feel": "The five-kick bounce: 1, 2, 3, then two quick ones before the next bar.",
        "drums": {
            "kick": ["x...x...x..x..x.x...x...x..x..x."],
            "clap": ["....x.......x.......x.......x..."],
            "hat": ["x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x."],
        },
        "tips": ["The kick pattern IS the genre - keep it exact.",
                 "Chopped vocal stabs and bed-squeak style percs on the off-beats.",
                 "Short, punchy kicks; long 808s blur the bounce."],
    },
}

ROLE_WORDS = [  # order matters: first match wins
    ("openhat", ["open", " oh", "ohat", "o-hat"]),
    ("hat", ["hat", "hh", "hi-h", "hihat", "shaker"]),
    ("clap", ["clap", "clp"]),
    ("snare", ["snare", "snr", " sd", "rimshot"]),
    ("bass", ["808", "sub", "bass", "reese"]),
    ("kick", ["kick", "kik", " bd", "bassdrum"]),
    ("perc", ["perc", "rim", "conga", "bongo", "tom", "cowbell", "crash", "ride", "snap", "fx"]),
]


def channel_role(name):
    low = " " + (name or "").lower()
    if "bass drum" in low:
        return "kick"
    for role, words in ROLE_WORDS:
        if any(w in low for w in words):
            return role
    return None


def guess_genre(tempo):
    """Only a default for the dropdown - the user's choice always wins."""
    if 136 <= tempo <= 148:
        return "trap"
    for g, spec in GENRES.items():
        if spec["bpm"][0] <= tempo <= spec["bpm"][1]:
            return g
    return "trap"


def steps_str(bits):
    return "".join("x" if b else "." for b in bits)


def analyse_drums(channels, tempo, genre):
    """channels: [{"index", "name", "role", "steps": [bool,...]}] for the
    current pattern. Returns findings; fixes are step writes:
    {"steps": [{"ch": index, "pattern": "x...x..."}]} """
    out = []
    spec = GENRES.get(genre)
    if not spec:
        return out
    lo, hi = spec["bpm"]
    if not (lo - 2 <= tempo <= hi + 2):
        half, dbl = tempo / 2.0, tempo * 2.0
        if lo <= dbl <= hi or lo <= half <= hi:
            why = ("%.0f BPM is exactly half/double the usual %s range (%d-%d), so the "
                   "feel can still work - but FL's grid will be twice as coarse or fine "
                   "as tutorials assume." % (tempo, spec["label"], lo, hi))
            sev = "info"
        else:
            why = ("%s normally sits at %d-%d BPM. At %.0f it will not bounce the way "
                   "the genre does. %s" % (spec["label"], lo, hi, tempo, spec["feel"]))
            sev = "warn"
        out.append({"id": "tempo", "sev": sev,
                    "title": "Tempo %.0f is outside the %s range" % (tempo, spec["label"]),
                    "why": why, "tempo": spec["bpm_default"],
                    "fix_label": "Set %d BPM" % spec["bpm_default"]})

    by_role = {}
    for c in channels:
        if c.get("role") and any(c["steps"]):
            by_role.setdefault(c["role"], []).append(c)
    any_steps = any(any(c["steps"]) for c in channels)
    if not any_steps:
        return out

    def hits(role):
        s = set()
        for c in by_role.get(role, []):
            s.update(i % 16 for i, b in enumerate(c["steps"]) if b)
        return s

    back = hits("snare") | hits("clap")
    halftime = genre in ("trap", "drill", "rnb")
    if back:
        if halftime and {4, 12} <= back and 8 not in back:
            c = (by_role.get("snare") or by_role.get("clap"))[0]
            n = len(c["steps"])
            pat = (GENRES[genre]["drums"].get("snare") or GENRES[genre]["drums"]["clap"])[0]
            out.append({"id": "backbeat", "sev": "warn",
                        "title": "Snare is on beats 2 and 4 - %s wants half-time" % spec["label"],
                        "why": "With the snare on 2 and 4 this reads as a fast "
                               "double-time beat. %s Move it to step 9 of each bar "
                               "(beat 3) and the same tempo suddenly feels heavy." % spec["feel"],
                        "steps": [{"ch": c["index"], "pattern": (pat * 4)[:max(n, 32)]}],
                        "fix_label": "Move snare to half-time"})
        elif not halftime and genre != "afrobeats" and genre != "reggaeton" \
                and 8 in back and not ({4, 12} & back):
            out.append({"id": "backbeat", "sev": "info",
                        "title": "Snare only on beat 3 (half-time feel)",
                        "why": "%s usually has the snare/clap on beats 2 and 4 "
                               "(steps 5 and 13). Half-time is a valid choice, just "
                               "know it changes the energy." % spec["label"]})
    elif by_role.get("kick") or by_role.get("hat"):
        out.append({"id": "nosnare", "sev": "info",
                    "title": "No snare or clap in this pattern yet",
                    "why": "The backbeat is what the listener nods to. %s" % spec["feel"]})

    k = hits("kick")
    if by_role.get("kick"):
        if 0 not in k:
            out.append({"id": "kick1", "sev": "info",
                        "title": "No kick on the first step",
                        "why": "Starting the bar without a kick makes the loop point "
                               "feel weak. Intentional pickup patterns exist, but beat 1 "
                               "is the safest anchor."})
        per_bar = sum(1 for c in by_role["kick"] for b in c["steps"][:16] if b)
        if per_bar > 8 and genre != "house":
            out.append({"id": "busykick", "sev": "warn",
                        "title": "Kick is very busy (%d hits in the first bar)" % per_bar,
                        "why": "Too many kicks leave no room for the 808 and flatten "
                               "the groove. Most %s patterns use 2-4 kicks a bar." % spec["label"]})
    if genre == "drill" and by_role.get("hat"):
        h = hits("hat")
        if h == {0, 2, 4, 6, 8, 10, 12, 14}:
            c = by_role["hat"][0]
            out.append({"id": "drillhats", "sev": "warn",
                        "title": "Hi-hats are straight eighths - drill uses the 3-3-2 pattern",
                        "why": "Drill hats group as 3+3+2 sixteenths (steps 1, 4, 7, 9, "
                               "12, 15). That skipping feel is half of what makes it drill "
                               "rather than trap.",
                        "steps": [{"ch": c["index"], "pattern": (GENRES["drill"]["drums"]["hat"][0] * 2)[:max(len(c["steps"]), 32)]}],
                        "fix_label": "Use 3-3-2 hats"})
    if by_role.get("kick") and by_role.get("bass"):
        b = hits("bass")
        if b and not (b & k):
            out.append({"id": "808kick", "sev": "info",
                        "title": "808 never lands with the kick",
                        "why": "In most trap/drill the 808 hits together with the kick "
                               "(the kick gives the click, the 808 the weight). Yours are "
                               "always apart - fine if deliberate, thin if not."})
    return out


def gen_drums(genre, rng=None):
    """-> {role: 32-char step string}"""
    rng = rng or random
    spec = GENRES.get(genre) or GENRES["trap"]
    return dict((role, rng.choice(pats)) for role, pats in spec["drums"].items())


# =========================================================== note generators

def scale_notes(key, lo, hi, scale=None):
    ivs = scale or SCALES[key["mode"]]
    pcs = set((key["tonic"] + d) % 12 for d in ivs)
    return [n for n in range(lo, hi + 1) if n % 12 in pcs]


def gen_808(key, genre, kick_pattern=None, rng=None):
    """Bass line that follows the kick. Root mostly, fifth/octave for movement,
    slide notes for drill. Returns notes in beats for the piano roll script."""
    rng = rng or random
    kick = kick_pattern or gen_drums(genre, rng).get("kick", "x.......x.......")
    kick = (kick * 4)[:32]
    hits = [i for i, c in enumerate(kick) if c == "x"]
    root = 36 + key["tonic"]            # FL C3 octave
    if root > 43:
        root -= 12
    minor = key["mode"] == "minor"
    moves = [0, 0, 0, 7, 12, (10 if minor else 9), (3 if minor else 4)]
    notes = []
    for j, h in enumerate(hits):
        nxt = hits[j + 1] if j + 1 < len(hits) else 32
        num = root + (0 if j == 0 or h % 16 == 0 else rng.choice(moves))
        ln = max(0.25, (nxt - h) * 0.25)
        notes.append({"num": num, "t": h * 0.25, "len": ln, "vel": 0.9})
        if genre == "drill" and ln >= 1.0 and rng.random() < 0.5:
            notes.append({"num": num + rng.choice([12, 7, -5]), "t": h * 0.25 + ln - 0.5,
                          "len": 0.5, "vel": 0.9, "slide": True})
    return notes


PROGRESSIONS = {
    "minor": [[0, 5, 2, 6], [0, 3, 5, 4], [0, 6, 5, 6], [0, 5, 3, 4], [0, 2, 5, 6]],
    "major": [[0, 4, 5, 3], [0, 5, 3, 4], [3, 4, 0, 5], [0, 3, 5, 4]],
}
_ROMAN = {"minor": ["i", "ii°", "III", "iv", "v", "VI", "VII"],
          "major": ["I", "ii", "iii", "IV", "V", "vi", "vii°"]}


def gen_chords(key, genre, rng=None, sevenths=None):
    rng = rng or random
    prog = rng.choice(PROGRESSIONS[key["mode"]])
    if sevenths is None:
        sevenths = genre in ("lofi", "rnb", "boombap")
    sc = SCALES[key["mode"]]
    base = 48 + key["tonic"]
    if base > 55:
        base -= 12
    notes, names = [], []
    for bar, deg in enumerate(prog):
        tones = [0, 2, 4] + ([6] if sevenths else [])
        for k in tones:
            d = deg + k
            num = base + sc[d % 7] + 12 * (d // 7)
            notes.append({"num": num, "t": bar * 4.0, "len": 4.0, "vel": 0.7})
        names.append(_ROMAN[key["mode"]][deg])
    return notes, " - ".join(names)


def gen_melody(key, genre, rng=None):
    """4 bars: a 2-bar motif, then the motif again with a changed ending.
    Stepwise motion mostly, chord tones on strong beats."""
    rng = rng or random
    pool = scale_notes(key, 60 + key["tonic"] - 5, 60 + key["tonic"] + 14,
                       MODES["minor pentatonic"] if key["mode"] == "minor" and genre in ("trap", "drill") and rng.random() < 0.5 else None)
    strong = [n for n in pool if (n - key["tonic"]) % 12 in (0, 7, 3 if key["mode"] == "minor" else 4)]
    rhythms = {
        "sparse": [[0, 1.5, 2, 3.5], [0, 0.75, 1.5, 3], [0, 1, 2.5, 3], [0, 1.5, 3]],
        "busy": [[0, 0.5, 1, 1.5, 2.5, 3], [0, 0.75, 1.5, 2, 2.75, 3.5], [0, 0.5, 1.5, 2, 3, 3.5]],
    }
    kind = "sparse" if genre in ("trap", "drill", "rnb", "lofi") else "busy"

    def bar_notes(start):
        times = rng.choice(rhythms[kind])
        cur = rng.choice([n for n in strong if n <= 60 + key["tonic"] + 7] or strong)
        res = []
        for j, t in enumerate(times):
            if j:
                idx = pool.index(cur) if cur in pool else len(pool) // 2
                idx = max(0, min(len(pool) - 1, idx + rng.choice([-2, -1, -1, 1, 1, 2])))
                cur = pool[idx]
                if len(res) >= 2 and res[-1]["num"] == res[-2]["num"] == cur:
                    cur = pool[max(0, min(len(pool) - 1, idx + rng.choice([-1, 1])))]
            nxt = times[j + 1] if j + 1 < len(times) else 4.0
            res.append({"num": cur, "t": start + t, "len": min(nxt - t, 1.0),
                        "vel": 0.82 if t % 1 == 0 else 0.66})
        return res

    a, b = bar_notes(0.0), bar_notes(4.0)
    notes = a + b
    for n in a:
        notes.append(dict(n, t=n["t"] + 8.0))
    b2 = [dict(n, t=n["t"] + 8.0) for n in b]
    if b2:                               # resolve the second ending on the root
        tonic = min([n for n in pool if n % 12 == key["tonic"]] or [b2[-1]["num"]],
                    key=lambda s: abs(s - b2[-1]["num"]))
        b2[-1] = dict(b2[-1], num=tonic, len=1.0)
    return notes + b2
