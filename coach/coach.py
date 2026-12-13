#!/usr/bin/env python3
"""FL Coach - a teacher that watches your FL Studio session and corrects you.

    python3 coach.py            start the coach (http://127.0.0.1:8765)
    python3 coach.py --no-live  start without automatic piano roll reads

Three loops:
  watcher   polls FL through the Claude Bridge controller script; when you
            edit, it re-reads the step sequencer and (if the piano roll is in
            front) the real notes, then runs the theory engine on them.
  brain     answers questions with the session attached (claude CLI).
  http      serves the floating panel and executes actions in FL.
"""
import json
import os
import random
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import brain   # noqa: E402
import flio    # noqa: E402
import theory  # noqa: E402

PORT = 8765
SETTINGS = os.path.join(HERE, "settings.json")
DRUM_ROLES = ("kick", "snare", "clap", "hat", "openhat", "perc")

L = threading.RLock()
S = {
    "bridge": "connecting", "link": "unknown", "link_msg": "",
    "tempo": 0, "playing": False, "pattern": 1, "pattern_name": "", "pattern_len": 16,
    "selected": 0, "selected_name": "", "pr_focused": False, "pr_visible": False,
    "channels": [], "rolls": {},          # rolls: channel name -> {notes, ppq, at, role}
    "roll": None,                         # name of the roll analysed last
    "key": None, "key_locked": False, "key_info": None,
    "genre": "trap", "genre_locked": False,
    "findings": [], "chat": [], "log": [], "busy": False,
    "live": True, "model": "sonnet", "rev": 0,
}
_session = {"id": None}
_force_read = threading.Event()
_seen_alerts = set()


def bump():
    S["rev"] += 1


def log(msg):
    with L:
        S["log"].append({"t": time.strftime("%H:%M:%S"), "msg": msg})
        del S["log"][:-30]
        bump()


def load_settings():
    try:
        with open(SETTINGS) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return
    for k in ("key", "key_locked", "genre", "genre_locked", "live", "model"):
        if k in d:
            S[k] = d[k]


def save_settings():
    with open(SETTINGS, "w") as f:
        json.dump(dict((k, S[k]) for k in
                       ("key", "key_locked", "genre", "genre_locked", "live", "model")), f)


# ------------------------------------------------------------------ analysis

def roll_role(name):
    r = theory.channel_role(name)
    if r in DRUM_ROLES:
        return "drums"
    return "bass" if r == "bass" else "melody"


def analyse():
    """Recompute key + findings from whatever we currently know. Call with L held."""
    tonal = []
    for name, roll in S["rolls"].items():
        if roll["role"] != "drums":
            tonal.extend(roll["notes"])
    cur = S["rolls"].get(S["roll"]) if S["roll"] else None
    ppq = cur["ppq"] if cur else 96
    info = theory.detect_key(tonal, ppq, theory.GENRES[S["genre"]]["minor"]) if tonal else None
    S["key_info"] = None
    if info:
        S["key_info"] = {
            "confidence": info["confidence"], "distinct": info["distinct"],
            "candidates": [dict(c, name=theory.key_name(c)) for c in info["candidates"][:4]]}
        if not S["key_locked"]:
            S["key"] = info["best"]
    key = S["key"]
    finds = []
    if cur and cur["role"] != "drums" and key:
        for f in theory.analyse_melody(cur["notes"], cur["ppq"], key, S["key_locked"], cur["role"]):
            f["src"] = "notes"
            f["where"] = S["roll"]
            finds.append(f)
    if S["channels"]:
        for f in theory.analyse_drums(S["channels"], S["tempo"], S["genre"]):
            f["src"] = "drums"
            finds.append(f)
    if cur and cur["role"] != "drums" and cur["notes"] and key and \
            not any(f["src"] == "notes" and f["sev"] in ("error", "warn") for f in finds):
        finds.append({"id": "inkey", "sev": "good", "src": "notes", "where": S["roll"],
                      "title": "All %d notes are in %s" % (len(cur["notes"]), theory.key_name(key)),
                      "why": "Nothing clashing. " + (
                          "Key is locked." if S["key_locked"] else
                          "Key is my best guess (%d%% sure) - lock it once you have decided."
                          % int(100 * (info["confidence"] if info else 0)))})
    order = {"error": 0, "warn": 1, "info": 2, "good": 3}
    finds.sort(key=lambda f: order[f["sev"]])
    S["findings"] = finds
    # Put new errors in FL's own hint bar so they are seen without looking away.
    for f in finds:
        sig = (f["id"], f["title"])
        if f["sev"] == "error" and sig not in _seen_alerts:
            _seen_alerts.add(sig)
            threading.Thread(target=flio.hint, args=("Coach: " + f["title"],), daemon=True).start()
    live_sigs = set((f["id"], f["title"]) for f in finds)
    _seen_alerts.intersection_update(live_sigs)
    bump()


