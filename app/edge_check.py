# edge_check.py - is there coloured fringe (green / magenta) left on the outline?
# Build time only (needs numpy, scipy, Pillow).
#
#   python edge_check.py actions/sitting          (a clip made by clip_build.py)
#   python edge_check.py avatar_vt                (a rig made by rig_build.py)
#
# Every frame is laid over a dark (#282828) and a light (#F3F3F3) background.
# On the outline (visible pixels within RIM px of transparency) a pixel counts
# as fringe when, on that background, its colour is clearly green or magenta
# (the colours a keyed background and video compression leave behind) AND the
# character has no such colour of its own inside, within NEAR px (so a
# green-haired character's real hair or a pink scarf's edge is not counted).
# Prints the count per background and in total; PASS when the total is at most
# the limit (default: 2 per frame).  clip_build.py runs this after every build.
import json
import os
import struct
import sys
import zlib

import numpy as np
from scipy import ndimage as ndi

DARK = (0x28, 0x28, 0x28)
LIGHT = (0xF3, 0xF3, 0xF3)
RIM = 3          # outline band width (px)
NEAR = 8         # an inside colour this close (px) counts as the character's own
MIN_SAT = 0.30   # clearly coloured, not greyish
MIN_VAL = 0.12
PER_FRAME_LIMIT = 2.0


def hue_family(rgb):
    """-> int array: 0 none, 1 green, 2 magenta (HSV hue of rgb float 0..255, ... x 3)."""
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    mx = np.max(rgb, -1)
    mn = np.min(rgb, -1)
    c = mx - mn
    sat = np.where(mx > 0, c / np.maximum(mx, 1e-3), 0)
    val = mx / 255.0
    h = np.zeros(r.shape, np.float32)
    nz = c > 1e-3
    rr = nz & (mx == r)
    gg = nz & (mx == g) & ~rr
    bb = nz & ~rr & ~gg
    h[rr] = (60 * ((g - b)[rr] / c[rr])) % 360
    h[gg] = 60 * ((b - r)[gg] / c[gg]) + 120
    h[bb] = 60 * ((r - g)[bb] / c[bb]) + 240
    coloured = (sat >= MIN_SAT) & (val >= MIN_VAL)
    fam = np.zeros(r.shape, np.int8)
    fam[coloured & (h >= 75) & (h <= 165)] = 1
    fam[coloured & (h >= 270) & (h <= 335)] = 2
    return fam


def check_frame(prem):
    """prem: H x W x 4 uint8 premultiplied RGBA -> (fringe on dark, fringe on light, outline px)."""
    f = prem.astype(np.float32)
    a = f[..., 3] / 255.0
    vis = a > 0.02
    if not vis.any():
        return 0, 0, 0
    dist = ndi.distance_transform_edt(vis)
    rim = vis & (dist <= RIM)
    # the character's own colours: green / magenta that it has inside (past the
    # outline band) within NEAR px - a pink scarf, green hair - are not fringe
    inside = dist > RIM
    straight = np.clip(f[..., :3] / np.maximum(a[..., None], 1e-3), 0, 255)
    fam_in = np.where(inside, hue_family(straight), 0)
    own = {k: ndi.binary_dilation(fam_in == k, iterations=NEAR) for k in (1, 2) if (fam_in == k).any()}
    out = []
    for bg in (DARK, LIGHT):
        comp = f[..., :3] + np.array(bg, np.float32) * (1 - a[..., None])
        fam = hue_family(comp)
        bad = rim & (fam > 0)
        for k, m in own.items():
            bad &= ~((fam == k) & m)
        out.append(int(bad.sum()))
    return out[0], out[1], int(rim.sum())


def check_frames(frames, limit=None):
    """frames: list of premultiplied RGBA arrays -> dict with totals and pass/fail."""
    dark = light = rim = 0
    worst = (0, -1)
    for i, fr in enumerate(frames):
        d, l, r = check_frame(fr)
        dark += d
        light += l
        rim += r
        if d + l > worst[0]:
            worst = (d + l, i)
    lim = PER_FRAME_LIMIT * len(frames) if limit is None else limit
    total = dark + light
    return {"frames": len(frames), "dark": dark, "light": light, "total": total, "outline_px": rim,
            "limit": lim, "ok": total <= lim, "worst_frame": worst[1], "worst": worst[0]}


def report(res, label=""):
    verdict = "PASS" if res["ok"] else "NG"
    return (f"{verdict} 縁チェック{(' ' + label) if label else ''}: 緑・マゼンタの縁 合計 {res['total']}"
            f"（暗背景 {res['dark']} / 明背景 {res['light']}、{res['frames']} コマ、上限 {res['limit']:.0f}）"
            + (f"、いちばん多いコマ {res['worst_frame']}（{res['worst']}）" if res['worst'] else ""))


def load_clip_frames(folder):
    m = json.load(open(os.path.join(folder, "action.json"), encoding="utf-8"))
    P = m["tex"]
    data = open(os.path.join(folder, "frames.bin"), "rb").read()
    out, i = [], 0
    while i < len(data):
        (n,) = struct.unpack_from("<I", data, i)
        out.append(np.frombuffer(zlib.decompress(data[i + 4:i + 4 + n]), np.uint8).reshape(P, P, 4))
        i += 4 + n
    if len(out) != m["frames"]:
        raise SystemExit(f"frames.bin のコマ数が合いません（{len(out)} / action.json {m['frames']}）。転送で壊れた可能性")
    return out


def load_rig_texture(folder):
    rig = json.load(open(os.path.join(folder, "rig.json"), encoding="utf-8"))
    T = rig["tex"]
    raw = zlib.decompress(open(os.path.join(folder, "texture.rgba.z"), "rb").read())
    return [np.frombuffer(raw, np.uint8).reshape(T, T, 4)]


def main():
    if len(sys.argv) < 2:
        raise SystemExit(__doc__ if __doc__ else "python edge_check.py <actions/name | avatar_vt>")
    folder = sys.argv[1]
    if os.path.exists(os.path.join(folder, "action.json")):
        frames = load_clip_frames(folder)
    elif os.path.exists(os.path.join(folder, "rig.json")):
        frames = load_rig_texture(folder)
    else:
        raise SystemExit("action.json も rig.json もありません: " + folder)
    res = check_frames(frames)
    print(report(res, os.path.basename(os.path.normpath(folder))))
    print(json.dumps(res, ensure_ascii=False))
    sys.exit(0 if res["ok"] else 1)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    main()
