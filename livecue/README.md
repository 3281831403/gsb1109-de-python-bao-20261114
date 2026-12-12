# livecue：同节目时间轴上的直播分段字幕对账

`livecue` 是建立在本仓库 pysubs2 之上的直播字幕分段对账工具。它把多次、多源、
乱序到达的字幕分段，统一到**同一条节目时间轴**，交付稳定可查的 cue，并对时钟
回绕、不连续、重复投递、缺映射四类实况保留可核对的实播对照证据。

运行只依赖 Python 标准库与本仓库的 pysubs2（pysubs2 自身无第三方运行时依赖），
Python 3.10 及以上即可。所有时间内部使用整数毫秒，与 pysubs2 一致。

## 一键取证（验收主入口）

在仓库根目录执行：

```bash
python3 -m livecue proof
```

该命令会在 `artifacts/livecue-proof/` 下生成题述完整场景，并用**四个全新
Python 进程**演练断点恢复与映射复查（编排逻辑见 `livecue/proof.py`）：

1. 生成 12 次投递、10 个节目时段的归档；按到达序号只把 d1–d8 放入断点前
   归档，进程 A 首次对账（54 条规范 cue）；
2. 补入断点后到达的 d9–d12 文件并换成完整清单，进程 B 带同一账本恢复
   （71 条 cue；重投去重、迟到补空、缺映射挂账全部发生）；
3. 进程 C 再次重读完整归档复跑，跨进程时间轴哈希与 `cues.jsonl` 字节一致，
   重复输出为零；
4. 写入人工补映射 `mappings.json`，进程 D 复查缺映射分段，最终 79 条 cue、
   10 个时段全覆盖，独立验收全部通过。

成功时进程退出码为 0，终端最后一行是稳定标记：

```text
LIVECUE_PROOF_OK final_cues=79 duplicate_output_cues=0 duplicate_redelivery_occurrences_suppressed=10 max_anchor_residual_ms=16 duration_delta_ms=-500 cache_peak=4/4 restart_hash_equal=True
```

完整逐行证据在 `artifacts/livecue-proof/evidence/terminal_proof.log`，机器可读
断言结果在 `evidence/proof_result.json`，每个子进程的原始输出在
`evidence/phase1_run.log` … `evidence/phase4_final.log`，独立验收结果在
`evidence/phase2_verify.json` 与 `evidence/final_verify.json`。

也可以用文件入口运行同一件事：

```bash
python3 tools/run_livecue_proof.py --workdir artifacts/livecue-proof
bash tools/livecue_proof.sh
```

## 自带的实播对照归档

`examples/live_program/` 是生成器产出的静态归档，可直接对任意归档运行同一套
命令（该归档是“12 次投递全部到达、但尚未补 guest 映射”的状态，因此会留下
1 个 open 待处理分段）：

```bash
python3 -m livecue run \
  --archive examples/live_program \
  --out artifacts/livecue-example-out \
  --state artifacts/livecue-example-state \
  --cache-size 4
python3 -m livecue verify \
  --archive examples/live_program \
  --out artifacts/livecue-example-out
python3 -m livecue pending --state artifacts/livecue-example-state
```

`examples/live_program/README.md` 有逐文件的现象对照说明。场景生成器本身是
`livecue/scenario.py`，可用 `python3 -m livecue scenario --target <目录>`
重新生成一份字节确定的归档。

### 场景里的四份关键实况

