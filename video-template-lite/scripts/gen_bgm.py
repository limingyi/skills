#!/usr/bin/env python
"""gen_bgm.py — video-template-lite 占位背景音乐生成器（零素材依赖）。

程序化合成"轻快企业风"BGM：和弦垫 + 琶音拨弦 + 低音 + 轻打点。
用途：出片前的占位校验音，正式发布请替换为正版曲库音源。

用法:
  python gen_bgm.py --duration 90 --bpm 108 --out bgm.mp3 [--style corporate|calm]
"""
from __future__ import annotations

import argparse
import subprocess
import tempfile
import wave

import numpy as np

SR = 44100

# 和弦级（C–G–Am–F 进行，单位 Hz）
CHORDS = {
    "C":  [261.63, 329.63, 392.00],
    "G":  [196.00, 246.94, 293.66],
    "Am": [220.00, 261.63, 329.63],
    "F":  [174.61, 220.00, 261.63],
}
PROGRESSION = ["C", "G", "Am", "F"]


def _t(dur: float) -> np.ndarray:
    return np.arange(int(dur * SR)) / SR


def pad_chord(freqs: list[float], dur: float) -> np.ndarray:
    """柔和和弦垫：正弦 + 8 音分失谐，慢起音包络。"""
    t = _t(dur)
    out = np.zeros_like(t)
    for f in freqs:
        out += np.sin(2 * np.pi * f * t) + np.sin(2 * np.pi * f * 1.005 * t)
    attack = min(0.35, dur * 0.3)
    env = np.minimum(t / attack, 1.0) * np.minimum((dur - t) / min(0.5, dur * 0.4), 1.0)
    env = np.clip(env, 0, 1)
    return out * env * 0.10


def pluck(freq: float, dur: float = 0.3) -> np.ndarray:
    """琶音拨弦：指数衰减正弦。"""
    env = np.exp(-_t(dur) / 0.16)
    return np.sin(2 * np.pi * freq * _t(dur)) * env * 0.32


def bass(freq: float, dur: float = 1.4) -> np.ndarray:
    env = np.exp(-_t(dur) / 0.9)
    return np.sin(2 * np.pi * freq / 2 * _t(dur)) * env * 0.30


def hat(dur: float = 0.05) -> np.ndarray:
    rng = np.random.default_rng(7)
    return rng.standard_normal(int(dur * SR)) * np.exp(-_t(dur) / 0.012) * 0.10


def add(mix: np.ndarray, start: int, arr: np.ndarray) -> None:
    """安全叠加：把 arr 裁剪到 mix 边界内再加。"""
    end = min(len(mix), start + len(arr))
    if 0 <= start < end:
        mix[start:end] += arr[:end - start]


def build(duration: float, bpm: float, style: str) -> np.ndarray:
    beat = 60.0 / bpm
    bar = beat * 4
    n = int(duration * SR)
    mix = np.zeros(n + SR * 4)
    chord_i = 0
    t_bar = 0.0
    while t_bar < duration:
        name = PROGRESSION[chord_i % len(PROGRESSION)]
        freqs = CHORDS[name]
        start = int(t_bar * SR)
        # 垫 + 低音
        add(mix, start, pad_chord(freqs, bar))
        add(mix, start, bass(freqs[0]))
        # 琶音（8 分音符，5 音型）
        arp = freqs + [freqs[0] * 2, freqs[1] * 2]
        step = beat / 2
        for k in range(8):
            f = arp[k % len(arp)]
            s = int((t_bar + k * step) * SR)
            add(mix, s, pluck(f))
            if style == "corporate" and k % 2 == 1:
                s2 = s + int(step * 0.5 * SR)
                add(mix, s2, hat())
        chord_i += 1
        t_bar += bar
    mix = np.tanh(mix * 0.9)  # 软削波防炸
    mix *= 0.45 / max(1e-6, np.max(np.abs(mix[:n])))
    # 首尾淡入淡出
    fade = int(1.5 * SR)
    mix[:fade] *= np.linspace(0, 1, fade)
    mix[n - fade:n] *= np.linspace(1, 0, fade)
    return mix[:n]


def write_wav(path: str, mono: np.ndarray) -> None:
    # 轻微立体声展宽（右声道延迟 6ms）
    delay = int(0.006 * SR)
    right = np.concatenate([np.zeros(delay), mono[:-delay]])
    stereo = np.stack([mono, right], axis=1)
    pcm = (stereo * 32767).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def main() -> int:
    for stream in (sys.stdout, sys.stderr):   # GBK 控制台兜底
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="生成占位 BGM")
    ap.add_argument("--duration", type=float, default=90.0, help="秒")
    ap.add_argument("--bpm", type=float, default=108.0)
    ap.add_argument("--style", choices=["corporate", "calm"], default="corporate")
    ap.add_argument("--out", required=True, help="输出 mp3 路径")
    args = ap.parse_args()
    mix = build(args.duration, args.bpm, args.style)
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        wav_path = tf.name
    write_wav(wav_path, mix)
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", wav_path,
                    "-codec:a", "libmp3lame", "-b:a", "160k", "-y", args.out], check=True)
    import os
    os.unlink(wav_path)
    print(f"BGM OK: {args.out} ({args.duration}s, {args.style}, {args.bpm}bpm)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
