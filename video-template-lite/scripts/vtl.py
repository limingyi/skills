#!/usr/bin/env python
"""vtl.py — video-template-lite 统一入口。

  analyze  视频 → 模板骨架（测量层；版式/文案由 Agent 读 frames/ 回填）
  validate 校验 video-spec.json / template.json 契约
  layout   布局质检（溢出/截断/重叠/越安全区/字幕遮挡）
  render   模板 + 素材 → 视频（--backend html|ffmpeg；html 后端 --only 场景 增量渲染）
  qc       成片质检（时长漂移/静音尾/削波 + 抽帧 contact sheet）
  captions 旁白音频 + 文案 → 字幕 segments（标点分句 + 时长对齐，可直写 spec）
  bgm      生成占位 BGM
  doctor   环境自检（ffmpeg/Python/Node/playwright/浏览器/中文字体）

通用: --json 输出结构化结果；退出码 0 成功 / 1 环境或输入错误 / 2 契约错误。
工作目录: 任意；所有路径参数相对当前目录解析。GBK 控制台自动按 UTF-8 输出。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

LAYOUTS = {"title-top-shot-center", "versus-duo", "title-left-shot-right", "title-top-card-center",
           "cover-center", "bullets-center", "end-reveal", "free"}
ELEMENT_TYPES = {"title", "eyebrow", "subtitle", "body", "bullets", "screenshot", "image",
                 "badge", "endcard", "shape"}
ENTRANCES = {"fade", "fade-up", "fade-down", "slide-left", "slide-right", "slide-up", "drop-back", "pop",
             "zoom", "zoom-out", "bounce", "elastic", "spin", "flip", "wipe", "blur", "typewriter", "zoom-in", "kenburns"}
EXITS = {"none", "fade", "fade-up", "fade-down", "slide-left", "slide-right", "slide-up", "shrink", "zoom", "blur"}
EMPHASIS = {"pulse", "pulse-lg", "wiggle", "shake", "glow", "highlight", "underline", "color-pop", "bounce", "ring"}
TRANSITIONS = {"cut", "fade", "slideleft", "slideright", "slideup", "slidedown", "circleopen", "circleclose",
               "wipeleft", "wiperight", "wipeup", "wipedown", "zoomin", "zoomout", "blur", "flip", "pushleft", "diag"}


def load_json(path: str) -> dict:
    with open(path, encoding="utf-8-sig") as fp:   # utf-8-sig 兼容带 BOM 的文件（Windows 编辑器常见）
        return json.load(fp)


def _utf8_env() -> dict:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def cmd_analyze(a) -> int:
    cmd = [sys.executable, os.path.join(HERE, "analyze.py"), "--video", a.video, "--out", a.out,
           "--canvas", a.canvas, "--fps", str(a.fps), "--threshold", str(a.threshold)]
    if a.scenes:
        cmd += ["--scenes", a.scenes]
    if a.crop:
        cmd += ["--crop", a.crop]
    if a.skip_transitions:
        cmd += ["--skip-transitions"]
    if a.no_ocr:
        cmd += ["--no-ocr"]
    if a.ocr_frames != "mid":
        cmd += ["--ocr-frames", a.ocr_frames]
    if a.no_snap:
        cmd += ["--no-snap"]
    return subprocess.call(cmd, env=_utf8_env())


def _check_anim(issues, where, anim, allowed, dur_max):
    if not anim:
        return
    t = anim.get("type")
    if t not in allowed:
        issues.append(f"{where}: 未知动画 '{t}'（允许: {', '.join(sorted(allowed))}）")
    d = anim.get("duration")
    if d is not None and t not in ("zoom-in", "kenburns") and float(d) > dur_max + 1e-6:
        issues.append(f"{where}: 入场时长 {d}s 超过上限 {dur_max}s")


def validate_spec(spec: dict, base: str) -> tuple[list[str], list[str]]:
    errors, warns = [], []
    canvas = spec.get("canvas") or {}
    if not (canvas.get("width") and canvas.get("height") and canvas.get("fps")):
        errors.append("canvas: 缺少 width/height/fps")
    scenes = spec.get("scenes") or []
    if not scenes:
        errors.append("scenes: 为空")
    for i, s in enumerate(scenes, 1):
        w = f"scene[{i}]"
        if s.get("layout") not in LAYOUTS:
            errors.append(f"{w}: layout '{s.get('layout')}' 不在闭集")
        try:
            if float(s.get("duration", 0)) <= 0:
                errors.append(f"{w}: duration 必须 > 0")
        except (TypeError, ValueError):
            errors.append(f"{w}: duration 非数字")
        bg = s.get("background") or {}
        if bg.get("src") and not os.path.isfile(os.path.join(base, bg["src"])):
            errors.append(f"{w}: 背景图不存在 {bg['src']}")
        for j, e in enumerate(s.get("elements") or [], 1):
            ew = f"{w}.elements[{j}]"
            if e.get("type") not in ELEMENT_TYPES:
                errors.append(f"{ew}: type '{e.get('type')}' 不在闭集")
            zone = e.get("zone")
            if zone is not None:
                ok4 = isinstance(zone, list) and len(zone) == 4 and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in zone)
                if not ok4:
                    errors.append(f"{ew}: zone 需为 [x,y,w,h] 四个数字（相对可用区比例）")
                elif any(v < 0 or v > 1 for v in zone):
                    errors.append(f"{ew}: zone 值需在 0..1 内，当前 {zone}")
            if s.get("layout") == "free" and zone is None:
                errors.append(f"{ew}: free 布局元素必须带 zone:[x,y,w,h]")
            if e.get("type") == "shape" and not (e.get("fill") or e.get("border") or e.get("color")):
                warns.append(f"{ew}: shape 无 fill/border/color 将不可见")
            if e.get("type") in ("screenshot", "image") and not e.get("src"):
                errors.append(f"{ew}: screenshot/image 缺少 src")
            if e.get("src") and e.get("type") in ("screenshot", "image") and not os.path.isfile(os.path.join(base, e["src"])):
                errors.append(f"{ew}: 图片不存在 {e['src']}")
            if e.get("type") in ("title", "eyebrow", "subtitle", "body", "badge", "endcard") and not e.get("text"):
                errors.append(f"{ew}: 缺少 text")
            _check_anim(errors, ew + ".anim", e.get("anim"), ENTRANCES, 0.45)
            _check_anim(errors, ew + ".exit", e.get("exit"), EXITS, 0.6)
            em = e.get("emphasis")
            if em and em.get("type") not in EMPHASIS:
                errors.append(f"{ew}.emphasis: 未知类型 '{em.get('type')}'")
        nar = s.get("narration") or {}
        if nar.get("file") and not os.path.isfile(os.path.join(base, nar["file"])):
            errors.append(f"{w}: 旁白音频不存在 {nar['file']}")
        cap = s.get("caption")
        if cap and not (cap.get("text") or cap.get("segments")):
            warns.append(f"{w}: caption 无 text/segments 将不渲染")
        for k, seg in enumerate((cap or {}).get("segments") or [], 1):
            if not seg.get("text"):
                errors.append(f"{w}.caption.segments[{k}] 缺少 text")
            if seg.get("start") is None or seg.get("end") is None:
                errors.append(f"{w}.caption.segments[{k}] 需要 start/end")
            elif float(seg["end"]) <= float(seg["start"]):
                errors.append(f"{w}.caption.segments[{k}] end 必须大于 start")
    tr = spec.get("transitions") or {}
    if tr.get("default", {}).get("type", "fade") not in TRANSITIONS:
        errors.append("transitions.default.type 不在闭集")
    for k, v in (tr.get("overrides") or {}).items():
        if v.get("type") not in TRANSITIONS:
            errors.append(f"transitions.overrides[{k}].type '{v.get('type')}' 不在闭集")
        if not (0 < float(v.get("duration", 0.4)) <= 2.0):
            warns.append(f"transitions.overrides[{k}].duration 建议在 (0, 2.0]")
    bgm = spec.get("bgm") or {}
    if bgm.get("file") and not os.path.isfile(os.path.join(base, bgm["file"])):
        errors.append(f"bgm.file 不存在 {bgm['file']}")
    for i in range(len(scenes) - 1):
        ov = (tr.get("overrides") or {}).get(str(i), tr.get("default", {"duration": 0.4}))
        if float(ov.get("duration", 0)) > float(scenes[i]["duration"]):
            errors.append(f"transitions[{i}]: 转场时长超过场景 {i + 1} 时长")
    if len(spec.get("scenes", [])) > 30:
        warns.append("场景数 > 30，建议拆分")
    if not bgm.get("file") and not any((s.get("narration") or {}).get("file") for s in scenes):
        warns.append("无 BGM 也无旁白，成片将静音")
    return errors, warns


def cmd_validate(a) -> int:
    spec = load_json(a.spec)
    errors, warns = validate_spec(spec, os.path.dirname(os.path.abspath(a.spec)))
    out = {"ok": not errors, "errors": errors, "warnings": warns}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 2 if errors else 0


def cmd_layout(a) -> int:
    cmd = ["node", os.path.join(HERE, "node", "qc_layout.js"), "--spec", a.spec]
    if a.out:
        cmd += ["--out", a.out]
    return subprocess.call(cmd, env=_utf8_env())


def cmd_render(a) -> int:
    spec = load_json(a.spec)
    errors, warns = validate_spec(spec, os.path.dirname(os.path.abspath(a.spec)))
    if errors:
        print(json.dumps({"ok": False, "errors": errors, "warnings": warns}, ensure_ascii=False, indent=2))
        return 2
    if warns:
        for w in warns:
            print(f"[warn] {w}")
    if getattr(a, "only", None) and a.backend == "ffmpeg":
        print("[render] --only 仅支持 html 后端（增量渲染基于帧缓存）", file=sys.stderr)
        return 1
    if a.backend == "html" and not a.skip_layout_check:
        rc = subprocess.call(["node", os.path.join(HERE, "node", "qc_layout.js"), "--spec", a.spec], env=_utf8_env())
        if rc == 1 and not a.force:
            print("[render] 布局质检存在 ERROR，已中止；加 --force 可强制渲染", file=sys.stderr)
            return 2
    script = "render_html.py" if a.backend == "html" else "render.py"
    cmd = [sys.executable, os.path.join(HERE, script), "--spec", a.spec, "--out", a.out]
    if a.backend == "html":
        if getattr(a, "only", None):
            cmd += ["--only", a.only]
        if getattr(a, "no_cache", False):
            cmd.append("--no-cache")
        if getattr(a, "cache_dir", None):
            cmd += ["--cache-dir", a.cache_dir]
        if a.keep_frames:
            cmd.append("--keep-frames")
    return subprocess.call(cmd, env=_utf8_env())


def cmd_qc(a) -> int:
    import render as ff  # 复用 ffprobe_dur
    v = a.video
    if not os.path.isfile(v):
        print(f"视频不存在: {v}", file=sys.stderr)
        return 1
    issues = []
    dur = ff.ffprobe_dur(v)
    expected = None
    if a.spec:
        spec = load_json(a.spec)
        scenes = spec["scenes"]
        tr = spec.get("transitions", {})
        d = tr.get("default", {"duration": 0.4})
        total, starts = 0.0, [0.0]
        for i in range(len(scenes) - 1):
            ov = (tr.get("overrides") or {}).get(str(i), d)
            starts.append(starts[i] + float(scenes[i]["duration"]) - float(ov["duration"]))
        expected = starts[-1] + float(scenes[-1]["duration"])
        if abs(dur - expected) > 0.5:
            issues.append(f"时长漂移 {dur:.2f}s vs 预期 {expected:.2f}s")
    p = subprocess.run(["ffmpeg", "-hide_banner", "-i", v, "-af", "volumedetect", "-vn", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    vol = p.stderr
    maxv = None
    for line in vol.splitlines():
        if "max_volume" in line:
            try:
                maxv = float(line.split("max_volume:")[1].split("dB")[0])
            except ValueError:
                pass
    if maxv is not None and maxv > -0.5:
        issues.append(f"音频削波风险 max_volume={maxv}dB")
    p2 = subprocess.run(["ffmpeg", "-hide_banner", "-i", v, "-af", "silencedetect=noise=-45dB:d=2", "-f", "null", "-"],
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    import re
    s_start = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", p2.stderr)]
    for s in s_start:
        if dur - s > 2.0:
            issues.append(f"结尾静音 {dur - s:.1f}s")
    out_dir = a.out_dir or (os.path.splitext(v)[0] + "-qc")
    os.makedirs(out_dir, exist_ok=True)
    if expected and a.spec:
        for i, st in enumerate(starts, 1):
            for tag, off in (("s", 0.2), ("m", float(scenes[i - 1]["duration"]) / 2), ("e", float(scenes[i - 1]["duration"]) - 0.3)):
                ff.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{st + off:.2f}", "-i", v, "-frames:v", "1", "-y",
                        os.path.join(out_dir, f"S{i:02d}-{tag}.png")], 60)
    result = {"ok": not issues, "duration": round(dur, 2), "expected": round(expected, 2) if expected else None,
              "maxVolumeDb": maxv, "issues": issues, "framesDir": out_dir}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if issues else 0


def cmd_bgm(a) -> int:
    return subprocess.call([sys.executable, os.path.join(HERE, "gen_bgm.py"), "--duration", str(a.duration),
                            "--bpm", str(a.bpm), "--style", a.style, "--out", a.out], env=_utf8_env())


# ---------------------------------------------------------------- v1.2: 旁白 → 字幕自动对齐

def split_caption_clauses(text: str, max_chars: int = 20) -> list[str]:
    """旁白文案 → 字幕分句：按标点切句、合并过短句、超长句均匀硬切（默认 ≤20 字/条）。"""
    parts = re.split(r"(?<=[，。！？；、…！,.:;!?])", text.strip())
    clauses = [p.strip() for p in parts if p.strip()]
    merged: list[str] = []
    for c in clauses:
        if merged and (len(merged[-1]) < 4 or len(c) < 4) and len(merged[-1]) + len(c) <= max_chars:
            merged[-1] += c
        else:
            merged.append(c)
    out: list[str] = []
    for c in merged:
        if len(c) <= max_chars:
            out.append(c)
        else:
            n = -(-len(c) // max_chars)
            step = -(-len(c) // n)
            for k in range(0, len(c), step):
                out.append(c[k:k + step])
    return out


def cmd_captions(a) -> int:
    import render as ff
    if a.text_file and not a.text:
        with open(a.text_file, encoding="utf-8-sig") as fp:
            a.text = fp.read()
    if not (a.text or "").strip():
        print("需要 --text 或 --text-file 提供旁白文案", file=sys.stderr)
        return 1
    if not os.path.isfile(a.narration):
        print(f"旁白音频不存在: {a.narration}", file=sys.stderr)
        return 1
    dur = ff.ffprobe_dur(a.narration)
    clauses = split_caption_clauses(a.text, a.max_chars)
    if not clauses:
        print("文案切分结果为空", file=sys.stderr)
        return 2
    total = sum(len(c) for c in clauses)
    start, tail = a.start, a.tail
    avail = dur - start - tail
    if avail <= 0:
        print(f"旁白时长 {dur:.2f}s 过短（start {start}s + tail {tail}s 无可用区间）", file=sys.stderr)
        return 2
    t = start
    segs = []
    for c in clauses:
        d = avail * len(c) / total
        segs.append({"text": c, "start": round(t, 2), "end": round(t + d, 2)})
        t += d
    segs[-1]["end"] = round(start + avail, 2)   # 消除舍入漂移

    patched = False
    if a.spec and a.scene:
        spec = load_json(a.spec)
        base = os.path.dirname(os.path.abspath(a.spec))
        scenes = spec.get("scenes") or []
        idx = None
        key = a.scene
        num = key[1:] if key[:1] in ("S", "s") and key[1:].isdigit() else key
        if num.isdigit() and 1 <= int(num) <= len(scenes):
            idx = int(num) - 1
        else:
            idx = next((i for i, s in enumerate(scenes) if str(s.get("id", "")) == key), None)
        if idx is None:
            print(f"--scene '{a.scene}' 未匹配到场景（可用: {', '.join(str(s.get('id', i + 1)) for i, s in enumerate(scenes))}）", file=sys.stderr)
            return 1
        sc = scenes[idx]
        need = start + dur
        if float(sc.get("duration", 0)) < need + 0.2:
            print(f"[warn] 场景 {sc.get('id', idx + 1)} 时长 {sc.get('duration')}s < 旁白+start {need:.2f}s，建议加长场景", file=sys.stderr)
        cap = sc.get("caption") or {}
        cap["segments"] = segs
        sc["caption"] = cap
        with open(a.spec, "w", encoding="utf-8") as fp:
            json.dump(spec, fp, ensure_ascii=False, indent=2)
            fp.write("\n")
        patched = True
    elif a.out:
        with open(a.out, "w", encoding="utf-8") as fp:
            json.dump(segs, fp, ensure_ascii=False, indent=2)
            fp.write("\n")
    print(json.dumps({
        "narration": os.path.abspath(a.narration), "duration": round(dur, 2),
        "segments": len(segs), "maxChars": a.max_chars,
        "patched": f"{a.spec} → scenes[{a.scene}].caption.segments" if patched else None,
        "segmentsList": segs,
    }, ensure_ascii=False, indent=2))
    if patched:
        errors, warns = validate_spec(load_json(a.spec), base)
        if errors:
            print(json.dumps({"ok": False, "errors": errors}, ensure_ascii=False, indent=2), file=sys.stderr)
            return 2
        if warns:
            for w in warns:
                print(f"[warn] {w}")
    return 0


def _cjk_font_ok() -> bool:
    try:
        if sys.platform == "win32":
            fonts_dir = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
            return any(os.path.isfile(os.path.join(fonts_dir, f))
                       for f in ("msyh.ttc", "msyh.ttf", "msyhbd.ttc", "simhei.ttf"))
        if sys.platform == "darwin":
            return os.path.isfile("/System/Library/Fonts/PingFang.ttc")
        fc = shutil.which("fc-list")
        if not fc:
            return False
        out = subprocess.run(["fc-list", ":lang=zh", "family"], capture_output=True, text=True, timeout=10)
        return bool(out.stdout.strip())
    except Exception:
        return False


def cmd_doctor(a) -> int:
    import importlib.util
    rows = []

    def add(ok, name, detail="", hint="", critical=True):
        rows.append({"ok": bool(ok), "name": name, "detail": detail, "hint": hint, "critical": critical})

    v = sys.version_info
    add(v >= (3, 10), f"Python {v.major}.{v.minor}.{v.micro}", "" if v >= (3, 10) else "需 ≥3.10")
    for mod, name, pip in (("PIL", "Pillow", "pip install pillow"), ("numpy", "numpy", "pip install numpy")):
        found = importlib.util.find_spec(mod) is not None
        add(found, name, hint=pip)
    for b in ("ffmpeg", "ffprobe"):
        p = shutil.which(b)
        add(p is not None, b, detail=p or "", hint="安装 ffmpeg 并加入 PATH（https://ffmpeg.org）")
    nv = None
    if shutil.which("node"):
        try:
            out = subprocess.run(["node", "-v"], capture_output=True, text=True, timeout=15).stdout.strip()
            nv = int(re.match(r"v(\d+)", out).group(1))
        except Exception:
            nv = None
    add(nv is not None and nv >= 18, f"Node {'v' + str(nv) if nv else '未安装'}", hint="需 ≥18（https://nodejs.org）")
    pw = os.path.isfile(os.path.join(HERE, "node", "node_modules", "playwright", "package.json"))
    add(pw, "playwright", detail="scripts/node 已安装" if pw else "缺失", hint="cd <skill>/scripts/node && npm install")
    if pw:
        p = subprocess.run(["node", os.path.join(HERE, "node", "doctor_browser.js")],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=120, env=_utf8_env())
        try:
            b = json.loads(p.stdout.strip().splitlines()[-1])
            add(b.get("ok"), "浏览器", detail=b.get("used") or "", hint=b.get("hint", ""))
        except Exception:
            add(False, "浏览器", detail=(p.stdout + p.stderr).strip()[:200], hint="浏览器检测失败")
    else:
        add(True, "浏览器", detail="（装好 playwright 后再检测）", critical=False)
    add(_cjk_font_ok(), "中文字体", hint="Windows 需微软雅黑；macOS PingFang；Linux 装 Noto CJK", critical=False)
    ocr_ok = False
    try:
        sys.path.insert(0, HERE)
        from analyze import ocr_available  # noqa: F401
        ocr_ok = ocr_available()
    except Exception:
        ocr_ok = False
    add(ocr_ok, "本地 OCR (rapidocr)", detail="可选：analyze 自动回填文案" if ocr_ok else "未安装",
        hint="pip install rapidocr-onnxruntime", critical=False)
    enc = (getattr(sys.stdout, "encoding", "") or "").lower().replace("-", "")
    add(enc == "utf8", f"控制台编码 {getattr(sys.stdout, 'encoding', '?')}",
        detail="已自动按 UTF-8 输出" if enc != "utf8" else "", critical=False)
    print("video-template-lite 环境自检")
    for r in rows:
        mark = "[ok]" if r["ok"] else "[缺]"
        line = f"  {mark} {r['name']}"
        if r["detail"]:
            line += f" — {r['detail']}"
        if not r["ok"] and r["hint"]:
            line += f"\n       ↳ {r['hint']}"
        print(line)
    miss = [r["name"] for r in rows if not r["ok"] and r["critical"]]
    print(json.dumps({"ok": not miss, "missing": miss}, ensure_ascii=False))
    return 1 if miss else 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):   # GBK 控制台兜底：统一按 UTF-8 输出
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(prog="vtl", description="video-template-lite 统一入口")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("analyze", help="视频 → 模板骨架")
    p.add_argument("--video", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--scenes")
    p.add_argument("--crop")
    p.add_argument("--threshold", type=float, default=0.35)
    p.add_argument("--canvas", default="1280x720")
    p.add_argument("--fps", type=int, default=30)
    p.add_argument("--skip-transitions", action="store_true")
    p.add_argument("--no-ocr", action="store_true", help="跳过本地 OCR 文案回填")
    p.add_argument("--ocr-frames", default="mid", help="OCR 抽帧标签（默认 mid，可 start,mid,end）")
    p.add_argument("--no-snap", action="store_true", help="禁用静音点吸附场景边界")
    p.set_defaults(fn=cmd_analyze)
    p = sub.add_parser("validate", help="校验 spec 契约")
    p.add_argument("--spec", required=True)
    p.set_defaults(fn=cmd_validate)
    p = sub.add_parser("layout", help="布局质检")
    p.add_argument("--spec", required=True)
    p.add_argument("--out")
    p.set_defaults(fn=cmd_layout)
    p = sub.add_parser("render", help="渲染成片")
    p.add_argument("--spec", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--backend", choices=["html", "ffmpeg"], default="html")
    p.add_argument("--only", help="只重渲指定场景（如 S3 或 3,S5），其余复用帧缓存（仅 html 后端）")
    p.add_argument("--no-cache", action="store_true", help="禁用帧缓存（<out>.frames）")
    p.add_argument("--cache-dir", help="帧缓存目录（默认 <out>.frames）")
    p.add_argument("--force", action="store_true", help="忽略布局 ERROR 强制渲染")
    p.add_argument("--skip-layout-check", action="store_true")
    p.add_argument("--keep-frames", action="store_true")
    p.set_defaults(fn=cmd_render)
    p = sub.add_parser("qc", help="成片质检")
    p.add_argument("--video", required=True)
    p.add_argument("--spec")
    p.add_argument("--out-dir")
    p.set_defaults(fn=cmd_qc)
    p = sub.add_parser("bgm", help="生成占位 BGM")
    p.add_argument("--out", required=True)
    p.add_argument("--duration", type=float, default=90)
    p.add_argument("--bpm", type=float, default=108)
    p.add_argument("--style", choices=["corporate", "calm"], default="corporate")
    p.set_defaults(fn=cmd_bgm)
    p = sub.add_parser("captions", help="旁白音频 + 文案 → 字幕 segments（按标点分句、按时长对齐，可直写 spec）")
    p.add_argument("--narration", required=True, help="旁白音频文件（取时长做对齐基准）")
    p.add_argument("--text", help="旁白文案（与 --text-file 二选一）")
    p.add_argument("--text-file", help="旁白文案文件（UTF-8）")
    p.add_argument("--spec", help="直写该 spec 的 caption.segments")
    p.add_argument("--scene", help="配合 --spec：场景 id（S3）或序号（3）")
    p.add_argument("--out", help="仅输出 segments JSON 到该文件（不写 spec）")
    p.add_argument("--start", type=float, default=0.3, help="首条字幕起始（场景内相对秒）")
    p.add_argument("--tail", type=float, default=0.3, help="末条字幕结束前留白（秒）")
    p.add_argument("--max-chars", type=int, default=20, help="单条字幕最大字数")
    p.set_defaults(fn=cmd_captions)
    p = sub.add_parser("doctor", help="环境自检（ffmpeg/Python/Node/playwright/浏览器/中文字体）")
    p.set_defaults(fn=cmd_doctor)
    a = ap.parse_args()
    try:
        return a.fn(a)
    except FileNotFoundError as e:
        print(f"文件不存在: {e.filename}", file=sys.stderr)
        return 1
    except json.JSONDecodeError as e:
        print(f"JSON 解析失败: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
