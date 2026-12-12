# windowkit — 固定录音窗选取与可播放交付

在某次现场录音的交付里，录音设备只能整块吐出**固定长度**的窗口，字幕却来自两条
轨道（同一句话可能在两轨各出现一次），其中一条**必选发言**正好跨在两个窗口的接缝
上，另有一段**禁止外发**的对白。目标是在给定窗口清单与段数上限 `K` 内，选出覆盖最
多**真实**发言的非重叠窗口；任何只截到半句的结果都不能记成功。

本目录在 `pysubs2.sampler` 之上交付：

1. **可独立复跑的选取**（`pysubs2.sampler.select_windows`）：按来源号合并双轨，
   同一句只算一次；窗口若切穿任何发言或含禁发对白即不可交付；在 `K` 个互不重叠的
   窗口内求最大覆盖（按结束时间的区间 DP），候选乱序、两轨对调都不改变结果。
2. **真实可播放的产物**：每个选中窗口从源 WAV **流式**拷出（有界分块，从不整段读入
   内存），写入独立 WAV；若窗口越出音频或短于一帧则拒绝写半截文件。
3. **逐句真实收录范围**：清单记录每句在源文件与所属 clip 中的帧范围、文字、双轨原始
   行号与时间。
4. **禁发与无解的证据**：禁发对白按**原轨道时间**列出；必选句无解时给出具体不可用窗
   及其原因，若属接缝则给出接缝毫秒数与左右两半各由哪些窗口承载。

## 它如何避免题述两类错误

* **边界切半 → 不算覆盖。** 覆盖判定要求某个被选窗口**完整包含**整句；贴边相接的
  两个窗口允许同时选中，但接缝处的句子不计覆盖。若该句是必选，`missing_required`
  给出 `seams`：接缝时刻、承载前半/后半的窗口 ID。
* **禁发对白混入 → 窗口直接作废。** 任何与禁发句相交的候选窗都进入
  `window_violations` / `unusable_candidates`，永不入选；清单同时按原轨道行号与
  毫秒区间列出禁发内容。
* **双轨重复 → 按来源号去重。** 合并时取时间并集，禁发/必选标记取或；覆盖按来源号
  计数，两轨对调结果不变。
* **内存 → 选择只看时间戳。** 选窗不读 PCM；抽窗按 `AUDIO_CHUNK_FRAMES` 分块，峰值
  随分块大小而非录音长度增长（见 `measure_footprint.py`）。

## 目录

```
pysubs2/sampler.py             核心：Utterance/CandidateWindow/select_windows/
                               SeamEvidence/write_window_clip/probe_clip
tests/test_sampler.py          单元测试（含穷举对拍、流式读取、截断检测）
windowkit/
  pipeline.py                  配置解析、双轨标注、候选可抽取审计、逐句范围
  audio_evidence.py            流式帧比对与能量（不整段读 PCM）
  make_fixtures.py             生成两轨 SRT、源 WAV、乱序候选
  run_select.py                select / verify 两个入口
  demo_naive_failure.py        反例：只数“碰到”的窗口会切句并带出禁发段
  measure_footprint.py         选择内存与流式抽取峰值
  run_acceptance.sh            一键验收
  tests/test_windowkit.py      端到端、乱序、换轨、篡改/截断拒绝
  fixtures/                    生成的素材（可随时重建）
```

## 复现

```bash
bash windowkit/run_acceptance.sh
```

或分步：

```bash
python3 -I windowkit/make_fixtures.py windowkit/fixtures
python3 -I windowkit/run_select.py select \
    --config windowkit/fixtures/session.json --out artifacts/delivery
python3 -I windowkit/run_select.py verify \
    --manifest artifacts/delivery/manifest.json \
    --out artifacts/delivery/verify.json
python3 -I windowkit/demo_naive_failure.py windowkit/fixtures artifacts/delivery
python3 -I windowkit/measure_footprint.py artifacts/footprint
python3 -m pytest tests/test_sampler.py windowkit/tests -q
```

## 验收点 → 证据

| 要求 | 证据 |
| --- | --- |
| 给定窗口与段数内覆盖最多真实发言 | `verify` 用**独立穷举**重算最优值并与交付覆盖数比对 |
| 双轨重复只算一次 | 合并按 `source_id`；`verify` 的换轨重跑给出相同覆盖 |
| 必选缺口可独立复盘 | `missing_required[].seams`：接缝毫秒 + 左右半窗口 ID；`verify` 复核接缝确在句内且两侧各只含一半 |
| 越过接缝不得记成功 | 半句在能量上确有语音（`demo` 与 `verify` 双证），且任何单窗都不含整句 |
| 禁发对白按原轨道时间可查 | `forbidden_dialogue[].original_copies`（轨道、行号、起止毫秒） |
| 禁发窗的具体清单 | `unusable_candidates[]` / `selection.forbidden_windows` |
| 窗口真实可从源音频抽出 | `candidate_windows[].extractable`；越界窗 `reason` |
| 可播放的产物 | 每个 clip 被 `wave` 与 `ffprobe` 两个独立读取端解码，时长/帧数与声明一致；帧内容与源逐字节相同 |
| 每句真实收录范围 | `utterances[]`：源帧范围 + clip 内帧偏移 |
| 实际选中窗数 | `verify` 从清单与 clip 头计数，`selected_count` |
| 候选乱序不影响 | `verify` 重排后重跑，选中集合相同 |
| 两轨对调不影响 | `verify` 反转轨道顺序重建后重跑，覆盖与窗口相同 |
| 不占全段 PCM 内存 | `measure_footprint.py`：300 s 源（9.16 MiB）峰值 42.9 KiB，且 10× 更长的源峰值不变 |
| 只截一半/篡改被拒 | `tests/test_windowkit.py`：篡改覆盖声明、截断 clip 均使 `verify` 失败 |

## 物料说明（fixture）

源音频 60 s / 8 kHz / 16-bit 立体声；每句是不同频率的正弦 burst，句间为真静音，
因此“这半句里到底有没有语音”可由能量直接判定。候选窗 5 s 一格并额外错位半格，另有
一个越出音频末端的窗口。必选句 5 的区间 `21500–25500 ms` 恰好跨过 `22500` 与
`25000` 两个候选边界；禁发句 4 在 `15000–17500 ms`，两轨同一行。`expectations.json`
记录所有关键区间、频率与文件哈希。
