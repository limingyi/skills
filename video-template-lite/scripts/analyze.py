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


# ---------------------------------------------------------------- v1.2: 入场方向推断

def entrance_guess(video: str, st: float, dur: float, fps: float, crop: str | None) -> dict:
    """入场方向推断（非确定性，供 Agent 参考）: 对比入场早期帧与稳定帧，
    在差分掩码内暴力搜索最优平移 (dx,dy) → 内容位移方向。
    dx<0 = 内容左移（自右入场 slide-left）；dy<0 = 内容上移（slide-up）。
    """
    t0 = st + 0.12
    t1 = st + min(0.95, max(0.6, dur / 3))
    if t1 - t0 < 0.3:
        return {"guess": "unknown", "note": "场景过短，无法推断"}
    e = frame_signature(video, t0, crop, 256, 144)
    s = frame_signature(video, t1, crop, 256, 144)
    diff = np.abs(e - s)
    mask = (diff > 14).astype(np.float32)
    msum = max(float(mask.sum()), 1.0)
    base = float((diff * mask).sum() / msum)
    if float(mask.mean()) < 0.01 or base < 4:
        return {"guess": "none", "strength": round(base, 1), "note": "开场近乎静止（无位移入场）"}
    best = (0, 0, base)
    for dx in range(-72, 73, 8):
        for dy in range(-28, 29, 4):
            if dx == 0 and dy == 0:
                continue
            shifted = np.roll(np.roll(e, dy, axis=0), dx, axis=1)
            score = float((np.abs(shifted - s) * mask).sum() / msum)
            if score < best[2] - 1.0:
                best = (dx, dy, score)
    dx, dy, score = best
    improved = score < base * 0.72
    if improved and abs(dx) >= 14 and abs(dx) >= abs(dy):
        guess = "slide-left" if dx < 0 else "slide-right"
    elif improved and dy <= -8:
        guess = "slide-up"
    elif improved and dy >= 8:
        guess = "fade-down"
    else:
        guess = "fade-or-pop"
    return {"guess": guess, "dx": int(dx), "dy": int(dy),
            "strength": round(base, 1), "improvement": round(1 - score / max(base, 0.1), 2),
            "note": "非确定性推断，Agent 读帧确认后填写 anim.type"}


# ---------------------------------------------------------------- v1.2: 静音点吸附场景边界

def snap_bounds_to_silence(bounds: list[float], silences: list[tuple[float, float]],
                           min_dur: float = 0.8, tol: float = 0.6) -> tuple[list[float], list[dict]]:
    """场景内边界吸附到附近的旁白停顿（静音段中点）。
    命中条件: 边界落在静音段 ±tol 内且静音 ≥0.25s；同一段静音只吸附一次；
    吸附后不得产生 <min_dur 的场景。"""
    used: set[int] = set()
    out = list(bounds)
    corrections = []
    for i in range(1, len(out) - 1):
        b = out[i]
        hit = None
        for j, (s0, s1) in enumerate(silences):
            if j in used or s1 - s0 < 0.25:
                continue
            if s0 - tol <= b <= s1 + tol:
                hit = j
                break
        if hit is None:
            continue
        s0, s1 = silences[hit]
        nb = round((s0 + s1) / 2, 2)
        if abs(nb - b) > 0.05 and nb - out[i - 1] > min_dur and out[i + 1] - nb > min_dur:
            out[i] = nb
            used.add(hit)
            corrections.append({"boundary": b, "snappedTo": nb, "silence": [round(s0, 2), round(s1, 2)]})
    return out, corrections


# ---------------------------------------------------------------- v1.2: 本地 OCR 回填文案

_OCR_ENGINE = None


def ocr_available() -> bool:
    return ocr_engine() is not None


def ocr_engine():
    """本地 OCR（可选依赖 rapidocr）：不装则返回 None，功能优雅降级。"""
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        try:
            from rapidocr_onnxruntime import RapidOCR  # noqa: F401
            import logging
            logging.getLogger("rapidocr").setLevel(logging.ERROR)
            _OCR_ENGINE = RapidOCR()
        except Exception:
            try:
                from rapidocr import RapidOCR  # rapidocr ≥2.x
                import logging
                logging.getLogger("rapidocr").setLevel(logging.ERROR)
                _OCR_ENGINE = RapidOCR()
            except Exception:
                _OCR_ENGINE = False
    return _OCR_ENGINE or None


def ocr_frame(png: str) -> list[dict]:
    eng = ocr_engine()
    if not eng:
        return []
    res = eng(png)
    if isinstance(res, tuple):
        res = res[0]
    if res is None:
        return []
    items = []
    if isinstance(res, list):                      # rapidocr_onnxruntime v1: [[box4x2, text, score], ...]
        for box, text, score in res:
            items.append((box, str(text), float(score)))
    else:                                          # rapidocr v2: result.boxes/.txts/.scores
        for box, text, score in zip(res.boxes, res.txts, res.scores):
            items.append((box, str(text), float(score)))
    out = []
    for box, text, score in items:
        text = text.strip()
        if not text:
            continue
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
        out.append({"text": text, "score": round(score, 3),
                    "box": [round(min(xs)), round(min(ys)), round(max(xs)), round(max(ys))]})
    return out