def roll_name(channel, pattern):
    return "%s · pattern %s" % (channel or "piano roll", pattern)


def store_roll(reply, name):
    with L:
        S["rolls"][name] = {"notes": reply["notes"], "ppq": reply["ppq"],
                            "at": time.time(), "role": roll_role(name.split(" · ")[0])}
        S["roll"] = name
        S["link"], S["link_msg"] = "armed", ""
        analyse()


LINK_HELP = {
    "not-armed": "Open a piano roll, click the wrench (Tools) at its top-left, then "
                 "Scripts > Claude Coach. Once per FL session - after that I read your "
                 "notes by myself.",
    "not-front": "FL Studio is not the front window.",
    "no-roll": "Open the piano roll of the channel you want me to work in, then try again.",
}


def link_problem(problem):
    with L:
        if problem.startswith("keys"):
            S["link"] = "blocked"
            S["link_msg"] = ("macOS has not allowed me to press keys in FL yet. Open "
                             "System Settings > Privacy & Security > Accessibility and "
                             "switch on FL Coach (add it with + if it is not listed). "
                             "I will pick it up by myself within a few seconds.")
        elif problem == "not-armed":
            S["link"], S["link_msg"] = "disarmed", LINK_HELP["not-armed"]
        else:
            return
        bump()


# ------------------------------------------------------------------- watcher

def watcher():
    last_undo = None
    our_undo = None            # the undo signature we ourselves left behind
    pr_dirty, dirty_at = True, 0.0
    last_grid, last_ctx = 0.0, None
    fails = 0
    while True:
        try:
            q = flio.quick_state()
        except flio.BridgeDown:
            with L:
                if S["bridge"] != "offline":
                    S["bridge"] = "offline"
                    bump()
            time.sleep(2.0)
            continue
        except Exception as e:           # never let the watcher die
            print("watcher:", e)
            time.sleep(1.0)
            continue
        now = time.time()
        with L:
            changed = S["bridge"] != "online"
            S["bridge"] = "online"
            for k in ("tempo", "playing", "pattern", "pattern_name", "pattern_len",
                      "selected", "selected_name", "pr_focused", "pr_visible"):
                if S[k] != q[k]:
                    S[k] = q[k]
                    changed = changed or k != "playing"
            if not S["genre_locked"]:
                g = theory.guess_genre(q["tempo"])
                if g != S["genre"] and not S["channels"]:
                    S["genre"] = g
            if changed:
                bump()
        undo = tuple(q["undo"])
        if undo != last_undo:
            if undo != our_undo:
                pr_dirty, dirty_at = True, now
                last_grid = 0.0
            last_undo = undo
        ctx = (q["pattern"], q["selected"], q["pr_visible"], q["channel_count"])
        if ctx != last_ctx:
            last_ctx = ctx
            pr_dirty, dirty_at, last_grid = True, now, 0.0
            with L:
                nm = roll_name(q["selected_name"], q["pattern"])
                S["roll"] = nm if nm in S["rolls"] else None
                analyse()

        # step sequencer: plain API reads, cheap and invisible -> refresh often
        if now - last_grid > (2.5 if not q["playing"] else 6.0):
            last_grid = now
            try:
                steps = max(16, min(64, int(q["pattern_len"])))
                grid = flio.read_grid(q["channel_count"], steps)
                for c in grid:
                    c["role"] = theory.channel_role(c["name"])
                with L:
                    if grid != S["channels"] or changed:
                        S["channels"] = grid
                        analyse()
            except flio.BridgeDown:
                pass

        # piano roll: needs the script, so only when you have just edited,
        # the roll is in front, and FL's redo list is empty (never clobber it).
        force = _force_read.is_set()
        want = force or (S["live"] and pr_dirty and q["pr_focused"]
                         and now - dirty_at > (12.0 if S["link"] == "blocked" else 0.9)
                         and (S["link"] != "disarmed" or fails < 2)
                         and (undo[1] == 0 or undo == our_undo))
        if want and (force or flio.frontmost_is_fl()):
            _force_read.clear()
            try:
                reply, problem = flio.pr_exchange({"op": "read"}, bring_forward=force)
                if reply:
                    fails = 0
                    store_roll(reply, roll_name(q["selected_name"], q["pattern"]))
                    pr_dirty = False
                    cnt, lst = flio.batch([("general", "getUndoHistoryCount"),
                                           ("general", "getUndoHistoryLast")])
                    our_undo = last_undo = (cnt, lst)
                else:
                    if problem == "not-armed" or problem.startswith("keys"):
                        fails += 1
                    link_problem(problem)
                    dirty_at = now + 4.0      # back off before trying again
            except flio.BridgeDown:
                pass
        if S["link"] == "armed":
            fails = 0
        time.sleep(0.35)