| 现象 | 实际分段来源 | 原始时钟实况 | 对账后的节目时间 | 证据位置 |
| --- | --- | --- | --- | --- |
| 媒体时钟真实回绕 | d8 `segments/enc-b/seg_007.srt` | 周期 3,600,000ms；第 4 条 cue 从 `00:59:40` 回退到 `00:00:05.020` | 循环展开补回一个周期，锚点拟合平移约 1,400,000ms；9 条 cue 全部落在节目 4800s–5400s，回绕后首条为 5,005,010ms | 报告 `phenomena.clock_wrap`、`mappings.seg_007_wrap` |
| 同名文件、台切换后重新开始 | d3 `segments/enc-a/seg_003.srt`（逻辑段 `seg_003_main_a`，节目 1200s–1800s）与 d6 `segments/enc-c/seg_003.srt`（逻辑段 `seg_003_switch`，节目 3000s–3600s） | 第二份是 `restart_epoch`，原始时间从 0 重新计数，含 ±18/−14ms 编码器抖动 | 按各自校时锚点独立拟合偏移约 3,000,000ms，8 条 cue 落在 3005s–3595s；不沿用 d3 的 offset=0 | 报告 `phenomena.same_name_restart`、`phenomena.clock_epoch_reset` |
| 同一分段重复投递 | d7 `segments/enc-a/seg_006.srt` 与 d9 `redeliveries/seg_006.redeliver.srt`（内容相同） | 两份文件的 10 条 cue 事件身份完全一致 | 10 个事件组各归并 2 个 occurrence，规范输出只保留 10 条；10 个多余 occurrence 全部压制 | 报告 `duplicate_event_groups`、`duplicate_delivery_groups`，每个来源带 delivery_id、路径与 sha256 |
| 迟到重投递补到空时间段 | d4 `segments/enc-a/seg_004.empty.srt`（0 条 cue）与 d10 `redeliveries/seg_004.late.srt`（8 条 cue） | d4 早到但为空，节目 40:00–50:00 没有字幕 | d10 到达后补齐 `[2,400,000, 3,000,000]` 时段 | 报告 `phenomena.late_gap_fill`、`deliveries` 中 d4 的 `cue_count=0` |
| 缺少映射 | d11 `segments/enc-x/seg_008.srt`（未知源 enc-x，清单无偏移、无匹配校时句） | 原始时间 5,000–595,000ms | 不强行上轴，登记到 `state/pending.json`（reason=`no_clock_mapping`，含路径、sha、原始范围、历史）；补 `mappings.json` 后重跑，状态迁移为 `resolved` 且历史保留 | `pending_register`、`livecue pending`、`phenomena.missing_mapping` |

其余可核验数字（最近一次干净运行，断言由 `proof` 强制）：最终 79 条规范
cue、79 个唯一 event_id、输出重复 cue=0；15 个校时锚点最大残差 16ms
（容差 300ms）；节目基准时长 7,200,000ms，产物跨度 7,199,500ms（差
−500ms，首条 cue 从 500ms 开始），末条 cue 结束于 7,200,000ms（容差
1000ms）；缓存上限 4、峰值驻留 4、淘汰 8。

## 命令行

```text
python3 -m livecue run      --archive DIR --out DIR [--state DIR]
                            [--cache-size N] [--anchor-max-residual-ms MS] [--json]
python3 -m livecue verify   --archive DIR --out DIR
python3 -m livecue pending  --state DIR [--json]
python3 -m livecue scenario --target DIR
python3 -m livecue proof    [--workdir DIR] [--python EXE]
```

`run` 写出：

- `program.srt` / `program.ass`：合并后的同节目时间轴字幕，可被真实
  pysubs2 入口重新打开；ASS 的 `Name` 字段写入稳定 `event_id`；
- `cues.jsonl`：每条规范 cue 一行，含 event_id、节目时间、文本与全部
  投递来源（delivery_id、路径、sha256、到达序号、原始/去回绕/节目时间）；
- `reconciliation_report.json`：完整对账报告（映射、现象证据、覆盖、
  对齐、时长、缓存统计、账本恢复计数、时间轴指纹）；
- `state/ledger.jsonl`：只追加的投递入账与待处理状态流水；
- `state/state.json`：已处理投递账户与历次运行记录（原子替换写入）；
- `state/pending.json`：待处理账当前状态与分段迁移历史。

`verify` 不采信报告自述，而是重新打开 SRT/ASS、重读 `cues.jsonl`、重算
每个来源文件的 sha256，并检查 event_id 唯一、输出重复为零、时间有序、
缓存峰值不越上限、锚点残差与节目时长在容差内、未覆盖时段都能在待处理账
找到对应 open 分段。任何检查失败时退出码为 1，终端输出
`LIVECUE_VERIFY_FAIL`；全部通过输出 `LIVECUE_VERIFY_OK`。

## 归档格式