def _iou(a, b) -> float:
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / max(ua, 1e-6)


def merge_ocr(frames_items: list[list[dict]]) -> list[dict]:
    """多帧 OCR 去重合并：同文本且位置 IoU>0.4 视为同一元素，保留最高分；按阅读顺序排序。"""
    merged: list[dict] = []
    for items in frames_items:
        for it in items:
            hit = next((m for m in merged if m["text"] == it["text"] and _iou(m["box"], it["box"]) > 0.4), None)
            if hit:
                hit["score"] = max(hit["score"], it["score"])
                hit["frames"] += 1
            else:
                merged.append({**it, "frames": 1})
    merged.sort(key=lambda m: (m["box"][1] // 30, m["box"][0]))
    return merged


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
    ap.add_argument("--no-ocr", action="store_true", help="跳过本地 OCR 文案回填")
    ap.add_argument("--ocr-frames", default="mid", help="参与 OCR 的抽帧标签，逗号分隔（默认 mid；可 start,mid,end）")
    ap.add_argument("--no-snap", action="store_true", help="禁用静音点吸附场景边界")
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
        snap_applied = False
    else:
        bounds = [0.0] + scene_cuts(args.video, args.threshold, args.fps, duration) + [round(duration, 2)]
        bounds = sorted(set(bounds))
        snap_applied = True
    has_audio = any(s["codec_type"] == "audio" for s in info["streams"])
    corrections = []
    if snap_applied and not args.no_snap and has_audio and len(bounds) > 2:
        # v1.2: 场景内边界吸附到旁白停顿（静音 ≥0.25s 且与边界距离 ≤0.6s）
        silences = silence_map(args.video, noise="-35dB", d=0.25)
        bounds, corrections = snap_bounds_to_silence(bounds, silences)
        if corrections:
            print(f"[analyze] 静音吸附: {len(corrections)} 处边界已对齐旁白停顿", flush=True)
    scenes = [(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1)]
    if not (1 <= len(scenes) <= 30):
        print(f"场景数异常: {len(scenes)}，请用 --scenes 手动指定边界", file=sys.stderr)
        return 2

    cw, ch = (int(v) for v in args.canvas.lower().split("x"))
    bg_dir = os.path.join(args.out, "assets", "bg")
    os.makedirs(bg_dir, exist_ok=True)

    report = {
        "schema": "vtl-analyze/2",
        "video": os.path.abspath(args.video), "sha256": sha256(args.video), "duration": round(duration, 3),
        "source": {"w": vs["width"], "h": vs["height"], "fps": vs["r_frame_rate"]},
        "crop": crop, "canvas": {"w": cw, "h": ch, "fps": args.fps},
        "scenes": [], "transitions": [], "caption": {}, "narration": [],
        "boundaryCorrection": corrections,
        "ocr": ({"available": False, "hint": "pip install rapidocr-onnxruntime（本地 OCR，自动回填 frames/ 中的文案与位置）"}
                if args.no_ocr or not ocr_available() else {"available": True, "frames": args.ocr_frames}),
    }
    ocr_on = (not args.no_ocr) and ocr_available()
    ocr_tags = [t.strip() for t in args.ocr_frames.split(",") if t.strip()]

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
        fw, fh = Image.open(paths["mid"]).size
        ocr_items = merge_ocr([ocr_frame(paths[t]) for t in ocr_tags if t in paths]) if ocr_on else []
        for it in ocr_items:   # 帧内像素 → 画布相对比例，方便映射布局 zone
            b = it["box"]
            it["ratio"] = [round(b[0] / fw, 3), round(b[1] / fh, 3), round(b[2] / fw, 3), round(b[3] / fh, 3)]
        report["scenes"].append({
            "id": sid, "start": st, "end": en, "duration": round(en - st, 2),
            "bg": bg, "bgStyle": "dots" if has_dots else "plain", "bgPng": f"assets/bg/bg-{sid}.png",
            "textStyle": text_style_probe(paths["mid"]),
            "captionProbe": caption_region_probe(paths["mid"]),
            "entrance": entrance_guess(args.video, st, en - st, args.fps, crop),
            "ocr": ocr_items,
            "ocrNote": "本地 OCR 自动回填；Agent 需校对错漏字并按语义分组为元素" if ocr_items else "",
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
    print(f"\n[analyze] 完成: {len(scenes)} 场景, 色板 {len(report['palette'])} 色, 转场 {len(report['transitions'])} 处, "
          f"静音吸附 {len(corrections)} 处 → {args.out}")
    if ocr_on:
        n_items = sum(len(s["ocr"]) for s in report["scenes"])
        print(f"[analyze] OCR 文案: {n_items} 条（Agent 校对错漏字并语义分组）")
    elif not report["ocr"]["available"]:
        print(f"[analyze] OCR 未启用: {report['ocr'].get('hint', '')}")
    print("[analyze] 下一步: Agent 读取 frames/ + ocr/entrance 字段回填 layout/elements/caption 后生成 template.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
