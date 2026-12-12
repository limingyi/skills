#!/usr/bin/env python
"""render_html.py — 默认渲染后端（Playwright + Canvas 时间线）。

管线: video-spec.json → 单页 HTML（vtl-core.js + engine.js 逐帧确定性渲染）
      → Playwright 逐帧截屏（浏览器本地优先: 系统 Chrome → Edge → 缓存 Chromium → 下载）
      → ffmpeg 合帧 → 复用 render.py 的混音链（旁白 adelay 对齐 + BGM ducking + loudnorm）

完整动效: 进入 18 / 退出 9 / 强调 10 / 转场 18 + 字幕 + 布局安全。
推荐经 vtl.py render 调用（自动先跑 validate + layout 质检）。

增量渲染（v1.1）: 帧缓存目录 <out>.frames/（默认开启），带 manifest 逐场景指纹。
  只改部分场景后 `--only S3,S5` 只重截这些场景的帧（含其后的转场帧），其余复用缓存 → 大幅提速。
  素材文件内容变化（mtime/size）、engine/core 变更、fps/画布变更都会自动失效对应缓存。
  --no-cache 回退旧行为（临时目录，渲完即删，除非 --keep-frames）。

用法:
  python render_html.py --spec video-spec.json --out out.mp4 [--quality 90] [--keep-frames]
                        [--only S3,S5] [--no-cache] [--cache-dir DIR]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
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


def _sha1(s) -> str:
    return hashlib.sha1(s.encode("utf-8") if isinstance(s, str) else s).hexdigest()


def _file_fp(base: str, rel) -> dict | None:
    """素材文件指纹: 内容变化（size/mtime）即失效缓存。"""
    if not rel:
        return None
    p = os.path.join(base, rel)
    try:
        st = os.stat(p)
        return {"s": st.st_size, "m": int(st.st_mtime)}
    except OSError:
        return None


def scene_hashes(spec, base: str) -> list[str]:
    """逐场景指纹: 场景 JSON + 主题 + 画布 + 相邻转场 + 引用的素材文件。"""
    default_t, overrides = transitions_of(spec)
    out = []
    for i, s in enumerate(spec["scenes"]):
        scene = {k: v for k, v in s.items() if not k.startswith("_")}
        fps = (spec.get("canvas") or {}).get("fps", 30)
        payload = {
            "scene": scene,
            "theme": spec.get("theme"),
            "canvas": spec.get("canvas"),
            "fps": fps,
            "transDefault": default_t,
            "transPrev": overrides.get(str(i - 1)) if i > 0 else None,
            "transThis": overrides.get(str(i), default_t),
            "files": [
                _file_fp(base, (s.get("background") or {}).get("src")),
                _file_fp(base, (s.get("caption") or {}).get("src")),
                *[_file_fp(base, e.get("src")) for e in scene.get("elements") or []],
            ],
        }
        out.append(_sha1(json.dumps(payload, ensure_ascii=False, sort_keys=True)))
    return out


def frame_ranges(starts, durations, fps: int, total_frames: int) -> list[tuple[int, int]]:
    """场景 i 拥有的帧区间（闭区间）。转场帧落在后一场景区间头部，同时依赖两场景。"""
    out = []
    for st, d in zip(starts, durations):
        f0 = max(0, math.ceil(st * fps - 1e-6))
        f1 = min(total_frames - 1, math.ceil((st + d) * fps - 1e-6) - 1)
        out.append((f0, max(f0, f1)))
    return out


def parse_only(tokens: str, scenes) -> set[int]:
    """--only "S3,5" → 场景索引集合（0 基）。支持 S 前缀 id、S 序号、纯序号。"""
    idx = set()
    for tok in tokens.split(","):
        tok = tok.strip()
        if not tok:
            continue
        key = tok[1:] if tok[:1] in ("S", "s") and tok[1:].isdigit() else tok
        hit = None
        if key.isdigit():
            n = int(key)
            if 1 <= n <= len(scenes):
                hit = n - 1
        if hit is None:
            for i, s in enumerate(scenes):
                if str(s.get("id", "")) == tok:
                    hit = i
                    break
        if hit is None:
            raise SystemExit(f"[html] --only: 找不到场景 '{tok}'（可用 id: {', '.join(str(s.get('id', i + 1)) for i, s in enumerate(scenes))}）")
        idx.add(hit)
    if not idx:
        raise SystemExit("[html] --only 为空")
    return idx


def main() -> int:
    for stream in (sys.stdout, sys.stderr):   # GBK 控制台兜底
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="HTML 后端渲染器（Playwright 逐帧，支持增量）")
    ap.add_argument("--spec", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--quality", type=int, default=90, help="中间帧 JPEG 质量")
    ap.add_argument("--keep-frames", action="store_true")
    ap.add_argument("--only", help="只重渲指定场景，如 --only S3 或 --only 3,S5；其余复用缓存帧")
    ap.add_argument("--no-cache", action="store_true", help="不使用帧缓存（旧行为: 临时目录渲完即删）")
    ap.add_argument("--cache-dir", help="帧缓存目录（默认 <out>.frames）")
    args = ap.parse_args()

    with open(args.spec, encoding="utf-8-sig") as fp:
        spec = json.load(fp)
    base = os.path.dirname(os.path.abspath(args.spec))
    spec["_base"] = base
    for s in spec["scenes"]:
        s["_base"] = base

    starts, total = scene_starts(spec)
    fps = int(spec.get("canvas", {}).get("fps", 30))
    W = int(spec.get("canvas", {}).get("width", 1280))
    H = int(spec.get("canvas", {}).get("height", 720))
    TOTAL = max(1, round(total * fps))
    durations = [float(s["duration"]) for s in spec["scenes"]]
    ranges = frame_ranges(starts, durations, fps, TOTAL)

    use_cache = not args.no_cache
    cache_dir = args.cache_dir or (args.out + ".frames")
    if use_cache:
        os.makedirs(cache_dir, exist_ok=True)
        frames = cache_dir
    else:
        tmp0 = tempfile.mkdtemp(prefix="vtl-html-")
        frames = os.path.join(tmp0, "frames")

    tmp = tempfile.mkdtemp(prefix="vtl-html-")
    html_path = os.path.join(tmp, "index.html")
    with open(html_path, "w", encoding="utf-8") as fp:
        fp.write(build_html(spec, base))

    manifest_path = os.path.join(cache_dir, "manifest.json") if use_cache else None
    old = None
    if use_cache and os.path.isfile(manifest_path):
        try:
            with open(manifest_path, encoding="utf-8") as fp:
                m = json.load(fp)
            with open(CORE_PATH, "rb") as fp:
                core_bytes = fp.read()
            with open(ENGINE_PATH, "rb") as fp:
                engine_bytes = fp.read()
            if (m.get("engineHash") == _sha1(core_bytes + engine_bytes) and m.get("fps") == fps
                    and m.get("w") == W and m.get("h") == H and m.get("total") == TOTAL
                    and len(m.get("scenes") or []) == len(spec["scenes"])):
                old = m
        except (OSError, ValueError, KeyError):
            old = None

    hashes = scene_hashes(spec, base)
    only_idx = parse_only(args.only, spec["scenes"]) if args.only else None
    if only_idx is not None and old is None:
        print("[html] 无有效帧缓存，--only 回退全量渲染", flush=True)

    capture = set()
    skipped = []
    for i, (f0, f1) in enumerate(ranges):
        changed = old is None or old["scenes"][i].get("hash") != hashes[i]
        missing = [f for f in range(f0, f1 + 1) if not os.path.isfile(os.path.join(frames, f"f{f:05d}.jpg"))]
        if changed and only_idx is not None and i not in only_idx:
            skipped.append(spec["scenes"][i].get("id", f"S{i + 1}"))
        if changed and (only_idx is None or i in only_idx):
            capture.update(range(f0, f1 + 1))
            if i + 1 < len(ranges):                       # 改了场景 i，其后转场帧（画的是场景 i）也要重截
                capture.update(range(ranges[i + 1][0], f1 + 1))
        elif missing:                                     # 缓存声称有效但磁盘帧缺失 → 补截
            capture.update(missing)
    if skipped:
        print(f"[html] 提示: 场景 {','.join(skipped)} 有变更但不在 --only 范围，成片将保留其缓存旧帧", flush=True)
    reuse = TOTAL - len(capture)
    if capture:
        cap_cmd = ["node", CAPTURE_JS, "--html", html_path, "--out", frames,
                   "--fps", str(fps), "--quality", str(args.quality),
                   "--w", str(W), "--h", str(H)]
        if old is not None:
            list_path = os.path.join(tmp, "frame-list.json")
            with open(list_path, "w", encoding="utf-8") as fp:
                json.dump(sorted(capture), fp)
            cap_cmd += ["--list", list_path]
        print(f"[html] compile ok, duration {total:.2f}s, {TOTAL} frames @ {fps}fps"
              f"{'，增量 ' + str(len(capture)) + ' 帧（复用 ' + str(reuse) + '）' if reuse > 0 and old is not None else ''}", flush=True)
        cap_log = ff.run(cap_cmd, timeout=5400)
        if cap_log.strip():
            print(cap_log.rstrip(), flush=True)
        if use_cache:
            with open(manifest_path, "w", encoding="utf-8") as fp:
                json.dump({"engineHash": _sha1(open(CORE_PATH, "rb").read() + open(ENGINE_PATH, "rb").read()),
                           "fps": fps, "w": W, "h": H, "total": TOTAL, "out": os.path.abspath(args.out),
                           "scenes": [{"id": s.get("id", f"S{i + 1}"), "hash": h, "range": list(r)}
                                      for i, (s, h, r) in enumerate(zip(spec["scenes"], hashes, ranges))]},
                          fp, ensure_ascii=False, indent=1)
    else:
        print(f"[html] compile ok, duration {total:.2f}s, {TOTAL} frames 全部命中缓存（素材/场景无变化，仅重混音）", flush=True)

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
    if not use_cache and not args.keep_frames:
        shutil.rmtree(tmp0, ignore_errors=True)
    shutil.rmtree(tmp, ignore_errors=True)
    if use_cache:
        print(f"[html] 帧缓存 {frames}（改场景后可 --only <场景id> 秒级增量）")
    elif args.keep_frames:
        print(f"[html] frames kept at {frames}")
    print(f"[done] {args.out} ({d:.2f}s, 预期 {total:.2f}s, 偏差 {abs(d - total):.2f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