`manifest.json` 的 `deliveries` 是投递清单，`received_seq` 是全局唯一的
到达序号（不是节目播出顺序）：

```json
{
  "program_id": "example-program",
  "deliveries": [
    {
      "delivery_id": "d8",
      "segment_id": "seg_007_wrap",
      "source_id": "enc-b",
      "channel": "CH-1",
      "path": "segments/enc-b/seg_007.srt",
      "received_seq": 8,
      "received_at": "2026-12-31T20:19:58+08:00",
      "attempt": 1,
      "kind": "initial",
      "clock": {
        "domain": "enc-b",
        "mode": "wrap",
        "wrap_period_ms": 3600000
      }
    }
  ]
}
```

`clock.mode` 三种形态：

- `continuous`：原始时间单调连续；给出 `offset_ms` 时视为声明映射
  （主编码器时钟与节目时钟一致时为 0）；不给则尝试用锚点拟合；
- `wrap`：文件内时钟在 `wrap_period_ms` 处回绕；引擎按周期循环展开，
  记录每处回绕点的前后原始时间与补回量；
- `restart_epoch`：换源/台切换后新历元从零点开始；必须有独立的
  `segment_id` 与映射，引擎不会按文件名或来源继承上一段偏移。

`program.json` 是完整节目的对照基准：`expected_duration_ms`、
`alignment_tolerance_ms`、`duration_tolerance_ms`、`broadcast_order`、
`segments`（每个逻辑分段的实际播出时段）与 `anchors`（经确认的校时句
文本与节目时刻）。锚点按文本在本段 cue 中匹配，用去回绕后的起点拟合
`offset = median(program_ms - unwrapped_ms)`，中位数对少量编码器抖动稳健；
残差超过 `--anchor-max-residual-ms`（默认 500ms）的映射被判为矛盾，
分段转入待处理账而不是强行落轴。

人工复查后可在归档根目录放 `mappings.json`：

```json
{
  "mappings": [
    {
      "segment_id": "seg_008_guest",
      "mode": "continuous",
      "offset_ms": 5400000,
      "note": "对照完整节目录像确认",
      "anchors": [{"text": "这里是江对岸的分会场", "program_ms": 5405000}]
    }
  ]
}
```

## 关键设计语义

事件身份是 `evt_` + 对 `segment_id + 段内序号 + 归一化文本` 的 SHA-1
前缀。重投递同一分段时身份不变，因此归并为一条规范 cue；同名文件来自
不同台切换历元时使用不同的 `segment_id`，身份自然不同。每个规范 cue
保留全部 occurrence 来源，重复事件因此总能追到实际分段文件与哈希。

每次 `run` 都重新读取归档并由归档全量重算规范时间轴（输出是归档与
映射的纯函数，带确定性指纹）；`state/` 账本负责跨进程记住投递入账与
待处理状态。断点后换进程重跑：已入账投递不重复记账，时间轴不重排、
不重放，两次产物字节一致。

活跃分段缓存 `BoundedSegmentCache(max_segments=N)` 是按解析后文件对象
个数计的 LRU 缓存，上限为正整数构造参数；任意时刻驻留数与峰值都不超过
上限，`hits/misses/evictions/peak_resident` 进入报告与验收。

## 作为库使用

```python
from livecue import reconcile_archive, BoundedSegmentCache
from livecue.verify import verify_outputs

report = reconcile_archive(
    "/path/to/archive",
    out_dir="/path/to/out",
    state_dir="/path/to/state",
    cache_max_segments=8,
)
result = verify_outputs("/path/to/archive", "/path/to/out")
assert result["ok"]
```

## 测试

```bash
python3 -m pytest tests/test_livecue_timebase.py \
    tests/test_livecue_cache_identity.py \
    tests/test_livecue_reconcile.py \
    tests/test_livecue_cli_proof.py -q
python3 -m pytest tests -q   # 含 pysubs2 原有全部测试
```

新增 18 个测试覆盖回绕数学、身份稳定性、缓存硬上限与淘汰、四现象完整
对账、补映射闭环、跨进程 `python -m livecue proof` 端到端与 CLI 流程；
仓库全部 163 个测试通过。
