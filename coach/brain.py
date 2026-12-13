"""The coach's reasoning: a headless `claude` CLI call (uses the Claude login
already on this Mac - no API key). Streams text back and extracts actions."""
import json
import os
import re
import shutil
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = os.path.join(HERE, ".brain")          # empty cwd: no project files leak in
SHOT = os.path.join(WORK, "screen.jpg")

SYSTEM = """You are FL Coach: a beat-making teacher and corrector sitting next to a producer \
who is working in FL Studio 2026 on a Mac right now. You see their live session as data \
(tempo, key, the notes in the open piano roll, the step sequencer, and a list of problems \
a rules engine already spotted), sent with every message.

How to teach:
- Be direct and specific to THEIR session: name the actual notes, steps, bars and channels.
- Short: under 120 words unless they ask for a full review or a walkthrough. They are \
mid-session, glancing over from FL. Answer the question first, then one next step.
- The SESSION includes genre_guide: the house reference for that genre (tempo, where the \
snare goes, hat pattern, step templates). Base genre advice and any steps you write on it.
- Always give the reason in one clause, so they learn the rule, not just the fix.
- Say what is good when it is good. Do not invent problems. If the data does not show \
something (sound choice, mixing, plugin settings), say you cannot see it rather than guess \
- unless a screenshot is attached, then use it.
- Respect their idea. When fixing, change the minimum: keep their rhythm, contour, note \
lengths and velocities unless that is the thing that is wrong.
- FL names MIDI note 60 "C5". Use FL names. Steps are numbered 1-16 per bar in FL's UI.
- Plain text only, no markdown headers or tables. Hyphen lists are fine.

You can act on FL. To do so, end your reply with ONE fenced block:
```actions
[ {...}, {...} ]
```
Action objects:
  {"type":"tempo","bpm":140}
  {"type":"key","key":"F# minor","lock":true}            set/lock the session key
  {"type":"genre","genre":"trap"}                        one of: GENRE_LIST
  {"type":"drums","genre":"drill","replace":false}       lay that genre's standard pattern on matching channels
  {"type":"steps","label":"...","channels":[{"role":"kick","pattern":"x.....x...x....."}]}
        role is kick|snare|clap|hat|openhat|perc|bass, or use "ch": channel index. 16 or 32 chars, x = hit.
  {"type":"generate","what":"melody"}                    melody | 808 | chords, in the session key
  {"type":"notes","label":"...","replace":false,"notes":[{"num":66,"t":0,"len":0.5,"vel":0.8,"slide":false}]}
        t and len in BEATS (4 per bar). Goes into the piano roll that is open.
  {"type":"edit","label":"...","edits":[{"i":3,"num":61,"t":1147,"set":{"num":62}}],"delete":[{"i":5,"num":70,"t":96}]}
        Change existing notes. Copy i, num and t EXACTLY from the session data (t in ticks); \
"set" may contain num, t (ticks), len (ticks), vel.
Add "run": true to an action ONLY when the producer explicitly asked you to do it \
("lay it down", "fix it", "set the tempo"). Otherwise leave it out and it appears as a \
button they can press. Never include an actions block when just explaining.
Everything you apply is one Cmd+Z away in FL, so act when asked instead of asking back."""


def cli_path():
    return shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")


def take_screenshot():
    os.makedirs(WORK, exist_ok=True)
    try:
        os.remove(SHOT)
    except OSError:
        pass
    subprocess.run(["screencapture", "-x", "-t", "jpg", SHOT], timeout=8)
    if not os.path.exists(SHOT):
        return None
    try:   # keep it small enough to read fast
        subprocess.run(["sips", "--resampleWidth", "1600", SHOT],
                       capture_output=True, timeout=8)
    except Exception:
        pass
    return SHOT


_ACT = re.compile(r"```actions\s*(.*?)```", re.S)


def split_actions(text):
    """-> (visible text, [actions])"""
    m = _ACT.search(text)
    if not m:
        # hide a block that is still being streamed
        cut = text.find("```actions")
        return (text[:cut].rstrip() if cut >= 0 else text), []
    try:
        acts = json.loads(m.group(1))
        if isinstance(acts, dict):
            acts = [acts]
    except ValueError:
        acts = []
    return (text[:m.start()] + text[m.end():]).strip(), [a for a in acts if isinstance(a, dict)]


def ask(prompt, genres, session_id=None, model="sonnet", screenshot=None, on_text=None):
    """Blocking. Calls on_text(full_text_so_far) as tokens arrive.
    Returns {"text", "session_id", "error"}."""
    os.makedirs(WORK, exist_ok=True)
    system = SYSTEM.replace("GENRE_LIST", ", ".join(genres))
    if screenshot:
        prompt += ("\n\nA screenshot of their screen right now is at %s - Read it "
                   "before answering." % screenshot)
    cmd = [cli_path(), "-p", prompt, "--model", model,
           "--output-format", "stream-json", "--verbose", "--include-partial-messages",
           "--setting-sources", "project", "--strict-mcp-config",
           "--tools", "Read" if screenshot else ""]
    if screenshot:
        cmd += ["--allowedTools", "Read"]
    if model != "opus":
        cmd += ["--effort", "low"]       # fast answers; pick "opus" for a deep review
    cmd += ["--system-prompt", system]
    if session_id:
        cmd += ["--resume", session_id]
    env = dict(os.environ)
    env.pop("ANTHROPIC_API_KEY", None)
    try:
        p = subprocess.Popen(cmd, cwd=WORK, env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, bufsize=1)
    except OSError as e:
        return {"text": "", "session_id": session_id, "error": "claude CLI not found: %s" % e}
    text, final, sid, err = "", None, session_id, None
    for line in p.stdout:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        t = ev.get("type")
        if t == "stream_event":
            e = ev.get("event", {})
            if e.get("type") == "content_block_delta" and e.get("delta", {}).get("type") == "text_delta":
                text += e["delta"].get("text", "")
                if on_text:
                    on_text(text)
            elif e.get("type") == "message_start" and text:
                text += "\n"            # a new turn after a tool call
        elif t == "result":
            sid = ev.get("session_id", sid)
            final = ev.get("result")
            if ev.get("is_error"):
                err = str(final or ev.get("subtype") or "error")
    p.wait()
    if final and not err:
        text = final if isinstance(final, str) else text
    if not text and not err:
        err = (p.stderr.read() or "no reply from claude").strip()[:400]
    return {"text": text, "session_id": sid, "error": err}
