# name=Claude Bridge
# supportedDevices=Claude Bridge Bus 1
#
# A file-based control bridge for FL Studio, built entirely on the official
# MIDI Scripting API. It polls a command directory during OnIdle and writes
# JSON results back. No FL internals are patched, hooked or modified.

import os
import json
import time
import traceback

import transport
import mixer
import ui
import midi
import device
import playlist
import channels
import patterns
import plugins
import general
import utils

# FL Studio's embedded Python sandboxes WRITES to the script's own directory.
# Reads work anywhere, but open(...,"w") outside this folder raises SystemError,
# so the whole mailbox lives here. The client has full filesystem access.
SCRIPT_DIR = os.path.expanduser(
    "~/Documents/Image-Line/FL Studio/Settings/Hardware/Claude Bridge")
BRIDGE   = os.path.join(SCRIPT_DIR, "_bridge")
INBOX    = os.path.join(BRIDGE, "inbox")
OUTBOX   = os.path.join(BRIDGE, "outbox")
STATUS   = os.path.join(BRIDGE, "status.json")
LOG      = os.path.join(BRIDGE, "bridge.log")

POLL_INTERVAL = 0.10   # seconds between inbox scans

MODULES = {
    "transport": transport,
    "mixer":     mixer,
    "ui":        ui,
    "device":    device,
    "playlist":  playlist,
    "channels":  channels,
    "patterns":  patterns,
    "plugins":   plugins,
    "general":   general,
    "midi":      midi,
    "utils":     utils,
}


def log(msg):
    try:
        with open(LOG, "a") as f:
            f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass


def jsonable(v):
    """Coerce an API return value into something json can encode."""
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, (list, tuple)):
        return [jsonable(x) for x in v]
    if isinstance(v, dict):
        return dict((str(k), jsonable(x)) for k, x in v.items())
    return str(v)


