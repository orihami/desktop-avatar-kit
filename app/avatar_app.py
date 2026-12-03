# avatar_app.py - desktop resident avatar (Windows, Python standard library only). v0.5
#
#   - Shows the Muse's own avatar (built by build_assets.py into avatar/) in a
#     frameless, always-on-top window with true per-pixel transparency
#     (Windows layered window), so edges stay smooth with no coloured halo.
#   - Stands still. Moves only when it means something: blinks, an occasional
#     glance, mouth and a small nod while speaking, a held lean or drawn pose
#     per state (state.json), a short hop on "celebrate". Changing to another
#     drawing cross-fades.
#   - Polls queue/ for dialogue JSON written by Muse, synthesizes speech
#     (Windows SAPI via speak.ps1, or VOICEVOX), plays the WAV and lip-syncs
#     from the WAV's own amplitude envelope.
#   - Drag to move (position is remembered), right-click to quit.
#     Single instance via lock file.
import json
import os
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import zlib

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
from avatar_core import read_queue, wav_envelope, mouth_open  # noqa: E402
from avatar_brain import Brain, STATES  # noqa: E402

CONFIG_PATH = os.path.join(BASE, "config.json")
QUEUE_DIR = os.path.join(BASE, "queue")
WORK_DIR = os.path.join(BASE, "work")
NOW_PLAYING = os.path.join(BASE, "now_playing.json")
STATE_PATH = os.path.join(BASE, "state.json")
POS_PATH = os.path.join(BASE, "position.json")
LOCK_PATH = os.path.join(BASE, "avatar_app.lock")
FADE_S = 0.28
HOP_ROOM = 34  # transparent headroom above the drawing so a hop is not clipped


