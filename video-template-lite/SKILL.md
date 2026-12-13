---
name: video-template-lite
description: 把 PPT 风格产品介绍视频转为可复用模板（提取背景/配色/文字样式/动画/转场/字幕/音频），再用新截图+文案+旁白一键渲染成片。触发词：视频转模板、模板转视频、换素材出片、PPT风格视频、产品介绍视频、视频模板。
---

# video-template-lite

把"PPT 风格产品介绍视频"拆成可复用模板，再按模板批量出片。纯本地：ffmpeg + Python + 浏览器（系统 Chrome/Edge 优先，缺失才下载）。

## 能力边界

- **适合**：以静态版式为主的介绍片（封面/功能页/结尾），3–30 场景，动效为进入/退出/强调/转场
- **不适合**：人物实拍、口播对口型、镜头运动；BGM 与人声的源分离（不做 Demucs）
- 模板契约 `video-spec.json` 是唯一真相源；所有渲染/质检共用同一份几何

## 技能工作流

```
视频 ──analyze──▶ 模板骨架 ──Agent 回填──▶ video-spec.json ──render──▶ 成片 ──qc──▶ 交付
                     │                           │
                     └ frames/ 读帧识别版式/文案    └ 换素材 = 改 spec 的 src/text/segments
```

### 步骤 1：分析（视频 → 模板）

```bash
cd <skill-root>/scripts && python vtl.py analyze --video <in.mp4> --out <template-dir> [--scenes 3.0,5.7,...] [--crop w:h:x:y] [--no-ocr] [--ocr-frames start,mid,end]
```

脚本产出 `analyze-report.json`（场景边界、背景色/点阵、色板、文字样式探测、字幕区探测、转场类型/时长、音频切片）+ `frames/scene-NN-{start,mid,end}.png`。自动化增强：

- **本地 OCR 回填文案**：已装 `rapidocr-onnxruntime` 时自动识别 frames/ 中的文案写入 `scenes[N].ocr`（text/score/box/ratio，多帧去重合并、按阅读顺序排序）；未装自动跳过并提示 `pip install rapidocr-onnxruntime`
- **入场方向推断**：`scenes[N].entrance.guess`（slide-left/right/up/fade-or-pop，帧差+位移搜索的非确定性推断，Agent 读帧确认）
- **静音点吸附边界**：自动检测的切点自动对齐旁白停顿（±0.6s 内的 ≥0.25s 静音段中点），修正记录在 `boundaryCorrection`；手动 `--scenes` 不吸附

**Agent 必须读帧回填**（脚本不做视觉理解）：逐场景读 `frames/`，填写 [references/analysis-checklist.md](references/analysis-checklist.md) 列出的全部字段——版式、文案、元素、进入/退出/强调动画、转场、主题/文字样式/阴影/描边、字幕样式。无原片字幕时，字幕样式继承文字风格，默认白字 + 深色描边。

### 步骤 2：写 spec（模板契约）

按 [references/spec-schema.md](references/spec-schema.md) 编写 `video-spec.json`。动画只能用闭集内的名称（进入 19 / 退出 10 / 强调 10 / 转场 18，以 `validate` 校验为准）。

**逐元素入场**：不要让一屏元素同时出现。每个元素给独立 `anim.delay`，锚点取字幕段起点（`seg_at`），一个场景最多三级：外壳先落 → 主体（强调短语 / 截图）跟旁白 → 页脚/贴纸/结尾卡补上。一张 PNG 里的多个元素要"依次进入"，先拆成多张 PNG（标题拆 base + 强调层，窗口卡拆壳 + 截图 + 页脚），再分别入场。`anim.delay` 无上限，但最后一级必须 ≤ 场景时长 − 1.0s。规程与代码见 [references/entrance-choreography.md](references/entrance-choreography.md)，马克笔标题用 `scripts/art_kit.py` 的 `marker_headline()`（按墨迹外框加 padding，四边等距）。

### 步骤 3：校验与布局质检

```bash
python vtl.py validate --spec <spec.json>       # 契约：闭集/时长上限/文件存在
node node/qc_layout.js --spec <spec.json>       # 几何：越界/截断/重叠/字幕遮挡（与渲染同源）
```

`validate` 退出码 2 或 `qc_layout` 有 ERROR 时必须修 spec，不得直接渲染。

### 步骤 4：渲染

```bash
python vtl.py render --spec <spec.json> --out <out.mp4> [--backend html|ffmpeg] [--only S3,S5]
```

默认 `html` 后端（Canvas 逐帧确定性渲染，动效完整）；`ffmpeg` 后端仅用于快速预览。`render` 自动先跑 validate + layout 质检。

**增量渲染**：html 后端带帧缓存 `<out>.frames/`。只改部分场景后加 `--only S3`（场景 id 或序号），只重截这些场景的帧（含其后转场帧），其余复用缓存——长片换文案秒级出片。素材文件内容变化、fps/画布/engine 变更自动失效缓存；`--only` 范围外有变更的场景会提示保留旧帧。