# ------------------------------------------------------------------- actions

def find_channel(role=None, ch=None):
    with L:
        chans = list(S["channels"])
    if ch is not None:
        return next((c for c in chans if c["index"] == int(ch)), None)
    alts = {"snare": ["snare", "clap"], "clap": ["clap", "snare"],
            "openhat": ["openhat"], "perc": ["perc"]}.get(role, [role])
    for r in alts:
        for c in chans:
            if c.get("role") == r:
                return c
    return None


def do_steps(specs, replace=True):
    writes, placed, missing, kept = [], [], [], []
    for sp in specs:
        c = find_channel(sp.get("role"), sp.get("ch"))
        if not c:
            missing.append(sp.get("role") or "channel %s" % sp.get("ch"))
            continue
        if not replace and any(c["steps"]):
            kept.append(c["name"])
            continue
        pat = sp["pattern"]
        if len(pat) <= 16:
            pat = (pat * 2)[:32] if len(pat) == 16 else pat
        writes.append({"ch": c["index"], "pattern": pat})
        placed.append(c["name"])
    if writes:
        flio.write_steps(writes, steps=max(len(w["pattern"]) for w in writes))
    msg = []
    if placed:
        msg.append("wrote steps on " + ", ".join(placed))
    if kept:
        msg.append("left %s alone (already has steps)" % ", ".join(kept))
    if missing:
        msg.append("no channel for " + ", ".join(missing) +
                   " - add a sample to the channel rack and name it; FL's scripting "
                   "cannot create channels")
    return "; ".join(msg) or "nothing to write"


def do_notes(cmd, label):
    reply, problem = flio.pr_exchange(dict(cmd, op="apply"), bring_forward=True)
    if not reply:
        link_problem(problem)
        raise RuntimeError(LINK_HELP.get(problem) or S["link_msg"] or problem)
    if not reply.get("ok"):
        raise RuntimeError(reply.get("error", "script error"))
    with L:
        name = roll_name(S["selected_name"], S["pattern"])
    store_roll(reply, name)
    a = reply.get("applied", {})
    parts = ["%d %s" % (a[k], k) for k in ("edited", "deleted", "added") if a.get(k)]
    if a.get("skipped"):
        parts.append("%d skipped (those notes had changed)" % a["skipped"])
    return "%s in %s: %s. Cmd+Z in FL undoes it." % (label, name, ", ".join(parts) or "no change")


