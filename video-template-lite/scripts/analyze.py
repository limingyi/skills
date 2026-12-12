#!/usr/bin/env python
"""analyze.py — video-template-lite 测量层（视频 → 模板的自动化部分）。

职责（确定性，可脚本化）:
  probe → cropdetect → 场景切点 + 转场类型/时长估计 → 逐场景抽帧（首/中/尾）
  → 场景背景色/全局色板 → 文字样式采样（标题区亮度/描边/阴影）→ 字幕区检测
  → 音轨切片 → 模板骨架 template.json（版式/文案/槽位由 Agent 读帧回填）

视觉理解（版式分类、文案抄录、元素清单）不在本脚本内——Agent 读取 frames/ 后填写。

用法:
  python analyze.py --video in.mp4 --out <template-dir> [--scenes 3.0,5.7,...] [--crop w:h:x:y]
                   [--threshold 0.35] [--canvas 1280x720] [--json]
退出码: 0 成功 / 1 环境或输入错误 / 2 契约错误
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from statistics import median

try:
    from PIL import Image, ImageDraw
    import numpy as np
except ImportError:
    print("需要 Pillow 与 numpy（DSH bundled Python 自带）", file=sys.stderr)
    sys.exit(1)

SR = 44100
DOT_SPACING, DOT_RADIUS, DOT_ALPHA = 36, 2.5, 80


# ---------------------------------------------------------------- ffmpeg 封装

def run(cmd: list[str], timeout: int = 300) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout)
    if p.returncode != 0:
        tail = "\n".join((p.stderr or "").splitlines()[-8:])
        raise RuntimeError(f"cmd failed ({p.returncode}): {' '.join(cmd[:5])}…\n{tail}")
    return p.stdout


def ff_stderr(cmd: list[str], timeout: int = 300) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout)
    return p.stderr or ""


def probe(video: str) -> dict:
    out = run(["ffprobe", "-v", "error", "-show_entries",
               "format=duration:stream=codec_type,codec_name,width,height,r_frame_rate",
               "-of", "json", video])
    return json.loads(out)


def detect_crop(video: str, sample_at: float = 10.0, limit: int = 24) -> str | None:
    err = ff_stderr(["ffmpeg", "-hide_banner", "-ss", str(sample_at), "-t", "2", "-i", video,
                     "-vf", f"cropdetect=limit={limit}:round=2", "-f", "null", "-"], 120)
    last = None
    for line in err.splitlines():
        if "crop=" in line and "cropdetect" in line:
            seg = line.split("crop=")[-1].strip()
            if seg and not seg.startswith("0:0"):
                last = seg
    return last


def scene_cuts(video: str, threshold: float, fps: float, duration: float) -> list[float]:
    err = ff_stderr(["ffmpeg", "-hide_banner", "-i", video,
                     "-vf", f"select='gt(scene,{threshold})',metadata=print", "-an", "-f", "null", "-"], 600)
    cuts = []
    for line in err.splitlines():
        if "pts_time:" in line:
            try:
                cuts.append(float(line.split("pts_time:")[-1].strip()))
            except ValueError:
                pass
    merged: list[float] = []
    for t in cuts:
        if not merged or t - merged[-1] > max(0.5, 3 / fps):
            merged.append(round(t, 2))
    return merged


def grab(video: str, t: float, out_png: str, crop: str | None = None) -> str:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{max(0, t):.3f}", "-i", video, "-frames:v", "1"]
    if crop:
        cmd += ["-vf", f"crop={crop}"]
    cmd += ["-y", out_png]
    run(cmd, 60)
    return out_png


def frame_signature(video: str, t: float, crop: str | None, w: int = 64, h: int = 36) -> np.ndarray:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{max(0, t):.3f}", "-i", video, "-frames:v", "1"]
    vf = []
    if crop:
        vf.append(f"crop={crop}")
    vf.append(f"scale={w}:{h}")
    cmd += ["-vf", ",".join(vf), "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    p = subprocess.run(cmd, capture_output=True, timeout=60)
    return np.frombuffer(p.stdout[-w * h:], dtype=np.uint8).reshape(h, w).astype(np.float32)


# ---------------------------------------------------------------- 视觉测量

def hexc(rgb) -> str:
    return "#%02X%02X%02X" % tuple(int(max(0, min(255, round(v)))) for v in rgb)


def sample_bg(frame_png: str, patch=(16, 16, 110, 110)) -> str:
    im = Image.open(frame_png).convert("RGB").crop(patch)
    px = np.asarray(im).reshape(-1, 3)
    return hexc(np.median(px, axis=0))


def global_palette(frames: list[str], k: int = 8) -> list[str]:
    """全片主色板（量化众数，稳定且无需 sklearn）。"""
    hist: dict[tuple[int, int, int], int] = {}
    for f in frames:
        a = np.asarray(Image.open(f).convert("RGB").resize((96, 54))).astype(np.uint16)
        q = (a // 32) * 32 + 16
        for r, g, b in map(tuple, q.reshape(-1, 3)):
            hist[(r, g, b)] = hist.get((r, g, b), 0) + 1
    top = sorted(hist.items(), key=lambda kv: -kv[1])[:k]
    return [hexc(c) for c, _ in top]


def luminance(rgb) -> float:
    r, g, b = rgb
    return (0.299 * r + 0.587 * g + 0.114 * b) / 255


def text_style_probe(frame_png: str, title_box=(0.0, 0.03, 1.0, 0.24)) -> dict:
    """标题区文字样式: 亮度对比 → 深色/浅色字; 边缘梯度强度 → 推断描边/阴影。"""
    im = Image.open(frame_png).convert("RGB")
    W, H = im.size
    x0, y0, x1, y1 = int(title_box[0] * W), int(title_box[1] * H), int(title_box[2] * W), int(title_box[3] * H)
    crop = im.crop((x0, y0, x1, y1))
    a = np.asarray(crop).astype(np.float32)
    lum = 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]
    gx = np.abs(np.diff(lum, axis=1))
    strong = (gx > 90).mean()
    hi, lo = np.percentile(lum, 95), np.percentile(lum, 5)
    text_is_light = (255 - hi) < lo            # 若接近白的像素比接近黑的多 → 浅色字
    return {
        "colorGuess": "#FFFFFF" if text_is_light else "#1F1F1F",
        "contrast": round(float(hi - lo), 1),
        "edgeDensity": round(float(strong), 4),
        "hasStrokeOrShadow": bool(strong > 0.04),
        "note": "深色背景+强边缘 → 可能有描边/投影; 由 Agent 读帧确认",
    }


def caption_region_probe(frame_png: str) -> dict:
    """字幕区探测: 画面下方 25% 区域内，统计高对比文字行的存在性。"""
    im = Image.open(frame_png).convert("L")
    W, H = im.size
    band = np.asarray(im.crop((int(W * 0.1), int(H * 0.72), int(W * 0.9), int(H * 0.95)))).astype(np.float32)
    gx = np.abs(np.diff(band, axis=1))
    row_edge = (gx > 100).mean(axis=1)
    rows = int((row_edge > 0.08).sum())
    return {"textRows": rows, "likelyCaption": bool(rows >= 6 and rows <= 60)}


def transition_guess(video: str, t_cut: float, fps: float, crop: str | None) -> dict:
    """在切点前后 ±0.5s 采样帧差曲线，推断转场类型与时长。
    硬切: 单帧差尖峰; 溶解: 多帧中差; 滑动: 差持续且左右列不对称; 其它 → fade 兜底。
    """
    step = 1 / fps
    ts = [t_cut + k * step for k in range(-int(fps * 0.4), int(fps * 0.4) + 1)]
    sigs = [frame_signature(video, t, crop) for t in ts]
    diffs = [float(np.abs(sigs[i] - sigs[i - 1]).mean()) for i in range(1, len(sigs))]
    peak = max(diffs) if diffs else 0
    above = [d for d in diffs if d > peak * 0.35 and d > 6]
    span = len(above)
    if peak < 6:
        kind, dur = "fade", 0.3
    elif span <= 2:
        kind, dur = "cut", 0.0
    elif span <= 8:
        # 检查左右半区差异是否持续同向 → slide
        left = [float(np.abs(sigs[i][:, :32] - sigs[i - 1][:, :32]).mean()) for i in range(1, len(sigs))]
        right = [float(np.abs(sigs[i][:, 32:] - sigs[i - 1][:, 32:]).mean()) for i in range(1, len(sigs))]
        asym = abs(float(np.mean(left)) - float(np.mean(right)))
        kind = "slideleft" if asym > 4 and max(diffs) > 30 else "fade"
        dur = round(span / fps, 2)
    else:
        kind, dur = "fade", round(min(1.0, span / fps), 2)
    return {"type": kind, "duration": dur, "peakDiff": round(peak, 1), "frames": span}


def make_dots_bg(bg_hex: str, out_png: str, size: tuple[int, int], spacing=DOT_SPACING,
                 radius=DOT_RADIUS, alpha=DOT_ALPHA, dots="stagger") -> str:
    im = Image.new("RGB", size, bg_hex)
    ov = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    for row, y in enumerate(range(0, size[1] + spacing, spacing)):
        x0 = spacing // 2 if (dots == "stagger" and row % 2) else 0
        for x in range(x0, size[0] + spacing, spacing):
            d.ellipse((x - radius, y - radius, x + radius, y + radius), fill=(255, 255, 255, alpha))
    Image.alpha_composite(im.convert("RGBA"), ov).convert("RGB").save(out_png)
    return out_png


def make_plain_bg(bg_hex: str, out_png: str, size: tuple[int, int]) -> str:
    Image.new("RGB", size, bg_hex).save(out_png)
    return out_png


def dots_detected(frame_png: str, bg_hex: str) -> bool:
    """背景是否为点阵: 与纯色底的残差呈周期性小亮点。"""
    im = np.asarray(Image.open(frame_png).convert("RGB").resize((160, 90))).astype(np.int16)
    bg = np.array([int(bg_hex[i:i + 2], 16) for i in (1, 3, 5)], dtype=np.int16)
    resid = (im - bg)
    bright = (resid.sum(axis=2) > 90)
    frac = bright.mean()
    return 0.01 < frac < 0.12


# ---------------------------------------------------------------- 音频

def slice_audio(video: str, segments: list[tuple[str, float, float]], out_dir: str) -> list[str]:
    os.makedirs(out_dir, exist_ok=True)
    files = []
    for name, st, en in segments:
        out = os.path.join(out_dir, f"{name}.m4a")
        run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{st:.3f}", "-to", f"{en:.3f}", "-i", video,
             "-vn", "-c:a", "aac", "-b:a", "128k", "-y", out], 120)
        files.append(out)
    return files


def silence_map(video: str, noise: str = "-35dB", d: float = 0.4) -> list[tuple[float, float]]:
    err = ff_stderr(["ffmpeg", "-hide_banner", "-i", video, "-af", f"silencedetect=noise={noise}:d={d}", "-f", "null", "-"], 300)
    starts = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", err)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", err)]
    return list(zip(starts, ends))


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- 主流程

def main() -> int:
    for stream in (sys.stdout, sys.stderr):   # GBK 控制台兜底
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="video-template-lite 测量层")
    ap.add_argument("--video", required=True)
    ap.add_argument("--out", required=True, help="模板输出目录")
    ap.add_argument("--scenes", help="逗号分隔的场景边界秒（含首尾）；缺省自动检测")
    ap.add_argument("--crop", help="内容裁切区 w:h:x:y；缺省自动 cropdetect")
    ap.add_argument("--threshold", type=float, default=0.35)
    ap.add_argument("--canvas", default="1280x720")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--skip-transitions", action="store_true", help="跳过转场推断（加速）")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if not os.path.isfile(args.video):
        print(f"视频不存在: {args.video}", file=sys.stderr)
        return 1
    try:
        run(["ffmpeg", "-version"], 10)
    except Exception as e:  # noqa: BLE001
        print(f"ffmpeg 不可用: {e}", file=sys.stderr)
        return 1

    os.makedirs(args.out, exist_ok=True)
    frames_dir = os.path.join(args.out, "frames")
    os.makedirs(frames_dir, exist_ok=True)

    info = probe(args.video)
    duration = float(info["format"]["duration"])
    vs = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    if not vs:
        print("无视频流", file=sys.stderr)
        return 2
    crop = args.crop or detect_crop(args.video)
    if args.scenes:
        bounds = sorted({round(float(x), 2) for x in args.scenes.split(",")})
    else:
        bounds = [0.0] + scene_cuts(args.video, args.threshold, args.fps, duration) + [round(duration, 2)]
        bounds = sorted(set(bounds))
    scenes = [(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1)]
    if not (1 <= len(scenes) <= 30):
        print(f"场景数异常: {len(scenes)}，请用 --scenes 手动指定边界", file=sys.stderr)
        return 2

    cw, ch = (int(v) for v in args.canvas.lower().split("x"))
    bg_dir = os.path.join(args.out, "assets", "bg")
    os.makedirs(bg_dir, exist_ok=True)

    report = {
        "schema": "vtl-analyze/1",
        "video": os.path.abspath(args.video), "sha256": sha256(args.video), "duration": round(duration, 3),
        "source": {"w": vs["width"], "h": vs["height"], "fps": vs["r_frame_rate"]},
        "crop": crop, "canvas": {"w": cw, "h": ch, "fps": args.fps},
        "scenes": [], "transitions": [], "caption": {}, "narration": [],
    }

    for i, (st, en) in enumerate(scenes, 1):
        sid = f"scene-{i:02d}"
        mid = round((st + en) / 2, 2)
        paths = {}
        for tag, t in (("start", st + min(0.25, (en - st) / 4)), ("mid", mid), ("end", en - min(0.25, (en - st) / 4))):
            paths[tag] = grab(args.video, t, os.path.join(frames_dir, f"{sid}-{tag}.png"), crop)
        bg = sample_bg(paths["mid"])
        has_dots = dots_detected(paths["mid"], bg)
        bg_png = os.path.join(bg_dir, f"bg-{sid}.png")
        if has_dots:
            make_dots_bg(bg, bg_png, (cw, ch))
        else:
            make_plain_bg(bg, bg_png, (cw, ch))
        report["scenes"].append({
            "id": sid, "start": st, "end": en, "duration": round(en - st, 2),
            "bg": bg, "bgStyle": "dots" if has_dots else "plain", "bgPng": f"assets/bg/bg-{sid}.png",
            "textStyle": text_style_probe(paths["mid"]),
            "captionProbe": caption_region_probe(paths["mid"]),
            "frames": {k: os.path.relpath(v, args.out).replace(os.sep, "/") for k, v in paths.items()},
            "layout": None, "elements": [],     # ← Agent 读帧后填写
        })

    report["palette"] = global_palette([s and os.path.join(args.out, f"frames/{s['id']}-mid.png") for s in report["scenes"]])
    cap_any = [s for s in report["scenes"] if s["captionProbe"]["likelyCaption"]]
    report["caption"] = {
        "hasSourceCaption": len(cap_any) >= max(1, len(report["scenes"]) // 2),
        "scenesWithCaption": [s["id"] for s in cap_any],
        "defaultIfMissing": "白字 + 深色描边(0.12em)，字号 = 正文字号，置于安全区底部上方 8%",
    }

    if not args.skip_transitions and len(scenes) > 1:
        for i in range(len(scenes) - 1):
            t_cut = scenes[i][1]
            report["transitions"].append({"index": i, "at": t_cut, **transition_guess(args.video, t_cut, args.fps, crop)})

    # 音频
    narr_dir = os.path.join(args.out, "assets", "narration")
    segs = [(s["id"], s["start"], s["end"]) for s in report["scenes"]]
    has_audio = any(s["codec_type"] == "audio" for s in info["streams"])
    if has_audio:
        report["narration"] = [os.path.relpath(p, args.out).replace(os.sep, "/") for p in slice_audio(args.video, segs, narr_dir)]
        ref = os.path.join(args.out, "assets", "bgm-reference.m4a")
        run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{scenes[0][0]:.3f}", "-to", f"{scenes[-1][1]:.3f}", "-i", args.video,
             "-vn", "-c:a", "aac", "-b:a", "160k", "-y", ref], 120)
        report["bgm"] = {"reference": "assets/bgm-reference.m4a", "pureMusicSegments": silence_map(args.video) and [] or [],
                         "note": "若无纯净音乐段，渲染时用自选 BGM 填充 theme.bgm.file"}
    else:
        report["bgm"] = {"reference": None, "note": "源视频无音轨"}

    with open(os.path.join(args.out, "analyze-report.json"), "w", encoding="utf-8") as fp:
        json.dump(report, fp, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\n[analyze] 完成: {len(scenes)} 场景, 色板 {len(report['palette'])} 色, 转场 {len(report['transitions'])} 处 → {args.out}")
    print("[analyze] 下一步: Agent 读取 frames/ 回填 layout/elements/caption 后生成 template.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
