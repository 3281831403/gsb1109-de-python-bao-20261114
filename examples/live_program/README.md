# 实播对照归档：《城市夜航》跨年直播

本目录由 `livecue/scenario.py` 的 `build_demo_archive()` 生成，是一份
虚构但内部自洽的两小时长直播归档。节目总时长 7,200,000ms（02:00:00），
`program.json` 是完整节目基准（实际播出顺序、时段、14 个确认校时句、
容差与断言期望值），`manifest.json` 是 12 次投递的到达清单。

到达顺序（`received_seq`）与节目播出顺序（`program.json.broadcast_order`）
刻意不同。各文件对照如下。

| 投递 | 文件 | 逻辑分段 | 来源/时钟 | 实况作用 |
| --- | --- | --- | --- | --- |
| d1 | `segments/enc-a/seg_001.srt` | `seg_001_opening` | enc-a，continuous，offset 0 | 开场 00:00–10:00，含锚点 |
| d2 | `segments/enc-a/seg_002.srt` | `seg_002_intro` | enc-a | 10:00–20:00 |
| d3 | `segments/enc-a/seg_003.srt` | `seg_003_main_a` | enc-a | 20:00–30:00，第一个同名 `seg_003.srt` |
| d4 | `segments/enc-a/seg_004.empty.srt` | `seg_004_gap` | enc-a | 0 条 cue 的空投递，留下 40:00–50:00 空时段 |
| d5 | `segments/enc-a/seg_005.srt` | `seg_005_mid` | enc-a | 30:00–40:00（播出顺序在 d4 时段之前） |
| d6 | `segments/enc-c/seg_003.srt` | `seg_003_switch` | enc-c，restart_epoch | 台切换后同名文件，新历元从 0 开始，对应节目 50:00–60:00；含 ±抖动锚点 |
| d7 | `segments/enc-a/seg_006.srt` | `seg_006_dupe` | enc-a | 40:00–48:00 段首次投递，10 条 cue |
| d8 | `segments/enc-b/seg_007.srt` | `seg_007_wrap` | enc-b，wrap 周期 3,600,000ms | 80:00–90:00；文件内部第 4 条 cue 处时钟真实回绕 |
| d9 | `redeliveries/seg_006.redeliver.srt` | `seg_006_dupe` | enc-a | d7 的重投递，内容与 d7 相同，必须去重 |
| d10 | `redeliveries/seg_004.late.srt` | `seg_004_gap` | enc-a | 迟到完整重投递，8 条 cue 补齐 d4 的空时段 |
| d11 | `segments/enc-x/seg_008.srt` | `seg_008_guest` | enc-x，无映射无锚点 | 60:00–70:00 外来信号，初始进入待处理账 |
| d12 | `segments/enc-a/seg_009.srt` | `seg_009_finale` | enc-a | 100:00–120:00 收尾，末条 cue 结束于 120:00:00 |

直接验收（不补 d11 映射时，结果为 71 条 cue 加 1 个 open 待处理分段，
`verify` 仍应通过）：

```bash
python3 -m livecue run --archive examples/live_program \
  --out artifacts/livecue-example-out --state artifacts/livecue-example-state
python3 -m livecue verify --archive examples/live_program \
  --out artifacts/livecue-example-out
```

完整的断点恢复与映射复查取证运行 `python3 -m livecue proof`，它会复制
本场景到 `artifacts/livecue-proof/` 并分四个进程演练。为 d11 补映射的
示例规则见 `livecue/scenario.py` 的 `GUEST_MAPPING_OVERLAY`，proof
第四阶段会把它写成归档内的 `mappings.json`。
