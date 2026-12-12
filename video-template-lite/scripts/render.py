#!/usr/bin/env python
"""render.py — ffmpeg 快速预览后端 + 共享音频混音链。

角色:
  * `--spec` 直接运行: ffmpeg 滤镜图渲染（仅支持 fade/fade-up/slide/zoom-in/pop/drop-back 子集，
    无字幕/强调/退出），用于秒级出预览。完整动效请用 render_html.py（默认后端）。
  * 被 render_html.py 复用: run() / mix_audio() / ffprobe_dur() —— 旁白 adelay 对齐、
    BGM sidechaincompress 闪避、loudnorm 归一。

约束: 元素盒/文字排版由 Pillow 预计算；滤镜文本统一转义。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw, ImageFont, ImageFilter


def _find_font() -> str:
    """跨平台粗体字体探测（Windows → macOS → Linux）。"""
    candidates = [
        "C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/msyh.ttc",
        "/System/Library/Fonts/PingFang.ttc", "/System/Library/Fonts/STHeiti Medium.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    raise FileNotFoundError("未找到可用的中文字体，请安装 Noto Sans CJK 或微软雅黑")


FONT_BOLD = _find_font()
FPS = 30
PAD = 22  # 预渲染卡片的阴影留白


# ---------------------------------------------------------------- 工具

def run(cmd: list[str], timeout: int = 900) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout)
    if p.returncode != 0:
        tail = "\n".join((p.stderr or "").splitlines()[-12:])
        raise RuntimeError(f"cmd failed ({p.returncode}): {' '.join(cmd[:6])}…\n{tail}")
    return p.stdout


def esc_drawtext(s: str) -> str:
    """drawtext 文本转义: \\ ' : %"""
    for a, b in (("\\", "\\\\"), ("'", "\\'"), (":", "\\:"), ("%", "\\%")):
        s = s.replace(a, b)
    return s


def esc_path(s: str) -> str:
    return s.replace("\\", "/").replace(":", "\\:")


def font(sz: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT_BOLD, sz)


def clip_expr(delay: float, dur: float) -> str:
    """ffmpeg 表达式: 动效进度 0→1（裸表达式，使用处自行加引号）。"""
    return f"clip((t-{delay:.2f})/{max(dur, 0.01):.2f},0,1)"


def ease_back_expr(delay: float, dur: float) -> str:
    """easeOutBack 回弹缓动（过冲后回落），p = clip((t-D)/DUR,0,1)。"""
    p = clip_expr(delay, dur)
    return f"(1+2.70158*pow({p}-1,3)+1.70158*pow({p}-1,2))"


# ---------------------------------------------------------------- 预渲染（Pillow → 带阴影/圆角/描边的 PNG）

def rounded(im: Image.Image, radius: int, border: str | None, border_w: int = 3,
            shadow: bool = True) -> Image.Image:
    """截图卡片: 圆角 + 可选描边 + 投影，四周留 PAD 空白。"""
    w, h = im.size
    card = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius, fill=255)
    card.paste(im, (0, 0), mask)
    if border:
        ImageDraw.Draw(card).rounded_rectangle((border_w // 2, border_w // 2,
                                                w - 1 - border_w // 2, h - 1 - border_w // 2),
                                               radius, outline=border, width=border_w)
    size = (w + PAD * 2, h + PAD * 2)
    out = Image.new("RGBA", size, (0, 0, 0, 0))
    if shadow:
        sh = Image.new("RGBA", size, (0, 0, 0, 0))
        ImageDraw.Draw(sh).rounded_rectangle((PAD + 5, PAD + 9, PAD + w + 5, PAD + h + 9),
                                             radius, fill=(0, 0, 0, 80))
        sh = sh.filter(ImageFilter.GaussianBlur(7))
        out = Image.alpha_composite(out, sh)
    out.paste(card, (PAD, PAD), card)
    return out


def pill(text: str, bg: str, fg: str, sz: int = 26, pad_x: int = 22, pad_y: int = 12,
         tilt: float = 0.0, radius: int | None = None) -> Image.Image:
    f = font(sz)
    tmp = Image.new("RGBA", (10, 10))
    tw = int(ImageDraw.Draw(tmp).textlength(text, font=f))
    w, h = tw + pad_x * 2, sz + pad_y * 2
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, w - 1, h - 1), radius if radius is not None else h // 2, fill=bg)
    d.text((pad_x, pad_y - 2), text, font=f, fill=fg)
    if tilt:
        im = im.rotate(tilt, expand=True, resample=Image.BICUBIC)
    return im


