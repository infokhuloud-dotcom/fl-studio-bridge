"""flpgen - write a new FL Studio 2026 project (.flp) with audio stems placed.

PyFLP cannot handle FL 2026 files, so this works at the event level, from two
templates captured from real FL 2026.1.3 saves:

  templates/base.flp            FL's default new project, untouched
  templates/audio_channel.json  the channel FL creates when a WAV is dropped on
                                the playlist (an "audio clip" channel)

FLP = "FLhd" header + "FLdt" chunk holding a flat list of events:
  id 0-63 -> 1 byte, 64-127 -> 2 bytes, 128-191 -> 4 bytes, 192-255 -> varint
  length + payload. Exception seen in FL 2026: id 172 carries 3 bytes.
Events used here (ids verified against real FL 2026 projects):
  156 tempo*1000 | 202 project data folder
  64 new channel, 203 channel name, 128 colour (0x00BBGGRR), 104 mixer insert,
  196 sample path | 233 playlist clips (88-byte records) | 238 track data
  (colour at +4), 239 track name (after the track's 238+43) | per mixer insert:
  [149 colour 0xFFBBGGRR] 42 [204 name] 236 ... 147
"""
import json, os, struct

HERE = os.path.dirname(os.path.abspath(__file__))
TPL = os.path.join(HERE, "templates")
FIXED3 = {172}


def parse(b):
    if b[:4] != b"FLhd":
        raise ValueError("not an FL Studio project")
    hl = struct.unpack_from("<I", b, 4)[0]
    header = b[8:8 + hl]
    p = 8 + hl
    if b[p:p + 4] != b"FLdt":
        raise ValueError("missing FLdt chunk")
    end = p + 8 + struct.unpack_from("<I", b, p + 4)[0]
    p += 8
    ev = []
    while p < end:
        e = b[p]; p += 1
        if e < 64: n = 1
        elif e < 128: n = 2
        elif e in FIXED3: n = 3
        elif e < 192: n = 4
        else:
            n = sh = 0
            while True:
                c = b[p]; p += 1
                n |= (c & 0x7F) << sh; sh += 7
                if not c & 0x80: break
        ev.append([e, b[p:p + n]]); p += n
    if p != end:
        raise ValueError("event stream overran the chunk")
    return header, ev


def serialize(header, ev):
    out = bytearray()
    for e, d in ev:
        out.append(e)
        if e >= 192:
            n = len(d)
            while True:
                c = n & 0x7F; n >>= 7
                out.append(c | (0x80 if n else 0))
                if not n: break
        out += d
    return b"FLhd" + struct.pack("<I", len(header)) + header + b"FLdt" + struct.pack("<I", len(out)) + bytes(out)


def u(v, n): return int(v).to_bytes(n, "little", signed=False)
def text(s): return (s + "\0").encode("utf-16-le")
def bgr(hexcol):
    h = hexcol.lstrip("#"); r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return r | (g << 8) | (b << 16)


# Field layout of one playlist record (FL 21+), from FL 2026 saves.
ITEM_TAIL = bytes.fromhex(
    "000000000000000000000000000000000000803f000000000000"
    "0000000000000000f03f00000000ffffffff0000000000000000")   # bytes 36..87


def clip_item(seq, channel, track, length, pos=0):
    it = struct.pack("<IHHIHH", pos, 20480, channel, length, 499 - track, 0)
    it += bytes.fromhex("7800400040648080")               # constant per FL
    it += struct.pack("<ff", -1.0, -1.0)                   # whole sample
    it += struct.pack("<I", seq) + ITEM_TAIL
    assert len(it) == 88
    return it