class Bridge:

    def __init__(self):
        self.last_poll = 0.0
        self.seen = set()

    # ---------- lifecycle ----------

    def OnInit(self):
        for d in (BRIDGE, INBOX, OUTBOX):
            try:
                os.makedirs(d, exist_ok=True)
            except Exception:
                pass
        try:
            self.seen = set(n for n in os.listdir(INBOX) if n.endswith(".json"))
        except Exception:
            self.seen = set()
        log("Claude Bridge online - FL %s" % general.getVersion())
        print("Claude Bridge online. Watching %s" % INBOX)
        self.write_status("online")
        ui.setHintMsg("Claude Bridge connected")

    def OnDeInit(self):
        self.write_status("offline")
        log("Claude Bridge offline")

    def OnIdle(self):
        now = time.time()
        if now - self.last_poll < POLL_INTERVAL:
            return
        self.last_poll = now
        self.poll()

    # ---------- command pump ----------

    def poll(self):
        try:
            names = sorted(os.listdir(INBOX))
        except Exception:
            return
        for name in names:
            if not name.endswith(".json") or name in self.seen:
                continue
            path = os.path.join(INBOX, name)
            try:
                # Ignore commands nobody is waiting for any more (clients give up
                # after a few seconds); replaying a stale backlog starves new calls.
                if time.time() - os.stat(path).st_mtime > 30:
                    self.mark_seen(name)
                    continue
            except Exception:
                continue
            try:
                with open(path, "r") as f:
                    cmd = json.load(f)
            except Exception:
                # Probably caught mid-write by the client; retry on the next tick.
                continue
            self.mark_seen(name)
            self.handle(cmd)

    def mark_seen(self, name):
        """FL cannot delete files, so consumed commands are tracked in memory.
        The client deletes the actual files once it has its response."""
        self.seen.add(name)
        if len(self.seen) > 4000:
            for old in list(self.seen)[:2000]:
                self.seen.discard(old)

    def handle(self, cmd):
        cid = str(cmd.get("id", int(time.time() * 1000)))
        try:
            result = self.execute(cmd)
            self.respond(cid, True, result, None)
        except Exception as e:
            tb = traceback.format_exc()
            log("error on %s: %s" % (cid, tb))
            self.respond(cid, False, None, "%s: %s" % (type(e).__name__, e))

    def respond(self, cid, ok, result, error):
        # No tmp+rename: FL's sandbox blocks os.replace. The client tolerates a
        # partially-written file by retrying the JSON parse until it succeeds.
        payload = {"id": cid, "ok": ok, "result": jsonable(result), "error": error}
        try:
            with open(os.path.join(OUTBOX, cid + ".json"), "w") as f:
                json.dump(payload, f)
        except Exception as e:
            log("respond failed: %s" % e)

    # ---------- operations ----------

    def execute(self, cmd):
        op = cmd.get("op", "call")

        if op == "ping":
            return {"pong": True, "fl": general.getVersion()}

        if op == "call":
            return self.do_call(cmd.get("module"), cmd.get("fn"),
                                cmd.get("args", []))

        if op == "batch":
            out = []
            for sub in cmd.get("cmds", []):
                try:
                    out.append({"ok": True, "result": jsonable(self.execute(sub))})
                except Exception as e:
                    out.append({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})
            return out

        if op == "dir":
            # Discovery: list the callables a whitelisted module actually exposes
            # in THIS FL build, rather than guessing from documentation.
            name = cmd.get("module")
            if name not in MODULES:
                raise ValueError("module '%s' not exposed" % name)
            mod = MODULES[name]
            return sorted(a for a in dir(mod)
                          if not a.startswith("_") and callable(getattr(mod, a, None)))

        if op == "snapshot":
            return self.snapshot(cmd.get("depth", "full"))

        if op == "undo_if":
            # Atomic "step back one undo level, but only if nothing new has been
            # added since": used by the coach to hide its read-only script runs.
            if general.getUndoHistoryLast() == 0 and \
                    general.getUndoHistoryCount() in cmd.get("counts", []):
                general.undoUp()
                return True
            return False

        if op == "hint":
            ui.setHintMsg(str(cmd.get("text", "")))
            return True

        raise ValueError("unknown op '%s'" % op)

    def do_call(self, mod_name, fn_name, args):
        if mod_name not in MODULES:
            raise ValueError("module '%s' not exposed" % mod_name)
        if not isinstance(fn_name, str) or fn_name.startswith("_"):
            raise ValueError("bad function name")
        mod = MODULES[mod_name]
        fn = getattr(mod, fn_name, None)
        if fn is None:
            raise AttributeError("%s.%s does not exist in this FL build"
                                 % (mod_name, fn_name))
        if not callable(fn):
            return fn
        return fn(*args)

    # ---------- project snapshot ----------

    def snapshot(self, depth="full"):
        snap = {
            "fl_version": general.getVersion(),
            "time": time.time(),
        }

        snap["transport"] = self.try_all({
            "playing":   (transport, "isPlaying",  []),
            "recording": (transport, "isRecording", []),
            "song_pos":  (transport, "getSongPos", []),
            "tempo":     (mixer,     "getCurrentTempo", []),
            "loop_mode": (transport, "getLoopMode", []),
        })

        # Channel rack
        chans = []
        try:
            n = channels.channelCount()
            for i in range(n):
                chans.append(self.try_all({
                    "index":  (None, i, None),
                    "name":   (channels, "getChannelName",   [i]),
                    "volume": (channels, "getChannelVolume", [i]),
                    "pan":    (channels, "getChannelPan",    [i]),
                    "muted":  (channels, "isChannelMuted",   [i]),
                    "solo":   (channels, "isChannelSolo",    [i]),
                    "color":  (channels, "getChannelColor",  [i]),
                    "target_mixer": (channels, "getTargetFxTrack", [i]),
                }))
        except Exception as e:
            snap["channels_error"] = str(e)
        snap["channels"] = chans

        # Mixer - only tracks that are named or non-default
        tracks = []
        try:
            n = mixer.trackCount()
            for i in range(n):
                t = self.try_all({
                    "index":  (None, i, None),
                    "name":   (mixer, "getTrackName",   [i]),
                    "volume": (mixer, "getTrackVolume", [i]),
                    "pan":    (mixer, "getTrackPan",    [i]),
                    "muted":  (mixer, "isTrackMuted",   [i]),
                })
                if depth == "full" or t.get("name"):
                    tracks.append(t)
        except Exception as e:
            snap["mixer_error"] = str(e)
        snap["mixer"] = tracks

        # Patterns
        pats = []
        try:
            n = patterns.patternCount()
            for i in range(1, n + 1):
                pats.append(self.try_all({
                    "index": (None, i, None),
                    "name":  (patterns, "getPatternName",  [i]),
                    "color": (patterns, "getPatternColor", [i]),
                }))
        except Exception as e:
            snap["patterns_error"] = str(e)
        snap["patterns"] = pats
        try:
            snap["active_pattern"] = patterns.patternNumber()
        except Exception:
            pass

        # Playlist tracks
        pl = []
        try:
            n = playlist.trackCount()
            for i in range(1, n + 1):
                name = playlist.getTrackName(i)
                if depth == "full" or name != ("Track %d" % i):
                    pl.append({"index": i, "name": name})
        except Exception as e:
            snap["playlist_error"] = str(e)
        snap["playlist"] = pl

        return snap

    def try_all(self, spec):
        """spec: key -> (module, fn_or_literal, args). module None = literal."""
        out = {}
        for key, (mod, fn, args) in spec.items():
            if mod is None:
                out[key] = fn
                continue
            try:
                f = getattr(mod, fn, None)
                out[key] = jsonable(f(*args)) if callable(f) else None
            except Exception:
                out[key] = None
        return out

    # ---------- status heartbeat ----------

    def write_status(self, state):
        try:
            with open(STATUS, "w") as f:
                json.dump({
                    "state": state,
                    "fl_version": general.getVersion(),
                    "updated": time.time(),
                }, f)
        except Exception:
            pass

    # ---------- MIDI passthrough ----------

    def OnMidiMsg(self, event):
        event.handled = False


bridge = Bridge()


def OnInit():
    bridge.OnInit()

def OnDeInit():
    bridge.OnDeInit()

def OnIdle():
    bridge.OnIdle()

def OnMidiMsg(event):
    bridge.OnMidiMsg(event)
