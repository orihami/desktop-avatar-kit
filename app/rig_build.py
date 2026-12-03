# rig_build.py - one picture -> a deformable mesh rig (build time; needs numpy, scipy, Pillow).
#
#   python rig_build.py <picture.png|webp> <rig_spec.json> <out_dir> [--char-height 1000]
#
# Like Live2D, the picture is never cut into pieces: a fine triangle mesh is laid
# over the whole picture and each mesh point gets smooth weights saying how much
# it follows each motion (breath, head, hair L/R, ahoge, arm, eyes, mouth, face turn).
# Because the picture stays one continuous surface, no seams or plate edges appear.
# The runtime (vt_motion.py + vt_gl.py) only needs the Python standard library.
import argparse
import json
import math
import os
import sys
import zlib

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage as ndi

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import keying  # noqa: E402

CELL = 10  # mesh cell in texture px
# Sizes below are written for a character 960 texture px tall (REF_TEX) drawn
# 1212 px tall in its source picture (REF_SRC, the first avatar this was tuned
# on); they are scaled by the real character height, so any avatar at any
# resolution gets the same proportions.
REF_TEX = 960.0
REF_SRC = 1212.0


def colour_rule(col, rule):
    """Pixels whose colour matches a rule: {"min": [r,g,b], "max": [r,g,b]} (exclusive
    bounds, null = no bound) and/or {"sum_lt": n} / {"sum_gt": n} (r+g+b)."""
    m = np.ones(col.shape[:2], bool)
    for c in range(3):
        lo = (rule.get("min") or [None] * 3)[c]
        hi = (rule.get("max") or [None] * 3)[c]
        if lo is not None:
            m &= col[..., c] > lo
        if hi is not None:
            m &= col[..., c] < hi
    tot = col.sum(-1)
    if "sum_lt" in rule:
        m &= tot < rule["sum_lt"]
    if "sum_gt" in rule:
        m &= tot > rule["sum_gt"]
    return m


def sample_rule(col, solid, pts, r=6, tol=60):
    """Automatic colour rule: the median colour around the given points (on the
    picture), +- tol per channel."""
    T = col.shape[0]
    samples = []
    for (px, py) in pts:
        x0, x1 = int(max(0, px - r)), int(min(T, px + r + 1))
        y0, y1 = int(max(0, py - r)), int(min(T, py + r + 1))
        sub = col[y0:y1, x0:x1][solid[y0:y1, x0:x1]]
        if len(sub):
            samples.append(sub)
    if not samples:
        return None
    med = np.median(np.concatenate(samples), axis=0)
    return {"min": [float(v - tol) for v in med], "max": [float(v + tol) for v in med], "auto": True}


def smooth(m, sigma):
    return ndi.gaussian_filter(m.astype(np.float32), sigma)


def smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0, 1)
    return t * t * (3 - 2 * t)


def poly_mask(shape, pts):
    im = Image.new("L", (shape[1], shape[0]), 0)
    ImageDraw.Draw(im).polygon([tuple(p) for p in pts], fill=255)
    return np.array(im) > 0


