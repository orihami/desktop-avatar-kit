# avatar_brain.py - decides what the avatar looks like at each moment.
# No GUI, no I/O: given the time and what Muse is doing, it returns which
# drawing to show (group, face, tilt angle) and a small vertical offset.
# Principle (企画の意志.md): stand still; move only when it means something.
import math
import random

STATES = ("idle", "working", "thinking", "sleepy")
# tilt held per state when no drawn pose exists for it
STATE_TILT = {"idle": 0, "working": -1, "thinking": 4, "sleepy": 0}
TILT_STEP_S = 0.07  # one degree per step -> a lean takes ~0.3 s


class Brain:
    def __init__(self, manifest, rng=None):
        self.rng = rng or random.Random()
        self.groups = {g: set(v["faces"]) for g, v in manifest["groups"].items()}
        self.angles = sorted(manifest["angles"])
        self.state = "idle"
        self.state_since = 0.0
        self.celebrate_until = 0.0
        self.celebrate_from = 0.0
        self.emotion = None
        self.angle = 0
        self._angle_t = 0.0
        self.next_blink = 2.0
        self.blink_until = 0.0
        self.glance = None
        self.glance_until = 0.0
        self.next_glance = 8.0
        self.nod_at = -10.0
        self._was_open = False
        self._quiet_since = 0.0

    # --- inputs ---------------------------------------------------------
    def set_state(self, st, now):
        if st in STATES and st != self.state:
            self.state = st
            self.state_since = now

    def celebrate(self, now, seconds):
        self.celebrate_from = now
        self.celebrate_until = now + max(0.6, seconds)

    def set_emotion(self, name):
        self.emotion = name or None

    def start_line(self, now):
        """A new line of dialogue begins: one small nod."""
        self.nod_at = now
        self._quiet_since = now

    # --- output ---------------------------------------------------------
    def _group(self, now):
        if now < self.celebrate_until and "pose_celebrate" in self.groups:
            return "pose_celebrate"
        if self.emotion and "emotion_" + self.emotion in self.groups:
            return "emotion_" + self.emotion
        if "pose_" + self.state in self.groups:
            return "pose_" + self.state
        return "base"

    def frame(self, now, speaking=False, mouth_open=False):
        """-> (group, face, angle, y_offset)"""
        group = self._group(now)
        faces = self.groups[group]

        # blink: natural irregular interval; slower and longer when sleepy
        if self.state == "sleepy":
            gap, closed = (3.0, 6.0), 0.9
        elif self.state == "thinking":
            gap, closed = (3.5, 7.0), 0.14
        else:
            gap, closed = (2.4, 5.0), 0.12
        if now >= self.next_blink:
            self.blink_until = now + closed
            self.next_blink = now + closed + self.rng.uniform(*gap)
        blinking = now < self.blink_until

        # glance: only while quietly idle, or held to one side while thinking
        if speaking or self.state not in ("idle", "thinking") or now < self.celebrate_until:
            self.glance = None
            self.next_glance = max(self.next_glance, now + 4.0)
        elif self.state == "thinking":
            self.glance = "lookR"
            self.glance_until = now
            self.next_glance = now + self.rng.uniform(7.0, 14.0)
        else:
            if self.glance is None and now >= self.next_glance:
                self.glance = self.rng.choice(("lookL", "lookR"))
                self.glance_until = now + self.rng.uniform(1.8, 3.0)
            elif self.glance is not None and now >= self.glance_until:
                self.glance = None
                self.next_glance = now + self.rng.uniform(7.0, 14.0)

        # phrase starts (mouth opens after a pause) earn a small nod
        if speaking:
            if mouth_open and not self._was_open and now - self._quiet_since > 0.45:
                self.nod_at = now
            if mouth_open:
                self._quiet_since = now
        self._was_open = mouth_open and speaking

        talking = speaking and mouth_open
        if talking and blinking:
            face = "blink_talk" if "blink_talk" in faces else ("talk" if "talk" in faces else "idle")
        elif talking:
            face = "talk" if "talk" in faces else "idle"
        elif blinking:
            face = "blink" if "blink" in faces else "idle"
        elif self.glance and self.glance in faces:
            face = self.glance
        else:
            face = "idle"

        # tilt: only the plain drawing leans; drawn poses are shown as drawn
        target = STATE_TILT.get(self.state, 0) if group == "base" else 0
        if now < self.celebrate_until:
            target = 0
        target = min(self.angles, key=lambda a: abs(a - target))
        if self.angle != target and now - self._angle_t >= TILT_STEP_S:
            self.angle += 1 if target > self.angle else -1
            self._angle_t = now
        angle = self.angle if group == "base" else 0

        # vertical: still by default; a nod is a soft 4 px dip, a celebration hops
        y = 0.0
        t = now - self.nod_at
        if 0 <= t < 0.38:
            y += 4.0 * math.sin(math.pi * t / 0.38)
        if now < self.celebrate_until:
            tc = now - self.celebrate_from
            y -= 26.0 * abs(math.sin(math.pi * tc / 0.5))
        return group, face, angle, int(round(y))
