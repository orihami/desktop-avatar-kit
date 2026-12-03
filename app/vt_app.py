# vt_app.py - the avatar as a moving (VTuber-like) desktop resident. Windows, stdlib only.
#
#   - The rig (rig.json + texture.rgba.z, made by rig_build.py) is one picture
#     covered by a fine mesh; vt_motion bends it (breath, head, hair, eyes,
#     mouth...) and vt_gl draws it with OpenGL into a per-pixel-alpha window.
#   - Same file interface as avatar_app.py: queue/ for lines, state.json for
#     what the Muse is doing, "event": "celebrate" for a short wave.
#   - Drag to move (remembered); drop her so her lower half overlaps a window
#     (or her feet are near its top edge) to seat her on its top edge. Right-click: size (小/中/大, saved in config.json) and quit.
#     Single instance.
import json
import os
import subprocess
import sys
import threading
import time
import zlib
from array import array

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import avatar_app as A  # noqa: E402  (speech, queue, lock, log)
from avatar_core import read_queue, wav_envelope  # noqa: E402
from vt_gl import Renderer  # noqa: E402
from vt_motion import Motion, Rig  # noqa: E402
from vt_stage import MIN_W, Perch, Player, drop_rules, drop_target, load_clips, window_ok  # noqa: E402

STATES = ("idle", "working", "thinking", "sleepy")
FPS = 30
SIZES = {"極小": 0.14, "小さめ": 0.20, "小": 0.28, "中": 0.38, "大": 0.50}  # vt_scale per menu step (before the screen's DPI)
DEFAULT_SCALE = 0.38
PERCH_CLIP_SPEED = 0.6   # sitting clip speed on a window (the clip was built 10 s -> 6 s, legs swung too fast)
PERCH_SWAY_SCALE = 0.4   # idle body motion while perched (1 = as when standing)


def perch_calm(cfg):
    """-> (sitting clip speed, idle sway scale) while perched, from config.json (clamped)."""
    speed = max(0.1, min(2.0, float(cfg.get("perch_clip_speed", PERCH_CLIP_SPEED))))
    sway = max(0.0, min(1.0, float(cfg.get("perch_sway_scale", PERCH_SWAY_SCALE))))
    return speed, sway


def opaque_top(frame, size, rows=None):
    """First row (from the top) of a premultiplied RGBA frame that has a visible pixel."""
    stride = size * 4
    for y in range(size if rows is None else rows):
        if max(frame[y * stride + 3:(y + 1) * stride:4]) > 64:
            return y
    return size


def alpha_bbox(tex, size, thresh=64):
    """(x0, y0, x1, y1) of the visible pixels of a size x size RGBA texture (alpha > thresh)."""
    stride = size * 4
    rows = [y for y in range(size) if max(tex[y * stride + 3:(y + 1) * stride:4]) > thresh]
    if not rows:
        return (0, 0, size, size)
    y0, y1 = rows[0], rows[-1] + 1
    band = tex[y0 * stride:y1 * stride]
    cols = [x for x in range(size) if max(band[x * 4 + 3::stride]) > thresh]
    return (cols[0], y0, cols[-1] + 1, y1)