def log(msg):
    """Append to work/app.log (pythonw has no console; the Muse reads this)."""
    try:
        os.makedirs(WORK_DIR, exist_ok=True)
        with open(os.path.join(WORK_DIR, "app.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def load_config():
    cfg = {"avatar_dir": "avatar", "voicevox_speaker": 1, "tts": "sapi",
           "mouth_threshold": 0.2, "poll_ms": 250}
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    return cfg


def acquire_lock():
    if os.path.exists(LOCK_PATH):
        try:
            with open(LOCK_PATH, "r") as f:
                pid = int(f.read().strip())
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if h:
                ctypes.windll.kernel32.CloseHandle(h)
                return False
        except Exception:
            pass
    with open(LOCK_PATH, "w") as f:
        f.write(str(os.getpid()))
    return True


def release_lock():
    """Remove the lock, but only our own (after a restart the new process holds it)."""
    try:
        with open(LOCK_PATH, "r") as f:
            if f.read().strip() != str(os.getpid()):
                return
        os.remove(LOCK_PATH)
    except (OSError, ValueError):
        pass


# ------------------------------------------------------------------ speech
def synth_sapi(text, out_wav):
    """Windows built-in speech via speak.ps1 (ASCII script, text via UTF-8 file)."""
    text_path = os.path.join(WORK_DIR, "line.txt")
    with open(text_path, "w", encoding="utf-8") as f:
        f.write(text)
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
         os.path.join(BASE, "speak.ps1"), "-TextFile", text_path, "-OutFile", out_wav],
        check=True, timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def synth_voicevox(text, out_wav, speaker=1):
    base = "http://127.0.0.1:50021"
    q = urllib.parse.urlencode({"text": text, "speaker": speaker})
    req = urllib.request.Request(base + "/audio_query?" + q, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        query = r.read()
    req = urllib.request.Request(
        base + "/synthesis?" + urllib.parse.urlencode({"speaker": speaker}),
        data=query, method="POST", headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    with open(out_wav, "wb") as f:
        f.write(data)


def play_wav(path):
    import winsound
    winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)


def stop_wav():
    try:
        import winsound
        winsound.PlaySound(None, winsound.SND_PURGE)
    except Exception:
        pass


# ------------------------------------------------------------------ frames
def load_frames(avatar_dir):
    mpath = os.path.join(avatar_dir, "manifest.json")
    if not os.path.exists(mpath):
        return None, None
    with open(mpath, "r", encoding="utf-8") as f:
        manifest = json.load(f)
    frames = {}
    for g, info in manifest["groups"].items():
        for face in info["faces"]:
            for deg in info["angles"]:
                p = os.path.join(avatar_dir, f"{g}.{face}.{deg}.bgra.z")
                with open(p, "rb") as f:
                    frames[(g, face, deg)] = zlib.decompress(f.read())
    return manifest, frames


# ------------------------------------------------------------------ display
class LayeredDisplay:
    """Two layered windows (per-pixel alpha) stacked at the same place, so a
    change of drawing can cross-fade: the new one fades in on top, then the
    old one underneath fades out."""

    def __init__(self, root, w, h, on_press, on_drag, on_release, on_menu):
        import ctypes
        from ctypes import wintypes
        self.ct, self.wt = ctypes, wintypes
        self.u32, self.g32 = ctypes.windll.user32, ctypes.windll.gdi32
        self.w, self.h = w, h + HOP_ROOM
        self.size = wintypes.SIZE(self.w, self.h)

        class BLENDFUNCTION(ctypes.Structure):
            _fields_ = [("BlendOp", ctypes.c_byte), ("BlendFlags", ctypes.c_byte),
                        ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_byte)]

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                        ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                        ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                        ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

        self.BLENDFUNCTION = BLENDFUNCTION
        u32, g32 = self.u32, self.g32
        u32.GetDC.restype = wintypes.HDC
        u32.GetDC.argtypes = [wintypes.HWND]
        g32.CreateCompatibleDC.restype = wintypes.HDC
        g32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g32.CreateDIBSection.restype = wintypes.HBITMAP
        g32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
                                         ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
        g32.SelectObject.restype = wintypes.HGDIOBJ
        g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        u32.UpdateLayeredWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                            ctypes.POINTER(wintypes.SIZE), wintypes.HDC,
                                            ctypes.POINTER(wintypes.POINT), wintypes.DWORD,
                                            ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD]
        u32.GetParent.restype = wintypes.HWND
        u32.GetParent.argtypes = [wintypes.HWND]
        u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]

        self.screen_dc = u32.GetDC(None)
        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth, bmi.biHeight = self.w, -self.h  # top-down
        bmi.biPlanes, bmi.biBitCount = 1, 32
        self.wins = []
        for _ in range(2):
            import tkinter as tk
            top = tk.Toplevel(root)
            top.overrideredirect(True)
            top.attributes("-topmost", True)
            top.geometry(f"{self.w}x{self.h}+0+0")
            top.update_idletasks()
            top.update()
            hwnd = u32.GetParent(top.winfo_id()) or top.winfo_id()
            ex = u32.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
            u32.SetWindowLongW(hwnd, -20, ex | 0x80000 | 0x80)  # WS_EX_LAYERED | WS_EX_TOOLWINDOW
            dc = g32.CreateCompatibleDC(self.screen_dc)
            bits = ctypes.c_void_p()
            bmp = g32.CreateDIBSection(dc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
            g32.SelectObject(dc, bmp)
            top.bind("<ButtonPress-1>", on_press)
            top.bind("<B1-Motion>", on_drag)
            top.bind("<ButtonRelease-1>", on_release)
            top.bind("<Button-3>", on_menu)
            self.wins.append({"top": top, "hwnd": hwnd, "dc": dc, "bits": bits, "key": None, "alpha": 0})
        self.front = 0  # index of the window showing the current drawing
        self.fade_t0 = None
        self.pos = (0, 0)
        self.y = 0
        self.ctypes_memset = ctypes.memset
        self.ctypes_memmove = ctypes.memmove
        for win in self.wins:
            ctypes.memset(win["bits"], 0, self.w * self.h * 4)

    def _put(self, win, key, frame):
        if win["key"] != key:
            # the drawing goes below HOP_ROOM transparent rows
            off = HOP_ROOM * self.w * 4
            self.ctypes_memmove(win["bits"].value + off, frame, len(frame))
            win["key"] = key

    def _apply(self, win):
        sig = (win["key"], int(win["alpha"]), self.pos, self.y)
        if win.get("sig") == sig:
            return  # nothing changed: leave the compositor alone
        win["sig"] = sig
        ct, wt = self.ct, self.wt
        dst = wt.POINT(self.pos[0], self.pos[1] + self.y - HOP_ROOM)
        src = wt.POINT(0, 0)
        blend = self.BLENDFUNCTION(0, 0, max(0, min(255, int(win["alpha"]))), 1)  # AC_SRC_ALPHA
        self.u32.UpdateLayeredWindow(win["hwnd"], self.screen_dc, ct.byref(dst), ct.byref(self.size),
                                     win["dc"], ct.byref(src), 0, ct.byref(blend), 2)  # ULW_ALPHA

    def show(self, key, frame, y, pos, now, fade):
        """Show `frame`; cross-fade if `fade` (the drawing itself changed)."""
        self.pos, self.y = pos, y
        cur = self.wins[self.front]
        other = self.wins[1 - self.front]
        if self.fade_t0 is None and cur["key"] != key:
            if fade and cur["key"] is not None:
                self._put(other, key, frame)
                other["alpha"] = 0
                other["top"].lift()
                self.fade_t0 = now
            else:
                self._put(cur, key, frame)
                cur["alpha"] = 255
        if self.fade_t0 is not None:
            # new drawing (other) rises over the old one, then the old one goes
            t = (now - self.fade_t0) / FADE_S
            other["alpha"] = 255 * min(1.0, t * 1.6)
            cur["alpha"] = 255 * max(0.0, min(1.0, 1.0 - (t - 0.6) / 0.4))
            if other["key"] != key:  # the target moved on during the fade
                self._put(other, key, frame)
            if t >= 1.0:
                log(f"fade: {cur['key']} -> {other['key']} in {now - self.fade_t0:.2f}s")
                cur["alpha"] = 0
                self.front = 1 - self.front
                self.fade_t0 = None
        for win in self.wins:
            self._apply(win)


class AvatarApp:
    def __init__(self, root, cfg, manifest, frames):
        self.root, self.cfg = root, cfg
        self.manifest, self.frames = manifest, frames
        self.brain = Brain(manifest)
        self.t0 = time.time()
        w, h = manifest["width"], manifest["height"]
        self.pos = self._initial_pos(w, h)
        import tkinter as tk
        self.menu = tk.Menu(root, tearoff=0)
        self.menu.add_command(label="終了", command=self.quit)
        self.display = LayeredDisplay(root, w, h, self._press, self._drag, self._release,
                                      lambda e: self.menu.tk_popup(e.x_root, e.y_root))
        self.speaking = False
        self.play_started = 0.0
        self.envelope, self.spc = [], 0.05
        self.duration = 0.0
        self._state_mtime = 0.0
        self._last_group = None
        self._read_state(force=True)
        threading.Thread(target=self._queue_loop, daemon=True).start()
        self._tick()

    def now(self):
        return time.time() - self.t0

    def _initial_pos(self, w, h):
        try:
            with open(POS_PATH, "r", encoding="utf-8") as f:
                p = json.load(f)
            return int(p["x"]), int(p["y"])
        except Exception:
            pass
        import ctypes
        from ctypes import wintypes
        r = wintypes.RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA
        return r.right - w - 16, r.bottom - h - 8

    # --- dragging -------------------------------------------------------
    def _press(self, e):
        self._grab = (e.x_root - self.pos[0], e.y_root - self.pos[1])

    def _drag(self, e):
        self.pos = (e.x_root - self._grab[0], e.y_root - self._grab[1])

    def _release(self, e):
        try:
            with open(POS_PATH, "w", encoding="utf-8") as f:
                json.dump({"x": self.pos[0], "y": self.pos[1]}, f)
        except OSError:
            pass

    def quit(self):
        stop_wav()
        release_lock()
        self.root.destroy()

    # --- state ----------------------------------------------------------
    def _read_state(self, force=False):
        try:
            m = os.path.getmtime(STATE_PATH)
        except OSError:
            return
        if not force and m == self._state_mtime:
            return
        self._state_mtime = m
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                st = str(json.load(f).get("state", ""))
            self.brain.set_state(st, self.now())
        except Exception:
            pass

    # --- dialogue (background thread) -----------------------------------
    def _queue_loop(self):
        os.makedirs(QUEUE_DIR, exist_ok=True)
        os.makedirs(WORK_DIR, exist_ok=True)
        while True:
            self._read_state()
            if not self.speaking:
                items = read_queue(QUEUE_DIR)
                if items:
                    item = items[0]
                    st = item.get("state")
                    if st in STATES:
                        self.brain.set_state(str(st), self.now())
                    if item.get("event") == "celebrate":
                        try:
                            secs = float(item.get("seconds", 2.0))
                        except (TypeError, ValueError):
                            secs = 2.0
                        self.brain.celebrate(self.now(), secs)
                    self._speak(item)
            time.sleep(self.cfg["poll_ms"] / 1000.0)

    def _speak(self, item):
        text = str(item.get("text", "")).strip()
        src = item.get("_path")
        if src:
            try:
                os.remove(src)
            except OSError:
                pass
        if not text:
            return
        emotion = str(item.get("emotion", "normal"))
        wav_path = str(item.get("audio", "")) if item.get("audio") else ""
        try:
            if not wav_path or not os.path.exists(wav_path):
                wav_path = os.path.join(WORK_DIR, "line.wav")
                if self.cfg["tts"] == "voicevox":
                    synth_voicevox(text, wav_path, int(self.cfg["voicevox_speaker"]))
                elif self.cfg["tts"] == "sapi":
                    synth_sapi(text, wav_path)
                else:
                    wav_path = ""
            with open(NOW_PLAYING, "w", encoding="utf-8") as f:
                json.dump({"text": text, "emotion": emotion, "started_at": time.time()}, f, ensure_ascii=False)
            if wav_path and os.path.exists(wav_path):
                env, self.spc = wav_envelope(wav_path)
                peak = max(env) if env else 0.0
                # judge the mouth against this line's own loudness, so a quiet voice still moves it
                self.envelope = [v / peak for v in env] if peak > 0.02 else []
                self.duration = len(env) * self.spc
                log(f"speak: {len(text)} chars, {self.duration:.1f}s, peak {peak:.2f}")
                if not self.envelope:
                    log("speak: the synthesized audio is silent - check the voice (FOR_MUSE.md)")
            else:
                self.envelope, self.duration = [], min(1.0 + len(text) * 0.12, 8.0)
                log(f"speak: no audio, mouth timed by text ({self.duration:.1f}s)")
            self.brain.set_emotion(emotion if emotion != "normal" else None)
            self.brain.start_line(self.now())
            self.play_started = time.time()
            self.speaking = True
            if self.envelope or (wav_path and os.path.exists(wav_path)):
                try:
                    play_wav(wav_path)
                except Exception as e:  # no audio device: keep the mouth moving anyway
                    log(f"play error: {e}")
            while time.time() - self.play_started < self.duration + 0.15:
                time.sleep(0.05)
            stop_wav()
        except Exception as e:
            log(f"speak error: {e!r}")
        finally:
            try:
                os.remove(NOW_PLAYING)
            except OSError:
                pass
            self.speaking = False
            self.brain.set_emotion(None)

    # --- animation (main thread) ----------------------------------------
    def _tick(self):
        now = self.now()
        is_open = False
        if self.speaking:
            t = time.time() - self.play_started
            if self.envelope:
                is_open = mouth_open(self.envelope, self.spc, t, float(self.cfg["mouth_threshold"]))
            else:
                is_open = int(t * 3) % 2 == 0
        group, face, angle, y = self.brain.frame(now, self.speaking, is_open)
        key = (group, face, angle)
        frame = self.frames.get(key) or self.frames[(group, face, 0)]
        fade = group != self._last_group and self._last_group is not None
        self._last_group = group
        self.display.show(key, frame, y, self.pos, now, fade)
        self.root.after(16 if self.display.fade_t0 is not None else 30, self._tick)


def main():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # real pixels: no blurry upscale
        except Exception:
            pass
    if not acquire_lock():
        print("avatar_app is already running.")
        return
    try:
        cfg = load_config()
        manifest, frames = load_frames(os.path.join(BASE, cfg["avatar_dir"]))
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        if manifest is None:
            # never stand in with someone else's character: say what is missing
            from tkinter import messagebox
            messagebox.showinfo("デスクトップアバター",
                                "アバターの絵がまだ組み立てられていません。\n"
                                "あなたの Muse に「FOR_MUSE.md を読んで、これになって」と頼んでください。")
            return
        log(f"start: {manifest['width']}x{manifest['height']}, groups {sorted(manifest['groups'])}")
        AvatarApp(root, cfg, manifest, frames)
        root.mainloop()
    finally:
        release_lock()


if __name__ == "__main__":
    main()
