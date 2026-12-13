# video-spec.json 契约

模板的唯一真相源。所有路径相对 spec 文件所在目录。

```jsonc
{
  "version": 1,
  "canvas": { "width": 1280, "height": 720, "fps": 30 },
  "theme": {                                  // 全部可选，省略用默认
    "safeMargin": { "x": 0.06, "y": 0.07 },   // 安全区
    "text": { "font": "\"Microsoft YaHei\", sans-serif", "weight": 700, "color": "#1F1F1F",
              "titleSize": 60, "bodySize": 34 },
    "caption": { "size": 34, "color": "#FFFFFF", "stroke": "#1F1F1F", "strokeWidth": 0.12,
                 "bottomOffset": 0.08, "maxLines": 2, "maxWidth": 0.82 },
    "card": { "radius": 14, "shadow": { "color": "rgba(0,0,0,0.30)", "blur": 14, "offsetY": 8 } }
  },
  "bgm": { "file": "audio/bgm.mp3", "volume": 0.3, "duckUnderNarration": true },
  "transitions": { "default": { "type": "fade", "duration": 0.4 },
                   "overrides": { "0": { "type": "slideleft", "duration": 0.35 } } },  // key = 场景索引 i → i+1
  "scenes": [
    {
      "id": "S1", "layout": "title-top-shot-center", "duration": 8.0,
      "background": { "src": "assets/bg/bg-scene-01.png" },        // 或 { "color": "#5875F7" } / { "gradient": ["#0B1F3A", "#123B70"] }
      "elements": [
        { "type": "title", "text": "手动出账", "color": "#FBE055", "stroke": "#C9A227",
          "anim": { "type": "drop-back", "duration": 0.45, "delay": 0.1 },
          "exit": { "type": "fade-up", "duration": 0.3 },
          "emphasis": { "type": "underline", "at": 0.9, "duration": 0.5 } },
        { "type": "screenshot", "src": "shots/01.png", "frame": { "radius": 12, "border": "#5875F7", "shadow": true },
          "anim": { "type": "zoom-in", "delay": 0.3, "zoomSpeed": 0.0003 } }
      ],
      "narration": { "file": "audio/narration-S1.mp3" },
      "caption": { "style": { "size": 32 }, "segments": [ { "text": "…", "start": 0.3, "end": 4.0 } ] }
    }
  ]
}
```

## 布局闭集（7 预设 + free）

| layout | 区域划分（安全区内相对比例） | 适用 |
|---|---|---|
| `title-top-shot-center` | 标题上 / 截图居中 | 功能页 |
| `versus-duo` | 标题上 / 双卡左右 + VS 徽章居中 + 标签在卡下 | 对比页 |
| `title-left-shot-right` | 标题左 / 截图右 | 手写大标题页 |
| `title-top-card-center` | 标题上 / 单卡居中 | 弹窗/卡片展示 |
| `cover-center` | 大标题居中 + 副标题 | 封面 |
| `bullets-center` | 标题上 / 要点列表 | 要点页 |
| `end-reveal` | 标题上 / 结尾卡居中 | 结尾 |
| `free` | 无预设区域：每个元素必须带 `zone`，逐元素自由排版 | 原片版式不规则时 |

**元素级 zone 覆盖**：任意布局下元素均可带 `zone: [x, y, w, h]`（相对可用区的 0..1 比例），按 zone 精确放置并跳过 eyebrow/subtitle 自动调整。`validate` 强制：free 布局元素必须带 zone；zone 值须在 0..1。

有字幕时，所有布局自动在底部预留字幕条（`caption.size × lineHeight × maxLines + bottomOffset`），元素不得进入。

## 元素类型（10）

`title` `eyebrow`（标题上方小字） `subtitle` `body` `bullets`（`items[]` 或 `text[]`） `screenshot` `image` `badge`（`shape: pill|tag`，`tiltDeg`） `endcard` `shape`

`shape` 装饰性图形：`kind: rect|ellipse|line`（默认 rect）、`fill`、`border`/`borderWidth`、`radius`（line 为 `thickness`）。至少给 fill/border/color 之一，否则不可见；QC 不对 shape 做重叠检查（视为背景层）。

## 动画闭集

### 进入 `anim`（≤0.45s，`delay` 可选）

`delay` 是**元素入场起始时间**，没有上限（0 默认）。用它可以做逐元素依次入场：每个元素取不同 `delay`，锚点用字幕段起点（见 [entrance-choreography.md](entrance-choreography.md)）。`bullets` 还支持 `stagger`（每项追加间隔）。

| 类别 | 名称 | 效果 |
|---|---|---|
| 淡入 | `fade` `fade-up` `fade-down` | 透明度 + 轻位移 |
| 滑入 | `slide-left` `slide-right` `slide-up` | 70–90px 位移，quint 缓出 |
| 回弹 | `drop-back` | 下落 + easeOutBack 过冲 |
| 缩放 | `pop` `zoom` `zoom-out` `elastic` | 落章 / 放大入 / 缩小入 / 弹性 |
| 旋转/翻转 | `spin` `flip` | 旋转 180° / 水平翻入 |
| 特殊 | `bounce` `wipe` `blur` `typewriter` | 弹跳 / 横向揭示 / 模糊入 / 逐字 |
| 环境 | `zoom-in` `kenburns` | 入场 0.3s 淡入 + 全程慢速 Ken Burns（`zoomSpeed`） |

### 退出 `exit`（≤0.35s）

`none` `fade` `fade-up` `fade-down` `slide-left` `slide-right` `slide-up` `shrink` `zoom` `blur`

### 强调 `emphasis`（`at` 触发；`repeat: true` + `gap` 循环）

`pulse` `pulse-lg` `wiggle` `shake` `glow` `highlight` `underline` `color-pop`（配 `emphasisColor`） `bounce` `ring`

### 转场 `transitions`（0.3–0.8s）

`cut` `fade` `slideleft` `slideright` `slideup` `slidedown` `circleopen` `circleclose` `wipeleft` `wiperight` `wipeup` `wipedown` `zoomin` `zoomout` `blur` `flip` `pushleft` `diag`

## 约束（validate 强制）

- 入场 `duration` ≤ 0.45s（`zoom-in`/`kenburns` 不受限）；退出 ≤ 0.6s
- 转场时长 ≤ 前一场景时长
- 所有 `src` / `narration.file` / `bgm.file` 必须存在
- `caption.segments` 必须有 `text/start/end` 且 `end > start`
- 场景 `duration` 建议 ≥ 旁白时长 + 0.5s
- 元素 `zone`（如有）须为 4 个 0..1 数字；`free` 布局每个元素必须带 zone
- 入场 `delay` 无上限，但最后一级入场须 ≤ `场景 duration − 1.0`（否则被转场切掉）；同场景多层叠放（标题 base/hot、卡片壳/截图/页脚）会触发 `qc_layout` 的「元素重叠 WARN」，属预期，只要 `errors = 0` 即通过

## 渲染命令

```bash
python vtl.py render --spec video-spec.json --out out.mp4 [--only S3,S5]
```

`--only`：只重截指定场景的帧（含其后转场帧），其余场景复用 `<out>.frames/` 帧缓存；场景/素材/engine 任一变化会自动失效对应缓存。
