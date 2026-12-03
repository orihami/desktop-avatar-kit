# avatar_core.py - queue reading and WAV amplitude envelope (stdlib only).
# GUI-free so it can be unit tested headless:  python avatar_core.py --selftest
import json
import os
import struct
import sys
import wave


def read_queue(queue_dir):
    """Return a list of dialogue dicts from *.json files in queue_dir, oldest first.

    Files still being written use the .part suffix and are ignored.
    Each item is the parsed JSON plus a '_path' key with the source file path.
    Unparseable files are renamed to *.bad so one bad file cannot jam the queue.
    """
    items = []
    if not os.path.isdir(queue_dir):
        return items
    names = sorted(n for n in os.listdir(queue_dir) if n.endswith(".json"))
    for name in names:
        path = os.path.join(queue_dir, name)
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or "text" not in data:
                raise ValueError("missing 'text'")
            data["_path"] = path
            items.append(data)
        except Exception:
            try:
                os.replace(path, path + ".bad")
            except OSError:
                pass
    return items


def wav_envelope(path, chunk_ms=50):
    """Peak amplitude (0.0-1.0) per chunk of a WAV file, for lip sync.

    Returns (envelope_list, seconds_per_chunk). Supports 8/16/24/32-bit PCM,
    mono or stereo (channels are max-pooled).
    """
    with wave.open(path, "rb") as w:
        n_channels = w.getnchannels()
        sampwidth = w.getsampwidth()
        framerate = w.getframerate()
        n_frames = w.getnframes()
        raw = w.readframes(n_frames)
    frames_per_chunk = max(1, int(framerate * chunk_ms / 1000))
    bytes_per_frame = sampwidth * n_channels
    total_chunks = (n_frames + frames_per_chunk - 1) // frames_per_chunk
    envelope = []
    max_val = float((1 << (sampwidth * 8 - 1)) - 1) if sampwidth > 1 else 127.0
    for c in range(total_chunks):
        start = c * frames_per_chunk * bytes_per_frame
        end = min(len(raw), start + frames_per_chunk * bytes_per_frame)
        peak = 0
        if sampwidth == 2:
            samples = struct.unpack("<%dh" % ((end - start) // 2), raw[start:end])
            for s in samples:
                a = -s if s < 0 else s
                if a > peak:
                    peak = a
        elif sampwidth == 1:
            for b in raw[start:end]:
                a = abs(b - 128)
                if a > peak:
                    peak = a
        else:  # 24/32-bit: approximate from the most significant bytes
            step = sampwidth
            for i in range(start, end - sampwidth + 1, step):
                s = int.from_bytes(raw[i:i + sampwidth], "little", signed=True)
                a = -s if s < 0 else s
                if a > peak:
                    peak = a
        envelope.append(min(1.0, peak / max_val))
    return envelope, chunk_ms / 1000.0


def mouth_open(envelope, sec_per_chunk, t_sec, threshold=0.12):
    """True if the mouth should be open at playback time t_sec."""
    if not envelope:
        return False
    idx = int(t_sec / sec_per_chunk)
    if idx >= len(envelope):
        return False
    return envelope[idx] >= threshold


def _selftest():
    import math
    import tempfile

    tmp = tempfile.mkdtemp(prefix="avatar_core_test_")
    qdir = os.path.join(tmp, "queue")
    os.makedirs(qdir)
    # a complete file and a still-writing .part file
    with open(os.path.join(qdir, "001.json"), "w", encoding="utf-8") as f:
        json.dump({"text": "こんにちは", "emotion": "smile"}, f, ensure_ascii=False)
    with open(os.path.join(qdir, "002.json.part"), "w", encoding="utf-8") as f:
        f.write('{"text": "writ')
    items = read_queue(qdir)
    assert len(items) == 1 and items[0]["text"] == "こんにちは", items
    assert items[0].get("emotion") == "smile"

    # synthetic wav: loud first half, silent second half
    wav_path = os.path.join(tmp, "test.wav")
    framerate = 8000
    with wave.open(wav_path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(framerate)
        frames = []
        for i in range(framerate):  # 1 second total
            amp = 12000 if i < framerate // 2 else 0
            v = int(amp * math.sin(2 * math.pi * 440 * i / framerate))
            frames.append(struct.pack("<h", v))
        w.writeframes(b"".join(frames))
    env, spc = wav_envelope(wav_path, chunk_ms=50)
    assert len(env) == 20, len(env)
    assert mouth_open(env, spc, 0.25) is True, env
    assert mouth_open(env, spc, 0.75) is False, env
    print("selftest OK: queue=1 item, envelope=20 chunks, lip sync opens/closes as expected")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
    else:
        print("avatar_core: run with --selftest, or import from avatar_app.")
