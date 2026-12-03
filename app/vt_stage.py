# vt_stage.py - what the character is doing and where it stands (no GUI, stdlib only).
#
#   Actions: short clips made from the Muse's own videos (clip_build.py), e.g.
#     actions/working/  (typing)   actions/searching/ (pulls out a phone)
#     actions/thinking/            actions/sitting/   (sits on a window edge)
#   A state with a clip of the same name plays that clip; otherwise the moving
#   body (vt_motion) shows the state. Speaking always turns back to the body,
#   which can move its mouth. Clips start/stop with a short cross-fade.
#
#   Perch: after a quiet while, the character hops onto the top edge of the
#   window you are using, follows it when it moves, and hops home when it
#   goes away. Only windows that are on screen, not maximized, not tiny, and
#   leave room above for her head when she sits (window_ok). Dropping her so
#   that the lower half of her body overlaps a window (or with her feet near
#   its top edge) seats her on that window's top edge by hand, at the spot where
#   she was dropped; dropping her elsewhere makes that spot home.
import hashlib
import json
import math
import os
import struct
import zlib

FADE = 0.3


class Clip:
    def __init__(self, folder):
        with open(os.path.join(folder, "action.json"), "r", encoding="utf-8") as f:
            m = json.load(f)
        self.name = m["name"]
        self.fps = float(m["fps"])
        self.tex = m["tex"]
        self.size = m["size"]
        self.anchor = m["anchor"]
        self.kind = m.get("anchor_kind", "feet")
        self.loop = m["loop"]
        self.frames = []
        with open(os.path.join(folder, "frames.bin"), "rb") as f:
            data = f.read()
        self.problem = verify_frames(data, m)
        if self.problem:
            raise ValueError(f"{self.name}: {self.problem}")
        i = 0
        while i < len(data):
            (n,) = struct.unpack_from("<I", data, i)
            self.frames.append(data[i + 4:i + 4 + n])
            i += 4 + n
        self._cache = (-1, None)

    def frame(self, k):
        if self._cache[0] != k:
            self._cache = (k, zlib.decompress(self.frames[k]))
        return self._cache[1]


def verify_frames(data, meta):
    """frames.bin against action.json -> None if sound, else what is wrong.
    A copy that failed half-way can keep the right size but carry broken bytes,
    so: the size and sha256 when action.json has them (clip_build.py from v0.8 on),
    and always that every frame unpacks to a full canvas."""
    want = meta.get("bytes")
    if want is not None and len(data) != want:
        return f"frames.bin の大きさが違う（{len(data)} / {want} バイト）"
    sha = meta.get("sha256")
    if sha and hashlib.sha256(data).hexdigest() != sha:
        return "frames.bin の中身が action.json の sha256 と合わない（転送で壊れた）"
    full = meta["tex"] * meta["tex"] * 4
    i = k = 0
    while i < len(data):
        if i + 4 > len(data):
            return "frames.bin の終わりが欠けている"
        (n,) = struct.unpack_from("<I", data, i)
        if not sha:  # no hash to trust: unpack every frame once
            try:
                if len(zlib.decompress(data[i + 4:i + 4 + n])) != full:
                    return f"コマ {k} の大きさが違う"
            except zlib.error:
                return f"コマ {k} が壊れている（展開できない）"
        i += 4 + n
        k += 1
    if i != len(data) or k != meta["frames"]:
        return f"コマ数が合わない（{k} / {meta['frames']}）"
    return None


def load_clips(folder, log=None):
    """{name: Clip} for every sound actions/<name>/. A broken one is left out
    (and reported through log) instead of crashing the app mid-play."""
    clips = {}
    if os.path.isdir(folder):
        for n in sorted(os.listdir(folder)):
            if os.path.exists(os.path.join(folder, n, "action.json")):
                try:
                    clips[n] = Clip(os.path.join(folder, n))
                except (ValueError, OSError, KeyError, struct.error) as ex:
                    if log:
                        log(f"vt clip skipped: {n}: {ex}")
    return clips


