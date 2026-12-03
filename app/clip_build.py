# clip_build.py - turn a short video of the character into an action clip.
# Build time only (needs numpy, Pillow and ffmpeg).
#
#   python clip_build.py <video.mp4|webm|gif|png-folder> <name> [options]
#     --rig avatar_vt        the moving body this clip belongs to (for size)
#     --anchor feet|seat     what touches the ground/edge: the feet (default) or the seat (sitting)
#     --seat X,Y             for --anchor seat: the seat point in the first frame (video px)
#     --loop auto|none       find a seamless loop (default auto)
#     --fps 15               playback frame rate (default 15)
#     --stand-h first|<px>|<file>   how tall the character STANDS, in this video's px
#                            (= the avatar picture's height; sets the clip's size):
#                            first (default) = the first frame is the standing pose;
#                            a number = that many video px; a video / png = its first
#                            frame is the standing pose in the same framing (use this
#                            for sitting videos that start seated)
#
# The video should be the same character as the avatar picture, full body,
# still camera, one flat background colour, starting (and ideally ending)
# in the avatar picture's standing pose. See FOR_MUSE.md "動作の動画".
#
# Output: actions/<name>/ with frames.bin (zlib-compressed premultiplied RGBA
# frames, power-of-two canvas), action.json (incl. the size and sha256 of
# frames.bin, so a broken copy is noticed), and check/:
#   sheet_dark.png / sheet_light.png  the frames on #28 and #F3 backgrounds
#   edge.txt                          the edge check (green / magenta fringe)
#
# The edge treatment (keying.py: both despills, 6px band, soft rim recoloured,
# alpha < 0.06 cut) is the standard and only path. The old clip_build_clean.py
# is no longer needed.
import argparse
import glob
import json
import os
import struct
import subprocess
import tempfile
import zlib

import hashlib
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import keying  # noqa: E402
from edge_check import check_frames, report  # noqa: E402


def read_frames(src, fps):
    if os.path.isdir(src):
        files = sorted(glob.glob(os.path.join(src, "*.png")))
        return [np.array(Image.open(f).convert("RGBA")) for f in files]
    tmp = tempfile.mkdtemp(prefix="clip_")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-i", src, "-vf", f"fps={fps}", "-pix_fmt", "rgba",
                    os.path.join(tmp, "f_%04d.png")], check=True)
    files = sorted(glob.glob(os.path.join(tmp, "f_*.png")))
    out = [np.array(Image.open(f).convert("RGBA")) for f in files]
    for f in files:
        os.remove(f)
    os.rmdir(tmp)
    return out


def char_box(al):
    """Bounding box of the character (alpha > 0.5), ignoring specks
    (pieces smaller than 0.05% of the largest piece)."""
    from scipy import ndimage as ndi
    m = al > 0.5
    lab, n = ndi.label(m)
    if n == 0:
        return None
    sizes = ndi.sum(m, lab, range(1, n + 1))
    keep = np.isin(lab, 1 + np.nonzero(sizes >= sizes.max() * 0.0005)[0])
    yy, xx = np.nonzero(keep)
    return (int(xx.min()), int(yy.min()), int(xx.max()) + 1, int(yy.max()) + 1)