def endcard(text: str, bg: str, fg: str, w: int = 880, h: int = 150, sz: int = 44) -> Image.Image:
    im = Image.new("RGBA", (w + PAD * 2, h + PAD * 2), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((PAD, PAD, PAD + w, PAD + h), 26, fill=bg, outline="#FBE055", width=4)
    f = font(sz)
    tw = d.textlength(text, font=f)
    d.text((PAD + (w - tw) / 2, PAD + (h - sz) / 2 - 4), text, font=f, fill=fg)
    return im


def load_shot(src: str, maxw: int, maxh: int, radius: int, border: str | None,
              shadow: bool) -> tuple[Image.Image, int, int]:
    """载入截图，contain 缩放到盒内，预渲染卡片。返回 (png, w, h)。"""
    im = Image.open(src).convert("RGB")
    r = min(maxw / im.width, maxh / im.height)
    w, h = max(1, int(im.width * r)), max(1, int(im.height * r))
    im = im.resize((w, h), Image.LANCZOS)
    return rounded(im, radius, border, shadow=shadow), w, h


# ---------------------------------------------------------------- 布局（1280x720 闭集）

def zone_px(z, cw=1280, ch=720):
    """元素 zone [x,y,w,h]（相对可用区 0..1）→ 像素盒 (x0,y0,x1,y1)。可用区按安全区比例近似（预览后端不扣字幕条）。"""
    ux0, uy0, ux1, uy1 = int(cw * 0.06), int(ch * 0.07), int(cw * 0.94), int(ch * 0.93)
    return (int(ux0 + z[0] * (ux1 - ux0)), int(uy0 + z[1] * (uy1 - uy0)),
            int(ux0 + (z[0] + z[2]) * (ux1 - ux0)), int(uy0 + (z[1] + z[3]) * (uy1 - uy0)))


def make_gradient_png(path, colors, w, h):
    """线性渐变背景 PNG（预览近似：水平渐变；engine 为对角渐变）。"""
    cols = [tuple(int(c.lstrip('#')[j:j + 2], 16) for j in (0, 2, 4)) for c in colors]
    grad = Image.new("RGB", (len(cols), 1))
    grad.putdata(cols)
    grad.resize((w, h), Image.BILINEAR).save(path)


def layout_boxes(layout: str, scene: dict | None = None, cw: int = 1280, ch: int = 720) -> dict:
    L = {
        "title-top-shot-center": {"title": (0, 40, 1280, 132), "zone": (95, 178, 1185, 700),
                                  "align": "center", "titleSize": 62},
        "versus-duo": {"title": (0, 40, 1280, 128), "zone": (48, 168, 1232, 608),
                       "align": "center", "titleSize": 56,
                       "duo": True, "badgeCenter": (640, 388), "tagY": 636},
        "title-left-shot-right": {"title": (56, 150, 462, 570), "zone": (486, 108, 1236, 612),
                                  "align": "left", "titleSize": 66},
        "title-top-card-center": {"title": (0, 40, 1280, 132), "zone": (230, 168, 1050, 700),
                                  "align": "center", "titleSize": 62},
        "end-reveal": {"title": (0, 150, 1280, 260), "zone": (200, 270, 1080, 450),
                       "align": "center", "titleSize": 46},
        # v1.1 补齐：此前缺 cover-center/bullets-center 会 KeyError；像素盒按 engine 比例换算
        "cover-center": {"title": (145, 162, 1137, 336), "zone": (415, 508, 866, 620),
                         "align": "center", "titleSize": 70},
        "bullets-center": {"title": (122, 50, 1158, 162), "zone": (190, 211, 1090, 632),
                           "align": "center", "titleSize": 52},
    }
    if layout == "free":
        # 自由布局: 标题/截图盒取第一个带 zone 的对应元素；其余元素在各自循环里按 el.zone 放置
        tzone = next((e["zone"] for e in (scene or {}).get("elements", [])
                      if e.get("type") == "title" and e.get("zone")), None)
        szone = next((e["zone"] for e in (scene or {}).get("elements", [])
                      if e.get("type") in ("screenshot", "image") and e.get("zone")), None)
        return {"title": zone_px(tzone, cw, ch) if tzone else (int(cw * 0.06), int(ch * 0.07), int(cw * 0.94), int(ch * 0.21)),
                "zone": zone_px(szone, cw, ch) if szone else (int(cw * 0.06), int(ch * 0.27), int(cw * 0.94), int(ch * 0.93)),
                "align": "center", "titleSize": 56, "free": True}
    return L[layout]


# ---------------------------------------------------------------- 场景滤镜链构建

def text_drawtext(el, box, align) -> str:
    """title/eyebrow/subtitle → drawtext 带动效。"""
    x0, y0, x1, y1 = box
    sz = el.get("size", 56)
    color = el.get("color", "#1F1F1F").replace("#", "0x")
    fontf = FONT_BOLD if el.get("fontStyle") != "handwritten" else FONT_BOLD  # 手写体待装，兜底
    txt = esc_drawtext(el["text"])
    anim = el.get("anim", {})
    delay, dur = anim.get("delay", 0.0), anim.get("duration", 0.42)
    prog = clip_expr(delay, dur)
    back = ease_back_expr(delay, dur)
    tw_est = int(len(el["text"]) * sz * 1.02) + 40
    if align == "left":
        x = f"{x0}"
    else:
        x = f"(w-text_w)/2"
    a_type = anim.get("type", "fade")
    y = f"{y0}"
    if a_type == "fade-up":
        y = f"{y0}+26*(1-{prog})"
    elif a_type == "drop-back":
        y = f"{y0}+46*(1-{back})"
    elif a_type == "slide-right":
        x = f"{x0}-60*(1-{prog})"
    elif a_type == "slide-left":
        x = f"{x0}+60*(1-{prog})"
    stroke = ""
    if el.get("stroke"):
        stroke = f":bordercolor=0x{el['stroke'][1:]}:borderw=3"
    return (f"drawtext=fontfile='{esc_path(fontf)}':text='{txt}':fontsize={sz}"
            f":fontcolor=0x{color[2:]}{stroke}"
            f":x='{x}':y='{y}':alpha='{prog}'")


def overlay_chain(el, png_path, box_xy, base_label, idx, dur):
    """浮层 PNG → 入场动效 overlay 滤镜片段。入场统一 ≤0.45s。
    支持: fade / fade-up / slide-left / slide-right / slide-up /
          drop-back(回弹) / pop(落章缩弹, zoompan) / zoom-in(入场0.3s+慢速Ken Burns)
    返回 (chain, out_label)。"""
    anim = el.get("anim", {})
    a_type = anim.get("type", "fade")
    delay = anim.get("delay", 0.0)
    dur_a = anim.get("duration", 0.42)
    src = f"[{idx}:v]"
    frames = max(2, int(dur * FPS) + 1)
    x, y = str(box_xy[0]), str(box_xy[1])
    if a_type == "zoom-in":
        # 入场淡入固定 0.3s；Ken Burns 慢速缩放为环境动效，与入场速度无关
        cw, ch = el["_w"], el["_h"]
        chain = (f"{src}format=rgba,scale={cw}:{ch}:flags=lanczos,"
                 f"zoompan=z='min(1.0+{el.get('zoomSpeed', 0.0009):.5f}*on,1.10)':d={frames}"
                 f":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={cw}x{ch},fps={FPS},"
                 f"format=rgba,fade=t=in:st={delay:.2f}:d=0.30:alpha=1,settb=AVTB[e{idx}]")
    elif a_type == "pop":
        # 落章: 从 1.30 倍快速缩到 1.0（easeOut），0.38s 完成，配合快速淡入
        cw, ch = el["_w"], el["_h"]
        settle = max(2, int(0.38 * FPS))
        d0 = int(delay * FPS)
        chain = (f"{src}format=rgba,scale={cw}:{ch}:flags=lanczos,"
                 f"zoompan=z='1.0+0.30*pow(max(0,1-min((on-{d0})/{settle},1)),1.5)':d={frames}"
                 f":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={cw}x{ch},fps={FPS},"
                 f"format=rgba,fade=t=in:st={delay:.2f}:d=0.12:alpha=1,settb=AVTB[e{idx}]")
    else:
        prog = clip_expr(delay, dur_a)
        back = ease_back_expr(delay, dur_a)
        if a_type == "fade-up":
            y = f"{box_xy[1]}+26*(1-{prog})"
        elif a_type == "slide-up":
            y = f"{box_xy[1]}+70*(1-{prog})"
        elif a_type == "drop-back":
            y = f"{box_xy[1]}+46*(1-{back})"
        elif a_type == "slide-left":
            x = f"{box_xy[0]}+70*(1-{prog})"
        elif a_type == "slide-right":
            x = f"{box_xy[0]}-70*(1-{prog})"
        chain = (f"{src}format=rgba,fade=t=in:st={delay:.2f}:d={dur_a:.2f}:alpha=1,settb=AVTB[e{idx}]")
    x = x if x.startswith("'") else f"'{x}'"
    y = y if y.startswith("'") else f"'{y}'"
    ov = f"[{base_label}][e{idx}]overlay=x={x}:y={y}:format=auto[{base_label}c{idx}]"
    return chain, ov, f"{base_label}c{idx}"


def render_scene(spec, scene, out_mp4, tmpdir) -> None:
    dur = float(scene["duration"])
    cw, ch = spec["canvas"]["width"], spec["canvas"]["height"]
    boxes = layout_boxes(scene["layout"], scene, cw, ch)

    inputs = ["/dev/null"]  # 占位替换
    inputs = []
    chains, overlays = [], []
    cur = "[bg]"
    label_i = 0

    # 背景（v1.1: 支持 color/gradient，此前假设必有 src）
    bgd = scene.get("background") or {}
    if bgd.get("src"):
        bg = os.path.join(scene["_base"], bgd["src"])
        inputs += ["-loop", "1", "-t", f"{dur:.3f}", "-i", os.path.abspath(bg)]
    elif bgd.get("gradient"):
        gpath = os.path.join(tmpdir, "bg-gradient.png")
        make_gradient_png(gpath, bgd["gradient"], cw, ch)
        inputs += ["-loop", "1", "-t", f"{dur:.3f}", "-i", gpath]
    else:
        col = "0x" + (bgd.get("color") or "#EEEEEE").lstrip("#")
        inputs += ["-f", "lavfi", "-t", f"{dur:.3f}", "-i", f"color=c={col}:s={cw}x{ch}:r={FPS}"]
    chains.append(f"[{label_i}:v]scale={cw}:{ch},setsar=1,format=rgba,settb=AVTB[bg]")
    cur = "bg"
    label_i += 1

    # 元素
    texts = []
    has_eyebrow = any(e["type"] == "eyebrow" for e in scene.get("elements", []))
    tx, ty, tx1, ty1 = boxes["title"]
    if has_eyebrow:
        tx, ty = boxes["title"][0], boxes["title"][1] + 46
    shots = [e for e in scene.get("elements", []) if e["type"] == "screenshot"]
    badges = [e for e in scene.get("elements", []) if e["type"] == "badge"]
    endcards = [e for e in scene.get("elements", []) if e["type"] == "endcard"]

    # 布局分配
    if boxes.get("duo") and len(shots) >= 2:
        zx0, zy0, zx1, zy1 = boxes["zone"]
        half = (zx1 - zx0 - 40) // 2
        positions = [(zx0, zy0, zx0 + half, zy1), (zx0 + half + 40, zy0, zx1, zy1)]
    else:
        zx0, zy0, zx1, zy1 = boxes["zone"]
        positions = [(zx0, zy0, zx1, zy1)] * len(shots)

    for k, el in enumerate(shots):
        if el.get("zone"):   # v1.1: 元素级 zone 精确放置
            bx0, by0, bx1, by1 = zone_px(el["zone"], cw, ch)
        else:
            bx0, by0, bx1, by1 = positions[k] if k < len(positions) else positions[-1]
        maxw, maxh = bx1 - bx0 - 8, by1 - by0 - 8
        png, w, h = load_shot(os.path.join(scene["_base"], el["src"]), maxw, maxh,
                              el.get("frame", {}).get("radius", 14),
                              el.get("frame", {}).get("border"),
                              el.get("frame", {}).get("shadow", True))
        px = os.path.join(tmpdir, f"s{len(inputs)}_{k}.png")
        png.save(px)
        # 居中于盒
        ox = bx0 + (bx1 - bx0 - (w + PAD * 2)) // 2
        oy = by0 + (by1 - by0 - (h + PAD * 2)) // 2
        el["_w"], el["_h"] = w, h
        if el.get("anim", {}).get("type") == "zoom-in":
            inputs += ["-i", px]  # 单帧输入，由 zoompan 生成动画帧
        else:
            inputs += ["-loop", "1", "-t", f"{dur:.3f}", "-i", px]
        chain, ov, cur = overlay_chain(el, px, (ox, oy), cur, label_i, dur)
        chains.append(chain)
        overlays.append(ov)
        label_i += 1

    # 徽章 / 结尾卡
    for k, el in enumerate(badges + endcards):
        if el["type"] == "badge":
            png = pill(el["text"], el.get("bg", "#FFF9E8"), el.get("color", "#1F1F1F"),
                       sz=el.get("size", 26), tilt=el.get("tiltDeg", 0.0))
        else:
            png = endcard(el["text"], el.get("bg", "#FFF9E8"), el.get("color", "#1F1F1F"))
        px = os.path.join(tmpdir, f"b{len(inputs)}_{k}.png")
        png.save(px)
        pw, ph = png.size
        if el.get("zone"):   # v1.1: 元素级 zone 居中放置
            zx0, zy0, zx1, zy1 = zone_px(el["zone"], cw, ch)
            ox, oy = zx0 + (zx1 - zx0 - pw) // 2, zy0 + (zy1 - zy0 - ph) // 2
        elif el.get("shape") == "pill" and el.get("text") == "VS" and boxes.get("badgeCenter"):
            cx, cy = boxes["badgeCenter"]
            ox, oy = cx - pw // 2, cy - ph // 2
        elif el["type"] == "endcard":
            ox, oy = (cw - pw) // 2, boxes["zone"][1]
        elif boxes.get("tagY") is not None and el.get("position") == "bottom":
            ox, oy = (cw - pw) // 2, boxes["tagY"]
        else:
            ox, oy = (cw - pw) // 2, boxes.get("tagY", 620)
        el["_w"], el["_h"] = pw - PAD * 2, ph - PAD * 2
        inputs += ["-loop", "1", "-t", f"{dur:.3f}", "-i", px]
        chain, ov, cur = overlay_chain(el, px, (ox, oy), cur, label_i, dur)
        chains.append(chain)
        overlays.append(ov)
        label_i += 1

    # 文本（最上层）
    for el in scene.get("elements", []):
        if el["type"] in ("title", "eyebrow", "subtitle"):
            el = dict(el)
            if el.get("zone"):   # v1.1: 元素级 zone 精确放置
                tb = zone_px(el["zone"], cw, ch)
            elif el["type"] == "eyebrow":
                el["size"] = el.get("size", 28)
                tb = (0, 26, cw, 66)
            elif el["type"] == "subtitle":
                tb = (tx, ty1 - 8, tx1, ty1 + 58)
            else:
                el["size"] = el.get("size", boxes.get("titleSize", 56))
                tb = (tx, ty, tx1, ty1)
            texts.append(text_drawtext(el, tb, boxes.get("align", "center")))

    fc = ";".join(chains + overlays)
    final = f"[{cur}]"
    for t in texts:
        fc += f";{final}{t}[tx{label_i}]"
        final = f"[tx{label_i}]"
        label_i += 1
    fc += f";{final}format=yuv420p,fps={FPS},settb=AVTB[vout]"
    maps = ["-map", "[vout]"]

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"] + inputs + \
          ["-filter_complex", fc] + maps + \
          ["-c:v", "libx264", "-preset", "medium", "-crf", "18",
           "-r", str(FPS), "-t", f"{dur:.3f}", out_mp4]
    run(cmd, timeout=900)


