# vt_motion.py - Live2D-like motion for a mesh rig (Python standard library only).
#
# The picture is one continuous mesh; each motion moves mesh points by its own
# smooth weight, so nothing is ever cut apart:
#   breath  - the chest rises and falls (everything above the hips rides on it)
#   head    - slow tilt / nod around the neck; hanging hair follows at the top
#   turn    - eyes and mouth slide a little sideways = the face turns (parallax)
#   hairL/R - hair bends from its roots, a damped spring lagging behind the head
#   ahoge   - the antenna on top, a springier spring
#   eye0/1  - blink (squash) and gaze (slide)
#   mouth   - opens with the voice
#   arm     - the raised arm, only for a wave
import json
import math
import random
from array import array


def _noise(t, seeds):
    """Smooth, non-repeating wander in about [-1, 1] (sum of slow sines)."""
    return sum(math.sin(t * 2 * math.pi / p + ph) * a for p, ph, a in seeds)


class Spring:
    def __init__(self, k, damp):
        self.k, self.damp = k, damp
        self.x = 0.0
        self.v = 0.0

    def step(self, target, dt):
        # semi-implicit Euler in small substeps: stable at any frame rate
        n = max(1, int(dt / 0.004))
        h = dt / n
        for _ in range(n):
            self.v += (-self.k * (self.x - target) - self.damp * self.v) * h
            self.x += self.v * h
        return self.x


class Rig:
    def __init__(self, path):
        with open(path, "r", encoding="utf-8") as f:
            r = json.load(f)
        self.tex = r["tex"]
        self.rest = array("f", r["verts"])
        self.tris = array("I", r["tris"])
        self.n = len(self.rest) // 2
        self.d = {}
        for name, d in r["deformers"].items():
            self.d[name] = (d["pivot"], array("I", d["idx"]), array("f", d["w"]))
        self.mouth_half_h = r["deformers"].get("mouth", {}).get("half_h", 6.0)
        xs = self.rest[0::2]
        ys = self.rest[1::2]
        self.bbox = (min(xs), min(ys), max(xs), max(ys))
        # motion sizes in px (gaze, nod, face turn, hair wave) are written for a
        # character 960 texture px tall; unit scales them to this rig's character
        self.char_h = float(r.get("char_h") or 960.0)
        self.unit = self.char_h / 960.0