def build(stems, bpm, out_path, data_dir=None):
    """stems: list of dicts {name, path (absolute), color '#RRGGBB', seconds}.
    Stem i (0-based) -> channel i, playlist track i+1, mixer insert i+1."""
    header, ev = parse(open(os.path.join(TPL, "base.flp"), "rb").read())
    fmt, _nch, ppq = struct.unpack("<hHH", header[:6])
    donor = [[e, bytes.fromhex(h)] for e, h in json.load(open(os.path.join(TPL, "audio_channel.json")))]

    # 1. replace the default kit channels with one audio-clip channel per stem
    first = next(i for i, (e, _) in enumerate(ev) if e == 64)
    arr = next(i for i, (e, _) in enumerate(ev) if e == 99)
    chans = []
    for i, s in enumerate(stems):
        for e, d in donor:
            if e == 64: d = u(i, 2)
            elif e == 203: d = text(s["name"])
            elif e == 128: d = u(bgr(s["color"]), 4)
            elif e == 104: d = u(i + 1, 2)
            elif e == 196: d = text(s["path"])
            chans.append([e, d])
    ev = ev[:first] + chans + ev[arr:]

    # 2. globals: tempo, data folder
    for x in ev:
        if x[0] == 156: x[1] = u(round(bpm * 1000), 4)
        elif x[0] == 202 and data_dir: x[1] = text(data_dir.rstrip("/") + "/")

    # 3. playlist clips, one per stem on its own track, from bar 1
    items = b""
    for i, s in enumerate(stems):
        length = max(1, round(s["seconds"] * bpm / 60.0 * ppq))
        items += clip_item(i + 1, i, i, length)
    pl = next(i for i, (e, _) in enumerate(ev) if e == 233)
    ev[pl][1] = items

    # 4. playlist tracks: colour + name
    out, t = [], 0
    k = 0
    while k < len(ev):
        e, d = ev[k]
        out.append([e, d])
        if e == 238:
            iid = struct.unpack_from("<I", d, 0)[0]          # 1-based track id
            if 1 <= iid <= len(stems):
                s = stems[iid - 1]
                out[-1][1] = d[:4] + u(bgr(s["color"]), 4) + d[8:]
                if k + 1 < len(ev) and ev[k + 1][0] == 43:
                    out.append(ev[k + 1]); k += 1
                out.append([239, text(s["name"])])
        k += 1
    ev = out

    # 5. mixer inserts 1..N: colour + name ([149] 42 [204] 236 ... 147)
    mix = next(i for i, (e, _) in enumerate(ev) if e == 236) - 1   # master's 42
    out, ins = ev[:mix], 0
    for e, d in ev[mix:]:
        if e == 42 and 1 <= ins <= len(stems):
            s = stems[ins - 1]
            out += [[149, u(0xFF000000 | bgr(s["color"]), 4)], [42, d], [204, text(s["name"])]]
            continue
        out.append([e, d])
        if e == 147: ins += 1
    ev = out

    header = struct.pack("<hHH", fmt, len(stems), ppq) + header[6:]
    data = serialize(header, ev)
    parse(data)                                   # must read back cleanly
    tmp = out_path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, out_path)
    return out_path


def describe(path):
    """Short readback used for verification."""
    header, ev = parse(open(path, "rb").read())
    fmt, nch, ppq = struct.unpack("<hHH", header[:6])
    info = {"channels": nch, "ppq": ppq, "tempo": None, "chans": [], "clips": [], "tracks": {}, "inserts": []}
    cur = None
    for e, d in ev:
        if e == 156: info["tempo"] = int.from_bytes(d, "little") / 1000
        if e == 64: cur = {"i": int.from_bytes(d, "little")}; info["chans"].append(cur)
        if cur is not None and e == 203: cur["name"] = d.decode("utf-16-le").rstrip("\0")
        if cur is not None and e == 104: cur["insert"] = int.from_bytes(d, "little")
        if cur is not None and e == 196: cur["path"] = d.decode("utf-16-le").rstrip("\0")
        if e == 99: cur = None
        if e == 233:
            for k in range(0, len(d), 88):
                pos, _, idx, ln, tr = struct.unpack_from("<IHHIH", d, k)
                info["clips"].append({"pos": pos, "chan": idx, "len": ln, "track": 500 - tr})
        if e == 204: info["inserts"].append(d.decode("utf-16-le").rstrip("\0"))
    return info


if __name__ == "__main__":
    import sys
    b = open(sys.argv[1], "rb").read()
    h, ev = parse(b)
    assert serialize(h, ev) == b, "round-trip mismatch"
    print(json.dumps(describe(sys.argv[1]), indent=1))
