# avatar_check.py - one look at a built avatar before calling it done (build time:
# numpy, scipy, Pillow). Runs on any OS (no window is opened).
#
#   python avatar_check.py                    (avatar_vt/ and actions/ next to this file)
#   python avatar_check.py --rig DIR --actions DIR
#
# Prints, and exits 1 if anything is NG:
#   rig      character height / box, texture edge check
#   actions  each clip: frames.bin sound (size, sha256, every frame), edge check,
#            how well a feet clip's first frame lies on the body (size and feet),
#            sitting: seat -> top of head
#   perch    at 小/中/大 (100% DPI): body height, room needed above a window to sit,
#            and the drop rule tried on six placements on a test desktop
import argparse
import json
import os
import sys
import zlib

import numpy as np
from PIL import Image

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import edge_check  # noqa: E402
import vt_app  # noqa: E402
from vt_motion import Rig  # noqa: E402
from vt_stage import drop_rules, drop_target, load_clips, verify_frames  # noqa: E402

fails = []


def line(ok, text):
    print(("OK  " if ok else "NG  ") + text)
    if not ok:
        fails.append(text)


def first_frame_fit(clip_dir, meta, body, feet):
    """IoU of a feet clip's first frame (placed on the feet, at texture scale) with the body."""
    fr = edge_check.load_clip_frames(clip_dir)[0]
    P = meta["tex"]
    al = np.array(Image.fromarray(fr).resize((P * 2, P * 2), Image.BILINEAR))[..., 3] > 128
    T = body.shape[0]
    ox = int(round(feet[0] - meta["anchor"][0] * 2))
    oy = int(round(feet[1] - meta["anchor"][1] * 2))
    big = np.zeros((T + 4 * P, T + 4 * P), bool)
    off = 2 * P
    big[off + oy:off + oy + 2 * P, off + ox:off + ox + 2 * P] = al
    c = big[off:off + T, off:off + T]
    return (c & body).sum() / max(1, (c | body).sum())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rig", default=os.path.join(BASE, "avatar_vt"))
    ap.add_argument("--actions", default=os.path.join(BASE, "actions"))
    ap.add_argument("--config", default=os.path.join(BASE, "config.json"))
    a = ap.parse_args()
    cfg = {}
    if os.path.exists(a.config):
        cfg = json.load(open(a.config, encoding="utf-8"))

    # --- rig
    rj = json.load(open(os.path.join(a.rig, "rig.json"), encoding="utf-8"))
    rig = Rig(os.path.join(a.rig, "rig.json"))
    raw = zlib.decompress(open(os.path.join(a.rig, "texture.rgba.z"), "rb").read())
    T = rig.tex
    tex = np.frombuffer(raw, np.uint8).reshape(T, T, 4)
    box = rj.get("char_box") or vt_app.alpha_bbox(raw, T)
    print(f"--- 体（{a.rig}）")
    print(f"    キャラの高さ {rig.char_h:.0f}（テクスチャ px）、絵の範囲 {box}、足元 {rj.get('feet')}、動きの単位 {rig.unit:.3f}")
    res = edge_check.check_frames([tex])
    line(res["ok"], edge_check.report(res, "体の絵"))

    # --- actions
    print(f"--- 動作の部品（{a.actions}）")
    body = tex[..., 3] > 128
    feet = rj.get("feet")
    names = sorted(n for n in os.listdir(a.actions) if os.path.exists(os.path.join(a.actions, n, "action.json"))) \
        if os.path.isdir(a.actions) else []
    if not names:
        print("    （部品なし）")
    for n in names:
        d = os.path.join(a.actions, n)
        meta = json.load(open(os.path.join(d, "action.json"), encoding="utf-8"))
        data = open(os.path.join(d, "frames.bin"), "rb").read()
        prob = verify_frames(data, meta)
        line(prob is None, f"{n}: frames.bin {len(data)} バイト" + (
            "、sha256 一致" if meta.get("sha256") and prob is None else "（sha256 なし＝全コマを展開して確認）" if prob is None else
            f" → {prob}"))
        if prob:
            continue
        res = edge_check.check_frames(edge_check.load_clip_frames(d))
        line(res["ok"], edge_check.report(res, n))
        if meta.get("anchor_kind", "feet") == "feet":
            fit = first_frame_fit(d, meta, body, feet)
            line(fit >= 0.9, f"{n}: 最初のコマと体の重なり {fit:.3f}（0.9 以上で、溶けて替わるときに跳ねない。"
                             "低いなら動画の最初のコマが立ち姿か、--stand-h を確かめる）")
    clips = load_clips(a.actions)

    # --- perch
    print("--- 窓に座る（拡大率 100% の画面で）")
    frm, mino = drop_rules(cfg)
    sizes = dict(cfg.get("vt_sizes") or vt_app.SIZES)
    work = (0, 0, 1920, 1040)
    for label, vs in sorted(sizes.items(), key=lambda kv: float(kv[1])):
        sc = vt_app.screen_scale(float(vs), rig.char_h)
        room = vt_app.perch_room(rj, raw, rig, clips, sc)
        bx = room["char_box"]
        print(f"    {label}（vt_scale {vs}）: 立ち姿の高さ {room['body_h']:.0f}px、幅 {bx[2] - bx[0]:.0f}px、"
              f"座るのに窓の上に要る空き {room['need_sit']:.0f}px、立つのに {room['need_stand']:.0f}px")
        hb = bx[3] - bx[1]

        def win(rect, **kw):
            d = {"visible": True, "minimized": False, "maximized": False, "rect": rect, "work": work}
            d.update(kw)
            return d
        t = int(room["need_sit"]) + 60
        W = (1, win((300, t, 1300, t + 500)))
        cases = [
            ("上端ぴったり", [W], (800, t), True),
            ("中心より下だけ重なる", [W], (800, t + 0.4 * hb), True),
            ("体全体が窓の内側深く", [W], (800, t + 0.9 * hb + 100), True),
            ("全く重ならない", [W], (1700, t + 200), False),
            ("最大化した窓", [(2, win((0, 0, 1920, 1040), maximized=True))], (800, 600), False),
            ("画面の左端（窓も体もはみ出す）", [(3, win((-300, t, 700, t + 500)))], (-20, t + 0.3 * hb), True),
        ]
        for name, ws, at, want in cases:
            got = drop_target(ws, at, work, room["need_sit"], room["char_box"], frm, mino) is not None
            line(got == want, f"    {label}: {name} → {'座る' if got else '座らない'}")
    print("fails:", len(fails))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    main()
