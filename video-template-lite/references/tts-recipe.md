# 旁白 TTS 配方（edge-tts）

> 注意：edge-tts 走微软在线服务，生成旁白需要联网；本技能其余环节（渲染/QC/BGM 占位）均为纯本地。
> 已验证配方：`zh-CN-YunxiNeural` + 语速 `+6%`，适用于产品介绍片。

## 生成

```bash
pip install edge-tts
```

单条：

```bash
edge-tts --voice zh-CN-YunxiNeural --rate=+6% --text "手动出账，让财务效率翻倍。" --write-media audio/narration-S1.mp3
```

批量（PowerShell，旁白文案逐场景放在 `script/S1.txt … S8.txt`）：

```powershell
foreach ($i in 1..8) {
  edge-tts --voice zh-CN-YunxiNeural --rate=+6% `
    --text (Get-Content "script/S$i.txt" -Raw -Encoding UTF8) `
    --write-media "audio/narration-S$i.mp3"
}
```

## 裁剪首尾静音（建议必做）

TTS 首尾常有 0.2–0.5s 静音，不裁会拉长场景感知节奏：

```bash
ffmpeg -i in.mp3 -af "silenceremove=start_periods=1:start_threshold=-45dB,areverse,silenceremove=start_periods=1:start_threshold=-45dB,areverse" out.mp3
```

## 校准场景时长

```bash
ffprobe -v error -show_entries format=duration -of csv=p=0 audio/narration-S1.mp3
```

规则：场景 `duration` ≥ 旁白时长 + 0.5s（留呼吸感；`validate` 会提示）。旁白比画面短是正常的，长才有问题。

## 音色参考

| voice | 特点 | 适用 |
|---|---|---|
| `zh-CN-YunxiNeural` | 男声 · 阳光口语 | 产品介绍（默认推荐） |
| `zh-CN-XiaoxiaoNeural` | 女声 · 温暖 | 轻快/运营风格 |
| `zh-CN-YunyangNeural` | 男声 · 播音腔 | 正式汇报/政务 |
| `en-US-AriaNeural` | 女声 · 英文 | 英文版 |

语速建议 `+4%` ~ `+8%`：介绍片偏快一点更精神；超过 `+15%` 会出现吞字感。

## 字幕对齐

1. 旁白文案按标点切句（每段 ≤20 字，超出拆两条）
2. 在场景时长内按各段字数比例分配 `start/end`（首条 start ≥ 0.3s，末条 end ≤ duration − 0.3s）
3. 跑 `validate` 校验 segments；渲染后目检 qc 抽帧确认字幕与语音大致同步
