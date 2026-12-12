# microdvd-diag — MicroDVD 双速转制片时序诊断

面向“转制后接回原片、帧号看似连续，整条用同一帧率导入时开头正确、后半漂移”的
历史 MicroDVD 素材。不依赖任何视频画面，只用字幕帧号、片方许可帧率、一处许可切换区
和若干经确认的校时句，给出：

* 每组**满足全部有效（confirmed）锚**的帧率段 (r1 → r2)、接续帧号 s 的可行域、
  片头偏移 Δ 的可行域与整数解点；
* 每条被排除解释的**排除见证**：具体是哪条原句（或哪两句）使它不成立，并可反证；
* 对只标为“疑似录错”的句子**不无条件剔除**：不参与可行性，仅在每个解上独立复核；
* 跨切字幕（一条字幕的 start/end 分处接续点两侧）可独立重查；
* 单速错误导入 vs 真实双速时间的逐条漂移对照。

## 模型

帧号 f 的时间（毫秒）在接续点 s 两侧分别用 r1、r2 解释，Δ 为未知片头偏移：

```
T(f) = f·1000/r1 + Δ                      (f <  s)
T(f) = s·1000/r1 + (f-s)·1000/r2 + Δ      (f >= s)
```

全部内部运算用 `fractions.Fraction` 精确完成；最终整数毫秒经 `round()`，与
`pysubs2.time.frames_to_ms` 的舍入完全一致。

## 与 pysubs2 真实入口的关系

载入走真实的 `SSAFile.load(path, format_="microdvd", fps=1.0)`：fps=1.0 时
`frames_to_ms(f, 1.0) == 1000·f` 对整数帧恒等，因此从事件毫秒无损还原原始帧号，
诊断全程在帧域进行，校正结果再经 `SSAFile.to_string("srt")` 导出。测试会验证
帧号往返与 SRT 重新解析。

## 隔离与复跑

工具与夹具分目录存放（`tools/` 与 `fixtures/`），所有 Python 以 `-I` 运行，
避免把夹具目录放进导入路径：

```bash
# 一次性环境（在仓库根目录）
uv venv tools/.venv
uv pip install --python tools/.venv/bin/python -e . -e tools
# 重新生成合成夹具
tools/.venv/bin/python -I tools/generate_fixtures.py fixtures
# 测试
tools/.venv/bin/python -I -m pytest -c tools/pytest.ini tools/tests
```

## 命令

```bash
# 完整诊断（人类可读）
microdvd-diag diagnose <file.sub> <anchors.json>
# 机器可读
microdvd-diag diagnose <file.sub> <anchors.json> --json
# 用最佳解导出校正 SRT
microdvd-diag diagnose <file.sub> <anchors.json> --emit-srt corrected.srt
# 单速错误导入的漂移对照
microdvd-diag drift <file.sub> <anchors.json> --naive-fps 25
# 给定解，逐条事件（含跨切）独立重查
microdvd-diag recheck <file.sub> <anchors.json> \
    --r1 25 --r2 23.976 --switch-frame 12000 --delta -1500
```

（等价的模块调用：`python -I -m microdvd_diag.cli ...`）

## 校时句侧车格式

```json
{
  "permitted_fps": [23.976, 24.0, 25.0],
  "switch_window": [8000, 20000],
  "default_tolerance_ms": 120,
  "anchors": [
    {"label": "head-1", "event": 0, "side": "start",
     "observed": "0:00:18.500", "tolerance_ms": 60, "kind": "confirmed"},
    {"label": "suspect-12", "event": 12,
     "observed": "5:21:04.852", "tolerance_ms": 80, "kind": "suspected"}
  ]
}
```

`observed` 可为 `"H:MM:SS.mmm"` 字符串或毫秒数；`kind` 取 `confirmed` /
`suspected`；`side` 取 `start` / `end`（后者用于跨切事件的 end 帧复核）。

## 合成场景（均在 fixtures/ 下，无任何视频画面）

| 目录 | 场景 | 预期 |
| --- | --- | --- |
| `short_single_speed` | 短片独立时间戳、单速 25fps | 单速解命中真值 Δ=800；因全部锚都在前段，单速与“切换点在末锚之后”的双速组进入**实际平手**（最大残差相同，仅 1ms 舍入级差异），工具不替使用者二选一 |
| `long_dual_speed` | 长片真实换速 25→23.976，含 45 万帧空隙与疑似句 | 唯一可行组，s/Δ 域含真值；疑似句残差 −840ms 超差但保留 |
| `tie` | 秒级时间戳、宽容差 | 多个帧率段**严格平手**（tie_key 完全相同），报告显式列出 |
| `no_alignment` | confirmed 锚自相矛盾（等效 30fps） | 无合法对齐，并点名最小阻塞句集（单句或句对），附最小性反证 |
| `cross_cut` | 一条字幕跨越接续点 | start/end 各自重算，end 帧锚残差为 0；23.976/24 两种后段帧率在该容差下实际平手 |
| `bench` | 空隙 10万→500万帧、事件/锚数增长 | 见下 |

## 成本特性

求解器枚举的是“许可帧率对 × 由锚帧号诱导的分区 × 整数 (s, Δ)”，**空隙本身不产生
任何枚举**。基准（`fixtures/bench`，见 `artifacts/benchmark.json`）：

* 空隙 100k → 5,000k 帧（50 倍）：约束求值次数与峰值内存恒定；
* 锚条数 2 → 12：求值量随锚/分区组合增长，峰值内存基本持平；
* 读量只取决于真实字幕条数（经 pysubs2 解析的事件数），与空隙长度无关。

## 已知边界（诚实声明）

* 模型只覆盖**一次**换速（片方许可的一处切换区）；多段换速需扩展模型。
* 排除见证的松弛搜索做到句对级别；若需同时放松三条以上，报告会明确说明而非漏报。
* 当全部锚都在接续点同侧时，数据本身无法区分单速与双速，工具以“平手组”如实呈现，
  不会静默选择。
