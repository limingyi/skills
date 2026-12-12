# 视频转模板：必采集字段清单

> Agent 读取 `frames/` 后逐场景填写。脚本（analyze.py）已自动给出标 ✓ 的项；其余必须由视觉识别补齐。
> 原则：记录"一致的视觉系统"而非每帧的独特内容；优先捕捉转场中间帧与动效起止帧。

## 1. 场景结构

| 字段 | 来源 | 说明 |
|---|---|---|
| start / end / duration | ✓ 脚本 | 切点 ±0.5s 容差；自动切点已吸附旁白停顿（`boundaryCorrection` 记录修正）；手动 `--scenes` 可修正且不吸附 |
| layout | Agent | 从闭集选最接近的：`title-top-shot-center` `versus-duo` `title-left-shot-right` `title-top-card-center` `cover-center` `bullets-center` `end-reveal`，或 `free`（元素逐个带 zone）；预设都不像时选最接近的并在 TEMPLATE.md 记录差异 |
| ocr 文案 | ✓ 本地 OCR（需 `pip install rapidocr-onnxruntime`） | `scenes[N].ocr[]`：text/score/box(帧内 px)/ratio(画布相对比例)/frames(命中帧数)；**Agent 必须校对错漏字**、按语义分组为元素（标题/正文/徽章），OCR 不区分元素归属 |
| entrance 入场方向参考 | ✓ 脚本（帧差+位移搜索） | `scenes[N].entrance.guess`（slide-left/right/up、fade-down、fade-or-pop、none）；**非确定性**，读 start/mid 帧对比确认后才写入 anim.type |

## 2. 主题与背景

| 字段 | 来源 | 说明 |
|---|---|---|
| bg 色值 | ✓ 脚本（角部中位数） | 每场景一个 |
| bgStyle（plain / dots / gradient / image） | ✓ 点阵自动识别；其余 Agent | 点阵记录点距与透明度（目测估） |
| palette 全片色板 | ✓ 脚本 8 色 | 主色/强调色/文字色从中挑 |
| text.colorGuess（深/浅字） | ✓ 脚本（标题区亮度） | 需 Agent 确认 |
| hasStrokeOrShadow | ✓ 脚本（边缘密度） | Agent 确认是描边还是投影，记录颜色/宽度（描边 ≈ 0.1–0.14em） |
| 卡片样式 | Agent | 圆角半径、描边色/宽、阴影（颜色/模糊/偏移）；用 `theme.card` 表达 |
| 装饰元素 | Agent | 星星/几何/线条等漂浮物：位置比例、颜色、是否动 |
| 与背景的融合方式 | Agent | 元素是浮在背景上（投影）还是嵌入（同色描边/无边） |

## 3. 文字样式

| 字段 | 说明 |
|---|---|
| font 家族/字重 | 圆体/手写/黑体/衬线；粗细 |
| titleSize / bodySize | 相对画布高度的占比（如 58/720） |
| letterSpacing / 行距 | 目测，默认 0 / 1.0 |
| 强调方式 | 色块高亮 / 下划线 / 变色 / 放大 |
| 中英混排 | 字体是否分开（英文更粗/更细） |

## 4. 动画（核心，必须完整采集）

每个元素记录三类，缺省为 `fade`：

| 类别 | 闭集 | 采集要点 |
|---|---|---|
| enter 进入 | fade fade-up fade-down slide-left slide-right slide-up drop-back pop zoom zoom-out bounce elastic spin flip wipe blur typewriter zoom-in(kenburns) | 读 start 帧与 mid 帧对比：方向（上下左右）、是否过冲（drop-back/pop）、是否缩放（zoom/pop）、是否旋转（spin/flip）；入场时长统一 ≤0.45s |
| exit 退出 | none fade fade-up fade-down slide-left slide-right slide-up shrink zoom blur | 读 end 帧：是否提前消失、方向；退出 ≤0.35s |
| emphasis 强调 | pulse pulse-lg wiggle shake glow highlight underline color-pop bounce ring | 元素静止后是否有脉冲/抖动/发光/下划线；记录触发时刻 `at`、是否循环 `repeat` |
| 转场 | cut fade slideleft slideright slideup slidedown circleopen circleclose wipeleft wiperight wipeup wipedown zoomin zoomout blur flip pushleft diag | ✓ 脚本区分 cut/fade/slide；圆形/翻转/缩放类须 Agent 读转场中帧确认；时长 0.3–0.8s |

采集方法：对比同场景 `start / mid / end` 三帧 + 必要时用 ffmpeg 抽转场前后 0.3s 的连续帧。

## 5. 字幕

| 情况 | 处理 |
|---|---|
| ✓ 脚本 `likelyCaption` 且 Agent 确认有字幕 | 记录：位置（底部偏移）、字号、颜色、描边色/宽、背景条、每屏行数、每段时长节奏 |
| 无原片字幕 | 字幕样式与文字风格一致：字体同 `theme.text.font`，默认白字 + 深色描边（0.12em），置于安全区底部上方；`segments` 与旁白对齐——直接用 `vtl.py captions --narration <音频> --text <文案> --spec <spec> --scene <S id>` 自动分句对齐，每段 ≤20 字（单行） |

## 6. 音频

| 字段 | 来源 | 说明 |
|---|---|---|
| narration 分场景切片 | ✓ 脚本 | 混音轨切片，含 BGM 残留 |
| bgm-reference 整轨 | ✓ 脚本 | 无法分离人声时作参考；正式出片自选纯 BGM |
| 纯音乐段 | ✓ silencedetect | 存在则可截取作 BGM |
| 音量关系 | Agent 试听 | BGM 相对旁白的响度，写入 `bgm.volume`（默认 0.3）与 `duckLevel` |

## 7. 业界对照补充（相对常见视频转模板方案）

| 维度 | 常见方案 | 本技能 |
|---|---|---|
| 颜色 | 主色板 | 主色板 + 每场景背景 + 文字深浅推断 |
| 排版 | 字体家族 | 字体/字重/字号占比/描边/阴影/强调方式 |
| 动效 | 转场 + 整体节奏 | 进入/退出/强调/转场四类闭集 + 时长上限 |
| 布局 | 构图描述 | 闭集布局 + 安全区几何（可校验） |
| 字幕 | 常缺省 | 有则采集，无则继承文字风格并给默认值 |
| 音频 | 常缺省 | 分场景切片 + BGM 参考 + 闪避混音 |
| 可校验性 | 无 | validate（契约）+ qc_layout（几何）+ qc（成片）三层 |
