# build_assets.py - turn the Muse's own drawings into display-ready frames.
# Python standard library only.
#
#   python build_assets.py            (reads my_avatar/, writes avatar/)
#   python build_assets.py --src DIR --height 320
#
# Input (my_avatar/, all PNGs the same canvas size, see FOR_MUSE.md):
#   idle.png (required), blink.png, talk.png, blink_talk.png, lookL.png, lookR.png
#   pose_<state>.png (+ pose_<state>_<face>.png)   state: working/thinking/sleepy/celebrate
#   emotion_<name>.png (+ emotion_<name>_<face>.png)
# Background may be real transparency or one flat colour (e.g. magenta);
# a flat colour is keyed out and its blended edge pixels are un-mixed so no
# coloured halo remains.
#
# Output (avatar/): premultiplied BGRA frames (*.bgra.z), manifest.json,
# and check/ (preview sheets on light and dark backgrounds, difference maps,
# report.txt) for the Muse to look at before calling it done.
import argparse
import json
import math
import os
import sys
import zlib

BASE = os.path.dirname(os.path.abspath(__file__))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles may not be UTF-8
except Exception:
    pass
sys.path.insert(0, BASE)
from pngio import read_png, write_png  # noqa: E402

FACES = ("idle", "blink", "talk", "blink_talk", "lookL", "lookR")
STATES = ("working", "thinking", "sleepy", "celebrate")
ANGLES = (-2, -1, 0, 1, 2, 3, 4, 5)  # degrees; + leans right (thinking), - leans left
FORMAT = 1


def log(*a):
    print(*a, flush=True)


# ---------------------------------------------------------------- loading
def scan_sources(src):
    """{group: {face: path}} from the file names in src."""
    groups = {}
    for name in sorted(os.listdir(src)):
        if not name.lower().endswith(".png"):
            continue
        stem = name[:-4]
        if stem in FACES:
            groups.setdefault("base", {})[stem] = os.path.join(src, name)
            continue
        for prefix in ("pose_", "emotion_"):
            if stem.startswith(prefix):
                rest = stem[len(prefix):]
                face = "idle"
                for f in sorted(FACES, key=len, reverse=True):
                    if rest.endswith("_" + f):
                        rest, face = rest[:-len(f) - 1], f
                        break
                if prefix == "pose_" and rest not in STATES:
                    log(f"  ! {name}: 状態名 '{rest}' は使われない（{', '.join(STATES)} のどれか）")
                    break
                groups.setdefault(prefix + rest, {})[face] = os.path.join(src, name)
                break
    return groups


def key_background(w, h, px):
    """Make a flat background colour transparent, un-mixing the edge pixels.

    Images that already carry transparency are returned untouched.
    """
    if any(px[i] < 255 for i in range(3, len(px), 4)):
        return px, None
    corners = [px[(y * w + x) * 4:(y * w + x) * 4 + 3] for x, y in
               ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))]
    k = corners[0]
    if any(max(abs(a - b) for a, b in zip(c, k)) > 12 for c in corners):
        raise SystemExit("背景が透過でも一色でもありません。背景を透過にするか、一色で塗ってください。")
    kr, kg, kb = k
    keyed = bytearray(w * h)
    for i in range(w * h):
        r, g, b = px[i * 4], px[i * 4 + 1], px[i * 4 + 2]
        if abs(r - kr) + abs(g - kg) + abs(b - kb) < 60:
            keyed[i] = 1
    # edge band: within 2 px of the keyed area
    band = bytearray(w * h)
    for y in range(h):
        row = y * w
        for x in range(w):
            if keyed[row + x]:
                continue
            for dy in (-2, -1, 0, 1, 2):
                yy = y + dy
                if 0 <= yy < h:
                    r2 = yy * w
                    if any(0 <= x + dx < w and keyed[r2 + x + dx] for dx in (-2, -1, 0, 1, 2)):
                        band[row + x] = 1
                        break
    out = bytearray(px)
    for i in range(w * h):
        o = i * 4
        if keyed[i]:
            out[o:o + 4] = b"\0\0\0\0"
        elif band[i]:
            # colour-to-alpha against the key colour (smallest alpha that
            # explains the pixel as foreground mixed with the key)
            a = 0.0
            for c, kc in ((px[o], kr), (px[o + 1], kg), (px[o + 2], kb)):
                if c > kc:
                    a = max(a, (c - kc) / (255 - kc) if kc < 255 else 0)
                elif c < kc:
                    a = max(a, (kc - c) / kc if kc > 0 else 0)
            a = min(1.0, a)
            if a < 0.02:
                out[o:o + 4] = b"\0\0\0\0"
                continue
            for j, kc in ((0, kr), (1, kg), (2, kb)):
                v = (px[o + j] - (1 - a) * kc) / a
                out[o + j] = 0 if v < 0 else 255 if v > 255 else int(v + 0.5)
            out[o + 3] = int(a * 255 + 0.5)
    return out, k