def stand_height(arg, first_box, fps):
    """--stand-h -> (standing height in video px, how it was decided)."""
    if arg in ("", "first"):
        return float(first_box[3] - first_box[1]), "最初のコマの高さ"
    try:
        return float(arg), "指定の数値"
    except ValueError:
        pass
    if not os.path.exists(arg):
        raise SystemExit(f"--stand-h: 数値でもファイルでもありません: {arg}")
    if os.path.isdir(arg) or not arg.lower().endswith(".png"):
        f0 = read_frames(arg, fps)[0]
    else:
        f0 = np.array(Image.open(arg).convert("RGBA"))
    _, al = keying.key(f0, keying.detect_bg(f0))
    b = char_box(al)
    if b is None:
        raise SystemExit(f"--stand-h: {arg} の最初のコマからキャラが見つかりません")
    return float(b[3] - b[1]), f"{os.path.basename(arg)} の最初のコマの高さ"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src"); ap.add_argument("name")
    ap.add_argument("--rig", default="avatar_vt")
    ap.add_argument("--out", default="actions")
    ap.add_argument("--anchor", default="feet", choices=("feet", "seat"))
    ap.add_argument("--seat", default="")
    ap.add_argument("--loop", default="auto", choices=("auto", "none"))
    ap.add_argument("--fps", type=int, default=15)
    ap.add_argument("--stand-h", default="first")
    a = ap.parse_args()

    rig = json.load(open(os.path.join(a.rig, "rig.json"), encoding="utf-8"))
    xs, ys = rig["verts"][0::2], rig["verts"][1::2]
    # the rig's character height in texture px (mesh bbox minus its empty margin)
    rig_char_h = rig.get("char_h") or (max(ys) - min(ys) - 6 * rig["cell"])

    frames = read_frames(a.src, a.fps)
    if len(frames) < 2:
        raise SystemExit("動画からコマが読めませんでした")
    bg = keying.detect_bg(frames[0])
    keyed = [keying.key(f, bg) for f in frames]
    # where the character is
    boxes = []
    for _, al in keyed:
        b = char_box(al)
        if b is None:
            raise SystemExit("背景を抜いたらキャラが残らないコマがあります（背景の色がキャラに近い？）")
        boxes.append(b)
    b0 = boxes[0]
    # scale: the standing height in this video = the avatar's height
    # clips are stored at half the rig's texture scale (one clip px = two texture px)
    stand_h, how = stand_height(a.stand_h, b0, a.fps)
    scale = rig_char_h * 0.5 / stand_h
    print(f"大きさの基準: 立ち姿の高さ {stand_h:.0f}px（{how}）、最初のコマの高さ {b0[3] - b0[1]}px")
    if a.anchor == "seat" and a.stand_h in ("", "first"):
        print("注意: 座りの動画は最初のコマが立ち姿でないことが多い。座って始まるなら --stand-h で立ち姿の高さを渡すこと")
    if a.anchor == "feet":
        anchor = ((b0[0] + b0[2]) / 2.0, float(b0[3]))
    else:
        if not a.seat:
            raise SystemExit("--anchor seat には --seat X,Y（座る点）が要ります")
        anchor = tuple(float(v) for v in a.seat.split(","))
    ux0 = min(b[0] for b in boxes); uy0 = min(b[1] for b in boxes)
    ux1 = max(b[2] for b in boxes); uy1 = max(b[3] for b in boxes)
    pad = 4
    w = int((ux1 - ux0) * scale) + 2 * pad
    h = int((uy1 - uy0) * scale) + 2 * pad
    P = 1
    while P < max(w, h):
        P *= 2
    out_frames = []
    for fg, al in keyed:
        prem = np.dstack([fg * al[..., None], al * 255]).astype(np.float32)
        crop = prem[uy0:uy1, ux0:ux1]
        im = Image.fromarray(np.clip(crop, 0, 255).astype(np.uint8), "RGBA").resize(
            (w - 2 * pad, h - 2 * pad), Image.LANCZOS)
        canvas = np.zeros((P, P, 4), np.uint8)
        canvas[pad:h - pad, pad:w - pad] = keying.finish_premul(np.array(im), bg)
        out_frames.append(canvas)
    anc = [(anchor[0] - ux0) * scale + pad, (anchor[1] - uy0) * scale + pad]

    # seamless loop: the later frame that looks most like an early frame
    n = len(out_frames)
    loop = [0, n - 1]
    if a.loop == "auto" and n >= 8:
        small = [np.array(Image.fromarray(f).resize((64, 64))).astype(np.float32) for f in out_frames]
        best = (1e18, 0, n - 1)
        for i in range(0, max(1, n // 3)):
            for j in range(max(i + 6, n // 2), n):
                d = np.abs(small[i] - small[j]).mean()
                if d < best[0]:
                    best = (d, i, j)
        loop = [best[1], best[2]]
    folder = os.path.join(a.out, a.name)
    os.makedirs(os.path.join(folder, "check"), exist_ok=True)
    blob = b"".join(struct.pack("<I", len(z)) + z for z in (zlib.compress(fr.tobytes(), 6) for fr in out_frames))
    with open(os.path.join(folder, "frames.bin"), "wb") as f:
        f.write(blob)
    meta = {"format": 1, "name": a.name, "fps": a.fps, "frames": n, "tex": P, "size": [w, h],
            "anchor": anc, "anchor_kind": a.anchor, "loop": loop,
            "bytes": len(blob), "sha256": hashlib.sha256(blob).hexdigest(),
            "source": {"crop": [int(ux0), int(uy0), int(ux1), int(uy1)], "scale": scale, "pad": pad,
                       "stand_h": stand_h,
                       "bg": None if bg is None else [round(float(v)) for v in bg]}}
    with open(os.path.join(a.out, a.name, "action.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    # contact sheets on a dark and a light background, then the edge check
    step = max(1, n // 12)
    picks = out_frames[::step][:12]
    for nm, col in (("sheet_dark.png", (0x28, 0x28, 0x28)), ("sheet_light.png", (0xF3, 0xF3, 0xF3))):
        sheet = Image.new("RGB", (w * len(picks), h), col)
        for i, fr in enumerate(picks):
            bgi = Image.new("RGBA", (w, h), col + (255,))
            sheet.paste(Image.alpha_composite(bgi, _unprem(fr[:h, :w])), (i * w, 0))
        sheet.save(os.path.join(folder, "check", nm))
    old = os.path.join(folder, "check", "sheet.png")
    if os.path.exists(old):
        os.remove(old)  # the old single grey sheet
    print(f"{a.name}: {n} frames @ {a.fps}fps, {w}x{h} (canvas {P}), anchor {a.anchor} {anc[0]:.0f},{anc[1]:.0f}, loop {loop}")
    res = check_frames(out_frames)
    line = report(res, a.name)
    with open(os.path.join(folder, "check", "edge.txt"), "w", encoding="utf-8") as f:
        f.write(line + "\n" + json.dumps(res, ensure_ascii=False) + "\n")
    print(line)
    print(f"check/sheet_dark.png と check/sheet_light.png を自分の目で見ること（背景の抜け・大きさ・足元）")
    return res


def _unprem(fr):
    f = fr.astype(np.float32)
    al = f[..., 3:4] / 255
    rgb = np.where(al > 0, f[..., :3] / np.maximum(al, 1e-3), 0)
    return Image.fromarray(np.dstack([np.clip(rgb, 0, 255), f[..., 3]]).astype(np.uint8), "RGBA")


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    r = main()
    sys.exit(0 if r["ok"] else 1)