# ---------------------------------------------------------------- 拼接与混音

def concat_xfade(spec, seg_files, out_video) -> tuple[float, list[float]]:
    scenes = spec["scenes"]
    trans = spec.get("transitions", {})
    default_t = trans.get("default", {"type": "fade", "duration": 0.5})
    starts = [0.0]
    offs, last = [], 0.0
    inputs = []
    fc_parts = []
    prev = "[0:v]"
    for i in range(len(scenes) - 1):
        ov = trans.get("overrides", {}).get(str(i), default_t)
        tt, td = ov["type"], float(ov["duration"])
        last = last + float(scenes[i]["duration"]) - td
        offs.append(last)
        starts.append(last)
        inputs += ["-i", seg_files[i]]
    inputs += ["-i", seg_files[-1]]
    for i in range(len(scenes) - 1):
        ov = trans.get("overrides", {}).get(str(i), default_t)
        lab = f"[x{i}]" if i < len(scenes) - 2 else "[vpre]"
        fc_parts.append(f"{prev}[{i + 1}:v]xfade=transition={ov['type']}"
                        f":duration={float(ov['duration']):.2f}:offset={offs[i]:.3f}{lab}")
        prev = lab if i < len(scenes) - 2 else prev
    # 修正: 最后一段输出标签
    fc_parts[-1] = fc_parts[-1].replace("[vpre]", "[vout]")
    fc = ";".join(fc_parts)
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"] + inputs + \
          ["-filter_complex", fc, "-map", "[vout]",
           "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-r", str(FPS), out_video]
    run(cmd, timeout=1800)
    total = float(scenes[-1]["duration"]) + offs[-1] if offs else float(scenes[0]["duration"])
    return total, starts