def execute(act):
    """Run one action in FL. Returns a human sentence."""
    t = act.get("type")
    with L:
        key, genre = S["key"], S["genre"]
    if t == "tempo":
        flio.set_tempo(act["bpm"])
        return "Tempo set to %s BPM." % act["bpm"]
    if t == "key":
        k = theory.parse_key(act.get("key", ""))
        if not k:
            raise RuntimeError("could not read key %r" % act.get("key"))
        with L:
            S["key"], S["key_locked"] = k, bool(act.get("lock", True))
            save_settings()
            analyse()
        return "Key %s %s." % ("locked to" if S["key_locked"] else "set to", theory.key_name(k))
    if t == "genre":
        if act.get("genre") not in theory.GENRES:
            raise RuntimeError("unknown genre")
        with L:
            S["genre"], S["genre_locked"] = act["genre"], True
            save_settings()
            analyse()
        return "Genre set to %s." % theory.GENRES[act["genre"]]["label"]
    if t == "drums":
        g = act.get("genre") or genre
        pats = theory.gen_drums(g)
        res = do_steps([{"role": r, "pattern": p} for r, p in pats.items()],
                       replace=bool(act.get("replace", False)))
        return "%s drums: %s." % (theory.GENRES[g]["label"], res)
    if t == "steps":
        r = do_steps(act.get("channels", []), replace=True)
        return r[:1].upper() + r[1:] + "."
    if t == "generate":
        if not key:
            raise RuntimeError("no key yet - lock a key first")
        what = act.get("what", "melody")
        if what in ("808", "bass"):
            kc = find_channel("kick")
            kp = theory.steps_str(kc["steps"]) if kc and any(kc["steps"]) else None
            notes, label = theory.gen_808(key, genre, kp), "808 line"
        elif what == "chords":
            notes, prog = theory.gen_chords(key, genre)
            label = "Chords (%s)" % prog
        else:
            notes, label = theory.gen_melody(key, genre), "Melody idea"
        return do_notes({"add": notes, "clear": bool(act.get("replace", False))},
                        "%s in %s" % (label, theory.key_name(key)))
    if t == "notes":
        return do_notes({"add": act.get("notes", []), "clear": bool(act.get("replace", False))},
                        act.get("label", "Notes"))
    if t == "edit":
        return do_notes({"edits": act.get("edits", []), "delete": act.get("delete", [])},
                        act.get("label", "Fix"))
    raise RuntimeError("unknown action %r" % t)


def run_action(act):
    try:
        msg = execute(act)
        log(msg)
        return {"ok": True, "msg": msg}
    except flio.BridgeDown:
        return {"ok": False, "msg": "FL Studio is not answering (is it open?)."}
    except Exception as e:
        return {"ok": False, "msg": str(e)}


def fix_finding(fid, src):
    with L:
        f = next((x for x in S["findings"] if x["id"] == fid and x["src"] == src), None)
    if not f:
        return {"ok": False, "msg": "That problem is already gone."}
    if "tempo" in f:
        return run_action({"type": "tempo", "bpm": f["tempo"]})
    if "steps" in f:
        return run_action({"type": "steps", "channels": f["steps"]})
    if "edits" in f or "delete" in f:
        return run_action({"type": "edit", "label": f.get("fix_label", "Fix"),
                           "edits": f.get("edits", []), "delete": f.get("delete", [])})
    return {"ok": False, "msg": "Nothing automatic for this one."}


# --------------------------------------------------------------------- brain