def build(src, spec_path, out, char_h=1000):
    spec = json.load(open(spec_path, encoding="utf-8"))
    src_im = np.array(Image.open(src).convert("RGBA"))
    rgb = src_im[..., :3]
    bg = keying.detect_bg(src_im)
    if bg is None and src_im[..., 3].min() >= 250:
        raise SystemExit("背景が透過でも一色でもありません（四隅の色がそろっていない）")
    fg, alpha = keying.key(src_im, bg)
    ys, xs = np.nonzero(alpha > 0.5)
    y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    s = char_h / float(y1 - y0)
    s = min(s, (char_h * 1.0) / float(x1 - x0)) if (x1 - x0) > (y1 - y0) else s
    T = 1 << int(math.ceil(math.log2(max((x1 - x0) * s, (y1 - y0) * s) + 40)))
    ox = (T - (x1 - x0) * s) / 2 - x0 * s   # source -> texture: p * s + (ox, oy)
    oy = (T - (y1 - y0) * s) / 2 - y0 * s

    def P(p):
        return [p[0] * s + ox, p[1] * s + oy]

    char_tex = (y1 - y0) * s
    ut = char_tex / REF_TEX   # texture px per reference px
    us = char_tex / REF_SRC   # texture px per reference source px

    def it(n):
        return max(1, int(round(n * ut)))

    # resample to texture space (premultiplied, high-quality)
    prem = np.dstack([fg * alpha[..., None], alpha * 255]).astype(np.float32)
    im = Image.fromarray(np.clip(prem, 0, 255).astype(np.uint8), "RGBA")
    W, H = rgb.shape[1], rgb.shape[0]
    tw, th = int(round(W * s)), int(round(H * s))
    im = im.resize((tw, th), Image.LANCZOS)
    tex = np.zeros((T, T, 4), np.uint8)
    ix, iy = int(round(ox)), int(round(oy))
    sub = np.array(im)
    sx0, sy0 = max(0, -ix), max(0, -iy)
    dx0, dy0 = max(0, ix), max(0, iy)
    w_ = min(tw - sx0, T - dx0); h_ = min(th - sy0, T - dy0)
    tex[dy0:dy0 + h_, dx0:dx0 + w_] = sub[sy0:sy0 + h_, sx0:sx0 + w_]
    tex = keying.finish_premul(tex, bg)  # the resize blends the rim again
    a = tex[..., 3].astype(np.float32) / 255
    pr = tex[..., :3].astype(np.float32)
    col = pr / np.maximum(a[..., None], 1e-3)
    r, g, b = col[..., 0], col[..., 1], col[..., 2]
    solid = a > 0.5

    # --- region masks (texture space) -------------------------------------
    # body = clothes and legs (hair must not pull on it), hair = what may swing.
    # rig_spec "regions" says by colour which is which; without it the hair colour
    # is sampled at the hair roots / ahoge and the body is the rest below the neck.
    regions = spec.get("regions") or {}
    neck0 = P(spec["neck"])
    yy0 = np.mgrid[0:T, 0:T][0]
    hair_rule = regions.get("hair") or sample_rule(
        col, solid, [P(h["root"]) for h in spec["hair"]] + [P(spec["ahoge"]["root"])])
    hair_col = colour_rule(col, hair_rule) if hair_rule else np.zeros_like(solid)
    body_rule = regions.get("body")
    if body_rule:
        dark = solid & colour_rule(col, body_rule)
    else:
        dark = solid & ~hair_col & (yy0 > neck0[1] + 0.02 * char_tex)
    br = body_rule or {}
    dark = ndi.binary_opening(dark, iterations=it(br.get("open", 3)))       # drop thin outlines
    body = ndi.binary_closing(dark, iterations=it(br.get("close", 18)))     # incl. panels of other colours
    body = ndi.binary_fill_holes(body) & solid
    body = ndi.binary_opening(body, iterations=it(4))
    hair = ndi.binary_closing(solid & hair_col, iterations=it(4)) & solid & ~body
    spec_used = {"hair": hair_rule, "body": body_rule or "auto: below the neck, not hair"}
    face = np.zeros_like(solid)
    fc = P(spec["face"]["c"]); frx = spec["face"]["rx"] * s; fry = spec["face"]["ry"] * s
    yy, xx = np.mgrid[0:T, 0:T].astype(np.float32)
    face = (((xx - fc[0]) / frx) ** 2 + ((yy - fc[1]) / fry) ** 2) < 1.0
    arm = ndi.binary_dilation(poly_mask((T, T), [P(p) for p in spec["arm"]["poly"]]), iterations=it(6)) & (a > 0.01)

    def keep_out(m, grow, ramp):
        """1 on m (grown to cover its white outline), easing to 0 over ~2*ramp px outside.
        Gentle ramps keep the mesh from folding where moving meets still."""
        g = ndi.binary_dilation(m, iterations=it(grow)) if grow else m
        return np.clip(smooth(g, ramp * ut) * 2.0, 0, 1)

    neck = P(spec["neck"])
    hip_y = spec["hip_y"] * s + oy
    body_out = keep_out(body, 8, 30)
    arm_out = keep_out(arm, 8, 14)
    # head: everything above the neck follows the head; hanging hair is attached
    # to the head at the top and lets go of it further down
    w_head_plain = smoothstep(neck[1] + 50 * ut, neck[1] - 50 * ut, yy)
    w_head_hair = smoothstep(neck[1] + 330 * us, neck[1] - 60 * us, yy)
    hair_soft = np.clip(smooth(hair, 12 * ut) * 1.5, 0, 1)
    w_head = smooth((w_head_plain * (1 - hair_soft) + w_head_hair * hair_soft) * (1 - arm_out), 8 * ut)
    # breath: everything above the hips rides on the chest
    w_breath = smoothstep(hip_y, hip_y - 160 * us, yy)
    # hair bundles bend from their roots: more the further down the strand.
    # The weight also covers the empty space around the hair (moving nothing
    # there is harmless) so the hair's own edge never gets torn.
    w_hair = {}
    for hs in spec["hair"]:
        root = P(hs["root"])
        side = (xx < neck[0] - 40 * us) if hs["name"] == "L" else (xx > neck[0] + 40 * us)
        reach = np.clip((yy - root[1]) / (hs["len"] * s), 0, 1) ** 1.35
        w = smooth(side, 25 * ut) * reach * (1 - body_out) * (1 - arm_out)
        w_hair[hs["name"]] = smooth(w, 6 * ut)
    # ahoge: the antenna on top
    ah = spec["ahoge"]; ar = P(ah["root"]); at = P(ah["tip"])
    L = math.hypot(at[0] - ar[0], at[1] - ar[1])
    dist_from_root = np.clip((ar[1] - yy) / L, 0, 1)
    # the swing moves the tip sideways by up to L * sin(14 deg); a weight narrower
    # than about half its length shears the mesh, so the width is at least L / 2
    arx = max(ah["r"] * s, 0.5 * L)
    near_ahoge = ((xx - (ar[0] + at[0]) / 2) ** 2 / arx ** 2 + (yy - (ar[1] + at[1]) / 2) ** 2 / (L * 0.75) ** 2) < 1
    w_ahoge = smooth(smooth(near_ahoge, 6 * ut) * dist_from_root ** 1.2, 4 * ut)
    # raised arm: rotates around the shoulder (only for a wave)
    sh = P(spec["arm"]["shoulder"])
    w_arm = keep_out(arm, 4, 20) * smoothstep(sh[1] + 30 * us, sh[1] - 110 * us, yy)
    # face features: local boxes with a soft rim, inside the face only
    face_soft = smooth(face, 4 * ut)

    def box_weight(c, w, h, pad, pad_up=None, pad_x=None, min_pad=0.0):
        """1 on the box, fading to 0 over `pad` (optionally less upward / sideways).
        min_pad (texture px): the fade is never narrower than this (see the mouth)."""
        c = P(c); w *= s; h *= s
        pu = max(min_pad, (pad if pad_up is None else pad_up) * us)
        pd = max(min_pad, pad * us)
        px_ = (pad if pad_x is None else pad_x) * us
        dx = (np.abs(xx - c[0]) - w / 2) / px_
        up = yy < c[1]
        dy = (np.abs(yy - c[1]) - h / 2) / np.where(up, pu, pd)
        d = np.maximum(np.maximum(dx, dy), 0)
        return np.clip(1 - d, 0, 1) * face_soft

    w_eyes = [box_weight(e["c"], e["w"], e["h"], 13) for e in spec["eyes"]]
    # the mouth opens by pushing its edges up to 1.45 x half its drawn height (vt_motion);
    # a fade narrower than that push folds the mesh, so it is at least 1.2 x the push
    push = 1.45 * spec["mouth"]["h"] * s / 2
    w_mouth = box_weight(spec["mouth"]["c"], spec["mouth"]["w"], spec["mouth"]["h"], 20, pad_up=14, pad_x=14,
                         min_pad=1.2 * push)
    w_turn = smooth(face, 14 * ut) * face_soft

    # --- mesh ---------------------------------------------------------------
    n = T // CELL + 1
    keep_cells = ndi.binary_dilation(
        ndi.maximum_filter(a > 0.01, size=CELL)[::CELL, ::CELL][: n - 1, : n - 1], iterations=3)
    vid = -np.ones((n, n), np.int64)
    verts = []
    tris = []
    for cy in range(n - 1):
        for cx in range(n - 1):
            if not keep_cells[cy, cx]:
                continue
            ids = []
            for (vx, vy) in ((cx, cy), (cx + 1, cy), (cx + 1, cy + 1), (cx, cy + 1)):
                if vid[vy, vx] < 0:
                    vid[vy, vx] = len(verts)
                    verts.append((vx * CELL, vy * CELL))
                ids.append(int(vid[vy, vx]))
            tris += [ids[0], ids[1], ids[2], ids[0], ids[2], ids[3]]
    V = np.array(verts, np.float32)

    def sample(m):
        xi = np.clip(V[:, 0].astype(int), 0, T - 1)
        yi = np.clip(V[:, 1].astype(int), 0, T - 1)
        return m[yi, xi]

    deformers = {}

    def add(name, w, extra):
        wv = sample(w)
        idx = np.nonzero(wv > 0.004)[0]
        deformers[name] = dict(extra, idx=idx.tolist(), w=[round(float(x), 4) for x in wv[idx]])

    add("breath", w_breath, {"pivot": [neck[0], hip_y]})
    add("head", w_head, {"pivot": neck})
    for hs in spec["hair"]:
        add("hair" + hs["name"], w_hair[hs["name"]], {"pivot": P(hs["root"])})
    add("ahoge", w_ahoge, {"pivot": ar})
    add("arm", w_arm, {"pivot": P(spec["arm"]["shoulder"])})
    for i, e in enumerate(spec["eyes"]):
        add(f"eye{i}", w_eyes[i], {"pivot": P(e["c"])})
    add("mouth", w_mouth, {"pivot": P(spec["mouth"]["c"]), "half_h": spec["mouth"]["h"] * s / 2})
    add("turn", w_turn, {"pivot": fc})

    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "texture.rgba.z"), "wb") as f:
        f.write(zlib.compress(tex.tobytes(), 6))
    feet = [float((x0 + x1) / 2 * s + ox), float(y1 * s + oy)]
    bx = np.nonzero(a.max(0) > 0.25)[0]
    by = np.nonzero(a.max(1) > 0.25)[0]
    rig = {"format": 1, "tex": T, "cell": CELL, "scale_from_source": s,
           "char_h": float((y1 - y0) * s), "feet": feet,
           "char_box": [int(bx[0]), int(by[0]), int(bx[-1]) + 1, int(by[-1]) + 1],
           "verts": [round(float(v), 2) for v in V.reshape(-1)], "tris": tris, "deformers": deformers}
    with open(os.path.join(out, "rig.json"), "w", encoding="utf-8") as f:
        json.dump(rig, f, separators=(",", ":"))
    # debug views of the weights
    dbg = os.path.join(out, "check")
    os.makedirs(dbg, exist_ok=True)
    base = (np.dstack([pr, a * 255]) * 0.35).astype(np.uint8)
    for name, w in (("head", w_head), ("hairL", w_hair["L"]), ("hairR", w_hair["R"]), ("breath", w_breath),
                    ("arm", w_arm), ("face", w_eyes[0] + w_eyes[1] + w_mouth + w_turn * 0.3), ("body", body), ("hair", hair)):
        v = base.copy()
        v[..., 0] = np.clip(v[..., 0] + np.clip(w, 0, 1) * 255, 0, 255)
        v[..., 3] = 255
        Image.fromarray(v).resize((T // 2, T // 2)).save(os.path.join(dbg, f"w_{name}.png"))
    print(f"texture {T}x{T}, verts {len(V)}, tris {len(tris)//3}, " +
          ", ".join(f"{k}:{len(d['idx'])}" for k, d in deformers.items()))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("src"); ap.add_argument("spec"); ap.add_argument("out")
    ap.add_argument("--char-height", type=int, default=960)
    a = ap.parse_args()
    build(a.src, a.spec, a.out, a.char_height)
