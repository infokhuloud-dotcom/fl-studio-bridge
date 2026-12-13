"""FL Studio I/O for the coach: the controller-script bridge (state, tempo, step
sequencer) and the piano roll script link (read and edit real notes)."""
import json
import os
import subprocess
import sys
import threading
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import flctl  # noqa: E402

PR_DIR = os.path.expanduser(
    "~/Documents/Image-Line/FL Studio/Settings/Piano roll scripts")
PR_DATA = os.path.join(PR_DIR, "_claude")
PR_CMD = os.path.join(PR_DATA, "coach_cmd.json")
PR_OUT = os.path.join(PR_DATA, "coach_out.json")
PR_SCRIPT_SRC = os.path.join(HERE, "Claude Coach.pyscript")
PR_SCRIPT_DST = os.path.join(PR_DIR, "Claude Coach.pyscript")
FL_BUNDLE = "com.image-line.flstudio"
WID_PIANO = 3

_lock = threading.RLock()       # one conversation with FL at a time


class BridgeDown(Exception):
    pass


def install_script():
    """Keep the copy FL loads identical to the source in this folder."""
    os.makedirs(PR_DATA, exist_ok=True)
    with open(PR_SCRIPT_SRC) as f:
        src = f.read()
    try:
        with open(PR_SCRIPT_DST) as f:
            if f.read() == src:
                return False
    except OSError:
        pass
    with open(PR_SCRIPT_DST, "w") as f:
        f.write(src)
    return True


def batch(calls, timeout=4.0):
    """calls: [(module, fn, *args)] -> list of results (None where a call failed)."""
    cmd = {"op": "batch", "cmds": [{"op": "call", "module": c[0], "fn": c[1],
                                    "args": list(c[2:])} for c in calls]}
    with _lock:
        try:
            r = flctl.send(cmd, timeout=timeout)
        except TimeoutError:
            raise BridgeDown()
    if not r.get("ok"):
        raise BridgeDown(r.get("error"))
    return [x.get("result") if x.get("ok") else None for x in r["result"]]


def call(module, fn, *args):
    return batch([(module, fn) + tuple(args)])[0]


def hint(text):
    try:
        with _lock:
            flctl.send({"op": "hint", "text": text}, timeout=2.0)
    except Exception:
        pass


def quick_state():
    r = batch([
        ("mixer", "getCurrentTempo"), ("transport", "isPlaying"),
        ("general", "getUndoHistoryCount"), ("general", "getUndoHistoryLast"),
        ("patterns", "patternNumber"), ("channels", "channelCount"),
        ("channels", "selectedChannel"), ("ui", "getFocused", WID_PIANO),
        ("ui", "getVisible", WID_PIANO), ("ui", "getFocused", 1),
    ])
    pat = r[4] or 1
    sel = r[6] if r[6] is not None else 0
    r2 = batch([("patterns", "getPatternLength", pat), ("patterns", "getPatternName", pat),
                ("channels", "getChannelName", sel)])
    return {"tempo": (r[0] or 0) / 1000.0, "playing": bool(r[1]),
            "undo": (r[2], r[3]), "pattern": pat, "pattern_len": r2[0] or 16,
            "pattern_name": r2[1] or "", "channel_count": r[5] or 0,
            "selected": sel, "selected_name": r2[2] or "",
            "pr_focused": bool(r[7]), "pr_visible": bool(r[8]),
            "rack_focused": bool(r[9])}


def read_grid(count, steps):
    """Channel names + step sequencer bits of the current pattern."""
    count = min(count, 40)
    names = batch([("channels", "getChannelName", i) for i in range(count)])
    calls = [("channels", "getGridBit", i, s) for i in range(count) for s in range(steps)]
    bits = batch(calls, timeout=8.0) if calls else []
    out = []
    for i in range(count):
        row = bits[i * steps:(i + 1) * steps]
        out.append({"index": i, "name": names[i] or "", "steps": [bool(b) for b in row]})
    return out


def write_steps(writes, steps=32):
    """writes: [{"ch": index, "pattern": "x...x..."}] into the current pattern."""
    calls = []
    for w in writes:
        pat = w["pattern"]
        for s in range(max(steps, len(pat))):
            on = 1 if s < len(pat) and pat[s] not in ".-_ " else 0
            calls.append(("channels", "setGridBit", int(w["ch"]), s, on))
    if calls:
        batch(calls, timeout=8.0)


