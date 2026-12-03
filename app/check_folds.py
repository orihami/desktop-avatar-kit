# check_folds.py - after rig_build.py: run the motion for minutes and make sure
# no mesh triangle ever flips (a flip = the picture folding over itself).
#   python check_folds.py avatar_vt          (needs numpy; build-time only)
import math
import os
import random
import sys

import numpy as np

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
from vt_motion import Motion, Rig  # noqa: E402


def scene(m, t):
    t = t % 24
    if 6.0 <= t < 11.0:
        tt = t - 6.0
        m.set_voice(max(0.0, math.sin(tt * 2 * math.pi * 3.1)) if (tt % 2.2) < 1.6 else 0.0)
        if (tt % 2.2) < 1 / 30:
            m.nod(t)
    else:
        m.set_voice(0.0)
    m.set_state("thinking" if 12.0 <= t < 16.5 else "working" if 16.5 <= t < 18.5 else "idle")
    if abs(t - 19.0) < 1 / 60:
        m.wave(t)


def main():
    rig = Rig(os.path.join(sys.argv[1] if len(sys.argv) > 1 else os.path.join(BASE, "avatar_vt"), "rig.json"))
    T = np.array(rig.tris).reshape(-1, 3)
    R = np.array(rig.rest).reshape(-1, 2)

    def area(P):
        a, b, c = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
        return (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])

    A0 = area(R)
    total = 0
    for seed in range(4):
        m = Motion(rig, random.Random(seed))
        flips = 0
        for f in range(60 * 30):
            t = f / 30
            scene(m, t)
            r = area(np.array(m.deform(m.pose(t, 1 / 30))).reshape(-1, 2)) / A0
            flips += int((r <= 0).sum())
        print(f"seed {seed}: folded triangles {flips}")
        total += flips
    print("OK: the picture never folds" if total == 0 else f"NG: {total} folds - soften the weights or lower the motion limits")
    sys.exit(1 if total else 0)


if __name__ == "__main__":
    main()