def clip_height(clip):
    """Clip px from its anchor (feet / seat) up to the top of the head, over the loop."""
    n = len(clip.frames)
    a0, a1 = clip.loop
    picks = sorted(set([0, a0, a1, (a0 + a1) // 2, n - 1] + list(range(a0, a1 + 1, max(1, (a1 - a0) // 4)))))
    top = min(opaque_top(clip.frame(k), clip.tex) for k in picks if 0 <= k < n)
    return max(0.0, clip.anchor[1] - top)


def screen_scale(vt_scale, char_h, dpi=96):
    """Screen px per texture px. vt_scale is for a character 960 texture px tall
    (rig_build's default), so 小/中/大 look the same height for any rig."""
    return vt_scale * 960.0 / float(char_h or 960.0) * dpi / 96.0


def perch_room(rj, tex, rig, clips, scale):
    """Her sizes on screen (px) for sitting on windows and for the drop rule:
    body_h      feet -> top of the head, standing (the drawn picture, not the mesh margin)
    char_box    her drawn body relative to the feet (dx0, dy0, dx1, dy1)
    need_stand  room above the feet for any standing pose (body and feet clips)
    need_sit    room above the seat when sitting (the sitting clip; else need_stand)"""
    fx, fy = rj.get("feet", [(rig.bbox[0] + rig.bbox[2]) / 2, rig.bbox[3]])
    bx0, by0, bx1, by1 = rj.get("char_box") or alpha_bbox(tex, rig.tex)
    body_h = (fy - by0) * scale
    need_stand = max([body_h] + [clip_height(c) * 2 * scale for c in clips.values() if c.kind != "seat"])
    sit = clips.get("sitting")
    need_sit = clip_height(sit) * 2 * scale if sit is not None and sit.kind == "seat" else need_stand
    return {"body_h": body_h, "need_stand": need_stand, "need_sit": need_sit,
            "char_box": ((bx0 - fx) * scale, (by0 - fy) * scale, (bx1 - fx) * scale, (by1 - fy) * scale)}


def save_config_value(key, value):
    """Change one key in config.json, keeping everything else as it is."""
    try:
        with open(A.CONFIG_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        raw = {}
    raw[key] = value
    tmp = A.CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(raw, f, ensure_ascii=False)
    os.replace(tmp, A.CONFIG_PATH)


class Window:
    """One frameless always-on-top layered window showing premultiplied BGRA pixels."""

    def __init__(self, root, w, h, x, y, on_press, on_drag, on_release, on_menu):
        import ctypes
        import tkinter as tk
        from ctypes import wintypes as wt
        self.ct, self.wt = ctypes, wt
        u32, g32 = ctypes.windll.user32, ctypes.windll.gdi32
        self.u32 = u32
        self.w, self.h = w, h

        class BLEND(ctypes.Structure):
            _fields_ = [("op", ctypes.c_byte), ("flags", ctypes.c_byte), ("alpha", ctypes.c_ubyte), ("fmt", ctypes.c_byte)]

        class BIH(ctypes.Structure):
            _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                        ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                        ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                        ("biClrImportant", wt.DWORD)]
        u32.GetDC.restype = wt.HDC
        u32.GetDC.argtypes = [wt.HWND]
        g32.CreateCompatibleDC.restype = wt.HDC
        g32.CreateCompatibleDC.argtypes = [wt.HDC]
        g32.CreateDIBSection.restype = wt.HBITMAP
        g32.CreateDIBSection.argtypes = [wt.HDC, ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
        g32.SelectObject.restype = wt.HGDIOBJ
        g32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
        u32.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT), ctypes.POINTER(wt.SIZE), wt.HDC,
                                            ctypes.POINTER(wt.POINT), wt.DWORD, ctypes.POINTER(BLEND), wt.DWORD]
        u32.GetParent.restype = wt.HWND
        u32.GetParent.argtypes = [wt.HWND]
        u32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
        u32.SetWindowLongW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_long]
        self.top = top = tk.Toplevel(root)
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        top.geometry(f"{w}x{h}+{x}+{y}")
        top.update_idletasks()
        top.update()
        self.hwnd = u32.GetParent(top.winfo_id()) or top.winfo_id()
        u32.SetWindowLongW(self.hwnd, -20, u32.GetWindowLongW(self.hwnd, -20) | 0x80000 | 0x80)
        self.sdc = u32.GetDC(None)
        self.mdc = g32.CreateCompatibleDC(self.sdc)
        bih = BIH(ctypes.sizeof(BIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        self.bits = ctypes.c_void_p()
        bmp = g32.CreateDIBSection(self.mdc, ctypes.byref(bih), 0, ctypes.byref(self.bits), None, 0)
        g32.SelectObject(self.mdc, bmp)
        self.blend = BLEND(0, 0, 255, 1)
        self.size = wt.SIZE(w, h)
        self.src = wt.POINT(0, 0)
        for ev, fn in (("<ButtonPress-1>", on_press), ("<B1-Motion>", on_drag),
                       ("<ButtonRelease-1>", on_release), ("<Button-3>", on_menu)):
            top.bind(ev, fn)

    def show(self, pixels, x, y):
        ct = self.ct
        ct.memmove(self.bits, pixels, self.w * self.h * 4)
        dst = self.wt.POINT(x, y)
        self.u32.UpdateLayeredWindow(self.hwnd, self.sdc, ct.byref(dst), ct.byref(self.size), self.mdc,
                                     ct.byref(self.src), 0, ct.byref(self.blend), 2)

    def set_click_through(self, on):
        ex = self.u32.GetWindowLongW(self.hwnd, -20)
        new = (ex | 0x20) if on else (ex & ~0x20)
        if new != ex:
            self.u32.SetWindowLongW(self.hwnd, -20, new)

    def raise_top(self):
        # back to the top of the topmost band, without stealing activation
        self.u32.SetWindowPos(self.hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)


class Desk:
    """Win32 lookups: the window in use, what state it is in, and where its top edge is."""

    SHELL = ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "TkTopLevel")
    TRAY = ("Shell_TrayWnd", "Shell_SecondaryTrayWnd")  # the taskbar(s): a surface she may be put on by hand

    def __init__(self, own_hwnds):
        import ctypes
        from ctypes import wintypes as wt
        self.ct, self.wt = ctypes, wt
        self.u32 = ctypes.windll.user32
        self.u32.GetForegroundWindow.restype = wt.HWND
        self.u32.GetAncestor.restype = wt.HWND
        self.u32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
        self.u32.MonitorFromWindow.restype = wt.HANDLE
        self.u32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
        self.u32.GetMonitorInfoW.argtypes = [wt.HANDLE, ctypes.c_void_p]
        self.u32.FindWindowW.restype = wt.HWND
        self.u32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
        self.dwm = ctypes.windll.dwmapi
        self.own = set(int(h) for h in own_hwnds)
        r = wt.RECT()
        self.u32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)
        self.work = (r.left, r.top, r.right, r.bottom)

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]
        self.MI = MONITORINFO

    def tray_hwnd(self):
        """The primary taskbar window (Shell_TrayWnd), or None."""
        h = self.u32.FindWindowW("Shell_TrayWnd", None)
        return int(h) if h else None

    def class_of(self, hwnd):
        if not hwnd:
            return ""
        buf = self.ct.create_unicode_buffer(64)
        self.u32.GetClassNameW(self.wt.HWND(hwnd), buf, 64)
        return buf.value

    def foreground(self):
        h = self.u32.GetForegroundWindow()
        if not h:
            return None
        h = self.u32.GetAncestor(h, 2) or h  # GA_ROOT
        return None if int(h) in self.own else int(h)

    def _work_of(self, h):
        """The work area of the monitor a window is on."""
        u, ct = self.u32, self.ct
        mi = self.MI()
        mi.cbSize = ct.sizeof(mi)
        mon = u.MonitorFromWindow(h, 2)  # nearest monitor
        if mon and u.GetMonitorInfoW(mon, ct.byref(mi)):
            return (mi.rcWork.left, mi.rcWork.top, mi.rcWork.right, mi.rcWork.bottom)
        return self.work

    def info(self, hwnd, allow_tray=False):
        """{"visible", "minimized", "maximized", "rect", "work"} or None (gone / not a real window)."""
        u, ct, wt = self.u32, self.ct, self.wt
        if int(hwnd) in self.own:
            return None
        h = wt.HWND(hwnd)
        if not u.IsWindow(h):
            return None
        buf = ct.create_unicode_buffer(64)
        u.GetClassNameW(h, buf, 64)
        cls = buf.value
        if cls in self.SHELL:
            if not (allow_tray and cls in self.TRAY):
                return None
            r = wt.RECT()
            u.GetWindowRect(h, ct.byref(r))
            return {"visible": bool(u.IsWindowVisible(h)), "minimized": False,
                    "maximized": False, "rect": (r.left, r.top, r.right, r.bottom),
                    "work": self._work_of(h), "tray": True}
        cloaked = ct.c_int(0)
        self.dwm.DwmGetWindowAttribute(h, 14, ct.byref(cloaked), 4)
        r = wt.RECT()
        if self.dwm.DwmGetWindowAttribute(h, 9, ct.byref(r), ct.sizeof(r)) != 0:
            u.GetWindowRect(h, ct.byref(r))
        work = self._work_of(h)
        return {"visible": bool(u.IsWindowVisible(h)) and not cloaked.value,
                "minimized": bool(u.IsIconic(h)), "maximized": bool(u.IsZoomed(h)),
                "rect": (r.left, r.top, r.right, r.bottom), "work": work}

    def rect_of(self, hwnd, need_above, allow_tray=False):
        inf = self.info(hwnd, allow_tray=allow_tray)
        if inf and inf.get("tray"):
            l, t, r, b = inf["rect"]
            wl, wt, wr, wb = inf["work"]
            if not inf["visible"] or r - l < MIN_W or t - wt < need_above:
                return None
            return (max(l, wl), t, min(r, wr), b)
        return window_ok(inf, self.work, need_above)

    def windows(self):
        """Top-level windows, front to back."""
        ct, wt = self.ct, self.wt
        out = []
        proc = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        def cb(h, _l):
            if h and self.u32.IsWindowVisible(h):
                inf = self.info(int(h), allow_tray=True)
                if inf:
                    out.append((int(h), inf))
            return len(out) < 400
        self.u32.EnumWindows(proc(cb), 0)
        return out


