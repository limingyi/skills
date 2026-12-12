#!/usr/bin/env python
"""render_html.py — 默认渲染后端（Playwright + Canvas 时间线）。

管线: video-spec.json → 单页 HTML（vtl-core.js + engine.js 逐帧确定性渲染）
      → Playwright 逐帧截屏（浏览器本地优先: 系统 Chrome → Edge → 缓存 Chromium → 下载）
      → ffmpeg 合帧 → 复用 render.py 的混音链（旁白 adelay 对齐 + BGM ducking + loudnorm）

完整动效: 进入 18 / 退出 9 / 强调 10 / 转场 18 + 字幕 + 布局安全。
推荐经 vtl.py render 调用（自动先跑 validate + layout 质检）。

用法:
  python render_html.py --spec video-spec.json --out out.mp4 [--quality 90] [--keep-frames]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import render as ff  # noqa: E402  复用 run()/mix_audio()/ffprobe_dur()

ENGINE_PATH = os.path.join(HERE, "lib_html", "engine.js")
CORE_PATH = os.path.join(HERE, "lib_html", "vtl-core.js")
CAPTURE_JS = os.path.join(HERE, "node", "capture_frames.js")


def transitions_of(spec) -> tuple[dict, dict]:
    t = spec.get("transitions", {})
    return t.get("default", {"type": "fade", "duration": 0.4}), t.get("overrides", {})


def scene_starts(spec) -> tuple[list[float], float]:
    default_t, overrides = transitions_of(spec)
    scenes = spec["scenes"]
    starts = [0.0]
    for i in range(len(scenes) - 1):
        ov = overrides.get(str(i), default_t)
        starts.append(starts[i] + float(scenes[i]["duration"]) - float(ov["duration"]))
    total = starts[-1] + float(scenes[-1]["duration"])
    return starts, total


def build_html(spec, spec_dir: str) -> str:
    with open(CORE_PATH, encoding="utf-8") as fp:
        core = fp.read()
    with open(ENGINE_PATH, encoding="utf-8") as fp:
        engine = fp.read()
    clean = {k: v for k, v in spec.items() if not k.startswith("_")}
    spec_json = json.dumps(clean, ensure_ascii=False)
    engine = engine.replace("__SPEC_JSON__", spec_json)
    base_uri = f"file:///{spec_dir.replace(os.sep, '/')}/"
    return ("<!doctype html><html><head><meta charset='utf-8'>"
            f"<base href='{base_uri}'>"
            "<style>html,body{margin:0;padding:0;background:#000}canvas{display:block}</style></head>"
            "<body><canvas id='stage'></canvas><script>\n" + core + "\n</script><script>\n" + engine + "\n</script></body></html>")


def main() -> int:
    ap = argparse.ArgumentParser(description="HTML 后端渲染器（Playwright 逐帧）")
    ap.add_argument("--spec", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--quality", type=int, default=90, help="中间帧 JPEG 质量")
    ap.add_argument("--keep-frames", action="store_true")
    args = ap.parse_args()

    with open(args.spec, encoding="utf-8") as fp:
        spec = json.load(fp)
    base = os.path.dirname(os.path.abspath(args.spec))
    spec["_base"] = base
    for s in spec["scenes"]:
        s["_base"] = base

    starts, total = scene_starts(spec)
    fps = int(spec.get("canvas", {}).get("fps", 30))
    W = int(spec.get("canvas", {}).get("width", 1280))
    H = int(spec.get("canvas", {}).get("height", 720))

    tmp = tempfile.mkdtemp(prefix="vtl-html-")
    html_path = os.path.join(tmp, "index.html")
    with open(html_path, "w", encoding="utf-8") as fp:
        fp.write(build_html(spec, base))
    frames = os.path.join(tmp, "frames")

    print(f"[html] compile ok, duration {total:.2f}s, {int(total * fps)} frames @ {fps}fps", flush=True)
    node = "node"
    cap_cmd = [node, CAPTURE_JS, "--html", html_path, "--out", frames,
               "--fps", str(fps), "--quality", str(args.quality),
               "--w", str(W), "--h", str(H)]
    cap_log = ff.run(cap_cmd, timeout=5400)
    if cap_log.strip():
        print(cap_log.rstrip(), flush=True)

    silent = os.path.join(tmp, "video.mp4")
    ff.run(["ffmpeg", "-hide_banner", "-loglevel", "error",
            "-framerate", str(fps), "-i", os.path.join(frames, "f%05d.jpg"),
            "-c:v", "libx264", "-preset", "medium", "-crf", "18",
            "-pix_fmt", "yuv420p", "-r", str(fps), "-y", silent], timeout=1800)

    has_audio = bool(spec.get("bgm", {}).get("file")) or \
        any((s.get("narration") or {}).get("file") for s in spec["scenes"])
    if has_audio:
        ff.mix_audio(spec, starts, total, silent)
        final = silent.replace(".mp4", ".final.mp4")
    else:
        final = silent
    shutil.move(final, args.out)
    d = ff.ffprobe_dur(args.out)
    if not args.keep_frames:
        shutil.rmtree(tmp, ignore_errors=True)
    else:
        print(f"[html] frames kept at {frames}")
    print(f"[done] {args.out} ({d:.2f}s, 预期 {total:.2f}s, 偏差 {abs(d - total):.2f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