class Motion:
    """Decides the pose each frame and deforms the mesh."""

    def __init__(self, rig, rng=None):
        self.rig = rig
        self.rng = rng or random.Random()
        r = self.rng.random
        self.seed_head = [(7.3, r() * 6, 0.55), (11.9, r() * 6, 0.3), (19.1, r() * 6, 0.15)]
        self.seed_turn = [(9.7, r() * 6, 0.6), (15.3, r() * 6, 0.4)]
        self.seed_wind = [(5.1, r() * 6, 0.6), (8.3, r() * 6, 0.4)]
        self.seed_wind2 = [(6.7, r() * 6, 0.6), (9.9, r() * 6, 0.4)]
        self.hairL = Spring(26.0, 3.2)
        self.hairR = Spring(22.0, 2.8)
        self.ahoge = Spring(60.0, 3.0)
        self.head_s = Spring(30.0, 9.0)    # head follows its target smoothly
        self.nod_s = Spring(90.0, 14.0)
        self.gaze_x = Spring(400.0, 38.0)  # saccades: fast, no wobble
        self.gaze_y = Spring(400.0, 38.0)
        self.mouth = 0.0
        self.state = "idle"
        self.talk_level = 0.0
        self.next_blink = 2.0
        self.blink_t0 = -10.0
        self.next_saccade = 1.5
        self.sacc = (0.0, 0.0)
        self.nod_at = -10.0
        self.wave_t0 = -10.0
        self.wave_len = 0.0
        self.prev_head = 0.0
        self.out = array("f", rig.rest)
        self.seed_body = [(8.9, r() * 6, 0.6), (13.7, r() * 6, 0.4)]
        self.lean_s = Spring(14.0, 6.0)
        self.prev_lean = 0.0
        self.wave_amp = 0.5
        self.calm_target = 1.0  # 1 = normal idle motion; perched on a window it is set lower
        self.calm = 1.0         # follows calm_target slowly so the change is never a jump

    # --- inputs ---------------------------------------------------------------
    def set_state(self, st):
        self.state = st

    def set_voice(self, level):
        """0..1 loudness of the voice right now (0 when silent)."""
        self.talk_level = level

    def set_calm(self, scale):
        """Scale of the idle body motion (breath, sway, lean, head wander); 1 = normal."""
        self.calm_target = max(0.0, min(1.0, scale))

    def nod(self, t):
        self.nod_at = t

    def wave(self, t, seconds=1.8):
        self.wave_t0, self.wave_len = t, seconds

    # --- pose -----------------------------------------------------------------
    def pose(self, t, dt):
        st = self.state
        self.calm += (self.calm_target - self.calm) * min(1.0, dt * 1.2)
        cs = self.calm
        # breath: ~4 s, a touch deeper when idle
        breath = cs * math.sin(t * 2 * math.pi / 3.9)
        p = {"breath": 0.009 * breath}
        # head wander + state lean
        lean = {"thinking": 3.5, "working": -1.5, "sleepy": 3.0}.get(st, 0.0)
        head_t = lean + cs * 1.6 * _noise(t, self.seed_head)
        head = self.head_s.step(head_t, dt)
        # the upper body leans and sways too (the whole figure, not just the head)
        lean_t = {"thinking": 1.2, "working": -1.0, "sleepy": 1.5}.get(st, 0.0) + cs * 1.4 * _noise(t, self.seed_body)
        lean = self.lean_s.step(lean_t, dt)
        lean_vel = (lean - self.prev_lean) / max(dt, 1e-3)
        self.prev_lean = lean
        p["lean"] = lean
        p["sway"] = cs * 0.5 * _noise(t + 3.0, self.seed_body)
        head_vel = (head - self.prev_head) / max(dt, 1e-3)
        self.prev_head = head
        p["head"] = head
        down = {"working": 5.0, "sleepy": 4.0}.get(st, 0.0)
        nt = t - self.nod_at
        nod_kick = 7.0 * math.sin(math.pi * nt / 0.32) if 0 <= nt < 0.32 else 0.0
        p["nod"] = self.nod_s.step(down + nod_kick, dt)
        turn = cs * 2.2 * _noise(t, self.seed_turn) + {"thinking": 3.0}.get(st, 0.0)
        p["turn"] = turn
        # hair: lags behind the head (inertia) and drifts in a slow breeze
        swing = -0.5 * (head + lean) - 0.035 * (head_vel + lean_vel)
        p["hairL"] = self.hairL.step(swing + 1.3 * _noise(t, self.seed_wind), dt)
        p["hairR"] = self.hairR.step(swing + 1.3 * _noise(t, self.seed_wind2), dt)
        # a slow wave running down the strands (flowing hair), stronger when the body moves
        self.wave_amp += (min(1.0, 0.45 + 0.12 * abs(lean_vel) + 0.06 * abs(head_vel)) - self.wave_amp) * min(1.0, dt * 1.5)
        p["hair_wave_amp"] = self.wave_amp
        p["hair_wave_ph"] = t * 2 * math.pi / 2.6
        p["ahoge"] = self.ahoge.step(-2.5 * head - 0.08 * head_vel - 1.2 * p["nod"], dt)
        # gaze: quick saccades held for a while; thinking looks up and aside
        if t >= self.next_saccade:
            if st == "thinking":
                self.sacc = (5.0, -6.0)
            elif st == "working":
                self.sacc = (self.rng.uniform(-3, 3), 4.0)
            else:
                self.sacc = (self.rng.choice((-1, 1)) * self.rng.uniform(2, 6), self.rng.uniform(-2, 2)) \
                    if self.rng.random() < 0.55 else (0.0, 0.0)
            self.next_saccade = t + self.rng.uniform(1.2, 3.5)
        p["gx"] = self.gaze_x.step(self.sacc[0] + 0.5 * turn, dt)
        p["gy"] = self.gaze_y.step(self.sacc[1], dt)
        # blink: quick close, short hold, slower open; sometimes a double blink
        if t >= self.next_blink:
            self.blink_t0 = t
            gap = self.rng.uniform(2.5, 5.5) * (1.6 if st == "thinking" else 1.0)
            self.next_blink = t + (0.35 if self.rng.random() < 0.12 else gap)
        bt = t - self.blink_t0
        if bt < 0.07:
            close = bt / 0.07
        elif bt < 0.11:
            close = 1.0
        elif bt < 0.24:
            close = 1.0 - (bt - 0.11) / 0.13
        else:
            close = 0.0
        if st == "sleepy":
            close = max(close, 0.55)
        p["blink"] = close * close * (3 - 2 * close)
        # mouth: fast attack, slower release, so it reads as speech not flicker
        tgt = self.talk_level
        k = 0.55 if tgt > self.mouth else 0.22
        self.mouth += (tgt - self.mouth) * min(1.0, k * dt * 60)
        p["mouth"] = self.mouth
        # wave (celebrate / greet)
        wt = t - self.wave_t0
        p["arm"] = 0.8 * breath
        if 0 <= wt < self.wave_len:
            env = math.sin(math.pi * wt / self.wave_len)
            p["arm"] -= env * (3.5 + 3.5 * math.sin(wt * 2 * math.pi / 0.55))  # waves outward, away from the head
        # limits measured with the fold check (no mesh triangle may flip)
        p["gx"] *= 1.0 - 0.6 * p["blink"]  # eyes do not wander while shut
        p["gy"] *= 1.0 - 0.6 * p["blink"]
        for k, lim in (("lean", 3.0), ("hairL", 2.8), ("hairR", 2.8), ("arm", 7.0), ("head", 4.5), ("ahoge", 14.0), ("nod", 8.0), ("gx", 5.0), ("gy", 5.0)):
            p[k] = max(-lim, min(lim, p[k]))
        return p

    # --- mesh -----------------------------------------------------------------
    def deform(self, p):
        rig = self.rig
        rest = rig.rest
        out = self.out
        out[:] = rest
        D = rig.d
        u = rig.unit
        if u != 1.0:  # px motions scale with the character (angles and ratios do not need to)
            p = dict(p, gx=p["gx"] * u, gy=p["gy"] * u, nod=p["nod"] * u, turn=p["turn"] * u)

        def rot(name, deg):
            if name not in D or abs(deg) < 1e-4:
                return
            (px, py), idx, w = D[name]
            a = math.radians(deg)
            for i, wi in zip(idx, w):
                c, s = math.cos(a * wi), math.sin(a * wi)
                x = out[2 * i] - px
                y = out[2 * i + 1] - py
                out[2 * i] = px + c * x - s * y
                out[2 * i + 1] = py + s * x + c * y

        # 1) local motions on the flat picture
        for k, name in enumerate(("eye0", "eye1")):
            if name not in D:
                continue
            (cx, cy), idx, w = D[name]
            sy = 1.0 - 0.9 * p["blink"]
            sx = 1.0 + 0.2 * p["blink"]
            for i, wi in zip(idx, w):
                x, y = out[2 * i], out[2 * i + 1]
                out[2 * i] = x + wi * ((x - cx) * (sx - 1) + p["gx"])
                out[2 * i + 1] = y + wi * ((y - cy) * (sy - 1) + p["gy"])
        if "mouth" in D:
            (cx, cy), idx, w = D["mouth"]
            m = p["mouth"]
            hh = rig.mouth_half_h
            push = 1.45 * hh * m  # lips part: upper edge up, lower edge down
            for i, wi in zip(idx, w):
                x, y = out[2 * i], out[2 * i + 1]
                f = max(-1.0, min(1.0, (y - cy) / hh))
                out[2 * i] = x + wi * (-(x - cx) * 0.15 * m + 0.6 * p["turn"])
                out[2 * i + 1] = y + wi * f * push
        if "turn" in D:
            _, idx, w = D["turn"]
            dx = p["turn"]
            for i, wi in zip(idx, w):
                out[2 * i] += wi * dx
        rot("hairL", p["hairL"])
        rot("hairR", p["hairR"])
        amp = p.get("hair_wave_amp", 0.0) * 16.0 * u
        wl = 95.0 * u
        if amp:
            for k, name in enumerate(("hairL", "hairR")):
                if name not in D:
                    continue
                (rx, ry), idx, w = D[name]
                ph = p["hair_wave_ph"] + k * 1.7
                for i, wi in zip(idx, w):
                    # travels from root to tip: tips swing later and further
                    out[2 * i] += wi * amp * math.sin(ph - (rig.rest[2 * i + 1] - ry) / wl)
        rot("ahoge", p["ahoge"])
        rot("arm", p["arm"])
        # 2) the head tilts and nods (carrying the face and the hair roots)
        rot("head", p["head"])
        if "head" in D and p["nod"]:
            _, idx, w = D["head"]
            for i, wi in zip(idx, w):
                out[2 * i + 1] += wi * p["nod"]
        # 3) the upper body leans from the hips (head and hair ride along)
        rot("breath", p.get("lean", 0.0))
        # 4) breathing lifts everything above the hips
        if "breath" in D:
            (px, py), idx, w = D["breath"]
            e = p["breath"]
            for i, wi in zip(idx, w):
                out[2 * i + 1] = py + (out[2 * i + 1] - py) * (1 + e * wi)
        # 5) the whole figure sways a little over the feet
        sw = math.radians(p.get("sway", 0.0))
        if sw:
            c, s_ = math.cos(sw), math.sin(sw)
            fx = (rig.bbox[0] + rig.bbox[2]) / 2
            fy = rig.bbox[3]
            for i in range(rig.n):
                x = out[2 * i] - fx
                y = out[2 * i + 1] - fy
                out[2 * i] = fx + c * x - s_ * y
                out[2 * i + 1] = fy + s_ * x + c * y
        return out
