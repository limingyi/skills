# -*- coding: utf-8 -*-
"""art_kit —— 大字报/贴纸风格的素材合成小工具（配合 video-template-lite 使用）。

两块能力：
1) `marker_headline()`：超粗标题 + 关键短语马克笔底，**按真实墨迹外框**给块做 padding，
   四边等距、字在块内水平垂直居中；同时输出 base / hot 两层 PNG，便于强调短语单独入场。
2) `seg_at()` / `clamp_delays()`：把元素入场时间锚定到字幕段起点（= 旁白念到这句的时刻），
   并保证入场在场景结束前落定。

用法（在生成 spec 的构建脚本里）：

    from art_kit import marker_headline, seg_at, clamp_delays
    hd = marker_headline("有库存，原来**换不了**", RED, maxw=1660, maxh=168, base=118)
    hd["base"].save("assets/head/head-S2.png")
    hd["hot"].save("assets/head/head-S2-hot.png")      # 强调短语单独一层

    t_hot = seg_at(segs, 0, 0.55)                      # 念到「换不了」再砸下来
    delays = clamp_delays([0.05, t_hot, seg_at(segs, 1)], scene_duration)

依赖：Pillow；需要一台装了 Noto Sans SC / 思源黑体可变字重的机器（Windows 默认路径见 FONT_CANDIDATES）。
"""
from PIL import Image, ImageDraw, ImageFont
import os

INK = (23, 19, 15)
CREAM_CARD = (255, 251, 240)

# 可变字重字体：优先 Noto Sans SC VF（900 字重最接近原片大字报）
FONT_CANDIDATES = [
    r"C:\Windows\Fonts\NotoSansSC-VF.ttf",
    "/System/Library/Fonts/NotoSansSC-VF.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansSC-VF.ttf",
    r"C:\Windows\Fonts\msyhbd.ttc",
]


def _font_path(path=None):
    for p in ([path] if path else []) + FONT_CANDIDATES:
        if p and os.path.exists(p):
            return p
    raise FileNotFoundError("找不到可用的中文粗体字体，请用 font_path 指定（建议 Noto Sans SC VF）")


def font(size, weight=900, font_path=None):
    f = ImageFont.truetype(_font_path(font_path), size)
    try:
        f.set_variation_by_axes([weight])       # 变量字重；静态字体忽略
    except Exception:
        pass
    return f


def parse_markup(text):
    """'a**b**c' → [('a', False), ('b', True), ('c', False)]，**…** 内为强调短语"""
    out, acc, hot, i = [], "", False, 0
    while i < len(text):
        if text[i:i + 2] == "**":
            if acc:
                out.append((acc, hot))
            acc, hot = "", not hot
            i += 2
        else:
            acc += text[i]
            i += 1
    if acc:
        out.append((acc, hot))
    return out


def _wrap(parts, f, maxw, probe):
    lines, cur = [], []
    for seg, hot in parts:
        for ch in seg:
            cur.append((ch, hot))
            if probe.textlength("".join(c for c, _ in cur), font=f) > maxw:
                cur.pop()
                lines.append(cur)
                cur = [(ch, hot)]
    if cur:
        lines.append(cur)
    return lines


def marker_headline(text, accent, color=INK, font_path=None, maxw=1660, maxh=168, base=124,
                    pad=16, hot_text=None, padx=0.12, pady=0.10, radius=0.14):
    """生成标题两层图。

    - `**…**` 内的字压在马克笔色块上，色块 **按逐字墨迹外框** 加统一 padding：
      左右各 padx×字号、上下各 pady×字号，因此视觉上四边等距、字在块内居中。
    - 返回 {"base": RGBA, "hot": RGBA|None, "size": 实际字号, "lines": 行数}。
      base 与 hot 尺寸相同、像素对齐，两个元素用同一个 zone 即可叠放。
    """
    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    parts = parse_markup(text)
    size = base
    while size > 40:
        f = font(size, 900, font_path)
        lines = _wrap(parts, f, maxw, probe)
        if len(lines) <= 2 and len(lines) * int(size * 1.18) <= maxh:
            break
        size -= 4
    f = font(size, 900, font_path)
    lines = _wrap(parts, f, maxw, probe)
    lh = int(size * 1.18)
    asc, desc = f.getmetrics()
    cap = asc + desc
    tw = max(sum(probe.textlength(c, font=f) for c, _ in ln) for ln in lines)
    cw, chh = int(tw + pad * 4), int(len(lines) * lh + pad * 2)
    base_img = Image.new("RGBA", (cw, chh), (0, 0, 0, 0))
    hot_img = Image.new("RGBA", (cw, chh), (0, 0, 0, 0))
    db, dh = ImageDraw.Draw(base_img), ImageDraw.Draw(hot_img)
    # 浅色马克笔（黄/亮绿）配墨色字，深色配奶油白
    txt_on_hot = hot_text or ((INK + (255,)) if sum(accent) > 540 else (CREAM_CARD + (255,)))
    has_hot = False
    for li, ln in enumerate(lines):
        baseline = pad + li * lh + (lh - cap) // 2 + asc
        xs, x = [], pad * 2
        for c, _ in ln:
            xs.append(x)
            x += db.textlength(c, font=f)
        i2 = 0
        while i2 < len(ln):
            if ln[i2][1]:
                j = i2
                while j + 1 < len(ln) and ln[j + 1][1]:
                    j += 1
                run_chars = ln[i2:j + 1]
                # 真实墨迹外框：把这段字单独栅格化取 alpha bbox（含抗锯齿），四边留白才等距
                tmp = Image.new("RGBA", (cw, chh), (0, 0, 0, 0))
                ImageDraw.Draw(tmp).text((xs[i2], baseline), "".join(c for c, _ in run_chars),
                                         font=f, anchor="ls", fill=(0, 0, 0, 255))
                ink = tmp.getbbox()
                dh.rounded_rectangle([ink[0] - size * padx, ink[1] - size * pady,
                                      ink[2] + size * padx, ink[3] + size * pady],
                                     int(size * radius), fill=accent + (255,))
                has_hot = True
                i2 = j + 1
            else:
                i2 += 1
        for (c, hot), cx in zip(ln, xs):
            if hot:
                dh.text((cx, baseline), c, font=f, anchor="ls", fill=txt_on_hot)
            else:
                db.text((cx, baseline), c, font=f, anchor="ls", fill=color + (255,))
    box = Image.alpha_composite(base_img, hot_img).getbbox()
    if box:                                    # 两层同框裁剪，保证叠放不错位
        crop = (max(0, box[0] - 4), max(0, box[1] - 4), min(cw, box[2] + 4), min(chh, box[3] + 4))
        base_img, hot_img = base_img.crop(crop), hot_img.crop(crop)
    return {"base": base_img, "hot": hot_img if has_hot else None, "size": size, "lines": len(lines)}


def seg_at(segments, i, offset=0.0):
    """第 i 段字幕的起始时间 + offset（越界取末段）——元素入场的时间锚点"""
    if not segments:
        return max(0.0, offset)
    return max(0.0, segments[min(i, len(segments) - 1)]["start"] + offset)


def clamp_delays(delays, scene_duration, anim=0.42, tail=0.25):
    """压到「入场必须在场景结束前落定」，并去掉负数"""
    cap = max(0.05, scene_duration - anim - tail)
    return [round(max(0.0, min(d, cap)), 2) for d in delays]