def session_brief():
    with L:
        key = S["key"]
        cur = S["rolls"].get(S["roll"]) if S["roll"] else None
        d = {
            "tempo_bpm": S["tempo"], "playing": S["playing"],
            "genre_target": theory.GENRES[S["genre"]]["label"],
            "key": (theory.key_name(key) + (" (locked by producer)" if S["key_locked"] else
                    " (auto-detected, confidence %s)" % (S["key_info"] or {}).get("confidence")))
            if key else "unknown",
            "pattern": {"number": S["pattern"], "name": S["pattern_name"],
                        "length_steps": S["pattern_len"]},
            "step_sequencer": [{"ch": c["index"], "name": c["name"], "role": c.get("role"),
                                "steps": theory.steps_str(c["steps"])}
                               for c in S["channels"]],
            "piano_roll_link": S["link"],
            "genre_guide": {"bpm_range": theory.GENRES[S["genre"]]["bpm"],
                            "feel": theory.GENRES[S["genre"]]["feel"],
                            "step_templates_32": theory.GENRES[S["genre"]]["drums"],
                            "tips": theory.GENRES[S["genre"]]["tips"]},
            "rules_engine_findings": [{"severity": f["sev"], "title": f["title"],
                                       "detail": f["why"]} for f in S["findings"]],
        }
        if cur:
            ppq = cur["ppq"]
            d["open_piano_roll"] = {
                "channel": S["roll"], "role": cur["role"], "ticks_per_beat": ppq,
                "read_seconds_ago": int(time.time() - cur["at"]),
                "notes": [{"i": n["i"], "num": n["num"], "name": theory.note_name(n["num"], key),
                           "t": n["t"], "beat": round(n["t"] / float(ppq), 3),
                           "len": n["len"], "vel": n["vel"],
                           **({"slide": True} if n.get("slide") else {})}
                          for n in cur["notes"][:400]]}
        others = dict((nm, sorted(set(theory.note_name(n["num"], key) for n in r["notes"])))
                      for nm, r in S["rolls"].items() if nm != S["roll"])
        if others:
            d["other_piano_rolls_pitches"] = others
    return json.dumps(d, separators=(",", ":"))


def ask(text, use_screen):
    with L:
        if S["busy"]:
            return
        S["busy"] = True
        S["chat"].append({"role": "you", "text": text})
        msg = {"role": "coach", "text": "", "actions": [], "pending": True}
        S["chat"].append(msg)
        del S["chat"][:-40]
        model = S["model"]
        bump()

    def work():
        shot = brain.take_screenshot() if use_screen else None
        prompt = "SESSION (live data from FL Studio):\n%s\n\nPRODUCER: %s" % (session_brief(), text)

        def on_text(full):
            with L:
                msg["text"] = brain.split_actions(full)[0]
                bump()

        r = brain.ask(prompt, list(theory.GENRES), _session["id"], model, shot, on_text)
        _session["id"] = r.get("session_id") or _session["id"]
        visible, actions = brain.split_actions(r["text"] or "")
        results = []
        for a in actions:
            if a.pop("run", False):
                res = run_action(a)
                results.append(("Done: " if res["ok"] else "Could not: ") + res["msg"])
                a["done"] = res["ok"]
        with L:
            msg["text"] = visible if not r["error"] else (visible + "\n[%s]" % r["error"]).strip()
            if use_screen and not shot:
                msg["text"] += ("\n(I could not capture the screen - allow Screen "
                                "Recording for the app that launched me.)")
            msg["results"] = results
            msg["actions"] = [a for a in actions if not a.get("done")]
            msg["pending"] = False
            S["busy"] = False
            bump()

    threading.Thread(target=work, daemon=True).start()


def action_label(a):
    t = a.get("type")
    if t == "tempo":
        return "Set %s BPM" % a.get("bpm")
    if t == "key":
        return "Lock key: %s" % a.get("key")
    if t == "genre":
        return "Genre: %s" % a.get("genre")
    if t == "drums":
        return "Lay %s drums" % a.get("genre", "")
    if t == "generate":
        return "Write %s" % a.get("what")
    return a.get("label") or {"steps": "Write steps", "notes": "Write notes",
                              "edit": "Apply fix"}.get(t, t)


# ---------------------------------------------------------------------- http