### 步骤 5：成片质检

```bash
python vtl.py qc --video <out.mp4> --spec <spec.json> --out-dir <qc-dir>
```

检查时长漂移（>0.5s）、削波（>-0.5dB）、结尾静音（>2s），并按场景抽首/中/尾帧。**必须目检抽帧**：字幕不遮挡主体、标题字号未被异常缩小、元素居中。

## 换素材出片

只改 `video-spec.json`，不碰模板结构：

| 要换的 | 改哪里 |
|---|---|
| 截图/图片 | `scenes[N].elements[M].src`（路径相对 spec） |
| 文案 | `elements[M].text` |
| 旁白 | `scenes[N].narration.file` + `duration` ≥ 旁白时长 + 0.5s |
| 字幕 | `scenes[N].caption.segments[].text/start/end` |
| BGM | `bgm.file`（旁白处自动闪避） |
| 只重渲某场景 | `render --only <场景id>`（其余复用缓存帧，秒级） |
| 旁白转字幕 | `python vtl.py captions --narration audio/narration-S3.mp3 --text "文案" --spec <spec> --scene S3`（标点分句+按时长对齐，直写 caption.segments） |

`captions` 参数：`--start`（首条起始，默认 0.3s）、`--tail`（末尾留白，默认 0.3s）、`--max-chars`（单条 ≤20 字，超长自动硬切）、`--out segments.json`（只输出不写 spec）。

旁白 TTS 配方（音色/语速/裁剪静音/字幕对齐）见 [references/tts-recipe.md](references/tts-recipe.md)；无正版 BGM 时 `python vtl.py bgm --out bgm.mp3 --duration 90` 生成占位。

## 环境要求

ffmpeg/ffprobe（PATH 中）、Python 3.10+ 含 Pillow/numpy、Node 18+、浏览器（系统 Chrome → Edge → Playwright 缓存 → 自动下载）。首次使用先 `python vtl.py doctor` 一键自检；在 `scripts/node/` 执行 `npm install` 安装 playwright。GBK 控制台已自动按 UTF-8 输出，spec 文件带 BOM 也能解析。

## 决策树

| 情况 | 处理 |
|---|---|
| 源视频有黑边/录屏外壳 | `analyze` 自动 cropdetect；用 `--scenes` 指定内容起止点排除外壳 |
| 场景切分过碎/过疏 | 调 `--threshold`（0.25–0.45）或手动 `--scenes` |
| 转场识别为 fade 但原片是滑动/圆形 | 脚本只能可靠区分 cut/fade/slide；其余由 Agent 读转场中帧后手填 |
| qc_layout 报文字截断 | 缩短文案、放大该区、或换布局；不要靠 `--force` 绕过 |
| 标题被自动缩号过多（INFO） | 该布局区域太小，缩短标题或增大布局 zone |
| BGM 与旁白混合无法分离 | 用 `assets/bgm-reference.m4a` 试听后自选纯 BGM |
| 原片版式 7 种预设装不下 | 用 `free` 布局：元素逐个带 `zone:[x,y,w,h]`（相对可用区比例），QC 与渲染同源约束 |
| 需要路径动画/3D/粒子/口播对口型/实拍重建 | 本技能明确不支持（闭集词表），告知用户边界并建议 openmotion 系列技能 |
| 改了文案要重渲很慢 | `render --only <场景id>` 增量渲染，其余场景复用缓存帧 |
| 一屏元素同时出现、节奏拖沓 | 拆层（标题 base/hot、卡片壳/截图/页脚）+ 逐元素 `anim.delay` 锚字幕段，见 [references/entrance-choreography.md](references/entrance-choreography.md) |
| 马克笔色块四边不像居中 | 用 `art_kit.marker_headline()`，按栅格化墨迹 bbox 加 padding（`textbbox` 会把字身留白算进去） |

## 参考

- [references/analysis-checklist.md](references/analysis-checklist.md)：视频转模板必采集字段清单（动画/主题/字幕/音频）
- [references/spec-schema.md](references/spec-schema.md)：video-spec.json 完整契约与动画闭集
- [references/layout-rules.md](references/layout-rules.md)：布局安全规则（安全区/字幕条/padding/缩字策略）
- [references/entrance-choreography.md](references/entrance-choreography.md)：逐元素入场编排（节奏分级 / 锚定字幕段 / 拆层方法 / 马克笔底排版红线）
- [scripts/art_kit.py](scripts/art_kit.py)：大字报素材工具（`marker_headline()` 墨迹居中马克笔标题、`seg_at()` / `clamp_delays()` 入场时间计算）
- [references/tts-recipe.md](references/tts-recipe.md)：旁白 TTS 配方（edge-tts 音色/语速/静音裁剪/字幕对齐）
- [examples/mini-spec/](examples/mini-spec/)：可运行的最小示例（含 free 布局与 shape 元素 + 渲染预览帧）
