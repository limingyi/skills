# examples/mini-spec — 可运行最小示例

零外部素材的最小 `video-spec.json`（2 场景 / 4.6s / 静音），演示：

- `cover-center` 预设布局 + drop-back / pop 入场
- `free` 自由布局：元素用 `zone` 精确排版（v1.1）
- `shape` 装饰卡片（v1.1 起实际绘制）
- 底部字幕 segments

## 运行

```bash
cd <skill-root>/scripts
python vtl.py render --spec ../examples/mini-spec/video-spec.json --out mini.mp4
```

约 10s 出片（138 帧）。改 S2 文案后再跑 `--only S2` 可验证增量渲染（应显示"增量 75 帧（复用 63）"）。

## 预览

`preview/` 内为渲染抽帧（640×360）：`s1-cover.jpg` / `transition.jpg` / `s2-free.jpg`。