def mix_audio(spec, starts, total, out_video) -> None:
    bgm = spec.get("bgm", {}).get("file")
    narr = [(s.get("narration") or {}).get("file") for s in spec["scenes"]]
    inputs, fc_parts, labels = [], [], []
    vi = 1  # 输入 0 是视频文件，音频输入从 1 开始
    voice_labels = []
    for i, f in enumerate(narr):
        if not f:
            continue
        inputs += ["-i", os.path.join(spec["_base"], f)]
        delay = int(max(0, starts[i] + 0.05) * 1000)
        fc_parts.append(f"[{vi}:a]aresample=48000,adelay={delay}:all=1[n{vi}]")
        voice_labels.append(f"[n{vi}]")
        vi += 1
    music_in = vi
    if bgm:
        inputs += ["-i", os.path.join(spec["_base"], bgm)]
    if voice_labels:
        fc_parts.append("".join(voice_labels) +
                        f"amix=inputs={len(voice_labels)}:normalize=0,aresample=48000[voice]")
    if bgm:
        duck = spec.get("bgm", {}).get("duckUnderNarration", True)
        vol = spec.get("bgm", {}).get("volume", 0.3)
        fc_parts.append(f"[{music_in}:a]atrim=0:{total:.3f},volume={vol}[m0]")
        if duck and voice_labels:
            fc_parts.append("[voice]asplit=2[vmain][vsc]")
            fc_parts.append("[m0][vsc]sidechaincompress=threshold=0.04:ratio=7:attack=100:release=450[m1]")
            fc_parts.append("[m1][vmain]amix=inputs=2:normalize=0[mix]")
        elif voice_labels:
            fc_parts.append("[m0]anull[mxd]")
            fc_parts.append("[mxd][voice]amix=inputs=2:normalize=0[mix]")
        else:
            fc_parts.append("[m0]anull[mix]")
        final_in = "[mix]" if (duck and voice_labels) or voice_labels else "[m0]"
        fc_parts.append(f"{final_in}loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[aout]")
    else:
        fc_parts.append("[voice]loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[aout]")

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", out_video] + inputs + \
          ["-filter_complex", ";".join(fc_parts),
           "-map", "0:v", "-map", "[aout]",
           "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-t", f"{total:.3f}",
           "-movflags", "+faststart", out_video.replace(".mp4", ".final.mp4")]
    run(cmd, timeout=1200)