def premultiply(px):
    out = bytearray(px)
    for o in range(0, len(px), 4):
        a = px[o + 3]
        if a < 255:
            out[o] = px[o] * a // 255
            out[o + 1] = px[o + 1] * a // 255
            out[o + 2] = px[o + 2] * a // 255
    return out


def unpremultiply(px):
    out = bytearray(px)
    for o in range(0, len(px), 4):
        a = px[o + 3]
        if 0 < a < 255:
            for j in range(3):
                out[o + j] = min(255, px[o + j] * 255 // a)
    return out


def alpha_bbox(w, h, px):
    x0, y0, x1, y1 = w, h, -1, -1
    for y in range(h):
        row = px[y * w * 4 + 3:(y + 1) * w * 4:4]
        if any(row):
            y0 = min(y0, y); y1 = y
            xs = [i for i, a in enumerate(row) if a]
            x0 = min(x0, xs[0]); x1 = max(x1, xs[-1])
    return (x0, y0, x1 + 1, y1 + 1) if x1 >= 0 else None


# ---------------------------------------------------------------- resampling
def _weights(src_n, dst_n, scale, offset):
    """Area-coverage weights: dst pixel i covers src [offset + i/scale, offset + (i+1)/scale)."""
    ws = []
    for i in range(dst_n):
        a = offset + i / scale
        b = offset + (i + 1) / scale
        taps = []
        s = int(math.floor(a))
        while s < b:
            lo, hi = max(a, s), min(b, s + 1)
            if hi > lo and 0 <= s < src_n:
                taps.append((s, (hi - lo) * scale))
            s += 1
        ws.append(taps)
    return ws


def resize_premul(w, h, px, crop, scale, out_w, out_h, pad):
    """Area-average downscale of the crop box into an out_w x out_h canvas
    (premultiplied RGBA), with `pad` px of empty margin on every side."""
    cx0, cy0, cx1, cy1 = crop
    inner_w, inner_h = out_w - 2 * pad, out_h - 2 * pad
    wx = _weights(w, inner_w, scale, cx0)
    wy = _weights(h, inner_h, scale, cy0)
    # horizontal pass over the rows we need
    rows_needed = sorted({s for taps in wy for s, _ in taps})
    tmp = {}
    for y in rows_needed:
        base = y * w * 4
        line = [0.0] * (inner_w * 4)
        for i, taps in enumerate(wx):
            r = g = b = a = 0.0
            for s, wt in taps:
                o = base + s * 4
                r += px[o] * wt; g += px[o + 1] * wt; b += px[o + 2] * wt; a += px[o + 3] * wt
            line[i * 4:i * 4 + 4] = (r, g, b, a)
        tmp[y] = line
    out = bytearray(out_w * out_h * 4)
    for j, taps in enumerate(wy):
        acc = [0.0] * (inner_w * 4)
        for s, wt in taps:
            src = tmp[s]
            for k in range(inner_w * 4):
                acc[k] += src[k] * wt
        o = ((j + pad) * out_w + pad) * 4
        out[o:o + inner_w * 4] = bytes(min(255, int(v + 0.5)) for v in acc)
    return out


def rotate_premul(w, h, px, deg, pivot):
    """Bilinear rotation (premultiplied RGBA) about pivot, same canvas."""
    if deg == 0:
        return bytearray(px)
    t = math.radians(deg)
    c, s = math.cos(t), math.sin(t)
    px_, py_ = pivot
    out = bytearray(w * h * 4)
    for y in range(h):
        dy = y + 0.5 - py_
        # inverse map: src = R(-t) * (dst - pivot) + pivot
        sx = c * (0.5 - px_) + s * dy + px_ - 0.5
        sy = -s * (0.5 - px_) + c * dy + py_ - 0.5
        o = y * w * 4
        for x in range(w):
            if -1 < sx < w and -1 < sy < h:
                x0 = int(math.floor(sx)); y0 = int(math.floor(sy))
                fx = sx - x0; fy = sy - y0
                acc = [0.0, 0.0, 0.0, 0.0]
                for xx, yy, wt in ((x0, y0, (1 - fx) * (1 - fy)), (x0 + 1, y0, fx * (1 - fy)),
                                   (x0, y0 + 1, (1 - fx) * fy), (x0 + 1, y0 + 1, fx * fy)):
                    if wt and 0 <= xx < w and 0 <= yy < h:
                        q = (yy * w + xx) * 4
                        a = px[q + 3]
                        if a:
                            acc[0] += px[q] * wt; acc[1] += px[q + 1] * wt
                            acc[2] += px[q + 2] * wt; acc[3] += a * wt
                if acc[3] > 0.0:
                    out[o:o + 4] = bytes(min(255, int(v + 0.5)) for v in acc)
            o += 4
            sx += c
            sy -= s
    return out


def to_bgra(px):
    out = bytearray(px)
    out[0::4] = px[2::4]
    out[2::4] = px[0::4]
    return bytes(out)


# ---------------------------------------------------------------- checks
def diff_stats(w, h, a, b):
    """Pixels that differ between two straight-RGBA frames: (count, bbox)."""
    n = 0
    x0, y0, x1, y1 = w, h, -1, -1
    for i in range(w * h):
        o = i * 4
        if (abs(a[o + 3] - b[o + 3]) > 40 or
                (a[o + 3] > 128 and b[o + 3] > 128 and
                 abs(a[o] - b[o]) + abs(a[o + 1] - b[o + 1]) + abs(a[o + 2] - b[o + 2]) > 72)):
            n += 1
            x, y = i % w, i // w
            x0 = min(x0, x); x1 = max(x1, x); y0 = min(y0, y); y1 = max(y1, y)
    return n, ((x0, y0, x1 + 1, y1 + 1) if n else None)


def over(bg, w, h, prem):
    out = bytearray(w * h * 4)
    for i in range(w * h):
        o = i * 4
        a = prem[o + 3]
        for j in range(3):
            out[o + j] = min(255, prem[o + j] + bg[j] * (255 - a) // 255)
        out[o + 3] = 255
    return out


def sheet(frames, w, h, bg):
    cols = len(frames)
    out = bytearray(cols * w * h * 4)
    for k, prem in enumerate(frames):
        img = over(bg, w, h, prem)
        for y in range(h):
            d = (y * cols * w + k * w) * 4
            out[d:d + w * 4] = img[y * w * 4:(y + 1) * w * 4]
    return cols * w, h, out


# ---------------------------------------------------------------- main
def default_height():
    h = 300
    if sys.platform == "win32":
        try:
            import ctypes
            dpi = ctypes.windll.user32.GetDpiForSystem()
            h = int(h * dpi / 96)
        except Exception:
            pass
    return h


def build(src, out, height, angles=ANGLES):
    groups = scan_sources(src)
    if "base" not in groups or "idle" not in groups["base"]:
        raise SystemExit(f"{src} に idle.png がありません（必須）。FOR_MUSE.md を読んで素材を置いてください。")
    log(f"素材: {', '.join(f'{g}({len(f)}枚)' for g, f in groups.items())}")
    loaded = {}
    size = None
    for g, faces in groups.items():
        for face, path in faces.items():
            w, h, px = read_png(path)
            if size is None:
                size = (w, h)
            elif (w, h) != size:
                raise SystemExit(f"{os.path.basename(path)} の大きさ {w}x{h} が idle と違う {size[0]}x{size[1]}。全部同じキャンバスにしてください。")
            px, key = key_background(w, h, px)
            loaded[(g, face)] = px
            log(f"  読んだ: {os.path.basename(path)}" + (f"（背景色 {tuple(key)} を抜いた）" if key else ""))
    w, h = size
    # union of everything drawn, so every frame shares one placement
    boxes = [alpha_bbox(w, h, px) for px in loaded.values()]
    boxes = [b for b in boxes if b]
    bx0 = min(b[0] for b in boxes); by0 = min(b[1] for b in boxes)
    bx1 = max(b[2] for b in boxes); by1 = max(b[3] for b in boxes)
    scale = min(1.0, height / (by1 - by0))
    inner_w = max(1, round((bx1 - bx0) * scale))
    inner_h = max(1, round((by1 - by0) * scale))
    maxdeg = max(abs(a) for a in angles)
    pad = int(math.ceil(math.sin(math.radians(maxdeg)) * max(inner_w, inner_h))) + 3
    out_w, out_h = inner_w + 2 * pad, inner_h + 2 * pad
    pivot = (pad + inner_w / 2.0, pad + inner_h)  # feet: the body leans from the ground
    log(f"表示サイズ {out_w}x{out_h}（キャラ {inner_w}x{inner_h}、縮小率 {scale:.3f}）")

    os.makedirs(os.path.join(out, "check"), exist_ok=True)
    for n in os.listdir(out):
        if n.endswith(".bgra.z"):
            os.remove(os.path.join(out, n))
    manifest = {"format": FORMAT, "width": out_w, "height": out_h, "angles": list(angles),
                "pivot": pivot, "groups": {}}
    report = []
    previews = {}
    for (g, face), px in sorted(loaded.items()):
        prem = resize_premul(w, h, premultiply(px), (bx0, by0, bx1, by1), scale, out_w, out_h, pad)
        previews[(g, face)] = prem
        tilts = angles if g == "base" else (0,)
        for deg in tilts:
            frame = rotate_premul(out_w, out_h, prem, deg, pivot)
            with open(os.path.join(out, f"{g}.{face}.{deg}.bgra.z"), "wb") as f:
                f.write(zlib.compress(to_bgra(frame), 6))
        manifest["groups"].setdefault(g, {"faces": [], "angles": list(tilts)})["faces"].append(face)
        log(f"  作った: {g}/{face}（傾き {len(tilts)} 段）")

    # checks: a face variant must only differ around the eyes/mouth
    warn = 0
    ref_n = sum(1 for i in range(3, len(previews[("base", "idle")]), 4) if previews[("base", "idle")][i] > 128)
    for (g, face), prem in sorted(previews.items()):
        if face == "idle" or (g, "idle") not in previews:
            continue
        a = unpremultiply(previews[(g, "idle")])
        b = unpremultiply(prem)
        n, box = diff_stats(out_w, out_h, a, b)
        share = n / max(1, ref_n)
        boxshare = 0.0
        if box:
            boxshare = (box[2] - box[0]) * (box[3] - box[1]) / float(inner_w * inner_h)
        bad = share > 0.10 or boxshare > 0.45
        warn += bad
        report.append(f"{'要確認' if bad else 'OK'}  {g}/{face}: idle と違う画素 {share:.1%}、違う範囲 {box}（キャラの {boxshare:.0%}）")
        # difference map: the face variant with changed pixels marked red
        img = over((255, 255, 255), out_w, out_h, prem)
        for i in range(out_w * out_h):
            o = i * 4
            if (abs(a[o + 3] - b[o + 3]) > 40 or
                    (a[o + 3] > 128 and b[o + 3] > 128 and
                     abs(a[o] - b[o]) + abs(a[o + 1] - b[o + 1]) + abs(a[o + 2] - b[o + 2]) > 72)):
                img[o:o + 3] = b"\xff\x20\x20"
        write_png(os.path.join(out, "check", f"diff_{g}_{face}.png"), out_w, out_h, img)
    order = sorted(previews)
    for name, bg in (("sheet_light.png", (238, 238, 232)), ("sheet_dark.png", (24, 26, 30))):
        sw, sh, img = sheet([previews[k] for k in order], out_w, out_h, bg)
        write_png(os.path.join(out, "check", name), sw, sh, img)
    report.insert(0, "並び（sheet の左から）: " + " / ".join(f"{g}:{f}" for g, f in order))
    with open(os.path.join(out, "check", "report.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(report) + "\n")
    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    log("\n".join(report))
    log(f"完了: {out}（要確認 {warn} 件。check/ の画像を必ず見ること）")
    return warn


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=os.path.join(BASE, "my_avatar"))
    ap.add_argument("--out", default=os.path.join(BASE, "avatar"))
    ap.add_argument("--height", type=int, default=0, help="キャラの表示の高さ(px)。省略時は画面の拡大率から決める")
    args = ap.parse_args()
    build(args.src, args.out, args.height or default_height())


if __name__ == "__main__":
    main()
