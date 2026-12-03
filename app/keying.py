# keying.py - flat background colour -> clean alpha (build time; numpy + scipy).
# Shared by clip_build.py (videos) and rig_build.py (the still picture), so every
# avatar goes through the same edge treatment:
#
#   1. colour-to-alpha against the background colour (the blended edge is un-mixed)
#   2. despill in a band RIM px wide inside the outline, in BOTH directions of the
#      background's hue: the key colour itself (magenta bleeding in) and its
#      complement (H.264 chroma bleed off a magenta key leans green).
#      Only the part beyond the character's own colour just inside the outline is
#      removed, so a green-haired (or pink) character keeps its real colour.
#   3. translucent edge pixels (alpha < SOLID) take the colour of the nearest solid
#      pixel, so the soft rim carries the character's colours on any background
#   4. alpha below CUT is dropped (faint haze)
#   5. after resizing (finish_premul): the resize blends the rim again, so 2-4 run
#      once more at the final size; colour is clamped to alpha (an invalid
#      premultiplied pixel shows as a bright rim) and faint alpha is dropped
#
# A source that already has transparency skips 1 but still gets 2-4.
import numpy as np
from scipy import ndimage as ndi

RIM = 6        # despill band (px inside the outline)
SOLID = 0.90   # alpha at or above this counts as solid
CUT = 0.06     # alpha below this is dropped
KEY_DIST = 110  # |pixel - key| (sum of RGB) below this = background
OWN_SHARE = 0.02  # ...and it is the character's colour when this share of its inside has it
OWN_HUE = 40   # the character's own colour counts as green / magenta from this excess (0..255)


def detect_bg(frame):
    """Median of the four corners (RGB float). Real transparency -> None."""
    if frame.shape[-1] == 4 and frame[..., 3].min() < 250:
        return None
    c = [frame[0, 0, :3], frame[0, -1, :3], frame[-1, 0, :3], frame[-1, -1, :3]]
    return np.median(np.array(c, np.float32), axis=0)


def key_channels(bg):
    """Split R,G,B into the key's high and low channels, or None if the key is not a hue
    (grey / white / black background: nothing to despill)."""
    if bg is None:
        return None
    bg = np.asarray(bg, np.float32)
    if bg.max() - bg.min() < 80:
        return None
    mid = (bg.max() + bg.min()) / 2
    hi = [c for c in range(3) if bg[c] > mid]
    lo = [c for c in range(3) if bg[c] <= mid]
    return hi, lo


def _excess(fg, a, b):
    """How far channels a all stand above channels b (>= 0)."""
    return np.clip(np.min(fg[..., a], -1) - np.max(fg[..., b], -1), 0, None)


def _protect(ex, ref_ex, core):
    """Despill amount. Normally all of the excess. Only when the character itself is
    clearly that colour (OWN_SHARE of its inside has excess >= OWN_HUE, e.g. green
    hair on a magenta key) is the excess the inside already has left alone there."""
    if not core.any() or (ref_ex[core] >= OWN_HUE).mean() < OWN_SHARE:
        return ex
    return np.where(ref_ex >= OWN_HUE, np.clip(ex - ref_ex, 0, None), ex)


def colour_to_alpha(rgb, k, key_dist=KEY_DIST):
    a = rgb.astype(np.float32)
    d = np.abs(a - k).sum(-1)
    keyed = d < key_dist
    # border_value=1: the frame's own edge is background too (otherwise the four
    # corner pixels survive as specks)
    keyed = ndi.binary_opening(keyed, iterations=1, border_value=1)
    near = ndi.binary_dilation(keyed, iterations=3) & ~keyed
    al = np.zeros(d.shape, np.float32)
    for c in range(3):
        kc = k[c]
        up = (a[..., c] - kc) / max(1.0, 255 - kc)
        dn = (kc - a[..., c]) / max(1.0, kc)
        al = np.maximum(al, np.where(a[..., c] > kc, up, dn))
    alpha = np.where(keyed, 0.0, np.where(near, np.clip(al * 1.15, 0, 1), 1.0))
    fg = (a - (1 - alpha[..., None]) * k) / np.maximum(alpha[..., None], 1e-3)
    return np.clip(fg, 0, 255), alpha


def clean_edge(fg, alpha, bg, rim=RIM):
    """Despill (both hue directions of bg) + recolour the soft rim + cut faint alpha."""
    fg = fg.astype(np.float32).copy()
    alpha = np.where(alpha < CUT, 0.0, alpha)  # faint haze would push "the outline" outward
    vis = alpha > 0
    ch = key_channels(bg)
    if ch is not None and vis.any():
        hi, lo = ch
        dist = ndi.distance_transform_edt(vis)
        zone = vis & (dist <= rim)
        core = dist > rim + 2
        if core.any():
            idx = ndi.distance_transform_edt(~core, return_distances=False, return_indices=True)
            ref = fg[tuple(idx)]
        else:
            ref = np.zeros_like(fg)
        # key hue (e.g. magenta: R and B above G) -> pull the high channels down
        ex = _protect(_excess(fg, hi, lo), _excess(ref, hi, lo), core)
        for c in hi:
            fg[..., c] = np.where(zone, fg[..., c] - ex, fg[..., c])
        # complement (e.g. green: G above R and B) -> pull the low channels down
        ex = _protect(_excess(fg, lo, hi), _excess(ref, lo, hi), core)
        for c in lo:
            fg[..., c] = np.where(zone, fg[..., c] - ex, fg[..., c])
    solid = alpha >= SOLID
    if solid.any() and (~solid).any():
        idx = ndi.distance_transform_edt(~solid, return_distances=False, return_indices=True)
        near = fg[tuple(idx)]
        low = (alpha > 0) & (alpha < SOLID)
        fg = np.where(low[..., None], near, fg)
    alpha = np.where(alpha < CUT, 0.0, alpha)
    return np.clip(fg, 0, 255), alpha


def key(frame, bg):
    """frame: H x W x 3|4 uint8, bg: detect_bg(...) of the first frame (or None).
    -> (fg float RGB 0..255, alpha float 0..1), straight (not premultiplied)."""
    if frame.shape[-1] == 4 and (bg is None or frame[..., 3].min() < 250):
        alpha = frame[..., 3].astype(np.float32) / 255
        return clean_edge(frame[..., :3].astype(np.float32), alpha, bg)
    fg, alpha = colour_to_alpha(frame[..., :3], np.asarray(bg, np.float32))
    return clean_edge(fg, alpha, bg)



def finish_premul(px, bg=None):
    """px: H x W x 4 uint8 premultiplied RGBA right after a resize -> cleaned copy.
    The resize (LANCZOS) blends the rim again and overshoots, so the same edge
    treatment runs once more at the final size, then colour is clamped to alpha
    (a valid premultiplied pixel) and faint alpha is dropped."""
    f = px.astype(np.float32)
    a = f[..., 3] / 255
    col = f[..., :3] / np.maximum(a[..., None], 1e-3)
    col, a = clean_edge(np.clip(col, 0, 255), a, bg)
    out = np.clip(np.dstack([col * a[..., None], a * 255]) + 0.5, 0, 255).astype(np.uint8)
    out[..., :3] = np.minimum(out[..., :3], out[..., 3:4])
    out[out[..., 3] < int(CUT * 255 + 0.999)] = 0
    return out
