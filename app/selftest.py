# selftest.py - checks that need no screen:  python selftest.py
# PNG I/O, background keying, the frame builder, and the "stand still,
# move only when it means something" rules of avatar_brain.
import os
import random
import shutil
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles may not be UTF-8
except Exception:
    pass
sys.path.insert(0, BASE)
import avatar_core  # noqa: E402
from avatar_brain import Brain  # noqa: E402
from build_assets import build  # noqa: E402
from pngio import read_png, write_png  # noqa: E402

fails = 0


def ok(cond, name, detail=""):
    global fails
    print(("PASS " if cond else "FAIL ") + name + (f" - {detail}" if detail else ""))
    if not cond:
        fails += 1


def disc(w, h, cx, cy, r, bg, fg, eye_closed=False, mouth_open=False):
    """A simple test character on a flat background (anti-aliased edge)."""
    px = bytearray(w * h * 4)
    for y in range(h):
        for x in range(w):
            d = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
            a = max(0.0, min(1.0, r - d + 0.5))
            col = [int(fg[i] * a + bg[i] * (1 - a)) for i in range(3)]
            if a > 0.99:
                if abs(y - (cy - r // 3)) < (1 if eye_closed else 4) and abs(abs(x - cx) - r // 3) < 3:
                    col = [20, 20, 20]
                if mouth_open and abs(y - (cy + r // 3)) < 5 and abs(x - cx) < 6:
                    col = [20, 20, 20]
            px[(y * w + x) * 4:(y * w + x) * 4 + 4] = bytes(col + [255])
    return px


def test_build():
    tmp = tempfile.mkdtemp(prefix="avatar_selftest_")
    try:
        src = os.path.join(tmp, "src")
        os.makedirs(src)
        mag = (255, 0, 255)
        write_png(os.path.join(src, "idle.png"), 80, 80, disc(80, 80, 40, 44, 26, mag, (200, 180, 120)))
        write_png(os.path.join(src, "blink.png"), 80, 80, disc(80, 80, 40, 44, 26, mag, (200, 180, 120), eye_closed=True))
        write_png(os.path.join(src, "talk.png"), 80, 80, disc(80, 80, 40, 44, 26, mag, (200, 180, 120), mouth_open=True))
        w, h, px = read_png(os.path.join(src, "idle.png"))
        ok((w, h) == (80, 80) and px[3] == 255, "PNG の読み書き")
        out = os.path.join(tmp, "avatar")
        warn = build(src, out, 40, angles=(0, 2))
        ok(warn == 0, "差分が目と口だけなら要確認 0 件")
        ok(os.path.exists(os.path.join(out, "manifest.json")), "manifest.json ができる")
        ok(os.path.exists(os.path.join(out, "base.idle.2.bgra.z")), "傾きのフレームができる")
        import zlib
        import json
        man = json.load(open(os.path.join(out, "manifest.json"), encoding="utf-8"))
        fr = zlib.decompress(open(os.path.join(out, "base.idle.0.bgra.z"), "rb").read())
        ok(len(fr) == man["width"] * man["height"] * 4, "フレームの大きさが manifest と合う")
        ok(fr[3] == 0, "背景の色は透明になる")
        # no magenta left: in premultiplied BGRA, any pixel must not be pinker than its alpha allows
        pink = 0
        for o in range(0, len(fr), 4):
            b, g, r, a = fr[o], fr[o + 1], fr[o + 2], fr[o + 3]
            if a and r > g + 60 and b > g + 60:
                pink += 1
        ok(pink == 0, "縁にマゼンタが残らない", f"{pink} px")
        # a variant redrawn everywhere must be flagged
        write_png(os.path.join(src, "talk.png"), 80, 80, disc(80, 80, 43, 41, 30, mag, (120, 180, 200), mouth_open=True))
        ok(build(src, out, 40, angles=(0,)) >= 1, "顔以外まで描き変わった差分は要確認になる")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run(brain, t0, t1, dt=0.03, **kw):
    out = []
    t = t0
    while t < t1:
        out.append((t,) + brain.frame(t, **kw))
        t += dt
    return out


def test_brain():
    full = {"angles": [-2, -1, 0, 1, 2, 3, 4, 5],
            "groups": {"base": {"faces": ["idle", "blink", "talk", "blink_talk", "lookL", "lookR"]}}}
    b = Brain(full, random.Random(1))
    fr = run(b, 0, 60)
    ok(all(f[3] == 0 and f[4] == 0 for f in fr), "待機中は傾かず上下もしない（静かに佇む）")
    blinks = sum(1 for a, c in zip(fr, fr[1:]) if a[2] != "blink" and c[2] == "blink")
    ok(10 <= blinks <= 25, "瞬きは 2.4〜5 秒おき", f"{blinks} 回/60秒")
    glances = sum(1 for a, c in zip(fr, fr[1:]) if a[2] not in ("lookL", "lookR") and c[2] in ("lookL", "lookR"))
    ok(2 <= glances <= 8, "視線はたまに動く", f"{glances} 回/60秒")
    changes = sum(1 for a, c in zip(fr, fr[1:]) if a[1:] != c[1:])
    ok(changes < 120, "待機中の絵の切り替えは少ない（常時動かない）", f"{changes} 回/60秒")
    b.set_state("thinking", 60)
    fr = run(b, 60, 61)
    ok(fr[-1][3] == 4, "考え中は首をかしげる（4度）", str(fr[-1]))
    ok(max(abs(a[3] - c[3]) for a, c in zip(fr, fr[1:])) <= 1, "傾きは 1 度ずつなめらかに")
    ok(fr[-1][2] in ("lookR", "blink"), "考え中は視線を横に保つ")
    b.set_state("idle", 61)
    fr = run(b, 61, 62)
    ok(fr[-1][3] == 0 and fr[-1][2] in ("idle", "blink"), "待機に戻ると姿勢も視線も戻る", str(fr[-1]))
    # speaking: the mouth follows the audio, and a phrase start nods once
    b.start_line(62)
    fr = [(t,) + b.frame(t, speaking=True, mouth_open=(int(t * 5) % 2 == 0)) for t in [62 + i * 0.03 for i in range(60)]]
    ok(any(f[2] in ("talk", "blink_talk") for f in fr) and any(f[2] in ("idle", "blink") for f in fr), "話すと口が開閉する")
    ok(max(f[4] for f in fr) > 0 and max(f[4] for f in fr) <= 4, "話し始めに小さく頷く（4px まで）")
    b.celebrate(70, 2.0)
    fr = run(b, 70, 72)
    ok(min(f[4] for f in fr) < -15, "喜ぶと一瞬跳ねる")
    fr = run(b, 72.1, 74)
    ok(all(f[4] == 0 for f in fr), "喜びは一瞬で終わる")
    # drawn poses take over a state when they exist
    posed = {"angles": [0], "groups": {"base": {"faces": ["idle", "blink"]},
                                       "pose_working": {"faces": ["idle"]}}}
    b = Brain(posed, random.Random(2))
    b.set_state("working", 0)
    fr = run(b, 0, 10)
    ok(all(f[1] == "pose_working" for f in fr), "描いたポーズがあれば作業中はそれを出す")
    ok(all(f[2] == "idle" for f in fr), "ポーズに瞬きの絵がなければ無理に閉じない")


def test_stage():
    from vt_stage import Perch, Player

    class FakeClip:
        name, fps, loop = "working", 10.0, [2, 7]
    pl = Player({"working": FakeClip()})
    pl.want("working", 0.0)
    c, k, a = pl.step(0.15)
    ok(c is not None and 0 < a < 1, "動作は溶けて始まる", f"alpha {a:.2f}")
    c, k, a = pl.step(1.5)
    ok(a == 1.0 and 2 <= k <= 7, "始まったら繰り返しの範囲を回る", f"frame {k}")
    pl.want(None, 2.0)
    c, k, a = pl.step(2.15)
    ok(c is not None and a < 1, "やめるときも溶けて終わる")
    c, k, a = pl.step(2.4)
    ok(c is None, "溶け終わると体に戻る")
    # perch: quiet for a while -> hop onto the window in use, follow it, go home when it closes
    rects = {7: (100, 400, 900, 900)}
    pe = Perch((1800, 1000), wait_s=5.0)
    t = 0.0
    while t < 4.0:
        pe.update(t, True, 7, rects.get); t += 0.25
    ok(pe.target_hwnd is None, "静かになってすぐには窓に乗らない")
    while t < 8.0:
        pe.update(t, True, 7, rects.get); pe.offset(t); t += 0.25
    ok(pe.target_hwnd == 7, "しばらく静かだと使っている窓に乗る")
    mid = []
    pe2 = Perch((1800, 1000), wait_s=0.0)
    pe2.update(0.0, True, 7, rects.get)
    for i in range(20):
        mid.append(pe2.offset(i * 0.05)[1])
    ok(min(mid) < 400, "窓へは弧を描いて跳ぶ", f"最高点 y={min(mid):.0f}")
    while t < 10.0:
        pe.offset(t); pe.update(t, True, 7, rects.get); t += 0.25
    ok(abs(pe.ground[1] - 401) < 1 and 100 < pe.ground[0] < 900, "窓の上辺に立つ", str(pe.ground))
    rects[7] = (300, 300, 1100, 800)
    pe.update(t, True, 7, rects.get)
    ok(abs(pe.ground[1] - 301) < 1, "窓が動くとついていく")
    del rects[7]
    pe.update(t + 0.25, True, None, rects.get)
    for i in range(40):
        pe.offset(t + 0.3 + i * 0.05)
    ok(pe.target_hwnd is None and pe.ground == (1800, 1000), "窓が閉じると元の場所へ戻る")
    rects[8] = (100, 400, 900, 900)
    pe.dropped(t + 3, (500, 700))
    for i in range(40):
        pe.update(t + 3 + i * 0.25, True, 8, rects.get)
    ok(pe.target_hwnd is None and pe.ground == (500, 700), "ドラッグで置いた後はしばらくそこにいる")



def test_seat_rules():
    """Which windows she may sit on, and seating her by hand (drag & drop)."""
    from vt_stage import Perch, drop_target, window_ok
    work = (0, 0, 1920, 1040)
    need_sit, need_stand = 180, 370  # seat -> top of head when sitting / feet -> top of head standing

    def win(rect, **kw):
        d = {"visible": True, "minimized": False, "maximized": False, "rect": rect, "work": work}
        d.update(kw)
        return d
    # (a) room for the sitting pose (but not for standing): she sits
    w_ok = win((300, 240, 1300, 900))
    ok(window_ok(w_ok, work, need_sit) == (300, 240, 1300, 900), "座っても顔が見切れない窓には座れる（立ち姿の分は要らない）")
    infos = {5: w_ok}
    pe = Perch((1800, 1000), wait_s=2.0)
    t = 0.0
    while t < 6.0:
        pe.update(t, True, 5, lambda h: window_ok(infos.get(h), work, need_sit)); pe.offset(t); t += 0.25
    ok(pe.target_hwnd == 5 and abs(pe.ground[1] - 241) < 1, "顔が見切れない窓には自動で座る", str(pe.ground))
    # (b) face would be cut off (the case from the real desktop: top edge 78px from the top)
    w_cut = win((300, 78, 1300, 900))
    ok(window_ok(w_cut, work, need_sit) is None, "顔が見切れる窓には座らない（上端が画面上から78px）")
    infos = {6: w_cut}
    pe = Perch((1800, 1000), wait_s=2.0)
    for i in range(40):
        pe.update(i * 0.25, True, 6, lambda h: window_ok(infos.get(h), work, need_sit))
    ok(pe.target_hwnd is None and pe.ground == (1800, 1000), "顔が見切れる窓には自動でも乗らない")
    # (c) maximized / minimized / hidden / tiny windows
    ok(window_ok(win((300, 400, 1300, 900), maximized=True), work, need_sit) is None, "最大化した窓には座らない")
    ok(window_ok(win((0, 0, 1920, 1040)), work, need_sit) is None, "画面いっぱいの窓（実質の最大化）にも座らない")
    ok(window_ok(win((300, 400, 1300, 900), minimized=True), work, need_sit) is None, "最小化した窓には座らない")
    ok(window_ok(win((300, 400, 1300, 900), visible=False), work, need_sit) is None, "隠れた窓には座らない")
    ok(window_ok(win((300, 400, 500, 900)), work, need_sit) is None, "幅の小さすぎる窓には座らない")
    ok(window_ok(None, work, need_sit) is None, "閉じた窓には座らない")
    # (d) drag & drop onto a window's top edge
    front = (11, win((900, 600, 1500, 1000)))
    back = (12, win((200, 300, 1200, 900)))
    zoomed = (13, win((0, 0, 1920, 1040), maximized=True))
    wins = [front, back]
    ok(drop_target(wins, (500, 290), work, need_sit) == (12, (200, 300, 1200, 900)), "窓の上端あたりで離すとその窓が選ばれる")
    ok(drop_target(wins, (1000, 610), work, need_sit) == (11, (900, 600, 1500, 1000)), "重なっていても手前の窓の上端が選ばれる")
    ok(drop_target(wins, (1000, 700), work, need_sit) is None, "窓の中ほどで離すと普通の置き場所")
    ok(drop_target(wins, (500, 120), work, need_sit) is None, "窓から離れた所で離すと普通の置き場所")
    ok(drop_target([zoomed], (500, 10), work, need_sit) is None, "最大化した窓の上で離しても座らない")
    ok(drop_target([(14, win((200, 60, 1200, 900)))], (500, 60), work, need_sit) is None,
       "顔が見切れる窓の上で離しても座らない")
    infos = {12: back[1], 7: win((100, 500, 900, 1000))}
    rect = lambda h: window_ok(infos.get(h), work, need_sit)  # noqa: E731
    pe = Perch((1800, 1000), wait_s=1.0)
    pe.drag(0.0, (600, 500))
    ok(pe.home == (1800, 1000), "ドラッグ中は元の場所（home）を覚えたまま")
    pe.drop(0.1, (500, 290), 12, infos[12]["rect"])
    ok(pe.target_hwnd == 12 and pe.manual and pe.ground == (500, 301), "窓の上へドラッグして離すと座る（離した所の上端）", str(pe.ground))
    t = 0.2
    while t < 10.0:
        pe.update(t, True, 7, rect); pe.offset(t); t += 0.25
    ok(pe.target_hwnd == 12, "手で座らせている間は、別の窓へ自動で乗り換えない")
    infos[12] = win((400, 350, 1400, 950))
    pe.update(t, True, 7, rect)
    ok(pe.ground == (700, 351), "手で座らせた窓が動くとついていく", str(pe.ground))
    infos[12] = win((400, 350, 1400, 950), maximized=True)
    pe.update(t + 0.25, True, 7, rect)
    for i in range(40):
        pe.offset(t + 0.3 + i * 0.05)
    ok(pe.target_hwnd is None and not pe.manual and pe.ground == (1800, 1000), "最大化されたら元の場所へ戻る")
    infos[12] = back[1]
    pe.drop(t + 3, (500, 290), 12, infos[12]["rect"])
    infos[12] = win((200, 300, 1200, 900), minimized=True)
    pe.update(t + 3.25, True, 12, rect)
    for i in range(40):
        pe.offset(t + 3.3 + i * 0.05)
    ok(pe.target_hwnd is None and pe.ground == (1800, 1000), "最小化されたら元の場所へ戻る")
    infos[12] = back[1]
    pe.drop(t + 6, (500, 290), 12, infos[12]["rect"])
    del infos[12]
    pe.update(t + 6.25, True, None, rect)
    for i in range(40):
        pe.offset(t + 6.3 + i * 0.05)
    ok(pe.target_hwnd is None and pe.ground == (1800, 1000), "閉じたら元の場所へ戻る")
    infos[12] = back[1]
    pe.drop(t + 9, (500, 290), 12, infos[12]["rect"])
    pe.drag(t + 9.5, (1500, 900))
    pe.drop(t + 9.6, (1500, 900))
    ok(pe.target_hwnd is None and not pe.manual and pe.home == (1500, 900), "ドラッグで引き離すと解除され、そこが新しい home")
    for i in range(40):
        pe.update(t + 10 + i * 0.25, True, 12, rect)
    ok(pe.target_hwnd is None, "引き離した後はしばらく自動でも乗らない")


def test_size():
    import json
    import vt_app
    ok(vt_app.SIZES["中"] == 0.38 and vt_app.SIZES["小"] < 0.38 < vt_app.SIZES["大"], "大きさは 小・中（今の 0.38）・大")
    # the room she needs comes from the drawing: anchor (seat) -> first visible row
    class C:
        tex, anchor, loop, kind = 16, [8, 12], [0, 1], "seat"
        frames = [b"", b""]

        def frame(self, k):
            px = bytearray(16 * 16 * 4)
            top = 3 if k == 0 else 5
            for y in range(top, 13):
                px[(y * 16 + 8) * 4 + 3] = 255
            return bytes(px)
    ok(vt_app.clip_height(C()) == 9, "座り姿の高さ＝座る点から頭の上端まで（動きの中で一番高い所）")
    tmp = tempfile.mkdtemp(prefix="avatar_cfg_")
    old = vt_app.A.CONFIG_PATH
    try:
        vt_app.A.CONFIG_PATH = os.path.join(tmp, "config.json")
        with open(vt_app.A.CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump({"tts": "voicevox", "vt_scale": 0.38}, f)
        vt_app.save_config_value("vt_scale", 0.28)
        cfg = json.load(open(vt_app.A.CONFIG_PATH, encoding="utf-8"))
        ok(cfg == {"tts": "voicevox", "vt_scale": 0.28}, "選んだ大きさは config.json に保存され、他の設定は残る", str(cfg))
        ok(vt_app.A.load_config()["vt_scale"] == 0.28, "再起動後も保存した大きさで読み込まれる")
    finally:
        vt_app.A.CONFIG_PATH = old
        shutil.rmtree(tmp, ignore_errors=True)


def test_perch_calm():
    """v0.7.2: on a window she sits quietly - the sitting clip plays slower, the body sways less."""
    import json
    import vt_app
    from vt_motion import Motion
    from vt_stage import Player

    class Sit:
        name, fps, loop = "sitting", 15.0, [0, 10 ** 6]

    class Work:
        name, fps, loop = "working", 15.0, [0, 10 ** 6]
    sp = vt_app.PERCH_CLIP_SPEED
    ok(0.55 <= sp <= 0.65, "座り部品の速さの初期値は 0.55〜0.65 倍", str(sp))
    ok(0.0 < vt_app.PERCH_SWAY_SCALE <= 0.5, "窓の上の体の揺れの初期値は半分以下で、0（止める）ではない", str(vt_app.PERCH_SWAY_SCALE))
    clips = {"sitting": Sit(), "working": Work()}
    slow = Player(clips, {"sitting": sp})
    plain = Player(clips)
    slow.want("sitting", 0.0)
    plain.want("sitting", 0.0)
    ks, kp = slow.step(4.0)[1], plain.step(4.0)[1]
    ok(kp == 60 and abs(ks - 60 * sp) <= 1, "窓の上では座り部品がゆっくり進む", f"4秒で {ks} コマ（元の速さ {kp} コマ）")
    w = Player(clips, {"sitting": sp})
    w.want("working", 0.0)
    ok(w.step(4.0)[1] == 60, "座り以外の部品（作業中など）は速さを変えない")

    class Rig:
        rest = [0.0, 0.0]

    def amp(calm):
        m = Motion(Rig(), random.Random(3))
        m.set_calm(calm)
        m.calm = calm
        br, sw, ln = [], [], []
        t = 0.0
        for _ in range(int(60 / 0.033)):
            p = m.pose(t, 0.033)
            br.append(abs(p["breath"]))
            sw.append(abs(p["sway"]))
            ln.append(abs(p["lean"]))
            t += 0.033
        return max(br), max(sw), max(ln)
    full, calm = amp(1.0), amp(vt_app.PERCH_SWAY_SCALE)
    ok(all(0 < c <= 0.5 * f + 1e-9 for c, f in zip(calm, full)),
       "窓の上では呼吸・横揺れ・上体の傾きが半分以下（止まりはしない）",
       "呼吸 {:.4f}/{:.4f} 横揺れ {:.2f}/{:.2f} 傾き {:.2f}/{:.2f}".format(calm[0], full[0], calm[1], full[1], calm[2], full[2]))
    m = Motion(Rig(), random.Random(3))
    m.set_calm(0.4)
    m.pose(0.0, 0.033)
    ok(0.9 < m.calm < 1.0, "揺れの大きさは急に変わらず、なめらかに弱まる", f"{m.calm:.3f}")
    # the two numbers can be tuned in config.json (the owner's feel decides)
    tmp = tempfile.mkdtemp(prefix="avatar_cfg_")
    old = vt_app.A.CONFIG_PATH
    try:
        vt_app.A.CONFIG_PATH = os.path.join(tmp, "config.json")
        with open(vt_app.A.CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump({"perch_clip_speed": 0.5, "perch_sway_scale": 0.3}, f)
        got = vt_app.perch_calm(vt_app.A.load_config())
        ok(got == (0.5, 0.3), "速さと揺れの大きさは config.json で変えられる", str(got))
        ok(vt_app.perch_calm({}) == (vt_app.PERCH_CLIP_SPEED, vt_app.PERCH_SWAY_SCALE), "書いていなければ初期値")
        ok(vt_app.perch_calm({"perch_clip_speed": 0, "perch_sway_scale": 5}) == (0.1, 1.0), "おかしな値は範囲に収める")
    finally:
        vt_app.A.CONFIG_PATH = old
        shutil.rmtree(tmp, ignore_errors=True)
    src = open(os.path.join(BASE, "vt_app.py"), encoding="utf-8").read()
    ok("perch_calm(cfg)" in src and '{"sitting": self.perch_clip_speed}' in src and "set_calm(self.perch_sway_scale" in src,
       "アプリは config の値で座り部品の速さと揺れを決める")


def test_drop_overlap():
    """v0.8: dropping her so the lower half of her body overlaps a window seats her."""
    import random as _r
    from vt_stage import DROP_ABOVE, Perch, drop_rules, drop_target, lower_zone
    work = (0, 0, 1920, 1040)
    need_sit = 180
    box = (-180, -370, 180, 0)  # her drawn body relative to the feet (360 x 370 px)

    def win(rect, **kw):
        d = {"visible": True, "minimized": False, "maximized": False, "rect": rect, "work": work}
        d.update(kw)
        return d
    W = (12, win((200, 300, 1200, 900)))
    ok(lower_zone((500, 600), box) == (320, 415.0, 680, 600), "下半分 = 縦の中心から足元まで、横は体の幅", str(lower_zone((500, 600), box)))
    ok(drop_target([W], (500, 300), work, need_sit, box) == (12, (200, 300, 1200, 900)), "上端ぴったりに足元で座る")
    ok(drop_target([W], (500, 300 - DROP_ABOVE), work, need_sit, box) == (12, (200, 300, 1200, 900)),
       "従来どおり上端の少し上（90px）で離しても座る")
    ok(drop_target([W], (500, 480), work, need_sit, box) == (12, (200, 300, 1200, 900)),
       "中心より下だけ窓に重なると座る（足元は上端より180px下）")
    ok(drop_target([W], (500, 1100), work, need_sit, box) is None, "上半分だけ重なる（窓の下にいる）なら座らない")
    ok(drop_target([W], (700, 800), work, need_sit, box) == (12, (200, 300, 1200, 900)),
       "キャラ全体が窓の内側深くでも座る（下半分が重なっている）")
    ok(drop_target([W], (1600, 600), work, need_sit, box) is None, "全く重ならないなら座らない（普通の置き場所）")
    ok(drop_target([W], (1300, 600), work, need_sit, box) == (12, (200, 300, 1200, 900)),
       "足元は窓の外でも、体の下半分が横から重なれば座る")
    zoomed = (13, win((0, 0, 1920, 1040), maximized=True))
    ok(drop_target([zoomed], (700, 800), work, need_sit, box) is None, "最大化した窓に重ねても座らない")
    ok(drop_target([zoomed, W], (700, 800), work, need_sit, box) is None, "最大化した窓の後ろの窓にも座らない（見えていない）")
    front = (11, win((900, 600, 1500, 1000)))
    ok(drop_target([front, W], (850, 700), work, need_sit, box) == (11, (900, 600, 1500, 1000)),
       "2つの窓に重なれば手前の窓に座る")
    cut = (14, win((200, 60, 1200, 900)))
    ok(drop_target([cut], (700, 800), work, need_sit, box) is None, "顔が見切れる窓に重ねても座らない")
    # screen edges
    left = (15, win((0, 300, 800, 900)))
    ok(drop_target([left], (-100, 600), work, need_sit, box) == (15, (0, 300, 800, 900)), "画面の左端で半分はみ出していても座る")
    off = (16, win((-400, 300, 500, 900)))
    hit = drop_target([off], (-50, 600), work, need_sit, box)
    ok(hit == (16, (0, 300, 500, 900)), "画面の外にはみ出た窓は、見えている部分の上端に座る", str(hit))
    pe = Perch((1800, 1000))
    pe.drop(0.0, (-50, 600), hit[0], hit[1])
    ok(pe.ground[0] >= 0, "座る位置は画面の中（左端の外にはならない）", str(pe.ground))
    pe = Perch((1800, 1000))
    pe.drop(0.0, (700, 800), 12, W[1]["rect"])
    ok(pe.ground == (700, 301), "内側深くで離したら、離した横位置のまま上端に座る", str(pe.ground))
    ok(drop_target([(17, win((300, 500, 1300, 900)))], (500, 1040), work, need_sit, box) == (17, (300, 500, 1300, 900)),
       "画面の下端に立たせても、下半分が窓の下の方に重なれば座る")
    ok(drop_target([(17, win((300, 500, 1300, 900)))], (500, 1100), work, need_sit, box) is None,
       "画面の下端の外で、下半分が窓に重ならなければ座らない")
    # shares of her size: scale the whole desktop and her together -> the same answer
    # (away from the v0.7.1 band, which is in screen px on purpose)
    def scaled(k):
        wk = tuple(v * k for v in work)
        return [(12, dict(W[1], rect=tuple(v * k for v in W[1]["rect"]), work=wk))], wk
    same = True
    for dx in (-700, -500, 0, 500, 700, 860):
        for dy in (-400, -200, 300, 650, 800):
            r1 = drop_target(scaled(1)[0], (500 + dx, 300 + dy), work, need_sit, box) is None
            ws, wk = scaled(1.6)
            r2 = drop_target(ws, ((500 + dx) * 1.6, (300 + dy) * 1.6), wk, need_sit * 1.6,
                             tuple(v * 1.6 for v in box)) is None
            same &= r1 == r2
    ok(same, "判定はキャラの大きさに対する割合（画面ごと大きさを変えても同じ結果）")
    ok(drop_target([W], (500, 300 + 185 + 10), work, need_sit, box, frm=0.9) == (12, (200, 300, 1200, 900)),
       "perch_drop_from を変えると下側の範囲が変わる")
    ok(drop_target([W], (1300, 600), work, need_sit, box, min_overlap=0.5) is None,
       "perch_drop_min_overlap で少しだけの重なりは数えない")
    ok(drop_rules({}) == (0.5, 0.0) and drop_rules({"perch_drop_from": 2, "perch_drop_min_overlap": -1}) == (1.0, 0.0),
       "config の値は範囲に収める（書いていなければ 0.5 と 0）")
    # the v0.7.1 rule is a subset: wherever it seats her, v0.8 seats her on the same window
    rng = _r.Random(3)
    bad = 0
    for _ in range(3000):
        ws = []
        for k in range(rng.randint(1, 3)):
            l = rng.randint(-200, 1500); t = rng.randint(0, 900)
            ws.append((k, win((l, t, l + rng.randint(200, 900), t + rng.randint(150, 700)),
                              maximized=rng.random() < 0.1)))
        at = (rng.randint(-100, 2000), rng.randint(0, 1100))
        s = rng.uniform(0.5, 1.5)
        old = drop_target(ws, at, work, need_sit)
        new = drop_target(ws, at, work, need_sit, tuple(v * s for v in box))
        if old is not None and new != old:
            bad += 1
    ok(bad == 0, "従来の上端の判定で座る置き方は、新しい判定でも同じ窓に座る（3000通り）", f"{bad} 件違う")
    src = open(os.path.join(BASE, "vt_app.py"), encoding="utf-8").read()
    ok("self.char_box, self.drop_from, self.drop_min_overlap" in src, "アプリは体の矩形と config の割合で判定する")


def test_clip_integrity():
    """v0.8: a frames.bin broken in transfer (same size, wrong bytes) is found and left out."""
    import hashlib
    import json
    import struct
    import zlib
    from vt_stage import load_clips, verify_frames
    tex = 4
    frames = [bytes([k]) * (tex * tex * 4) for k in range(3)]
    blob = b"".join(struct.pack("<I", len(z)) + z for z in (zlib.compress(f) for f in frames))
    meta = {"format": 1, "name": "x", "fps": 15, "frames": 3, "tex": tex, "size": [4, 4], "anchor": [2, 4],
            "loop": [0, 2], "bytes": len(blob), "sha256": hashlib.sha256(blob).hexdigest()}
    ok(verify_frames(blob, meta) is None, "正しい frames.bin は通る")
    bad = bytearray(blob)
    bad[len(bad) // 2] ^= 0x55
    ok(verify_frames(bytes(bad), meta) is not None, "同じ大きさで中身が壊れた frames.bin を見抜く（sha256）")
    ok(verify_frames(blob[:-5], meta) is not None, "途中で切れた frames.bin を見抜く（大きさ）")
    old = {k: v for k, v in meta.items() if k not in ("bytes", "sha256")}
    ok(verify_frames(blob, old) is None, "sha256 の無い古い部品も、正しければ通る")
    p = verify_frames(bytes(bad), old)
    ok(p is not None and "コマ" in p, "sha256 の無い古い部品でも、壊れたコマを展開して見抜く", str(p))
    tmp = tempfile.mkdtemp()
    try:
        for name, data in (("good", blob), ("broken", bytes(bad))):
            os.makedirs(os.path.join(tmp, name))
            with open(os.path.join(tmp, name, "frames.bin"), "wb") as f:
                f.write(data)
            with open(os.path.join(tmp, name, "action.json"), "w", encoding="utf-8") as f:
                json.dump(dict(meta, name=name), f)
        logs = []
        clips = load_clips(tmp, logs.append)
        ok(sorted(clips) == ["good"] and any("broken" in m for m in logs),
           "壊れた部品は読み込まず、ログに残す（アプリは落ちない）", str(logs))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_generic_size():
    """v0.8: sizes follow the character, not the first avatar's numbers."""
    import vt_app
    ok(abs(vt_app.screen_scale(0.38, 960) - 0.38) < 1e-9, "高さ 960 のリグでは vt_scale がそのまま（今のアバターは変わらない）")
    ok(abs(vt_app.screen_scale(0.38, 640) * 640 - 0.38 * 960) < 1e-6, "低い解像度で作ったリグも、画面上の高さは同じ")
    ok(abs(vt_app.screen_scale(0.38, 960, 144) - 0.57) < 1e-9, "画面の拡大率 150% では 1.5 倍")
    ok(vt_app.alpha_bbox(bytes([0, 0, 0, 0] * 4 + [9, 9, 9, 255] + [0, 0, 0, 0] * 11), 4) == (0, 1, 1, 2),
       "体の矩形は絵の透明でない所から測る")


def test_ask_mailbox():
    """v1.0.2: tap-to-ask goes to a mailbox; the answer is written by the owner's Muse."""
    import json
    import re
    import tempfile
    import threading
    import urllib.request
    import importlib.util
    here = os.path.dirname(os.path.abspath(__file__))
    src = open(os.path.join(here, "vt_app.py"), encoding="utf-8").read()
    urls = re.findall(r'"ask_url",\s*"([^"]+)"', src)
    ok(bool(urls) and all(u.startswith(("http://127.0.0.1:", "http://localhost:")) for u in urls),
       "ask_url の既定に個人のアドレスを書かない", str(urls))
    ok("/answer/" in src, "アプリは id で返事を待つ（ポーリング）")
    relay = os.path.join(os.path.dirname(here), "ask-relay", "ask_mailbox.py")
    ok(os.path.isfile(relay), "郵便箱 ask_mailbox.py がある")
    if not os.path.isfile(relay):
        return
    rsrc = open(relay, encoding="utf-8").read()
    ok("subprocess" not in rsrc and "claude" not in rsrc.lower().replace("claude-", ""),
       "郵便箱は自分で答えない（AI を呼ばない）")
    spec = importlib.util.spec_from_file_location("ask_mailbox", relay)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    ok(m.HOST in ("127.0.0.1", os.environ.get("ASK_HOST")), "郵便箱の既定は 127.0.0.1", m.HOST)
    box = tempfile.mkdtemp(prefix="askbox-")
    srv = m.make_server("127.0.0.1", 0, box)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    try:
        req = urllib.request.Request(base + "/ask", data=json.dumps({"q": "テスト", "src": "pc"}).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            qid = json.loads(r.read().decode("utf-8"))["id"]
        with urllib.request.urlopen(base + "/answer/" + qid, timeout=5) as r:
            ok(json.loads(r.read().decode("utf-8")).get("status") == "pending", "答えが置かれるまでは pending")
        ok([x["q"] for x in m.pending(box)] == ["テスト"], "Muse は --pending で未回答の質問を見られる")
        m.write_answer(qid, "こたえ", box)
        with urllib.request.urlopen(base + "/answer/" + qid, timeout=5) as r:
            res = json.loads(r.read().decode("utf-8"))
        ok(res == {"status": "done", "a": "こたえ"}, "Muse の答えが届く", str(res))
        ok(m.pending(box) == [], "答えた質問は未回答の一覧から消える")
        ok(m.lookup("../etc", box) is None, "id の形でないものは受け付けない")
    finally:
        srv.shutdown()
        srv.server_close()


if __name__ == "__main__":
    test_build()
    test_brain()
    test_stage()
    test_seat_rules()
    test_drop_overlap()
    test_clip_integrity()
    test_generic_size()
    test_size()
    test_perch_calm()
    test_ask_mailbox()
    try:
        avatar_core._selftest()
    except AssertionError as e:
        ok(False, "avatar_core", str(e))
    print("fails:", fails)
    sys.exit(1 if fails else 0)