def public_state():
    with L:
        key = S["key"]
        cur = S["rolls"].get(S["roll"]) if S["roll"] else None
        flagged = set()
        for f in S["findings"]:
            flagged.update(f.get("notes", []))
        d = dict((k, S[k]) for k in (
            "bridge", "link", "link_msg", "tempo", "playing", "pattern", "pattern_name",
            "selected_name", "pr_focused", "pr_visible", "key_locked", "genre",
            "genre_locked", "busy", "live", "model", "rev", "log", "key_info"))
        d["key"] = theory.key_name(key) if key else None
        d["key_options"] = [theory.key_name({"tonic": t, "mode": m})
                            for m in ("minor", "major") for t in range(12)]
        d["genres"] = dict((g, {"label": v["label"], "bpm": v["bpm"], "feel": v["feel"],
                                "bpm_default": v["bpm_default"],
                                "tips": v["tips"]}) for g, v in theory.GENRES.items())
        d["findings"] = [dict((k, v) for k, v in f.items()
                              if k in ("id", "sev", "src", "title", "why", "fix_label", "where"))
                         for f in S["findings"]]
        d["channels"] = [{"name": c["name"], "role": c.get("role"),
                          "steps": theory.steps_str(c["steps"])} for c in S["channels"]
                         if c.get("role") or any(c["steps"])][:12]
        d["roll"] = None
        if cur:
            scale = theory.scale_pcs(key) if key else set()
            d["roll"] = {"name": S["roll"], "ppq": cur["ppq"], "age": int(time.time() - cur["at"]),
                         "notes": [[n["num"], n["t"], n["len"],
                                    0 if (n["num"] % 12 in scale or not key) else 1,
                                    theory.note_name(n["num"], key)] for n in cur["notes"][:600]]}
        d["chat"] = [dict(m, actions=[{"label": action_label(a), "idx": i}
                                      for i, a in enumerate(m.get("actions", []))])
                     for m in S["chat"]]
        return d


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/state"):
            return self._send(200, public_state())
        if self.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "ui.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        self._send(404, {"error": "not found"})

    def do_POST(self):
        # Local-only tool, but refuse cross-site form posts all the same.
        origin = self.headers.get("Origin", "")
        if origin and "127.0.0.1:%d" % PORT not in origin and "localhost:%d" % PORT not in origin:
            return self._send(403, {"ok": False})
        n = int(self.headers.get("Content-Length", 0) or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, {"ok": False})
        p = self.path
        if p == "/ask":
            text = (body.get("text") or "").strip()
            if text:
                ask(text, bool(body.get("screen")))
            return self._send(200, {"ok": True})
        if p == "/fix":
            return self._send(200, fix_finding(body.get("id"), body.get("src")))
        if p == "/do":
            return self._send(200, run_action(body.get("action", {})))
        if p == "/chat-action":
            with L:
                try:
                    act = S["chat"][int(body["msg"])]["actions"][int(body["idx"])]
                except (KeyError, IndexError, ValueError):
                    act = None
            if not act:
                return self._send(200, {"ok": False, "msg": "That suggestion expired."})
            res = run_action(dict(act))
            if res["ok"]:
                with L:
                    S["chat"][int(body["msg"])]["actions"].remove(act)
                    S["chat"][int(body["msg"])].setdefault("results", []).append("Done: " + res["msg"])
                    bump()
            return self._send(200, res)
        if p == "/read":
            _force_read.set()
            return self._send(200, {"ok": True})
        if p == "/settings":
            with L:
                if "genre" in body and body["genre"] in theory.GENRES:
                    S["genre"], S["genre_locked"] = body["genre"], True
                if "key" in body:
                    k = theory.parse_key(body["key"]) if body["key"] else None
                    S["key_locked"] = bool(k)
                    if k:
                        S["key"] = k
                if "live" in body:
                    S["live"] = bool(body["live"])
                if body.get("model") in ("haiku", "sonnet", "opus"):
                    S["model"] = body["model"]
                save_settings()
                analyse()
            return self._send(200, {"ok": True})
        self._send(404, {"ok": False})


def main():
    load_settings()
    if "--no-live" in sys.argv:
        S["live"] = False
    if flio.install_script():
        print("installed Claude Coach.pyscript into FL's piano roll scripts")
    threading.Thread(target=watcher, daemon=True).start()
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        print("FL Coach is already running on http://127.0.0.1:%d" % PORT)
        return 0
    print("FL Coach running: http://127.0.0.1:%d" % PORT)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    random.seed()
    sys.exit(main())