def set_tempo(bpm):
    call("mixer", "setCurrentTempo", int(round(float(bpm) * 1000)))


# --------------------------------------------------------------- piano roll

def frontmost_is_fl():
    try:
        asn = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True,
                             timeout=2).stdout.strip()
        info = subprocess.run(["lsappinfo", "info", "-only", "bundleid", asn],
                              capture_output=True, text=True, timeout=2).stdout
        return FL_BUNDLE in info
    except Exception:
        return False


def _osascript(src):
    p = subprocess.run(["osascript", "-e", src], capture_output=True, text=True, timeout=6)
    return p.returncode == 0, (p.stderr or "").strip()


def activate_fl():
    _osascript('tell application id "%s" to activate' % FL_BUNDLE)
    for _ in range(20):
        if frontmost_is_fl():
            return True
        time.sleep(0.05)
    return False


def _rerun_last_script():
    """Cmd+Opt+Y = 'Run last script again' in the piano roll."""
    return _osascript('tell application "System Events" to keystroke "y" '
                      'using {command down, option down}')


def _read_out():
    try:
        with open(PR_OUT) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def pr_exchange(cmd, bring_forward=False, wait=2.5):
    """Send one command to the piano roll script and return its reply.

    Returns (reply, problem). problem is None on success, else one of:
      "not-front"   FL is not the front app (and we were not asked to raise it)
      "no-roll"     no piano roll has the focus, so nothing was sent
      "keys"        macOS refused the keystroke (Accessibility permission)
      "not-armed"   the keystroke ran nothing, or ran some other script
                    (which is undone again) - the user must pick Claude Coach
                    once from the piano roll's Tools > Scripts menu.
    A read leaves FL's undo pointer exactly where the user had it: the script's
    empty history entry is stepped back over, so Cmd+Z still undoes THEIR edit.
    """
    with _lock:
        if bring_forward:
            activate_fl()
            try:
                vis, foc = batch([("ui", "getVisible", WID_PIANO), ("ui", "getFocused", WID_PIANO)])
                if not vis:
                    call("ui", "showWindow", WID_PIANO)
                if not foc:
                    call("ui", "setFocused", WID_PIANO)
            except BridgeDown:
                pass
            time.sleep(0.35)
        if not frontmost_is_fl():
            return None, "not-front"
        # The shortcut only means "run last script" inside a piano roll. Never
        # send it anywhere else, or while FL is showing a dialog.
        try:
            if not call("ui", "getFocused", WID_PIANO):
                return None, "no-roll"
        except BridgeDown:
            return None, "no-roll"
        cmd = dict(cmd, id=uuid.uuid4().hex[:12])
        os.makedirs(PR_DATA, exist_ok=True)
        tmp = PR_CMD + ".tmp"
        with open(tmp, "w") as f:
            json.dump(cmd, f)
        os.replace(tmp, PR_CMD)

        before = call("general", "getUndoHistoryCount")
        ok, err = _rerun_last_script()
        if not ok:
            return None, "keys: " + err
        deadline = time.time() + wait
        reply = None
        while time.time() < deadline:
            r = _read_out()
            if r and r.get("id") == cmd["id"]:
                reply = r
                break
            time.sleep(0.05)
        if reply is None:
            time.sleep(0.2)
            after = call("general", "getUndoHistoryCount")
            if after is not None and before is not None and after > before:
                call("general", "undoUp")       # some other script ran: revert it
            return None, "not-armed"
        if reply.get("op") == "read":
            _step_back_over_read(before)
        return reply, None


def _step_back_over_read(before):
    """Undo the script's empty history entry - but only if it is still the
    newest one. If you edited in the split second since, leave history alone
    (one harmless empty step) rather than undo YOUR edit."""
    try:
        r = flctl.send({"op": "undo_if", "counts": [before, before + 1]}, timeout=3.0)
        if r.get("ok"):
            return
    except TimeoutError:
        return
    # Older controller script without the atomic op: check, then step back.
    cnt, last = batch([("general", "getUndoHistoryCount"), ("general", "getUndoHistoryLast")])
    if last == 0 and cnt in (before, before + 1):
        call("general", "undoUp")
