# assmerge — 身份保持的双轨 ASS 样式合并与文本感知剪接

两家采访字幕使用**相同样式名但不同配色**。朴素合并会让后加载的样式表静默覆盖
前者，于是行内 `\rName` 复位跳到另一家的颜色；剪接若只改时间戳，幸存片段又会
从错误的默认样式重新解析。本工具在 `pysubs2` 之上解决这两个问题，交付能被
pysubs2 重开、能被独立渲染器（libass/ffmpeg）独立渲染的 ASS，并保留每个被
截/合样式阶段与复位目标的原始身份。

## 它如何避免题述两类错误

1. **同名异样式 → 身份命名，不覆盖。** 每个 `(轨道, 原始样式名)` 映射到稳定的
   输出名 `轨道__原名`（如 `A__Default`、`B__Default`）。行 `Style` 字段与所有
   行内 `\rName` 目标一起改写，裸 `\r`（回到本行样式）语义不变。
2. **同语义真可共用 → 内容寻址，一行实物。** 字段完全相等的样式只生成一条
   `[V4+ Styles]` 记录；规范行以字典序最小的属主命名，因此**合并反序不改变任何
   物理行名**。所有别名仍可经清单回推到原始身份。
3. **剪接 → 文本感知 + 状态物化。** 切点把事件文本在最近的覆写块边界拆开，尾部
   前置一个“物化前缀”，完整复刻切点处的有效样式（颜色/粗斜体/字号/字体/缩放等），
   使尾部与未剪源轨逐字渲染一致，而不是从首个默认样式重启。
4. **无法回推 → 明确位置，绝不臆测。** 时间相关卡拉OK（`\k/\kf/\t/\fad`）、
   定位（`\pos/\move`）、矢量绘图（`\p`）或任何未识别标签跨越切点时，剪接被
   拒绝：原事件整条保留，并在同一时间戳写入 `Comment` 标记，清单记录精确毫秒
   区间、字符偏移与原因。

## 目录

```
assmerge/
  assmerge/                 包
    tag_model.py            行内标签状态机：行走/复位/物化/不可移植判定
    style_table.py          样式表内容寻址合并（身份 + 共用）
    event_rewrite.py        行样式与 \rName 改写，无法解析即标记
    cutter.py               文本感知剪接引擎
    merger.py               顶层流水线 + 清单写出
    verifier.py             语义预言机 + libass 像素级逐帧验收
  fixtures/                 两份原始轨道与剪接计划（生成器产出）
  tests/test_assmerge.py    20 个单元/端到端测试
  make_fixtures.py          生成 track_a.ass / track_b.ass
  build_merged.py           双序（A,B 与 B,A）合并驱动
  run_verify.py             运行验收
  demo_naive_failure.py     朴素合并反例（libass 像素证据）
  measure_footprint.py      样式实物数 / 接缝峰值度量
  stress_footprint.py       大量重复字幕压力对照
artifacts/deliverables/     merged_a_b.ass / merged_b_a.ass + 清单
```

## 复现（隔离解释器，路径显式传入）

```bash
uv venv .venv
uv pip install --python .venv/bin/python -e . pillow numpy pytest

.venv/bin/python -I assmerge/make_fixtures.py assmerge/fixtures
.venv/bin/python -I assmerge/build_merged.py \
    --fixtures assmerge/fixtures --plan assmerge/fixtures/cut_plan.json \
    --out artifacts/deliverables
.venv/bin/python -I assmerge/run_verify.py \
    --deliverables artifacts/deliverables --workdir artifacts/verify_frames
.venv/bin/python -I -m pytest assmerge/tests -q
.venv/bin/python -I assmerge/demo_naive_failure.py \
    assmerge/fixtures artifacts/verify_frames/naive_demo
.venv/bin/python -I assmerge/measure_footprint.py artifacts/deliverables
.venv/bin/python -I assmerge/stress_footprint.py \
    assmerge/fixtures artifacts/verify_frames/stress
```

## 验收点 → 证据

| 验收要求 | 证据 |
| --- | --- |
| 两份素材反序结果一致 | `run_verify` 的 CROSS-ORDER EQUIVALENCE；物理行集合与身份映射相同 |
| 切点位于内联复位之前/之后 | 清单 `cuts[].kind = before_inline_reset / after_inline_reset`，逐帧 PASS |
| 同名异样式互不串色 | `A__*` 与 `B__*` 独立行；libass 在复位帧采到各自颜色 |
| 同语义真可共用 | `Shared` 两轨别名指向同一规范行，物理表仅一行 |
| 无法回推保留明确位置 | 清单 `unresolved[]`（毫秒区间+字符偏移+原因）+ 同时间戳 Comment，原事件整条保留 |
| 重复字幕不膨胀样式/峰值 | 617 事件仍为 7 条物理样式、接缝峰值 3（见 stress 输出） |
| 逐帧核对切点前后有效样式与片尾回弹 | verifier 对每个接缝头/尾及片尾 `\r` 回弹渲染并像素断言 |
| pysubs2 可重开、独立渲染 | 往返事件逐条 `equals`、样式指纹一致；libass 独立渲染通过 |

## 清单（manifest）字段

- `style_aliases`：每个 `(轨道, 原名)` → 输出名 / 规范物理行 / 全字段指纹；
- `name_map`：身份名映射，供复位目标回推；
- `event_provenance`：每个事件 id → 来源轨道、原始行样式、原始起始时间；
- `cuts`：每个接缝的边界字符、头/尾事件 id、物化前缀、复位前后分类；
- `unresolved`：被拒绝剪接的精确位置与原因；
- `rewrite_issues`：无法解析的行样式或 `\rName`（降级为裸 `\r` 并标记）。

事件 id 同时写入 ASS 的 `Name` 列（渲染器忽略），使交付文件本身可追溯。