# ---------------------------------------------------------------- 主流程

def main() -> int:
    for stream in (sys.stdout, sys.stderr):   # GBK 控制台兜底
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="video-template-lite 渲染引擎")
    ap.add_argument("--spec", required=True, help="video-spec.json")
    ap.add_argument("--out", required=True, help="输出 mp4")
    args = ap.parse_args()

    with open(args.spec, encoding="utf-8-sig") as fp:
        spec = json.load(fp)
    base = os.path.dirname(os.path.abspath(args.spec))
    spec["_base"] = base
    for s in spec["scenes"]:
        s["_base"] = base

    tmp = tempfile.mkdtemp(prefix="vtl-render-")
    segs = []
    for i, sc in enumerate(spec["scenes"], 1):
        seg = os.path.join(tmp, f"scene-{i:02d}.mp4")
        print(f"[render] scene {i}/{len(spec['scenes'])} → {os.path.basename(seg)}", flush=True)
        render_scene(spec, sc, seg, tmp)
        segs.append(seg)

    final_video = os.path.join(tmp, "video.mp4")
    total, starts = concat_xfade(spec, segs, final_video)
    print(f"[render] xfade 完成, 时长 {total:.2f}s", flush=True)

    if any((s.get("narration") or {}).get("file") or spec.get("bgm", {}).get("file")
           for s in spec["scenes"]) or spec.get("bgm", {}).get("file"):
        mix_audio(spec, starts, total, final_video)
        out = args.out
        final = final_video.replace(".mp4", ".final.mp4")
        os.replace(final, out)
    else:
        os.replace(final_video, args.out)
        out = args.out

    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
    d = ffprobe_dur(out)
    print(f"[done] {out} ({d:.2f}s, 预期 {total:.2f}s, 偏差 {abs(d - total):.2f}s)")
    return 0


def ffprobe_dur(f: str) -> float:
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
               "-of", "csv=p=0", f])
    return float(out.strip().splitlines()[0])


if __name__ == "__main__":
    sys.exit(main())
