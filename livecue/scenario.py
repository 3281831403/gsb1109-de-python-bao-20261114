"""题述实播对照场景的确定性生成器。

生成一份虚构长直播《城市夜航》（节目总时长 7,200,000ms = 2 小时）的
归档，其中完整包含题目点名的全部实况：

- d8 seg_007_wrap：enc-b 媒体时钟在文件内部于节目 5000s 处真实回绕
  （周期 3,600,000ms），未展开时后半段 cue 会落到 0 附近、被排到开场前；
- d3 与 d6 同名文件 seg_003.srt：前者是 enc-a 主频道 20:00-30:00 段，
  后者是台切换后 enc-c 备用源在 50:00-60:00 重新开始的新历元；
- d4 seg_004.empty.srt 是早到的空投递，d10 seg_004.late.srt 是迟到的
  完整重投递，补齐节目 40:00-50:00 的空时间段；
- d7 与 d9 是 seg_006 的同一分段两次投递（内容逐字节一致），重投重复；
- d11 seg_008_guest 来自未知源 enc-x，没有可用校时锚点，初始进入待处理账，
  随后由 mappings.json 补映射复查通过。

时间数据全部以“节目时间”书写，再按各源时钟形态编码成原始文件时间戳，
因此对照关系可以从原始文件、清单、program.json 三层逐一核对。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pysubs2

PROGRAM_ID = "city-night-voyage-20261212"
EXPECTED_DURATION_MS = 7_200_000
PHASE1_MAX_SEQ = 8
CACHE_MAX = 4


def ms(seconds: float) -> int:
    return int(round(seconds * 1000))


@dataclass(frozen=True)
class CueSpec:
    start_s: float
    end_s: float
    text: str
    raw_jitter_ms: int = 0


@dataclass(frozen=True)
class FileScenario:
    delivery_id: str
    segment_id: str
    path: str
    received_seq: int
    source_id: str
    channel: str
    kind: str
    # 原始时间戳编码方式：identity（raw=节目时间）、epoch（raw=节目-epoch_start）、
    # wrap（raw=(节目-unwrap_origin) mod period）、unknown（同 epoch 但无映射）。
    encoding: str
    epoch_start_ms: int = 0
    wrap_origin_ms: int = 0
    wrap_period_ms: int = 0
    clock_mode: str = "continuous"
    clock_offset_ms: int | None = 0
    received_at: str = ""
    attempt: int = 1
    note: str = ""
    cues: list[CueSpec] = field(default_factory=list)


def _cue_tables() -> dict[str, list[CueSpec]]:
    return {
        "seg_001": [
            CueSpec(0.5, 4.0, "（片头音乐）城市夜航，现在开始"),
            CueSpec(5.0, 9.5, "各位观众晚上好，欢迎收看《城市夜航》直播"),
            CueSpec(12.0, 16.0, "我是今晚的主持人林岚，在演播室向大家问好"),
            CueSpec(20.0, 25.0, "今天的直播将持续两个小时，陪您走过城市的夜晚"),
            CueSpec(60.0, 65.0, "先来看今晚的第一条路线：江滨步道"),
            CueSpec(120.0, 125.0, "记者已经到达江滨步道，那里的灯光刚刚亮起"),
            CueSpec(300.0, 305.0, "江边的风很大，观众朋友们的热情却没有减弱"),
            CueSpec(560.0, 595.0, "开场段落告一段落，我们把信号交给前方记者"),
        ],
        "seg_002": [
            CueSpec(605.0, 610.0, "这里是江滨步道的主入口，人流正在有序进入"),
            CueSpec(660.0, 665.0, "沿街的商铺都挂上了跨年的装饰"),
            CueSpec(720.0, 726.0, "我们看到，志愿服务站为夜跑的市民准备了热水"),
            CueSpec(900.0, 905.0, "接下来镜头会沿着步道向东，全程大约三公里"),
            CueSpec(1080.0, 1086.0, "第一站是去年落成的江景观景平台"),
            CueSpec(1150.0, 1195.0, "平台上已经聚集了不少等待倒计时的市民"),
        ],
        "seg_003a": [
            CueSpec(1205.0, 1210.0, "观景平台的视野非常开阔，可以看到两岸的灯火"),
            CueSpec(1260.0, 1266.0, "对岸的摩天轮今晚提前亮灯"),
            CueSpec(1400.0, 1406.0, "据现场工作人员介绍，摩天轮的灯光秀每半小时一场"),
            CueSpec(1500.0, 1505.0, "现在我们连线塔顶的摄像同事"),
            CueSpec(1620.0, 1626.0, "从塔顶看下去，整条江岸像一条发光的带子"),
            CueSpec(1740.0, 1795.0, "二十点整的灯光秀即将开始，请大家不要眨眼"),
        ],
        "seg_005": [
            CueSpec(1805.0, 1810.0, "灯光秀结束，江面恢复了平静"),
            CueSpec(1860.0, 1865.0, "接下来我们前往老城区的骑楼街"),
            CueSpec(1920.0, 1926.0, "骑楼街的老字号今晚延长了营业时间"),
            CueSpec(2000.0, 2006.0, "这家开了四十年的糖水铺，今晚排起了长队"),
            CueSpec(2100.0, 2105.0, "老板说，最受欢迎的是姜汁撞奶"),
            CueSpec(2200.0, 2206.0, "街角的评书场正在讲一段城市旧事"),
            CueSpec(2340.0, 2395.0, "老城区的故事，我们稍后继续"),
        ],
        "seg_004_full": [
            CueSpec(2405.0, 2410.0, "现在回到骑楼街，评书场的演出还在继续"),
            CueSpec(2460.0, 2466.0, "今晚的曲目讲的是这座城市一百年前的码头"),
            CueSpec(2520.0, 2526.0, "台下的听众里，有不少是祖孙三代一起来的"),
            CueSpec(2600.0, 2606.0, "评书先生的醒木一拍，全场安静下来"),
            CueSpec(2700.0, 2705.0, "码头的故事讲到了最后一批船工的离开"),
            CueSpec(2800.0, 2806.0, "散场之后，观众会沿骑楼走到江边"),
            CueSpec(2900.0, 2906.0, "十五分钟后，那里将有一场民谣演出"),
            CueSpec(2960.0, 2995.0, "我们的记者会在民谣现场继续为您报道"),
        ],
        "seg_003_switch": [
            CueSpec(
                3005.0, 3010.0,
                "信号切换到第二演播室，这里是城市频道的备用直播间",
                raw_jitter_ms=18,
            ),
            CueSpec(
                3060.0, 3066.0,
                "换源之后，我们继续关注骑楼街到江边的动线",
                raw_jitter_ms=-14,
            ),
            CueSpec(3120.0, 3126.0, "新的摄像机位架设在民谣舞台的侧后方"),
            CueSpec(3200.0, 3206.0, "民谣演出的第一首歌，写给深夜下班的人"),
            CueSpec(3300.0, 3305.0, "歌手说，这首歌的灵感来自江面上的夜班船"),
            CueSpec(3400.0, 3406.0, "现场观众举起手机，灯光汇成一片星海"),
            CueSpec(3500.0, 3506.0, "演出将持续到十点整的跨年倒计时"),
            CueSpec(3560.0, 3595.0, "备用信号工作正常，我们把画面切回主演播室"),
        ],
        "seg_006": [
            CueSpec(3605.0, 3610.0, "回到主演播室，主持人正在汇总今晚的路线"),
            CueSpec(3700.0, 3706.0, "从江滨步道到老城骑楼，再到江边民谣现场"),
            CueSpec(3800.0, 3806.0, "三路记者发来的画面都已确认"),
            CueSpec(3900.0, 3905.0, "接下来是观众互动环节"),
            CueSpec(4000.0, 4006.0, "弹幕里有观众问，跨年倒计时在哪里举行"),
            CueSpec(4060.0, 4066.0, "答案是江中心的观景平台，主会场设在那里"),
            CueSpec(4200.0, 4206.0, "警方提示，前往主会场的市民请听从现场引导"),
            CueSpec(4400.0, 4406.0, "地铁延长运营一小时，末班车推迟到零点半"),
            CueSpec(4600.0, 4606.0, "我们来看一下主会场的实时人流"),
            CueSpec(4700.0, 4795.0, "主会场已经座无虚席，倒计时准备进入最后一小时"),
        ],
        "seg_007_wrap": [
            CueSpec(4805.0, 4810.0, "主会场的灯光开始按倒计时节奏变化"),
            CueSpec(4900.0, 4906.0, "摄像信号由备用编码器乙接管"),
            CueSpec(4980.0, 4986.0, "编码器时钟接近这一轮的终点"),
            CueSpec(
                5005.0, 5010.0,
                "时钟回绕之后，画面继续进入倒计时时段",
                raw_jitter_ms=20,
            ),
            CueSpec(5060.0, 5066.0, "现场的倒计时牌显示，距离零点还有五十多分钟"),
            CueSpec(5120.0, 5126.0, "江面上的船鸣响汽笛，像是在提前致意"),
            CueSpec(5200.0, 5206.0, "主持人连线三路记者，确认各自位置"),
            CueSpec(5300.0, 5306.0, "观景平台的大屏幕开始播放城市年度影像"),
            CueSpec(5360.0, 5395.0, "年度影像里，有这座城市清晨的第一班渡轮"),
        ],
        "seg_008_guest": [
            CueSpec(5405.0, 5410.0, "（外来信号）这里是江对岸的分会场"),
            CueSpec(5460.0, 5466.0, "分会场的倒计时装置已经就位"),
            CueSpec(5520.0, 5526.0, "本地市民代表将在这里敲响新年钟声"),
            CueSpec(5600.0, 5606.0, "目前现场秩序良好"),
            CueSpec(5700.0, 5705.0, "钟声将在零点准时响起"),
            CueSpec(5800.0, 5806.0, "我们将在主会场和分会场之间来回切换"),
            CueSpec(5900.0, 5906.0, "感谢各路人马的配合"),
            CueSpec(5960.0, 5995.0, "外来信号暂告一段落"),
        ],
        "seg_009": [
            CueSpec(6005.0, 6010.0, "主会场的倒计时进入最后阶段"),
            CueSpec(6100.0, 6106.0, "主持人和三路记者在大屏幕前汇合"),
            CueSpec(6200.0, 6206.0, "回顾这两个小时，我们走过了城市的夜色"),
            CueSpec(6400.0, 6406.0, "从江边到骑楼，从民谣到灯火"),
            CueSpec(6600.0, 6606.0, "弹幕里满屏都是新年快乐"),
            CueSpec(6800.0, 6806.0, "倒计时牌上的数字开始跳动"),
            CueSpec(7000.0, 7006.0, "十、九、八……请和我们一起倒数"),
            CueSpec(7100.0, 7106.0, "三、二、一——新年快乐！"),
            CueSpec(7150.0, 7200.0, "今晚的《城市夜航》到这里结束，感谢陪伴，我们明年再见"),
        ],
    }


def scenario_files() -> list[FileScenario]:
    tables = _cue_tables()
    return [
        FileScenario(
            delivery_id="d1", segment_id="seg_001_opening",
            path="segments/enc-a/seg_001.srt", received_seq=1,
            source_id="enc-a", channel="CH-1 城市频道", kind="initial",
            encoding="identity", clock_mode="continuous", clock_offset_ms=0,
            received_at="2026-12-31T18:59:58+08:00",
            note="开场分段，主编码器时钟与节目时钟一致",
            cues=tables["seg_001"],
        ),
        FileScenario(
            delivery_id="d2", segment_id="seg_002_intro",
            path="segments/enc-a/seg_002.srt", received_seq=2,
            source_id="enc-a", channel="CH-1 城市频道", kind="initial",
            encoding="identity", clock_mode="continuous", clock_offset_ms=0,
            received_at="2026-12-31T19:09:58+08:00", cues=tables["seg_002"],
        ),
        FileScenario(
            delivery_id="d3", segment_id="seg_003_main_a",
            path="segments/enc-a/seg_003.srt", received_seq=3,
            source_id="enc-a", channel="CH-1 城市频道", kind="initial",
            encoding="identity", clock_mode="continuous", clock_offset_ms=0,
            received_at="2026-12-31T19:19:58+08:00",
            note="文件名 seg_003.srt 的第一份（主频道 20:00-30:00）",
            cues=tables["seg_003a"],
        ),
        FileScenario(
            delivery_id="d4", segment_id="seg_004_gap",
            path="segments/enc-a/seg_004.empty.srt", received_seq=4,
            source_id="enc-a", channel="CH-1 城市频道", kind="initial",
            encoding="identity", clock_mode="continuous", clock_offset_ms=0,
            received_at="2026-12-31T19:29:58+08:00",
            note="早到的空投递：编码器瞬时异常写出 0 条 cue，留下 40:00-50:00 空白",
            cues=[],
        ),
        FileScenario(
            delivery_id="d5", segment_id="seg_005_mid",
            path="segments/enc-a/seg_005.srt", received_seq=5,
            source_id="enc-a", channel="CH-1 城市频道", kind="initial",
            encoding="identity", clock_mode="continuous", clock_offset_ms=0,
            received_at="2026-12-31T19:39:58+08:00", cues=tables["seg_005"],
            note="实际播出顺序在 seg_004 时段之前（30:00-40:00），到达顺序却在空投递之后",
        ),
        FileScenario(
            delivery_id="d6", segment_id="seg_003_switch",
            path="segments/enc-c/seg_003.srt", received_seq=6,
            source_id="enc-c", channel="CH-2 备用直播间", kind="initial",
            encoding="epoch", epoch_start_ms=3_000_000,
            clock_mode="restart_epoch", clock_offset_ms=None,
            received_at="2026-12-31T19:49:58+08:00",
            note="台切换后换源 enc-c，同名 seg_003.srt 是新历元从 0 重新开始；"
            "错误管线会借用 d3 的 offset=0，把它排到开场前",
            cues=tables["seg_003_switch"],
        ),
        FileScenario(
            delivery_id="d7", segment_id="seg_006_dupe",
            path="segments/enc-a/seg_006.srt", received_seq=7,
            source_id="enc-a", channel="CH-1 城市频道", kind="initial",
            encoding="identity", clock_mode="continuous", clock_offset_ms=0,
            received_at="2026-12-31T19:59:58+08:00", cues=tables["seg_006"],
        ),
        FileScenario(
            delivery_id="d8", segment_id="seg_007_wrap",
            path="segments/enc-b/seg_007.srt", received_seq=8,
            source_id="enc-b", channel="CH-1 城市频道（备用编码器乙）", kind="initial",
            encoding="wrap", wrap_origin_ms=1_400_000, wrap_period_ms=3_600_000,
            clock_mode="wrap", clock_offset_ms=None,
            received_at="2026-12-31T20:19:58+08:00",
            note="媒体时钟在节目 83:20（原始计数跨 3,600,000）处真实回绕；"
            "回绕后的后半段若按原始时间直接摆放会落到 00:00 附近",
            cues=tables["seg_007_wrap"],
        ),
        FileScenario(
            delivery_id="d9", segment_id="seg_006_dupe",
            path="redeliveries/seg_006.redeliver.srt", received_seq=9,
            source_id="enc-a", channel="CH-1 城市频道", kind="redelivery", attempt=2,
            encoding="identity", clock_mode="continuous", clock_offset_ms=0,
            received_at="2026-12-31T20:24:10+08:00",
            note="投递保证机制的重投：与 d7 内容相同，重投后不得重复显示",
            cues=tables["seg_006"],
        ),
        FileScenario(
            delivery_id="d10", segment_id="seg_004_gap",
            path="redeliveries/seg_004.late.srt", received_seq=10,
            source_id="enc-a", channel="CH-1 城市频道", kind="late_redelivery", attempt=2,
            encoding="identity", clock_mode="continuous", clock_offset_ms=0,
            received_at="2026-12-31T20:31:42+08:00",
            note="迟到的完整重投递，补齐 d4 空投递留下的 40:00-50:00 时间段",
            cues=tables["seg_004_full"],
        ),
        FileScenario(
            delivery_id="d11", segment_id="seg_008_guest",
            path="segments/enc-x/seg_008.srt", received_seq=11,
            source_id="enc-x", channel="江对岸分会场（外来信号）", kind="initial",
            encoding="unknown", epoch_start_ms=5_400_000,
            clock_mode="continuous", clock_offset_ms=None,
            received_at="2026-12-31T20:39:15+08:00",
            note="未知外来源：清单无偏移，字幕中没有匹配的确认校时句，必须挂待处理账",
            cues=tables["seg_008_guest"],
        ),
        FileScenario(
            delivery_id="d12", segment_id="seg_009_finale",
            path="segments/enc-a/seg_009.srt", received_seq=12,
            source_id="enc-a", channel="CH-1 城市频道", kind="initial",
            encoding="identity", clock_mode="continuous", clock_offset_ms=0,
            received_at="2026-12-31T20:59:58+08:00", cues=tables["seg_009"],
        ),
    ]


def _encode_raw(cue: CueSpec, spec: FileScenario) -> tuple[int, int]:
    p_start = ms(cue.start_s)
    p_end = ms(cue.end_s)
    if spec.encoding == "identity":
        raw_start, raw_end = p_start, p_end
    elif spec.encoding in ("epoch", "unknown"):
        raw_start = p_start - spec.epoch_start_ms
        raw_end = p_end - spec.epoch_start_ms
    elif spec.encoding == "wrap":
        raw_start = (p_start - spec.wrap_origin_ms) % spec.wrap_period_ms
        raw_end = (p_end - spec.wrap_origin_ms) % spec.wrap_period_ms
    else:  # pragma: no cover - 构造期错误
        raise ValueError(f"未知编码方式 {spec.encoding}")
    jitter = cue.raw_jitter_ms
    return raw_start + jitter, raw_end + jitter


def write_delivery_file(root: Path, spec: FileScenario) -> Path:
    target = root / spec.path
    target.parent.mkdir(parents=True, exist_ok=True)
    subtitle = pysubs2.SSAFile()
    for cue in spec.cues:
        start, end = _encode_raw(cue, spec)
        if end <= start:
            raise ValueError(f"{spec.delivery_id} cue {cue.start_s}s 编码后时间倒挂")
        subtitle.events.append(
            pysubs2.SSAEvent(start=start, end=end, text=cue.text)
        )
    subtitle.save(str(target), format_="srt")
    return target


def build_program_reference() -> dict[str, Any]:
    slots = {
        "seg_001_opening": {"program_start_ms": 0, "program_end_ms": 600_000, "source_id": "enc-a"},
        "seg_002_intro": {"program_start_ms": 600_000, "program_end_ms": 1_200_000, "source_id": "enc-a"},
        "seg_003_main_a": {"program_start_ms": 1_200_000, "program_end_ms": 1_800_000, "source_id": "enc-a"},
        "seg_005_mid": {"program_start_ms": 1_800_000, "program_end_ms": 2_400_000, "source_id": "enc-a"},
        "seg_004_gap": {"program_start_ms": 2_400_000, "program_end_ms": 3_000_000, "source_id": "enc-a"},
        "seg_003_switch": {"program_start_ms": 3_000_000, "program_end_ms": 3_600_000, "source_id": "enc-c"},
        "seg_006_dupe": {"program_start_ms": 3_600_000, "program_end_ms": 4_800_000, "source_id": "enc-a"},
        "seg_007_wrap": {"program_start_ms": 4_800_000, "program_end_ms": 5_400_000, "source_id": "enc-b"},
        "seg_008_guest": {"program_start_ms": 5_400_000, "program_end_ms": 6_000_000, "source_id": "enc-x"},
        "seg_009_finale": {"program_start_ms": 6_000_000, "program_end_ms": 7_200_000, "source_id": "enc-a"},
    }
    anchors = [
        ("a-open", "seg_001_opening", 5_000, "各位观众晚上好，欢迎收看《城市夜航》直播"),
        ("a-s1", "seg_001_opening", 120_000, "记者已经到达江滨步道，那里的灯光刚刚亮起"),
        ("a-s2", "seg_002_intro", 605_000, "这里是江滨步道的主入口，人流正在有序进入"),
        ("a-s3", "seg_003_main_a", 1_205_000, "观景平台的视野非常开阔，可以看到两岸的灯火"),
        ("a-s5", "seg_005_mid", 1_805_000, "灯光秀结束，江面恢复了平静"),
        ("a-s4", "seg_004_gap", 2_405_000, "现在回到骑楼街，评书场的演出还在继续"),
        ("a-sw1", "seg_003_switch", 3_005_000, "信号切换到第二演播室，这里是城市频道的备用直播间"),
        ("a-sw2", "seg_003_switch", 3_060_000, "换源之后，我们继续关注骑楼街到江边的动线"),
        ("a-s6", "seg_006_dupe", 3_605_000, "回到主演播室，主持人正在汇总今晚的路线"),
        ("a-s6b", "seg_006_dupe", 4_060_000, "答案是江中心的观景平台，主会场设在那里"),
        ("a-w1", "seg_007_wrap", 4_805_000, "主会场的灯光开始按倒计时节奏变化"),
        ("a-w2", "seg_007_wrap", 5_005_000, "时钟回绕之后，画面继续进入倒计时时段"),
        ("a-f1", "seg_009_finale", 6_005_000, "主会场的倒计时进入最后阶段"),
        ("a-f2", "seg_009_finale", 7_100_000, "三、二、一——新年快乐！"),
    ]
    return {
        "program_id": PROGRAM_ID,
        "title": "城市夜航·跨年直播特别节目",
        "expected_duration_ms": EXPECTED_DURATION_MS,
        "alignment_tolerance_ms": 300,
        "duration_tolerance_ms": 1_000,
        "broadcast_order": list(slots.keys()),
        "segments": slots,
        "anchors": [
            {"anchor_id": aid, "segment_id": sid, "program_ms": pms, "text": text}
            for aid, sid, pms, text in anchors
        ],
        "expectations": {
            "phase1_max_seq": PHASE1_MAX_SEQ,
            "phase1_canonical_cues": 54,
            "phase2_canonical_cues_without_guest": 71,
            "final_canonical_cues": 79,
            "duplicate_event_groups": 10,
            "duplicate_delivery_groups": 1,
            "duplicate_occurrences_suppressed": 10,
            "clock_wrap_segments": ["seg_007_wrap"],
            "same_name_basename": "seg_003.srt",
            "same_name_segments": ["seg_003_main_a", "seg_003_switch"],
            "late_gap_segment": "seg_004_gap",
            "empty_delivery_id": "d4",
            "late_filling_delivery_id": "d10",
            "unmapped_segment": "seg_008_guest",
            "cache_max_segments": CACHE_MAX,
            "phase2_newly_accounted": 4,
            "phase2_already_known": 8,
            "rerun_already_known": 12,
        },
    }


def build_manifest() -> dict[str, Any]:
    deliveries = []
    for spec in scenario_files():
        clock = {"domain": spec.source_id, "mode": spec.clock_mode}
        if spec.clock_mode == "wrap":
            clock["wrap_period_ms"] = spec.wrap_period_ms
        if spec.clock_offset_ms is not None:
            clock["offset_ms"] = spec.clock_offset_ms
        deliveries.append(
            {
                "delivery_id": spec.delivery_id,
                "segment_id": spec.segment_id,
                "source_id": spec.source_id,
                "channel": spec.channel,
                "path": spec.path,
                "received_seq": spec.received_seq,
                "received_at": spec.received_at,
                "attempt": spec.attempt,
                "kind": spec.kind,
                "note": spec.note,
                "clock": clock,
            }
        )
    return {
        "schema_version": 1,
        "program_id": PROGRAM_ID,
        "description": "城市夜航长直播分段投递清单（到达顺序与节目播出顺序不同）",
        "deliveries": deliveries,
    }


def build_demo_archive(root: str | Path) -> Path:
    """在 root 下生成完整场景归档（全部投递文件 + manifest + program）。"""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    for spec in scenario_files():
        write_delivery_file(root, spec)
    (root / "manifest.json").write_text(
        json.dumps(build_manifest(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (root / "program.json").write_text(
        json.dumps(build_program_reference(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return root


GUEST_MAPPING_OVERLAY = {
    "mappings": [
        {
            "segment_id": "seg_008_guest",
            "mode": "continuous",
            "offset_ms": 5_400_000,
            "rate": 1.0,
            "note": "值班编辑对照完整节目录像与分会场确认句，补入 enc-x 时钟偏移",
            "anchors": [
                {"text": "这里是江对岸的分会场", "program_ms": 5_405_000}
            ],
        }
    ]
}