class VtApp:
    def __init__(self, root, cfg, rig_dir):
        self.root, self.cfg = root, cfg
        self.rig = Rig(os.path.join(rig_dir, "rig.json"))
        with open(os.path.join(rig_dir, "rig.json"), "r", encoding="utf-8") as f:
            rj = json.load(f)
        tex = zlib.decompress(open(os.path.join(rig_dir, "texture.rgba.z"), "rb").read())
        self.clips = load_clips(os.path.join(BASE, cfg.get("actions_dir", "actions")), A.log)
        self.base_scale = float(cfg.get("vt_scale", DEFAULT_SCALE))
        dpi = 96
        try:
            import ctypes
            dpi = ctypes.windll.user32.GetDpiForSystem()
        except Exception:
            pass
        scale = screen_scale(self.base_scale, self.rig.char_h, dpi)
        self.scale = scale
        fx, fy = rj.get("feet", [(self.rig.bbox[0] + self.rig.bbox[2]) / 2, self.rig.bbox[3]])
        self.feet = (fx, fy)
        # canvas (texture px) = the body plus every clip placed with its anchor on the feet
        x0, y0, x1, y1 = self.rig.bbox
        self.clip_rects = {}
        for name, c in self.clips.items():
            qx0 = fx - c.anchor[0] * 2
            qy0 = fy - c.anchor[1] * 2
            self.clip_rects[name] = (qx0, qy0, qx0 + c.tex * 2, qy0 + c.tex * 2)
            x0 = min(x0, qx0); y0 = min(y0, qy0)
            x1 = max(x1, qx0 + c.size[0] * 2); y1 = max(y1, qy0 + c.size[1] * 2)
        crop = (x0, y0, x1, y1)
        self.W = int((x1 - x0) * scale)
        self.H = int((y1 - y0) * scale)
        self.feet_px = ((fx - x0) * scale, (fy - y0) * scale)  # feet inside the window
        room = perch_room(rj, tex, self.rig, self.clips, scale)
        self.body_h, self.char_box = room["body_h"], room["char_box"]
        self.need_stand, self.need_sit = room["need_stand"], room["need_sit"]
        self.drop_from, self.drop_min_overlap = drop_rules(cfg)
        self._lower = 0.0  # px she is shifted down while perched so a standing pose stays on screen
        self.gl = Renderer(tex, self.rig.tex, self.rig.tris, crop, self.W, self.H)
        self.gl.set_uv(array("f", self.rig.rest))
        A.log(f"vt start: {self.W}x{self.H}, mesh {self.rig.n} points, gl {getattr(self.gl.ctx, 'mode', '?')}, "
              f"actions {sorted(self.clips) or 'none'}, scale {self.base_scale}, feet in window "
              f"{int(self.feet_px[0])},{int(self.feet_px[1])}")
        self.motion = Motion(self.rig)
        # perched on a window she sits quietly: the sitting clip plays slower and the
        # body's idle motion (breath, sway, lean) gets smaller (both in config.json)
        self.perch_clip_speed, self.perch_sway_scale = perch_calm(cfg)
        self.player = Player(self.clips, {"sitting": self.perch_clip_speed})
        self._shown = (None, -1)
        import tkinter as tk
        self.menu = tk.Menu(root, tearoff=0)
        self.sizes = dict(cfg.get("vt_sizes") or SIZES)
        cur = min(self.sizes, key=lambda k: abs(float(self.sizes[k]) - self.base_scale))
        self.size_var = tk.StringVar(root, cur if abs(float(self.sizes[cur]) - self.base_scale) < 0.005 else "")
        sm = tk.Menu(self.menu, tearoff=0)
        for name, val in sorted(self.sizes.items(), key=lambda kv: float(kv[1])):
            sm.add_radiobutton(label=name, value=name, variable=self.size_var,
                               command=lambda n=name: self.set_size(n))
        self.menu.add_cascade(label="大きさ", menu=sm)
        self.menu.add_command(label="Muse に質問", command=self._ask_open)
        self.menu.add_separator()
        self.menu.add_command(label="終了", command=self.quit)
        self.win = Window(root, self.W, self.H, 0, 0, self._press, self._drag, self._release,
                          lambda e: self.menu.tk_popup(e.x_root, e.y_root))
        self.desk = Desk([self.win.hwnd])
        self.t0 = time.perf_counter()
        self.perch = Perch(self._home(), float(cfg.get("perch_after_s", 25)))
        self.perch_on = bool(cfg.get("perch", True))
        self.perch_drop = bool(cfg.get("perch_drop", True))
        A.log(f"vt perch room: sitting needs {self.need_sit:.0f}px above a window, standing {self.need_stand:.0f}px; "
              f"drop: body {self.char_box[2] - self.char_box[0]:.0f}x{self.char_box[3] - self.char_box[1]:.0f}px, "
              f"sits when below {self.drop_from:.2f} of her height overlaps a window (min {self.drop_min_overlap:.2f})")
        self._dragging = False
        self._desk_t = 0.0
        self.last = 0.0
        self.speaking = False
        self.env, self.spc, self.play_started = [], 0.05, 0.0
        self._state_mtime = 0.0
        self._stats = [0.0, 0]
        threading.Thread(target=self._queue_loop, daemon=True).start()
        self._tick()

    def _home(self):
        try:
            with open(A.POS_PATH, "r", encoding="utf-8") as f:
                p = json.load(f)
            if "gx" in p:
                return (float(p["gx"]), float(p["gy"]))
        except Exception:
            pass
        l, t, r, b = self.desk.work
        return (r - self.W + self.feet_px[0] - 16, b - 2)

    def _press(self, e):
        g = self.perch.offset(self.now())
        g = (g[0], g[1] + self._lower)
        self._grab = (e.x_root - g[0], e.y_root - g[1])
        self._press_at = (e.x_root, e.y_root)
        self._moved = False
        self._dragging = True

    def _drag(self, e):
        if not self._moved and abs(e.x_root - self._press_at[0]) + abs(e.y_root - self._press_at[1]) < 5:
            return  # a click, not a drag
        self._moved = True
        self._lower = 0.0
        self.perch.drag(self.now(), (e.x_root - self._grab[0], e.y_root - self._grab[1]))

    def _release(self, e):
        self._dragging = False
        if not self._moved:
            self._ask_open()  # a tap (press without a drag): ask Muse
            return
        at = (e.x_root - self._grab[0], e.y_root - self._grab[1])
        hit = None
        # the bottom strip means the taskbar: it wins over the generic rules,
        # whose overlap test would otherwise send her to the top of whatever
        # window her lower half happens to cover
        try:
            th = self.desk.tray_hwnd()
            tinfo = self.desk.info(th, allow_tray=True) if th else None
        except Exception:
            th, tinfo = None, None
        if tinfo:
            l, t, r, b = tinfo["rect"]
            if l - 8 <= at[0] <= r + 8 and t - 48 <= at[1] <= b:
                hit = (th, tinfo["rect"])
        if hit is None and self.perch_drop:
            try:
                hit = drop_target(self.desk.windows(), at, self.desk.work, self.need_sit,
                                  self.char_box, self.drop_from, self.drop_min_overlap)
            except Exception as ex:
                A.log(f"vt drop error: {ex!r}")
        if hit:
            self.perch.drop(self.now(), at, hit[0], hit[1])
            A.log(f"vt perch: put on a window by hand -> {int(self.perch.ground[0])},{int(self.perch.ground[1])}")
            return  # home stays where it was: she goes back there when the window goes away
        self.perch.drop(self.now(), at)
        self._save_home()

    def _save_home(self):
        try:
            with open(A.POS_PATH, "w", encoding="utf-8") as f:
                json.dump({"gx": self.perch.home[0], "gy": self.perch.home[1]}, f)
        except OSError:
            pass

    # --- tap to ask: answers come back as text only, never spoken ---------------
    def _set_state(self, st):
        try:
            with open(os.path.join(BASE, "state.json"), "w", encoding="utf-8") as f:
                json.dump({"state": st}, f)
        except OSError:
            pass

    def _bubble(self, w, h, tail_dx):
        """A borderless speech bubble: a soft rounded shape with a little tail,
        drawn over a transparent colour. -> (window, canvas)"""
        import tkinter as tk
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg="#FF00FE")
        try:
            win.attributes("-transparentcolor", "#FF00FE")
        except Exception:
            pass
        cv = tk.Canvas(win, width=w, height=h, bg="#FF00FE", highlightthickness=0)
        cv.pack()
        fill = "#FFF6E9"
        bh = h - 12  # the tail takes the bottom 12 px
        r = 14
        cv.create_oval(2, 2, 2 + 2 * r, 2 + 2 * r, fill=fill, outline="")
        cv.create_oval(w - 2 - 2 * r, 2, w - 2, 2 + 2 * r, fill=fill, outline="")
        cv.create_oval(2, bh - 2 - 2 * r, 2 + 2 * r, bh - 2, fill=fill, outline="")
        cv.create_oval(w - 2 - 2 * r, bh - 2 - 2 * r, w - 2, bh - 2, fill=fill, outline="")
        cv.create_rectangle(2 + r, 2, w - 2 - r, bh - 2, fill=fill, outline="")
        cv.create_rectangle(2, 2 + r, w - 2, bh - 2 - r, fill=fill, outline="")
        tx = max(26, min(w - 26, tail_dx))
        cv.create_polygon(tx - 9, bh - 4, tx + 9, bh - 4, tx, h - 2, fill=fill, outline="")
        return win, cv

    def _bubble_pos(self, w, h):
        g = self.perch.offset(self.now())
        x = int(max(0, g[0] - w // 2))
        y = int(max(0, g[1] + self._lower - self.H - h + 10))
        return x, y, int(g[0] - x)

    def _voice_input(self):
        """Open Windows voice typing (Win+H) so the question can be dictated."""
        try:
            import ctypes
            u = ctypes.windll.user32
            u.keybd_event(0x5B, 0, 0, 0)        # left Win down
            u.keybd_event(0x48, 0, 0, 0)        # H down
            u.keybd_event(0x48, 0, 0x0002, 0)   # H up
            u.keybd_event(0x5B, 0, 0x0002, 0)   # left Win up
        except Exception:
            pass

    def _ask_open(self):
        if getattr(self, "_ask_win", None) is not None:
            try:
                self._ask_win.lift()
                self._ask_win.focus_force()
                return
            except Exception:
                self._ask_win = None
        import tkinter as tk
        w, h = 340, 108
        x, y, tail = self._bubble_pos(w, h)
        win, cv = self._bubble(w, h, tail)
        self._ask_win = win
        win.geometry(f"+{x}+{y}")
        tk.Label(win, text="Muse に聞く", bg="#FFF6E9", fg="#8A6D3B",
                 font=("Yu Gothic UI", 10, "bold")).place(x=16, y=7)
        ent = tk.Entry(win, font=("Yu Gothic UI", 11), relief="flat", bg="#FFFFFF",
                       highlightthickness=1, highlightbackground="#EBD9B4",
                       highlightcolor="#E8A33D")
        ent.place(x=14, y=32, width=w - 28, height=27)
        tk.Button(win, text="声で入力", font=("Yu Gothic UI", 9), relief="flat",
                  bg="#FFE1A8", activebackground="#FFD98A", fg="#5B4636",
                  command=self._voice_input).place(x=14, y=66, width=84, height=24)
        tk.Button(win, text="送る", font=("Yu Gothic UI", 9, "bold"), relief="flat",
                  bg="#FFC94D", activebackground="#FFB62E", fg="#5B4636",
                  command=lambda: self._ask_send(ent)).place(x=w - 92, y=66, width=78, height=24)
        ent.focus_set()
        ent.bind("<Return>", lambda e: self._ask_send(ent))
        ent.bind("<Escape>", lambda e: self._ask_close())
        win.protocol("WM_DELETE_WINDOW", self._ask_close)
        # dictation is the default way to ask: open voice typing right away
        win.after(300, self._voice_input)

    def _ask_close(self):
        if getattr(self, "_ask_win", None) is not None:
            try:
                self._ask_win.destroy()
            except Exception:
                pass
            self._ask_win = None

    def _ask_send(self, ent):
        q = ent.get().strip()
        self._ask_close()
        if not q:
            return
        self._set_state("thinking")
        url = str(self.cfg.get("ask_url", "http://127.0.0.1:8931/ask"))

        def work():
            # The mailbox pattern: file the question, then poll for Muse's
            # own answer. Muse (the personal agent) reads the question in
            # its chat and writes the reply back, so this can take a while.
            try:
                import urllib.request
                src = str(self.cfg.get("ask_src", "pc"))
                req = urllib.request.Request(url, data=json.dumps({"q": q, "src": src}).encode("utf-8"),
                                             headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=20) as r:
                    qid = json.loads(r.read().decode("utf-8"))["id"]
                base = url[:-4] if url.endswith("/ask") else url
                deadline = time.time() + 300
                ans = ""
                while time.time() < deadline:
                    time.sleep(3)
                    try:
                        with urllib.request.urlopen(f"{base}/answer/{qid}", timeout=20) as r:
                            res = json.loads(r.read().decode("utf-8"))
                    except Exception:
                        continue  # a network blip must not lose Muse's answer

                    if res.get("status") == "done":
                        ans = res.get("a", "")
                        break
                if not ans:
                    ans = "（返事がまだ来ないみたい。もう一度聞いて）"
            except Exception as ex:
                ans = f"（届かなかった: {ex.__class__.__name__}）"
            self.root.after(0, lambda: self._ask_show(ans))

        threading.Thread(target=work, daemon=True).start()

    def _ask_show(self, ans):
        self._set_state("idle")
        self._ans_close()
        if not ans:
            return
        import math
        import tkinter as tk
        w = 340
        lines = 0
        for para in str(ans).split("\n"):
            lines += max(1, math.ceil(len(para) / 21))
        h = max(64, min(264, 30 + lines * 20 + 12))
        x, y, tail = self._bubble_pos(w, h)
        win, cv = self._bubble(w, h, tail)
        self._ans_win = win
        win.geometry(f"+{x}+{y}")
        lbl = tk.Label(win, text=ans, font=("Yu Gothic UI", 11), justify="left",
                       wraplength=w - 28, bg="#FFF6E9", fg="#33302B")
        lbl.place(x=14, y=9, width=w - 28)
        lbl.bind("<Button-1>", lambda e: self._ans_close())
        win.bind("<Button-1>", lambda e: self._ans_close())
        win.after(30000, self._ans_close)

    def _ans_close(self):
        if getattr(self, "_ans_win", None) is not None:
            try:
                self._ans_win.destroy()
            except Exception:
                pass
            self._ans_win = None

    def set_size(self, name):
        """Menu: change the size. Saved to config.json; the app restarts itself at the new size."""
        val = float(self.sizes[name])
        if abs(val - self.base_scale) < 0.005:
            return
        try:
            save_config_value("vt_scale", val)
        except OSError as ex:
            A.log(f"vt size: could not save config ({ex!r})")
            return
        A.log(f"vt size: {name} (vt_scale {val}) - restarting")
        self._save_home()
        A.stop_wav()
        A.release_lock()
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        try:
            subprocess.Popen([sys.executable, os.path.join(BASE, "vt_app.py")], cwd=BASE, creationflags=flags)
        except Exception as ex:
            A.log(f"vt size: restart failed ({ex!r})")
        self.root.destroy()

    def quit(self):
        A.stop_wav()
        A.release_lock()
        self.root.destroy()

    def now(self):
        return time.perf_counter() - self.t0

    # --- Muse's files ----------------------------------------------------------
    def _read_state(self):
        try:
            m = os.path.getmtime(A.STATE_PATH)
        except OSError:
            return
        if m == self._state_mtime:
            return
        self._state_mtime = m
        try:
            with open(A.STATE_PATH, "r", encoding="utf-8") as f:
                st = str(json.load(f).get("state", ""))
            if st in STATES or st in self.clips:
                self.motion.set_state(st)
        except Exception:
            pass

    def _queue_loop(self):
        os.makedirs(A.QUEUE_DIR, exist_ok=True)
        os.makedirs(A.WORK_DIR, exist_ok=True)
        while True:
            self._read_state()
            if not self.speaking:
                items = read_queue(A.QUEUE_DIR)
                if items:
                    item = items[0]
                    if item.get("state") in STATES or item.get("state") in self.clips:
                        self.motion.set_state(str(item["state"]))
                    if item.get("event") == "celebrate":
                        self.motion.wave(self.now(), float(item.get("seconds", 1.8) or 1.8))
                    self._speak(item)
            time.sleep(self.cfg.get("poll_ms", 250) / 1000.0)

    def _speak(self, item):
        text = str(item.get("text", "")).strip()
        if item.get("_path"):
            try:
                os.remove(item["_path"])
            except OSError:
                pass
        if not text:
            return
        wav = str(item.get("audio", "")) if item.get("audio") else ""
        try:
            if not wav or not os.path.exists(wav):
                wav = os.path.join(A.WORK_DIR, "line.wav")
                if self.cfg["tts"] == "voicevox":
                    A.synth_voicevox(text, wav, int(self.cfg["voicevox_speaker"]))
                elif self.cfg["tts"] == "sapi":
                    A.synth_sapi(text, wav)
                else:
                    wav = ""
            env, spc = wav_envelope(wav) if wav and os.path.exists(wav) else ([], 0.05)
            peak = max(env) if env else 0.0
            self.env = [v / peak for v in env] if peak > 0.02 else []
            self.spc = spc
            dur = len(env) * spc if env else min(1.0 + len(text) * 0.12, 8.0)
            A.log(f"vt speak: {len(text)} chars, {dur:.1f}s, peak {peak:.2f}")
            self.motion.nod(self.now())
            self.play_started = time.perf_counter()
            self.speaking = True
            if wav and os.path.exists(wav):
                try:
                    A.play_wav(wav)
                except Exception as e:
                    A.log(f"play error: {e}")
            while time.perf_counter() - self.play_started < dur + 0.1:
                time.sleep(0.03)
            A.stop_wav()
        except Exception as e:
            A.log(f"vt speak error: {e!r}")
        finally:
            self.speaking = False
            self.env = []

    def _voice_level(self):
        if not self.speaking:
            return 0.0
        t = time.perf_counter() - self.play_started
        if self.env:
            i = int(t / self.spc)
            v = self.env[i] if i < len(self.env) else 0.0
            return max(0.0, min(1.0, (v - 0.12) / 0.55))
        return 0.6 if int(t * 6) % 2 == 0 else 0.1

    # --- frame -----------------------------------------------------------------
    def _zorder(self, now):
        """Stay above the taskbar, but let clicks through where she covers it.

        The taskbar is topmost too and rises over her when it is clicked, so
        her place at the top of the band is re-asserted periodically (but not
        while a shell flyout such as Start or the calendar is open). Where
        her window overlaps the taskbar, it turns click-through while the
        cursor is there, so the buttons underneath stay pressable; her body
        above the bar stays grabbable.
        """
        try:
            fg = self.desk.foreground()
            if self.desk.class_of(fg) != "Windows.UI.Core.CoreWindow":
                self.win.raise_top()
            through = False
            if not self._dragging:
                tray = getattr(self, "_tray", None) or self.desk.tray_hwnd()
                if tray:
                    self._tray = tray
                    inf = self.desk.info(tray, allow_tray=True)
                    if inf:
                        pt = self.win.wt.POINT()
                        self.win.u32.GetCursorPos(self.win.ct.byref(pt))
                        g = self.perch.offset(now)
                        wx = g[0] - self.feet_px[0]
                        wy = g[1] + self._lower - self.feet_px[1]
                        tl, tt, tr, tb = inf["rect"]
                        if tl <= pt.x <= tr and tt <= pt.y <= tb and wx <= pt.x <= wx + self.W and wy <= pt.y <= wy + self.H:
                            through = True
            self.win.set_click_through(through)
        except Exception:
            pass

    def _tick(self):
        t0 = time.perf_counter()
        now = self.now()
        dt = min(0.1, max(1e-3, now - self.last)) if self.last else 1.0 / FPS
        self.last = now
        st = self.motion.state
        # where to stand: perch on the window in use when it is quiet
        if (self.perch_on or self.perch.target_hwnd is not None) and not self._dragging \
                and now - self._desk_t > 0.25:
            self._desk_t = now
            fg = self.desk.foreground()
            if self.perch_on and self.perch.target_hwnd is None:
                # her home base is the taskbar: left alone she settles there,
                # instead of flying off to whatever window happens to be in front
                if getattr(self, "_tray", None) is None:
                    self._tray = self.desk.tray_hwnd()
                if self._tray:
                    fg = self._tray
            self.perch.update(now, st == "idle" and not self.speaking, fg,
                              lambda h: self.desk.rect_of(h, self.need_sit, allow_tray=(h == self.perch.target_hwnd or h == getattr(self, "_tray", None))), auto=self.perch_on)
        # riding a window: track it every frame, not only on the 0.25 s decision
        # tick above - at 4 Hz she followed in visible steps (felt like hopping)
        if self.perch.target_hwnd is not None and self.perch.hop is None and not self._dragging:
            rect = self.desk.rect_of(self.perch.target_hwnd, self.need_sit, allow_tray=True)
            if rect is not None:
                self.perch.ground = self.perch.spot(rect)
        if now - getattr(self, "_z_t", 0.0) >= 0.3:
            self._z_t = now
            self._zorder(now)
        g = self.perch.offset(now)
        tgt = self.perch.target_hwnd
        if tgt != getattr(self, "_last_tgt", None):
            A.log(f"vt perch: {'on a window' if tgt else 'home'} -> feet {int(self.perch.hop[3][0]) if self.perch.hop else int(g[0])},"
                  f"{int(self.perch.hop[3][1]) if self.perch.hop else int(g[1])}")
            self._last_tgt = tgt
        hopping = self.perch.hop is not None
        # what to do: a clip for this state, the sitting clip when perched, else the body
        want = None
        if not self.speaking and not hopping:
            if st in self.clips:
                want = st
            elif st == "idle" and self.perch.target_hwnd is not None and "sitting" in self.clips:
                want = "sitting"
        self.player.want(want, now)
        self.motion.set_calm(self.perch_sway_scale if self.perch.target_hwnd is not None else 1.0)
        # face never cut off: on a window with room only for sitting, a standing pose
        # (speaking, a feet clip) slides down in front of the window instead
        lower = 0.0
        if self.perch.target_hwnd is not None and not hopping and want != "sitting" and not self._dragging:
            inf = self.desk.info(self.perch.target_hwnd) if now - getattr(self, "_room_t", -1) > 0.25 else None
            if inf is not None:
                self._room_t, self._room_top = now, inf["work"][1]
            lower = max(0.0, getattr(self, "_room_top", self.desk.work[1]) + self.need_stand - g[1])
        self._lower += (lower - self._lower) * min(1.0, dt * 8)
        if abs(self._lower - lower) < 0.5:
            self._lower = lower
        clip, k, ca = self.player.step(now)
        if (clip.name if clip else None) != getattr(self, "_last_clip", None):
            A.log(f"vt clip: {clip.name if clip else 'body'}")
            self._last_clip = clip.name if clip else None
        rect = None
        if clip is not None:
            if self._shown != (clip.name, k):
                self.gl.set_clip_frame(clip.frame(k), clip.tex)
                self._shown = (clip.name, k)
            rect = self.clip_rects[clip.name]
        self.motion.set_voice(self._voice_level())
        verts = self.motion.deform(self.motion.pose(now, dt))
        px = self.gl.draw(verts, base_alpha=1.0 - ca, clip_rect=rect, clip_alpha=ca)
        self.win.show(px, int(round(g[0] - self.feet_px[0])), int(round(g[1] + self._lower - self.feet_px[1])))
        spent = time.perf_counter() - t0
        self._stats[0] += spent
        self._stats[1] += 1
        if self._stats[1] == 300:
            A.log(f"vt frame: {self._stats[0] / 300 * 1000:.1f} ms average, ground {int(g[0])},{int(g[1])}, "
                  f"perched {self.perch.target_hwnd is not None}, clip {clip.name if clip else '-'}")
            self._stats = [0.0, 0]
        self.root.after(max(1, int((1.0 / FPS - spent) * 1000)), self._tick)


def main():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    if not A.acquire_lock():
        print("avatar is already running.")
        return
    try:
        cfg = A.load_config()
        rig_dir = os.path.join(BASE, cfg.get("vt_dir", "avatar_vt"))
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        if not os.path.exists(os.path.join(rig_dir, "rig.json")):
            from tkinter import messagebox
            messagebox.showinfo("デスクトップアバター", "動く体（avatar_vt）がまだ組み立てられていません。\nあなたの Muse に頼んでください。")
            return
        VtApp(root, cfg, rig_dir)
        root.mainloop()
    finally:
        A.release_lock()


if __name__ == "__main__":
    main()
