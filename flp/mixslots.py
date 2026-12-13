"""mixslots - put stock FL plugins into mixer slots of a .flp by copying them from saved projects.

FL stores a filled mixer slot as a block of events [201 plugin name, 212 wrapper,
155, 128 colour, 41, 213 state, ...] placed right before the slot's `98 <slot>` event
inside the insert ([149] 42 [204] 236 ... 98:0 .. 98:9 ... 147). Copying a block from a
real FL 2026 save gives the exact plugin with that save's settings; parameters are then
set live through the bridge (flmix.py set).
"""
import glob, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from flpgen import parse, serialize, text, u, bgr

DONOR_GLOBS = [os.path.expanduser("~/Documents/Image-Line/FL Studio/Projects/*/*.flp"),
               os.path.expanduser("~/Documents/Image-Line/FL Studio/Projects/*/Backup/*.flp")]


def insert_ranges(ev):
    """[(start, end)] event index range per mixer insert (0 = master)."""
    first = next(i for i, (e, _) in enumerate(ev) if e == 236) - 1          # master's 42
    out, s = [], first
    for i in range(first, len(ev)):
        if ev[i][0] == 147:
            out.append((s, i + 1)); s = i + 1
    return out


def slot_blocks(ev):
    """{plugin name: [events]} for every filled mixer slot in a project."""
    found = {}
    for s, e in insert_ranges(ev):
        i = s
        while i < e:
            if ev[i][0] == 201:
                j = i
                while j < e and ev[j][0] != 98:
                    j += 1
                name = ev[i][1].decode("utf-16-le", "replace").rstrip("\0")
                if name and name not in found:
                    found[name] = [list(x) for x in ev[i:j]]
                i = j
            i += 1
    return found


def donors(wanted):
    got = {}
    files = sorted(set(f for g in DONOR_GLOBS for f in glob.glob(g)), key=os.path.getmtime, reverse=True)
    for f in files:
        try:
            _, ev = parse(open(f, "rb").read())
        except Exception:
            continue
        for name, blk in slot_blocks(ev).items():
            if name in wanted and name not in got:
                got[name] = blk
        if all(w in got for w in wanted):
            break
    return got


def apply(src, out, chains, names=None):
    """chains: {insert: [(slot, plugin name), ...]}; names: {insert: (name, '#RRGGBB')}"""
    header, ev = parse(open(src, "rb").read())
    want = sorted({p for ch in chains.values() for _, p in ch})
    blocks = donors(want)
    missing = [w for w in want if w not in blocks]
    if missing:
        raise SystemExit("no saved project contains: %s" % ", ".join(missing))
    # work from the last insert backwards so indices stay valid
    ranges = insert_ranges(ev)
    for ins in sorted(set(chains) | set(names or {}), reverse=True):
        s, e = ranges[ins]
        seg = ev[s:e]
        # refuse to overwrite an occupied slot
        occupied, pending = set(), False
        for eid, d in seg:
            if eid == 201:
                pending = True
            elif eid == 98:
                if pending:
                    occupied.add(int.from_bytes(d, "little"))
                pending = False
        new = []
        for eid, d in seg:
            if eid == 98:
                slot = int.from_bytes(d, "little")
                for sl, plug in chains.get(ins, []):
                    if sl == slot:
                        if slot in occupied:
                            raise SystemExit("insert %d slot %d already holds a plugin" % (ins, slot))
                        for x in blocks[plug]:
                            x = list(x)
                            if x[0] == 212:
                                # wrapper: +0 insert index, +4 slot index, +16 flags (bit0 = editor open)
                                w = bytearray(x[1])
                                w[0:4] = u(ins, 4); w[4:8] = u(slot, 4)
                                w[16] &= 0xFE
                                x[1] = bytes(w)
                            new.append(x)
            new.append([eid, d])
        if names and ins in names:
            nm, col = names[ins]
            # drop existing name/colour, then write [149] 42 [204]
            new = [x for x in new if x[0] not in (149, 204)]
            k = next(i for i, x in enumerate(new) if x[0] == 42)
            new[k:k + 1] = [[149, u(0xFF000000 | bgr(col), 4)], new[k], [204, text(nm)]]
        ev[s:e] = new
    data = serialize(header, ev)
    parse(data)
    with open(out, "wb") as f:
        f.write(data)
    return out