class Player:
    """Plays clips: intro -> loop while wanted -> outro, cross-fading with the body."""

    def __init__(self, clips, speeds=None):
        self.clips = clips
        self.speeds = dict(speeds or {})  # {"sitting": 0.6}: play that clip slower (1.0 = as built)
        self.cur = None       # Clip being shown (or fading out)
        self.t0 = 0.0
        self.leaving_at = None
        self.fade_in_at = 0.0
        self.frame_idx = 0

    def want(self, name, now):
        clip = self.clips.get(name) if name else None
        if self.cur is clip and self.leaving_at is None:
            return
        if self.cur is clip and self.leaving_at is not None:
            self.leaving_at = None  # changed its mind: keep playing
            return
        if self.cur is None:
            if clip is not None:
                self.cur, self.t0, self.fade_in_at, self.leaving_at = clip, now, now, None
            return
        if self.leaving_at is None:
            self.leaving_at = now  # finish politely, then the next one starts

    def step(self, now):
        """-> (clip or None, frame index, clip alpha)"""
        c = self.cur
        if c is None:
            return None, 0, 0.0
        k = int((now - self.t0) * c.fps * self.speeds.get(c.name, 1.0))
        a0, a1 = c.loop
        if k > a1:
            k = a0 + (k - a0) % max(1, a1 - a0 + 1)
        alpha = min(1.0, (now - self.fade_in_at) / FADE)
        if self.leaving_at is not None:
            out = (now - self.leaving_at) / FADE
            alpha = min(alpha, max(0.0, 1.0 - out))
            if out >= 1.0:
                self.cur = None
                return None, 0, 0.0
        self.frame_idx = k
        return c, k, alpha


MIN_W = 240          # narrower windows are not something to sit on
# Dropping her by hand (drop_target). Two ways count as "on a window":
#  1. the v0.7.1 rule, kept as is: the feet land from DROP_ABOVE px above a
#     window's top edge to DROP_BELOW px below it (screen px)
#  2. the v0.8 rule: the lower part of her body overlaps the window. "Lower part"
#     = from DROP_FROM of her height (0 = top of the head, 0.5 = her vertical
#     centre) down to her feet, and it must cover at least DROP_MIN_OVERLAP of
#     that part's area (0 = any overlap at all). Both are shares of her size,
#     so they work the same at any size and for any avatar.
DROP_ABOVE = 90
DROP_BELOW = 45
DROP_FROM = 0.5
DROP_MIN_OVERLAP = 0.0


def window_ok(info, work, need_above):
    """Can the character sit on this window?  -> its rect (l, t, r, b) or None.

    info: {"visible", "minimized", "maximized", "rect", optional "work"} or None (closed).
    All three must hold: it is on screen (not minimized / hidden), it is a
    window one can sit on (not maximized, not tiny), and sitting there does not
    cut off the face: the room above its top edge (to the top of the work area
    of its monitor) is at least need_above = seat point to the top of the head
    in the sitting pose."""
    if not info or not info.get("visible") or info.get("minimized") or info.get("maximized"):
        return None
    l, t, r, b = info["rect"]
    wl, wt, wr, wb = info.get("work") or work
    if l <= wl and t <= wt and r >= wr and b >= wb:
        return None  # fills the screen: as good as maximized
    if r - l < MIN_W or t >= wb - 40:
        return None
    if t - wt < need_above:
        return None  # her face would be cut off by the top of the screen
    l, r = max(l, wl), min(r, wr)  # only the part of the edge that is on screen
    if r - l < MIN_W:
        return None
    return (l, t, r, b)


def drop_rules(cfg):
    """(perch_drop_from, perch_drop_min_overlap) from config.json, kept in range."""
    f = float(cfg.get("perch_drop_from", DROP_FROM))
    o = float(cfg.get("perch_drop_min_overlap", DROP_MIN_OVERLAP))
    return max(0.0, min(1.0, f)), max(0.0, min(1.0, o))


def lower_zone(at, box, frm=DROP_FROM):
    """Her lower part on screen: at = feet (x, y); box = her drawn rect relative to
    the feet (dx0, dy0, dx1, dy1), dy0 < 0 < ... -> (l, t, r, b)."""
    x, y = at
    dx0, dy0, dx1, dy1 = box
    top, bot = y + dy0, y + dy1
    return (x + dx0, top + frm * (bot - top), x + dx1, bot)


