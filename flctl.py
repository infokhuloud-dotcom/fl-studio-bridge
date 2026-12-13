#!/usr/bin/env python3
"""flctl - talk to FL Studio through the Claude Bridge controller script.

Usage:
  flctl.py ping
  flctl.py snapshot [--brief]
  flctl.py call <module> <fn> [args...]     # args are JSON-parsed, else strings
  flctl.py hint "text"
  flctl.py status
"""
import json, os, sys, time, uuid

# The mailbox lives inside FL's script folder: FL's embedded Python can only
# write there. This client has full filesystem access, so it reads/writes freely.
BRIDGE = os.path.expanduser(
    "~/Documents/Image-Line/FL Studio/Settings/Hardware/Claude Bridge/_bridge")
INBOX  = os.path.join(BRIDGE, "inbox")
OUTBOX = os.path.join(BRIDGE, "outbox")
TIMEOUT = 6.0


def send(cmd, timeout=TIMEOUT):
    cid = cmd.setdefault("id", uuid.uuid4().hex[:12])
    os.makedirs(INBOX, exist_ok=True)
    os.makedirs(OUTBOX, exist_ok=True)
    tmp = os.path.join(INBOX, cid + ".tmp")
    with open(tmp, "w") as f:
        json.dump(cmd, f)
    os.replace(tmp, os.path.join(INBOX, cid + ".json"))

    out = os.path.join(OUTBOX, cid + ".json")
    inp = os.path.join(INBOX, cid + ".json")
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(out):
            try:
                with open(out) as f:
                    resp = json.load(f)
            except ValueError:
                time.sleep(0.02)   # caught mid-write; retry
                continue
            # FL's sandbox cannot delete files, so the client cleans up both sides.
            for stale in (out, inp):
                try:
                    os.remove(stale)
                except OSError:
                    pass
            return resp
        time.sleep(0.05)
    # Never leave an unanswered command behind: a pile of stale inbox files
    # (65k of them by Dec 2026) makes FL's script re-run old commands and starve
    # new ones, which is exactly what made every call time out.
    for stale in (inp, out):
        try:
            os.remove(stale)
        except OSError:
            pass
    raise TimeoutError(
        "No reply in %.0fs. Is FL Studio running with 'Claude Bridge' "
        "selected as the controller type for a MIDI input port?" % timeout)


def coerce(a):
    try:
        return json.loads(a)
    except Exception:
        return a


def main(argv):
    if len(argv) < 2:
        print(__doc__); return 1
    verb = argv[1]

    if verb == "status":
        p = os.path.join(BRIDGE, "status.json")
        print(open(p).read() if os.path.exists(p) else "no status file yet")
        return 0

    if verb == "ping":
        cmd = {"op": "ping"}
    elif verb == "snapshot":
        cmd = {"op": "snapshot", "depth": "brief" if "--brief" in argv else "full"}
    elif verb == "hint":
        cmd = {"op": "hint", "text": argv[2]}
    elif verb == "dir":
        cmd = {"op": "dir", "module": argv[2]}
    elif verb == "call":
        cmd = {"op": "call", "module": argv[2], "fn": argv[3],
               "args": [coerce(a) for a in argv[4:]]}
    else:
        print(__doc__); return 1

    try:
        resp = send(cmd)
    except TimeoutError as e:
        print("TIMEOUT: %s" % e, file=sys.stderr); return 2

    print(json.dumps(resp, indent=2))
    return 0 if resp.get("ok") else 3


if __name__ == "__main__":
    sys.exit(main(sys.argv))