def overlap(a, b):
    """Area shared by two rects (l, t, r, b); 0 when they only touch or are apart."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


def drop_target(windows, at, work, need_above, box=None, frm=DROP_FROM, min_overlap=DROP_MIN_OVERLAP):
    """Where the user let go of her: on a window? -> (hwnd, rect) or None.

    windows: [(hwnd, info), ...] front to back (z-order); at: her feet;
    box: her drawn rect relative to the feet (None = only the v0.7.1 rule).
    1. v0.7.1: the first window whose top edge is near the feet decides
       (a window in front whose body is under the feet hides those behind it).
    2. v0.8: otherwise the frontmost window that overlaps her lower part
       (lower_zone) by more than min_overlap of its area decides.
    Either way the window must be one she may sit on (window_ok), else None."""
    x, y = at
    for hwnd, info in windows:
        if not info or not info.get("visible") or info.get("minimized"):
            continue
        l, t, r, b = info["rect"]
        if not (l <= x <= r):
            continue
        if t - DROP_ABOVE <= y <= t + DROP_BELOW:
            rect = window_ok(info, work, need_above)
            if rect:
                return (hwnd, rect)
            break
        if t < y < b:
            break  # the feet are in front of this window's body: rule 1 says no
    if box is None:
        return None
    zone = lower_zone(at, box, frm)
    area = max(1e-6, (zone[2] - zone[0]) * (zone[3] - zone[1]))
    for hwnd, info in windows:
        if not info or not info.get("visible") or info.get("minimized"):
            continue
        ov = overlap(zone, info["rect"])
        if ov <= 0 or ov < min_overlap * area:
            continue
        rect = window_ok(info, work, need_above)
        return (hwnd, rect) if rect else None  # the frontmost overlapping window decides
    return None


class Perch:
    """Where the feet (or the seat) are on screen; hops between home and window edges.

    Auto: after a quiet while, onto the window in use. Manual: the user dropped
    her on a window's top edge - she stays on that one (no auto switching).
    Either way she rides along when the window moves and hops home when it is
    closed, minimized or maximized. Dragging her off ends it."""

    def __init__(self, home, wait_s=25.0):
        self.ground = home
        self.home = home
        self.wait_s = wait_s
        self.target_hwnd = None
        self.manual = False
        self.seat_dx = None   # manual: where along the edge she was put (from the left)
        self.hop = None  # (t0, dur, from, to)
        self.quiet_since = 0.0
        self.no_perch_until = 0.0
        self._fg = None
        self._fg_since = 0.0

    def hop_to(self, now, to):
        fr = self.ground
        d = math.hypot(to[0] - fr[0], to[1] - fr[1])
        if d < 2:
            self.ground = to
            return
        self.hop = (now, 0.45 + min(0.6, d / 1800.0), fr, to)

    def offset(self, now):
        """(x, y) of the feet right now (during a hop: on an arc)."""
        if self.hop is None:
            return self.ground
        t0, dur, fr, to = self.hop
        u = (now - t0) / dur
        if u >= 1.0:
            self.ground = to
            self.hop = None
            return to
        e = u * u * (3 - 2 * u)
        d = math.hypot(to[0] - fr[0], to[1] - fr[1])
        lift = (60 + 0.18 * d) * 4 * u * (1 - u)
        return (fr[0] + (to[0] - fr[0]) * e, fr[1] + (to[1] - fr[1]) * e - lift)

    def _leave(self, now):
        self.target_hwnd = None
        self.manual = False
        self.seat_dx = None
        self.hop_to(now, self.home)

    def update(self, now, idle, foreground, rect_of, auto=True):
        """foreground: hwnd of the window in use (or None); rect_of(hwnd) -> (l, t, r, b)
        when she may sit on it, None when it is closed, minimized, maximized (or no
        longer fits her). auto=False: only keep up with a window she was put on."""
        if foreground != self._fg:
            self._fg, self._fg_since = foreground, now
        if not idle:
            self.quiet_since = now
        if self.hop is not None:
            return
        if self.target_hwnd is not None:
            rect = rect_of(self.target_hwnd)
            if rect is None:  # the window went away: home
                self._leave(now)
                return
            self.ground = self.spot(rect)  # ride along when it moves
            if self.manual:
                return  # put there by hand: stay on this one
        if not auto:
            return
        calm = idle and now - self.quiet_since >= self.wait_s and now >= self.no_perch_until
        if calm and foreground is not None and foreground != self.target_hwnd \
                and now - self._fg_since >= min(self.wait_s, 4.0):
            rect = rect_of(foreground)
            if rect is not None:
                self.target_hwnd = foreground
                self.hop_to(now, self.spot(rect))

    def spot(self, rect):
        l, t, r, _b = rect
        x = l + (0.72 * (r - l) if self.seat_dx is None else self.seat_dx)
        return (max(l + 60, min(r - 60, x)), t + 1)

    def drag(self, now, at):
        """Being dragged: follow the pointer, off any window (home is kept until the drop)."""
        self.ground = at
        self.hop = None
        self.target_hwnd = None
        self.manual = False
        self.seat_dx = None

    def drop(self, now, at, hwnd=None, rect=None):
        """Let go. On a window's top edge (hwnd, rect): sit on it, by hand.
        Anywhere else: that is home now, and no auto perching for a while."""
        self.hop = None
        if hwnd is not None and rect is not None:
            self.target_hwnd = hwnd
            self.manual = True
            self.seat_dx = at[0] - rect[0]
            self.ground = self.spot(rect)
            return
        self.drag(now, at)
        self.home = at
        self.no_perch_until = now + 120.0

    def dropped(self, now, at):
        """The user dragged it somewhere (not onto a window)."""
        self.drop(now, at)
