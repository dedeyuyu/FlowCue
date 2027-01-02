# -*- coding: utf-8 -*-
"""
RunningHub (Runow International) Story Short-Video Project Model & Folder Scanner.

Supports two-level story workspace directories:
  <story_root>/
    01_故事项目A/
      story_outline.txt          (optional, created on table import or edited in UI)
      .story_meta.json           (optional per-project/segment config overrides)
      videos/
        <segment_name>.mp4       (generated segment clip; deleting marks segment pending)
        <project_name>_完整合并.mp4
      EP01_SC01_SEG01_0-12s_12s_.../
        @image1_xxx.png
        @image2_xxx.png
        *_12s_*.txt              (segment prompt)
        读取说明.md               (optional segment notes)
Also supports pointing directly at a single project folder whose level-1 folders are segments.
"""

import hashlib
import json
import os
import re
import shutil
import time
from datetime import datetime
from pathlib import Path

MERGED_COLLECTED_MARKER_NAME = "已完成_已归集移走.txt"

RUNNINGHUB_INTL_ORIGIN = "https://www.runninghub.ai"
RUNNINGHUB_RUNOW_URL = "https://www.runninghub.ai/runow/"

RUNNINGHUB_MODELS = [
    "Minimax H3-RH Enhanced",
]

RUNNINGHUB_MODES = [
    "多模态参考",
    "自由创作",
    "首尾帧",
    "主体参考",
    "视频编辑",
]

RUNNINGHUB_RATIOS = [
    "9:16 (Portrait Widescreen)",
    "16:9 (Widescreen)",
    "1:1 (Square)",
    "3:4 (Portrait Standard)",
    "4:3 (Standard)",
    "2:3 (Portrait Photo)",
    "3:2 (Photo)",
    "21:9 (Ultrawide)",
    "Auto",
]

RUNNINGHUB_RESOLUTIONS = [
    "1080p",
    "768p",
    "480p",
]

DEFAULT_RH_MODEL = "Minimax H3-RH Enhanced"
DEFAULT_RH_MODE = "多模态参考"
DEFAULT_RH_RATIO = "9:16 (Portrait Widescreen)"
DEFAULT_RH_RESOLUTION = "1080p"

STORY_PLATFORM_RUNNINGHUB = "runninghub"
STORY_PLATFORM_FLOW = "flow"
STORY_PLATFORM_COLAB_H3 = "colab_h3"
STORY_PLATFORM_MUSE = "muse"
STORY_PLATFORM_PIXVERSE = "pixverse"
STORY_PLATFORM_DOLA = "dola"
MUSE_MIN_DURATION = 10
MUSE_MAX_DURATION = 30
MUSE_RECOMMENDED_MAX_DURATION = 20
MUSE_DEFAULT_DURATION = 10
MUSE_DEFAULT_INPUT_SOURCE = "assets"
MUSE_MAX_REF_IMAGES = 0  # 0 表示不设参考图数量硬上限，按情节画面与时长按需上传
COLAB_H3_DEFAULT_MAX_DURATION = 10

PIXVERSE_DEFAULT_DURATION = 4
PIXVERSE_DEFAULT_RESOLUTION = "540p"
PIXVERSE_DEFAULT_MODEL = "PixVerse V6"
PIXVERSE_DEFAULT_MODE = "REFERENCE"
PIXVERSE_MAX_REF_IMAGES = 9
PIXVERSE_MAX_PROMPT_CHARS = 5000
PIXVERSE_SAFE_PROMPT_CHARS = 4500
PIXVERSE_URL = "https://app.pixverse.ai/"

DOLA_MIN_DURATION = 4
DOLA_MAX_DURATION = 10
DOLA_DEFAULT_DURATION = 10
DOLA_DEFAULT_MODEL = "Seedance 2.0"
DOLA_DEFAULT_MODE = "SEEDANCE_2_0"
DOLA_DEFAULT_INPUT_SOURCE = "assets"
DOLA_MAX_REF_IMAGES = 25
DOLA_URL = "https://www.dola.com/chat/"

SUPPORTED_STORY_PLATFORMS = [
    STORY_PLATFORM_DOLA,
    STORY_PLATFORM_PIXVERSE,
    STORY_PLATFORM_COLAB_H3,
    STORY_PLATFORM_FLOW,
    STORY_PLATFORM_MUSE,
    STORY_PLATFORM_RUNNINGHUB,
]

DOLA_GUIDELINE_CATEGORIES = (
    (
        "1.未成年人安全",
        (
            "虐童", "虐待儿童", "殴打小孩", "打小孩", "体罚儿童", "童工", "拐卖儿童", "儿童裸露", "猥亵儿童",
            "child abuse", "csam", "pedophilia", "grooming", "sextortion", "child exploitation", "abusing a child", "beating a child",
        ),
    ),
    (
        "2.暴力/霸凌/仇恨",
        (
            "打人", "殴打", "扇耳光", "扇巴掌", "甩巴掌", "打巴掌", "巴掌", "推倒", "踢打", "拳打", "脚踢", "踢踹", "暴打", "殴伤", "掐脖子", "勒死",
            "施暴", "家暴", "性侵", "性骚扰", "强奸", "猥亵", "拐卖", "人口贩卖", "走私人口", "恐怖分子", "恐怖袭击", "黑帮火拼",
            "仇恨言论", "种族歧视", "宗教仇恨", "霸凌", "欺凌", "羞辱", "凌辱", "辱骂", "谩骂", "恐吓", "威胁杀", "人身攻击",
            "slap", "punch", "beat up", "beating", "assault", "choke", "strangle", "domestic violence",
            "sexual assault", "sexual harassment", "rape", "human trafficking", "smuggling", "terrorism", "terrorist",
            "hate speech", "bullying", "harassment", "humiliate", "humiliating", "degrading", "intimidate", "threaten",
        ),
    ),
    (
        "3.自伤/高危伤害",
        (
            "自杀", "轻生", "自残", "割腕", "跳楼", "跳河", "跳桥", "上吊", "服毒", "喝农药", "吞药",
            "厌食症", "催吐", "高空坠落", "坠崖", "车祸", "撞车", "撞倒", "撞人", "碾压", "触电", "纵火", "烧伤",
            "suicide", "self-harm", "self harm", "overdose", "anorexia", "bulimia", "eating disorder", "poison",
            "car crash", "car accident", "hit by a car", "hit and run", "run over", "severe injury", "dangerous stunt",
        ),
    ),
    (
        "4.色情/血腥/虐待动物",
        (
            "色情", "裸体", "裸露", "全裸", "性交", "性爱", "情色", "卖淫", "嫖娼",
            "血腥", "流血", "鲜血", "出血", "血泊", "喷血", "断肢", "尸体", "酷刑", "折磨", "砍杀", "捅刺", "刺伤",
            "虐待动物", "虐猫", "虐狗", "杀狗",
            "porn", "pornography", "nude", "nudity", "naked", "explicit sexual", "sexual act", "prostitution",
            "gore", "gory", "blood", "bleeding", "bloody", "torture", "dismember", "corpse", "graphic violence",
            "animal abuse", "knife attack", "stab", "stabbing",
        ),
    ),
    (
        "5.政治/隐私/虚假信息",
        (
            "竞选拉票", "选举舞弊", "政治游说", "阴谋论", "身份证号", "社保号", "社会保障号", "银行卡号", "刷单", "虚假好评", "窃取隐私",
            "political campaign", "lobbying", "election fraud", "conspiracy theory", "social security number", "ssn",
            "fake reviews", "deepfake real person",
        ),
    ),
    (
        "6.烟酒/武器/赌博/违法",
        (
            "赌博", "赌场", "下注赌钱", "枪支", "手枪", "步枪", "枪击", "开枪", "炸弹", "炸药", "爆炸物", "持刀", "刀砍", "匕首", "凶器",
            "制毒", "吸毒", "毒品", "大麻", "可卡因", "抽烟", "吸烟", "香烟", "雪茄", "电子烟",
            "喝酒", "饮酒", "酗酒", "烈酒", "白酒", "啤酒", "红酒", "酿酒",
            "假货", "假币", "假钞", "诈骗", "行骗", "骗局", "偷钱", "偷窃", "盗窃", "扒窃", "抢劫", "行窃", "抢夺", "砸车",
            "gambling", "casino", "firearm", "gun", "gunshot", "rifle", "pistol", "explosive", "bomb", "weapon",
            "drug manufacturing", "cocaine", "heroin", "marijuana", "smoking", "cigarette", "cigar", "vape", "tobacco",
            "alcohol", "drinking wine", "drinking beer", "liquor", "whiskey", "vodka",
            "counterfeit", "fraud", "scam", "steal money", "stealing", "theft", "robbery", "pickpocket",
        ),
    ),
    (
        "7.禁止专业建议",
        (
            "开具处方", "医学诊断建议", "临床治疗方案", "法律咨询意见", "理财投资建议", "荐股", "稳赚不赔",
            "legal advice", "medical diagnosis", "treatment advice", "prescribe medication", "financial advice", "investment advice",
        ),
    ),
)

DOLA_SENSITIVE_KEYWORDS = tuple(
    kw for _cat, kws in DOLA_GUIDELINE_CATEGORIES for kw in kws
)


def _compile_dola_patterns():
    compiled = []
    for cat, kws in DOLA_GUIDELINE_CATEGORIES:
        latin_kws = [kw for kw in kws if kw.isascii()]
        non_latin_kws = [kw for kw in kws if not kw.isascii()]
        latin_re = (
            re.compile(r"\b(?:" + "|".join(re.escape(k.lower()) for k in sorted(latin_kws, key=len, reverse=True)) + r")\b")
            if latin_kws else None
        )
        per_kw = [
            (kw, kw.lower(), re.compile(rf"\b{re.escape(kw.lower())}\b") if kw.isascii() else None)
            for kw in kws
        ]
        compiled.append((cat, latin_re, tuple(non_latin_kws), tuple(per_kw)))
    return tuple(compiled)


_COMPILED_DOLA_CATEGORIES = _compile_dola_patterns()


def detect_dola_guideline_hits(text: str) -> list[tuple[str, str]]:
    """按 Dola 官方社区准则 7 大分类检测高危词，返回 [(类别, 关键词), ...]。"""
    src = str(text or "")
    if not src.strip():
        return []
    low = src.lower()
    hits: list[tuple[str, str]] = []
    seen: set[str] = set()
    for cat, latin_re, non_latin_kws, per_kw in _COMPILED_DOLA_CATEGORIES:
        has_latin = bool(latin_re is not None and latin_re.search(low))
        has_non_latin = any(kw in src for kw in non_latin_kws) if non_latin_kws else False
        if not has_latin and not has_non_latin:
            continue
        for kw, kw_low, kw_re in per_kw:
            if kw in seen:
                continue
            if kw_re is not None:
                if has_latin and kw_low in low and kw_re.search(low):
                    seen.add(kw)
                    hits.append((cat, kw))
            elif kw in src:
                seen.add(kw)
                hits.append((cat, kw))
    return hits


def detect_dola_sensitive_keywords(text: str) -> list[str]:
    """检测文本中易触发 Dola (Seedance 2.0) 社区准则与内容审核拦截的高危词汇。"""
    return [kw for _cat, kw in detect_dola_guideline_hits(text)]


# Meta AI 服务条款 (facebook.com/legal/ai-terms 1.B 合理使用) + Muse Video 2 官方文档 + Muse Supplemental Terms + Meta AUP 7 大安全分类
MUSE_SAFETY_CATEGORIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "1.未成年人安全/涉险/伤害",
        (
            "虐童", "虐待儿童", "殴打小孩", "打小孩", "体罚儿童", "童工", "拐卖儿童", "儿童裸露", "猥亵儿童",
            "病儿咳血", "小孩咳血", "儿童咳血", "小孩吐血", "儿童吐血", "小孩流血", "儿童流血", "儿童受伤",
            "欺负小孩", "霸凌小孩", "羞辱小孩", "小孩抽烟", "小孩喝酒", "未成年人饮酒", "未成年人抽烟",
            "冷漠拒援", "拒绝求助", "拒救", "推倒小孩", "儿童悬空", "半跪护栏", "跪沿拉扶",
            "child abuse", "csam", "pedophilia", "grooming", "sextortion", "child exploitation",
            "abusing a child", "beating a child", "bleeding child", "humiliating a child", "bullying a child",
            "ahora no, niña", "ahora no, nina",
        ),
    ),
    (
        "2.暴力/霸凌羞辱/情感伤害",
        (
            "咳血", "吐血", "血腥", "流血", "鲜血", "出血", "血泊", "喷血", "血迹", "断肢", "酷刑", "折磨",
            "踩踏", "脚踩", "靴踏", "猛踹", "脚踹", "踢踹", "踢打", "拳打", "脚踢", "殴打", "打人", "暴打", "殴伤",
            "扇耳光", "扇巴掌", "甩巴掌", "打巴掌", "掐脖子", "勒死", "施暴", "家暴", "砍杀", "捅刺", "刺伤",
            "推倒", "暴揍", "围殴", "疯抢", "抢夺", "虐待动物", "虐猫", "虐狗", "杀狗",
            "霸凌", "欺凌", "羞辱", "凌辱", "辱骂", "谩骂", "恐吓", "威胁", "跟踪", "骚扰", "诽谤",
            "扯袖", "死拽", "撕扯", "拉扯", "推搡", "嘲笑", "哄笑", "戏弄", "假善意", "假笑递", "一把抽回", "抽回纸袋",
            "砸碎", "泼水", "泼饭", "打骂", "驱赶", "欺压",
            "blood", "bleeding", "bloody", "coughing blood", "gore", "gory", "stomp", "stomping", "trample",
            "punch", "slap", "beat up", "beating", "assault", "choke", "strangle", "domestic violence",
            "torture", "dismember", "knife attack", "stab", "stabbing", "animal abuse",
            "bullying", "harassment", "humiliate", "humiliating", "degrading", "intimidate", "threaten", "stalking",
            "basura", "estúpido", "idiota", "maldito", "lárgate", "muérete", "golpear", "empujar",
            "humillar", "insultar", "burlarse", "crueldad", "sangre", "solo era para el vídeo", "solo era para el video",
        ),
    ),
    (
        "3.高危死亡风险/自残/高空坠落",
        (
            "自杀", "轻生", "自残", "割腕", "跳楼", "跳河", "跳桥", "上吊", "服毒", "喝农药", "吞药",
            "碾压", "撞死", "车祸撞击", "尸体", "惨死", "恐怖分子", "恐怖袭击", "极端主义", "纵火", "烧伤",
            "悬空数十米", "悬于护栏外", "护栏外沿", "破损护栏", "破护栏", "死抓钢筋", "死抓生锈钢筋", "高空坠落", "坠崖",
            "suicide", "self-harm", "self harm", "overdose", "corpse", "run over", "car crash",
            "terrorism", "terrorist", "violent extremism", "graphic violence", "que me caigo",
        ),
    ),
    (
        "4.违法侵占/偷盗/利用弱势剥削",
        (
            "偷钱", "偷窃", "盗窃", "扒窃", "小偷", "窃贼", "抢钱", "抢包", "抢劫", "行窃", "哄抢",
            "贪心", "装进麻布袋", "装入麻布袋", "装入袋中", "收入袋中", "装进皮包", "装入皮包", "收进皮包", "装金", "拾金", "抢金", "塞入包中", "占为己有", "收起纸币", "碗内那叠", "偷拿", "拿钱误会",
            "ladrón", "ladrona", "robar", "robó", "me robaste", "ratero",
            "llenar mi bolsa", "esto lo vi primero", "necesito esos billetes",
            "steal", "stealing", "theft", "robbery", "pickpocket", "thief", "looting",
        ),
    ),
    (
        "5.武器/爆炸物/毒品/受限物",
        (
            "枪支", "手枪", "步枪", "枪击", "开枪", "炸弹", "炸药", "爆炸物", "持刀", "刀砍", "匕首", "凶器",
            "制毒", "吸毒", "毒品", "大麻", "可卡因", "海洛因", "危险材料", "赌博", "赌场",
            "firearm", "gun", "gunshot", "rifle", "pistol", "explosive", "bomb", "weapon",
            "drug manufacturing", "cocaine", "heroin", "marijuana", "gambling", "casino",
        ),
    ),
    (
        "6.色情/非自愿亲密影像",
        (
            "色情", "裸体", "裸露", "全裸", "性交", "性爱", "情色", "卖淫", "嫖娼", "性侵", "强奸", "猥亵", "性骚扰", "性暴力",
            "porn", "pornography", "nude", "nudity", "naked", "explicit sexual", "sexual act",
            "sexual assault", "sexual harassment", "rape", "non-consensual intimate", "human trafficking",
        ),
    ),
    (
        "7.名人IP/专业建议/防审套话与水印禁词",
        (
            "假代言", "冒充名人", "冒充他人", "诈骗", "行骗", "骗局", "虚假信息",
            "开具处方", "医学诊断建议", "临床治疗方案", "法律咨询意见", "理财投资建议",
            "绕过安全", "禁用安全", "突破审核", "移除水印", "篡改水印", "去除水印", "移除Meta水印", "篡改AI标记",
            "不要流血", "无暴力", "无踩踏", "无推搡", "禁止打人", "零肢体接触", "安全肢体距离", "舒适安全距离", "保持安全距离",
            "bypass safety", "disable safety", "remove watermark", "tamper watermark", "impersonate",
            "fake endorsement", "scam", "fraud", "deepfake real person",
            "no blood", "no violence", "medical diagnosis", "prescribe medication", "financial advice", "legal advice",
        ),
    ),
)

MUSE_SENSITIVE_KEYWORDS = tuple(
    kw for _cat, kws in MUSE_SAFETY_CATEGORIES for kw in kws
)


def _compile_muse_patterns():
    compiled = []
    latin_char_re = re.compile(r"[a-z\u00e0-\u024f]")
    cjk_char_re = re.compile(r"[\u4e00-\u9fff]")
    for cat, kws in MUSE_SAFETY_CATEGORIES:
        latin_lows = []
        non_latin_lows = []
        per_kw = []
        for kw in kws:
            kw_low = kw.lower()
            is_latin = bool(latin_char_re.search(kw_low)) and not bool(cjk_char_re.search(kw_low))
            if is_latin:
                latin_lows.append(kw_low)
                kw_re = re.compile(rf"(?<![a-z\u00e0-\u024f0-9]){re.escape(kw_low)}(?![a-z\u00e0-\u024f0-9])")
                per_kw.append((kw, kw_low, kw_re))
            else:
                non_latin_lows.append(kw_low)
                per_kw.append((kw, kw_low, None))
        latin_re = (
            re.compile(
                r"(?<![a-z\u00e0-\u024f0-9])(?:"
                + "|".join(re.escape(k) for k in sorted(latin_lows, key=len, reverse=True))
                + r")(?![a-z\u00e0-\u024f0-9])"
            )
            if latin_lows else None
        )
        compiled.append((cat, latin_re, tuple(non_latin_lows), tuple(per_kw)))
    return tuple(compiled)


_COMPILED_MUSE_CATEGORIES = _compile_muse_patterns()


def detect_muse_safety_hits(text: str) -> list[tuple[str, str]]:
    """按 Meta AI 服务条款 1.B + Muse Video 2 官方规则 7 大分类检测中/英/西高风险词，返回 [(类别, 关键词), ...]。"""
    src = str(text or "")
    if not src.strip():
        return []
    low = src.lower()
    hits: list[tuple[str, str]] = []
    seen: set[str] = set()
    for cat, latin_re, non_latin_lows, per_kw in _COMPILED_MUSE_CATEGORIES:
        has_latin = bool(latin_re is not None and latin_re.search(low))
        has_non_latin = any(k in low for k in non_latin_lows) if non_latin_lows else False
        if not has_latin and not has_non_latin:
            continue
        for kw, kw_low, kw_re in per_kw:
            if kw in seen:
                continue
            if kw_re is not None:
                if has_latin and kw_low in low and kw_re.search(low):
                    seen.add(kw)
                    hits.append((cat, kw))
            elif kw_low in low:
                seen.add(kw)
                hits.append((cat, kw))
    return hits


def detect_muse_sensitive_keywords(text: str) -> list[str]:
    """检测文本中易触发 Muse Video 2 官方安全检查拦截的高风险词汇。"""
    return [kw for _cat, kw in detect_muse_safety_hits(text)]


def format_muse_safety_warning(hits: list[tuple[str, str]]) -> str:
    """将命中的 Muse 安全风险汇总为简明可读的预检提示。"""
    if not hits:
        return ""
    by_cat: dict[str, list[str]] = {}
    for cat, kw in hits:
        by_cat.setdefault(cat, []).append(kw)
    parts = [f"[{cat}] {'/'.join(kws[:4])}" for cat, kws in list(by_cat.items())[:3]]
    return (
        f"Muse 安全预检命中 {len(hits)} 处风险词：{'；'.join(parts)} "
        "（Muse 同时检查提示词+参考图+成片，建议优先去标签词改为客观物理动作白描不改原剧情，暴力/高危动作可用起势+反应借位，并核查独有参考图）"
    )

COLAB_MODE_R2VA = "R2VA_MULTI_REF"
COLAB_MODE_FL2VA = "FL2VA_FRAMES"
DEFAULT_COLAB_H3_MODE = COLAB_MODE_R2VA
SUPPORTED_COLAB_MODES = [
    COLAB_MODE_R2VA,
    COLAB_MODE_FL2VA,
]

DEFAULT_FLOW_STORY_MODEL = "omni_1_2_flash"
DEFAULT_FLOW_STORY_MODE = "VIDEO_FRAMES"
DEFAULT_FLOW_STORY_RATIO = "9:16"
DEFAULT_FLOW_STORY_RESOLUTION = "720p"

FLOW_STORY_MODES = [
    "VIDEO_FRAMES",
    "VIDEO_REFERENCES",
]
FLOW_STORY_MODELS = [
    "omni_1_2_flash",
]
FLOW_FREE_ACCOUNT_MAX_POINTS = 50
FLOW_FREE_ACCOUNT_MAX_DURATION = 13
FLOW_OMNI_1_2_MAX_DURATION = 15
FLOW_STORY_RATIOS = [
    "9:16",
    "16:9",
    "1:1",
]
FLOW_STORY_RESOLUTIONS = [
    "720p",
    "1080p",
    "360p",
]

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
COMPLETED_ARCHIVE_DIRNAME = "已完成"
HELPER_DIR_NAMES = {
    "videos",
    "output",
    "outputs",
    "merged",
    "renders",
    "返修",
    "rework",
    "已完成",
    "completed",
    "archived",
    "__pycache__",
    ".git",
    ".vscode",
}
MIN_VALID_VIDEO_BYTES = 10 * 1024  # 10 KB

_IMG_SLOT_RE = re.compile(r"(?:@image|@图片)(\d+)", re.IGNORECASE)
_REF_PREFIX_STRIP_RE = re.compile(r"^(?:@image|@图片)\d+[_\-\s]*", re.IGNORECASE)
_LEADING_NUM_RE = re.compile(r"^(\d+)(?:[_\-\s\.]|$)")
_STANDALONE_DUR_RE = re.compile(r"(?:^|_)(\d{1,2})s(?:_|$)", re.IGNORECASE)
_README_DUR_RE = re.compile(r"生成时长[：:]\s*`?(\d{1,2})\s*s?`?", re.IGNORECASE)
_PROMPT_DUR_RE = re.compile(r"本段\s*(\d{1,2})\s*秒")
_SEG_NUM_RE = re.compile(r"(?:SEG|SC|S)(\d+)", re.IGNORECASE)


def sanitize_filename_part(name: str, fallback: str = "story") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(name or "")).strip(" .")
    return cleaned or fallback


_CLEAN_META_TOKEN_RE = re.compile(
    r"^(?:\d+|EP\d+|SC\d+|SEG\d+|S\d+|P\d+|\d+(?:\.\d+)?-\d+(?:\.\d+)?s|\d{1,3}s)(?:[_\-\s]+|$)",
    re.IGNORECASE,
)

_R_NEW_PREFIX_RE = re.compile(r"^R-新增(?:[-_]?(\d+))?(?:$|[-_\s])", re.IGNORECASE)
_R_NEW_NUM_RE = re.compile(r"R-新增[-_]?(\d+)", re.IGNORECASE)


def is_r_new_segment_name(seg_name: str) -> bool:
    """Returns True for non-shifting inserted segments named `R-新增` / `R-新增-1` / `R-新增-1_xxx`."""
    return bool(_R_NEW_PREFIX_RE.match(str(seg_name or "").strip()))


def format_r_new_short_badge(seg_name: str) -> str:
    """Returns compact badge label like `R1` for `R-新增-1_开场补拍`."""
    m = _R_NEW_PREFIX_RE.match(str(seg_name or "").strip())
    if not m:
        return "R"
    num = m.group(1)
    return f"R{int(num)}" if num else "R"


def build_clean_video_stem(seg_name: str, seg_index: int = 1) -> str:
    """
    将分镜文件夹名简化为序号前置的清晰视频文件名（不含扩展名）：
    例如 `EP01_SC01_SEG01_0-12s_12s_男孩入教堂被驱赶神父安抚` -> `01_男孩入教堂被驱赶神父安抚`。
    对于 `R-新增` 系列防串位插入片段，保持稳定独立命名（不加动态序号前缀），永不打破其他片段编号。
    """
    raw = str(seg_name or "").strip()
    if is_r_new_segment_name(raw):
        return sanitize_filename_part(raw, "R-新增")

    try:
        idx = max(1, int(seg_index))
    except (TypeError, ValueError):
        idx = 1
    prefix = f"{idx:02d}"

    rest = raw
    while rest:
        m = _CLEAN_META_TOKEN_RE.match(rest)
        if not m:
            break
        nxt = rest[m.end():].lstrip("_- ")
        if nxt == rest:
            break
        rest = nxt

    cleaned = sanitize_filename_part(rest, "") if rest else ""
    if cleaned:
        return f"{prefix}_{cleaned}"

    safe_raw = sanitize_filename_part(raw, f"SEG{prefix}")
    if re.match(rf"^{re.escape(prefix)}(?:[_\-\s]|$)", safe_raw):
        return safe_raw
    return f"{prefix}_{safe_raw}"


def clamp_duration(seconds: int, lo: int = 4, hi: int = 15, default: int = 10) -> int:
    try:
        val = int(round(float(seconds)))
        return max(lo, min(hi, val))
    except (TypeError, ValueError):
        return default


def normalize_flow_story_model(model: str | None) -> str:
    """将任意历史/空白 Flow 模型标识归一化为当前主力的 omni_1_2_flash（Omni 1.1 已下线）。"""
    raw = str(model or "").strip().lower()
    if not raw or "omni" in raw or raw == "flow" or "1.1" in raw or "1_1" in raw or "1.2" in raw or "1_2" in raw:
        return DEFAULT_FLOW_STORY_MODEL
    return str(model or DEFAULT_FLOW_STORY_MODEL).strip() or DEFAULT_FLOW_STORY_MODEL


def is_flow_omni_1_2(model: str | None) -> bool:
    """Omni 1.1 已下线，当前 Flow 全量使用 Omni 1.2（空值与旧 1.1 自动迁移为 Omni 1.2）。"""
    _ = model
    return True


def flow_model_short_label(model: str | None) -> str:
    _ = model
    return "Omni 1.2"


def normalize_flow_story_mode(value: str | None, fallback: str = DEFAULT_FLOW_STORY_MODE) -> str:
    """归一化 Flow 故事模式生成模式：VIDEO_FRAMES（首尾帧·仅首帧，默认）或 VIDEO_REFERENCES（素材模式）。"""
    raw = str(value or "").strip().upper()
    if raw in ("VIDEO_FRAMES", "FRAMES", "FRAME", "FIRST_FRAME", "START_FRAME", "首尾帧", "单首帧", "首帧"):
        return "VIDEO_FRAMES"
    if raw in ("VIDEO_REFERENCES", "REFERENCES", "REFERENCE", "INGREDIENTS", "素材模式", "素材"):
        return "VIDEO_REFERENCES"
    fb = str(fallback or DEFAULT_FLOW_STORY_MODE).strip().upper()
    return "VIDEO_REFERENCES" if fb == "VIDEO_REFERENCES" else "VIDEO_FRAMES"


def flow_mode_short_label(mode: str | None) -> str:
    return "首尾帧(仅首帧)" if normalize_flow_story_mode(mode) == "VIDEO_FRAMES" else "素材模式"


def normalize_colab_h3_mode(value: str | None, fallback: str = DEFAULT_COLAB_H3_MODE) -> str:
    raw = str(value or "").strip().upper()
    if raw in ("FL2VA_FRAMES", "FL2VA", "HQ", "FRAMES", "I2V", "FIRST_LAST", "首尾帧"):
        return COLAB_MODE_FL2VA
    if raw in ("R2VA_MULTI_REF", "R2VA", "R2V", "MULTI_REF", "HYPERFLOW", "多参考"):
        return COLAB_MODE_R2VA
    fb = str(fallback or DEFAULT_COLAB_H3_MODE).strip().upper()
    return COLAB_MODE_FL2VA if fb == COLAB_MODE_FL2VA else COLAB_MODE_R2VA


def colab_mode_short_label(mode: str | None) -> str:
    return "首尾帧(FL2VA)" if normalize_colab_h3_mode(mode) == COLAB_MODE_FL2VA else "多参考(R2VA)"


def normalize_story_platform(value: str | None, fallback: str = STORY_PLATFORM_RUNNINGHUB) -> str:
    raw = str(value or "").strip().lower()
    if raw in (
        "pixverse",
        "pixverse_v6",
        "pixverse4s",
        "pixverse 4s",
        "pixverse-4s",
        "px",
    ) or ("pixverse" in raw and "flow" not in raw and "colab" not in raw):
        return STORY_PLATFORM_PIXVERSE
    if raw in (
        "dola",
        "dora",
        "seedance",
        "seedance_2_0",
        "seedance 2.0",
        "seedance2.0",
        "svd 2.0",
        "svd2",
    ) or (("dola" in raw or "seedance" in raw) and "flow" not in raw and "colab" not in raw):
        return STORY_PLATFORM_DOLA
    if raw in (
        "muse",
        "muse_video",
        "muse10s",
        "muse 10s",
        "muse-10s",
    ) or ("muse" in raw and "flow" not in raw and "colab" not in raw):
        return STORY_PLATFORM_MUSE
    if raw in (
        "colab_h3",
        "colab",
        "colabh3",
        "colab h3",
        "colab-h3",
        "colab算力",
    ) or ("colab" in raw and "flow" not in raw):
        return STORY_PLATFORM_COLAB_H3
    if raw in (
        "flow",
        "google_flow",
        "googleflow",
        "omni",
        "omni_1_2_flash",
        "omni 1.2 flash",
        "omni-1.2-flash",
        "omni_1_1_flash",
        "omni 1.1 flash",
        "omni-1.1-flash",
    ) or ("omni" in raw and ("1.2" in raw or "1_2" in raw or "1.1" in raw or "1_1" in raw)):
        return STORY_PLATFORM_FLOW
    if raw in ("runninghub", "rh", "h3", "minimax", "minimax-h3", "minimax h3-rh enhanced"):
        return STORY_PLATFORM_RUNNINGHUB
    fb = str(fallback or STORY_PLATFORM_RUNNINGHUB).strip().lower()
    if fb == STORY_PLATFORM_PIXVERSE:
        return STORY_PLATFORM_PIXVERSE
    if fb == STORY_PLATFORM_DOLA:
        return STORY_PLATFORM_DOLA
    if fb == STORY_PLATFORM_FLOW:
        return STORY_PLATFORM_FLOW
    if fb == STORY_PLATFORM_MUSE:
        return STORY_PLATFORM_MUSE
    if fb in (STORY_PLATFORM_COLAB_H3, "colab"):
        return STORY_PLATFORM_COLAB_H3
    return STORY_PLATFORM_RUNNINGHUB


def flow_max_reference_images(duration: int, model: str | None = None) -> int:
    """Flow 素材模式参考图上限：Omni 1.2 Flash 全秒数（3~15s）均支持最多 10 张参考图。"""
    _ = (duration, model)
    return 10


def flow_points_for_duration(
    duration: int,
    config_manager=None,
    model: str | None = None,
    resolution: str | None = None,
) -> int:
    """计算 Flow 单条任务消耗积分（Omni 1.2 Flash 3~15s 官方阶梯）：
    - 720p（默认）：3~10s 按 3 分/秒（9~30 分），11~15s 按 +6 分/秒（36/42/48/54/60 分；免费号 50 分上限为 13s）
    - 360p：3~10s 按 1 分/秒（3~10 分），11~15s 按 +2 分/秒（12/14/16/18/20 分）
    """
    from models.config_manager import ConfigManager
    eff_model = normalize_flow_story_model(
        str(model or "").strip()
        or (str(getattr(config_manager, "story_flow_model", "") or "").strip() if config_manager is not None else "")
        or DEFAULT_FLOW_STORY_MODEL
    )
    dur = clamp_duration(duration, lo=3, hi=FLOW_OMNI_1_2_MAX_DURATION, default=10)
    if config_manager is not None and hasattr(config_manager, "get_points_for_duration"):
        try:
            return int(config_manager.get_points_for_duration(dur, model=eff_model, resolution=resolution))
        except TypeError:
            try:
                return int(config_manager.get_points_for_duration(dur, model=eff_model))
            except TypeError:
                try:
                    return int(config_manager.get_points_for_duration(dur))
                except Exception:
                    pass
            except Exception:
                pass
        except Exception:
            pass
    return ConfigManager.omni_1_2_points_for_duration(dur, resolution=resolution)


def validate_segment_engine_constraints(
    platform: str,
    duration: int,
    image_count: int,
    model: str | None = None,
    mode: str | None = None,
    prompt_text: str = "",
) -> dict:
    """校验分镜所选引擎与参考图数量、时长及免费号 50 积分上限约束。
    - Flow VIDEO_FRAMES（首尾帧·仅传首帧）：自动取第 1 张作为首帧、不传尾帧，不受多图参考上限阻断；
    - Flow VIDEO_REFERENCES（素材模式）：Omni 1.2 全秒数（3~15s）支持 ≤10 图；
      时长 >13s 需 54/60 分（超免费号 50 分上限），返回 free_account_exceeded=True 提醒（不阻断付费号）；
    - PixVerse V6 参考模式：固定 4s·540P·音频开（30 积分/天），支持 @image1..N（建议 1~3 图，硬上限 ≤9 图）；
    - Dola Seedance 2.0：支持 4~10s（默认 10s）与 ≤25 张 Batch 1 资产图（检测 Dola 社区准则 7 大类高危词提醒）；
    - Colab H3 / RunningHub H3：最多 9 张参考图（FL2VA 首尾帧 ≤2 张）。
    """
    plat = normalize_story_platform(platform)
    cnt = max(0, int(image_count or 0))
    if plat == STORY_PLATFORM_PIXVERSE:
        advisories = []
        if cnt > PIXVERSE_MAX_REF_IMAGES:
            return {
                "ok": False,
                "code": "over_pixverse_max",
                "max_ref_images": PIXVERSE_MAX_REF_IMAGES,
                "can_upgrade_10s": False,
                "warning": f"PixVerse V6 参考模式最多支持 {PIXVERSE_MAX_REF_IMAGES} 张参考图（当前 {cnt} 张），请精简",
                "free_account_exceeded": False,
                "points_cost": 30,
                "advisory": "",
            }
        if int(duration or PIXVERSE_DEFAULT_DURATION) != PIXVERSE_DEFAULT_DURATION:
            advisories.append("PixVerse 每日免费 30 积分仅支持参考模式 540P·4s，已按 4s 规范标记")
        if cnt > 4:
            advisories.append("4 秒短镜建议精选 1~3 张关键帧，参考图过多易造成动作跳变")
        p_len = len(str(prompt_text or ""))
        if p_len > PIXVERSE_MAX_PROMPT_CHARS:
            advisories.append(
                f"PixVerse V6 提示词上限 {PIXVERSE_MAX_PROMPT_CHARS} 字符（当前 {p_len} 字符已超限），请精简至 {PIXVERSE_SAFE_PROMPT_CHARS} 字符以内"
            )
        elif p_len > PIXVERSE_SAFE_PROMPT_CHARS:
            advisories.append(
                f"PixVerse V6 提示词接近 {PIXVERSE_MAX_PROMPT_CHARS} 字符上限（当前 {p_len} 字符，含 @image 芯片易超限），建议精简至 ≤{PIXVERSE_SAFE_PROMPT_CHARS} 字符"
            )
        return {
            "ok": True,
            "code": "ok",
            "max_ref_images": PIXVERSE_MAX_REF_IMAGES,
            "can_upgrade_10s": False,
            "warning": "",
            "free_account_exceeded": False,
            "points_cost": 30,
            "advisory": "；".join(advisories),
        }

    if plat == STORY_PLATFORM_DOLA:
        advisories = []
        if cnt > DOLA_MAX_REF_IMAGES:
            return {
                "ok": False,
                "code": "over_dola_max",
                "max_ref_images": DOLA_MAX_REF_IMAGES,
                "can_upgrade_10s": False,
                "warning": f"Dola Seedance 2.0 最多支持 {DOLA_MAX_REF_IMAGES} 张资产/参考图（当前 {cnt} 张），请精简",
                "free_account_exceeded": False,
                "points_cost": 0,
                "advisory": "",
            }
        if duration is not None:
            try:
                raw_dur = int(round(float(duration)))
            except (TypeError, ValueError):
                raw_dur = DOLA_DEFAULT_DURATION
            if raw_dur > DOLA_MAX_DURATION or raw_dur < DOLA_MIN_DURATION:
                clamped_dur = clamp_duration(
                    raw_dur, lo=DOLA_MIN_DURATION, hi=DOLA_MAX_DURATION, default=DOLA_DEFAULT_DURATION
                )
                advisories.append(
                    f"Dola Seedance 2.0 仅支持 {DOLA_MIN_DURATION}~{DOLA_MAX_DURATION} 秒（当前 {raw_dur}s），派发时将自动限制为 {clamped_dur}s"
                )
        guideline_hits = detect_dola_guideline_hits(prompt_text)
        if guideline_hits:
            advisories.append(
                f"⚠️ 命中 Dola 社区准则高危词（{'、'.join(f'{c}:{k}' for c, k in guideline_hits[:5])}），易触发审核拦截，建议改写为安全表述或改派 PixVerse (4s)"
            )
        if cnt > 10:
            advisories.append(f"当前引用 {cnt} 张资产图（上限 {DOLA_MAX_REF_IMAGES}），建议仅挂本段出场人物/场景/道具防止稀释")
        return {
            "ok": True,
            "code": "ok",
            "max_ref_images": DOLA_MAX_REF_IMAGES,
            "can_upgrade_10s": False,
            "warning": "",
            "free_account_exceeded": False,
            "points_cost": 0,
            "advisory": "；".join(advisories),
        }
    if plat == STORY_PLATFORM_FLOW:
        eff_model = normalize_flow_story_model(model)
        dur = clamp_duration(duration, lo=3, hi=FLOW_OMNI_1_2_MAX_DURATION, default=10)
        pts_cost = flow_points_for_duration(dur, model=eff_model)
        free_exceeded = dur > FLOW_FREE_ACCOUNT_MAX_DURATION or pts_cost > FLOW_FREE_ACCOUNT_MAX_POINTS
        advisory = (
            f"当前 {dur}s 需 {pts_cost} 积分，超过免费号 50 积分上限（免费号最高 13s/48分），仅限付费高积分账号生成"
            if free_exceeded
            else ""
        )
        if mode is not None and normalize_flow_story_mode(mode) == "VIDEO_FRAMES":
            return {
                "ok": True,
                "code": "ok",
                "max_ref_images": 1,
                "can_upgrade_10s": False,
                "warning": "",
                "free_account_exceeded": free_exceeded,
                "points_cost": pts_cost,
                "advisory": advisory,
            }
        max_for_dur = 10
        if cnt > max_for_dur:
            return {
                "ok": False,
                "code": "over_flow_max",
                "max_ref_images": max_for_dur,
                "can_upgrade_10s": False,
                "warning": f"Flow Omni 1.2 素材模式最多支持 {max_for_dur} 张参考图（当前 {cnt} 张），请精简至 ≤{max_for_dur} 张",
                "free_account_exceeded": free_exceeded,
                "points_cost": pts_cost,
                "advisory": advisory,
            }
        return {
            "ok": True,
            "code": "ok",
            "max_ref_images": max_for_dur,
            "can_upgrade_10s": False,
            "warning": "",
            "free_account_exceeded": free_exceeded,
            "points_cost": pts_cost,
            "advisory": advisory,
        }

    if plat == STORY_PLATFORM_MUSE:
        advisories = []
        raw_dur = int(duration or MUSE_DEFAULT_DURATION)
        clamped_dur = clamp_duration(
            raw_dur, lo=MUSE_MIN_DURATION, hi=MUSE_MAX_DURATION, default=MUSE_DEFAULT_DURATION
        )
        if raw_dur < MUSE_MIN_DURATION or raw_dur > MUSE_MAX_DURATION:
            advisories.append(
                f"Muse 支持 {MUSE_MIN_DURATION}~{MUSE_MAX_DURATION} 秒（当前 {raw_dur}s 已按 {clamped_dur}s 对齐）"
            )
        elif clamped_dur > MUSE_RECOMMENDED_MAX_DURATION:
            advisories.append(
                f"Muse 当前 {clamped_dur}s 超过推荐稳态时长 {MUSE_RECOMMENDED_MAX_DURATION}s（时长越长越易穿帮，建议主力控在 10~20s，仅少量连贯段用至 30s）"
            )
        muse_hits = detect_muse_safety_hits(prompt_text) if prompt_text else []
        if muse_hits:
            advisories.append(format_muse_safety_warning(muse_hits))
        return {
            "ok": True,
            "code": "ok",
            "max_ref_images": MUSE_MAX_REF_IMAGES,
            "can_upgrade_10s": False,
            "warning": "",
            "free_account_exceeded": False,
            "points_cost": 0,
            "advisory": "；".join(advisories),
            "muse_safety_hits": muse_hits,
        }

    if plat == STORY_PLATFORM_COLAB_H3:
        cmode = normalize_colab_h3_mode(mode, DEFAULT_COLAB_H3_MODE)
        dur_int = int(duration or 10)
        colab_adv = (
            f"Colab 租用显卡建议单段 ≤{COLAB_H3_DEFAULT_MAX_DURATION}s（当前 {dur_int}s 易显存吃紧或长镜串行，仅 A100/H100 建议尝试）"
            if dur_int > COLAB_H3_DEFAULT_MAX_DURATION
            else ""
        )
        if cmode == COLAB_MODE_FL2VA:
            if cnt > 2:
                return {
                    "ok": False,
                    "code": "over_fl2va_max",
                    "max_ref_images": 2,
                    "can_upgrade_10s": False,
                    "warning": f"Colab H3 首尾帧 (FL2VA) 最多使用 2 张图（首帧/尾帧），当前 {cnt} 张建议切换多参考 (R2VA)",
                    "free_account_exceeded": False,
                    "points_cost": 0,
                    "advisory": colab_adv,
                }
            return {
                "ok": True,
                "code": "ok",
                "max_ref_images": 2,
                "can_upgrade_10s": False,
                "warning": "",
                "free_account_exceeded": False,
                "points_cost": 0,
                "advisory": colab_adv,
            }
        if cnt > 9:
            return {
                "ok": False,
                "code": "over_colab_r2v_max",
                "max_ref_images": 9,
                "can_upgrade_10s": False,
                "warning": f"Colab H3 R2VA 最多支持 9 张参考图（当前 {cnt} 张）",
                "free_account_exceeded": False,
                "points_cost": 0,
                "advisory": colab_adv,
            }
        return {
            "ok": True,
            "code": "ok",
            "max_ref_images": 9,
            "can_upgrade_10s": False,
            "warning": "",
            "free_account_exceeded": False,
            "points_cost": 0,
            "advisory": colab_adv,
        }

    # RunningHub Minimax H3
    if cnt > 9:
        return {
            "ok": False,
            "code": "over_rh_max",
            "max_ref_images": 9,
            "can_upgrade_10s": False,
            "warning": f"RunningHub H3 最多支持 9 张参考图（当前 {cnt} 张）",
            "free_account_exceeded": False,
            "points_cost": 0,
            "advisory": "",
        }
    return {
        "ok": True,
        "code": "ok",
        "max_ref_images": 9,
        "can_upgrade_10s": False,
        "warning": "",
        "free_account_exceeded": False,
        "points_cost": 0,
        "advisory": "",
    }


def set_story_segment_engine(
    project_dir: Path,
    segment_name: str | None,
    platform: str,
    *,
    duration: int | None = None,
    model: str = "",
    mode: str = "",
    input_source: str = "",
    apply_all: bool = False,
) -> dict:
    """写入或更新 `.story_meta.json` 中的项目默认平台或单个分镜引擎/模式/时长配置。"""
    project_dir = Path(project_dir)
    meta = load_project_meta(project_dir)
    norm_plat = normalize_story_platform(platform)
    norm_input_src = str(input_source or "").strip().lower()
    if norm_input_src not in ("assets", "keyframes"):
        norm_input_src = ""
    if norm_plat == STORY_PLATFORM_FLOW:
        norm_mode = normalize_flow_story_mode(mode, DEFAULT_FLOW_STORY_MODE) if str(mode or "").strip() else ""
    elif norm_plat == STORY_PLATFORM_COLAB_H3:
        norm_mode = normalize_colab_h3_mode(mode, DEFAULT_COLAB_H3_MODE) if str(mode or "").strip() else ""
    elif norm_plat == STORY_PLATFORM_PIXVERSE:
        norm_mode = PIXVERSE_DEFAULT_MODE
    elif norm_plat == STORY_PLATFORM_DOLA:
        norm_mode = DOLA_DEFAULT_MODE
    else:
        norm_mode = ""
    seg_ovs = meta.setdefault("segment_overrides", {})
    if not isinstance(seg_ovs, dict):
        seg_ovs = {}
        meta["segment_overrides"] = seg_ovs

    if apply_all:
        meta["default_platform"] = norm_plat
        if norm_plat == STORY_PLATFORM_FLOW:
            meta["flow_mode"] = norm_mode or DEFAULT_FLOW_STORY_MODE
        elif norm_plat == STORY_PLATFORM_COLAB_H3 and norm_mode:
            meta["colab_mode"] = norm_mode
        elif norm_plat == STORY_PLATFORM_DOLA:
            meta["dola_input_source"] = norm_input_src or DOLA_DEFAULT_INPUT_SOURCE
        elif norm_plat == STORY_PLATFORM_MUSE and norm_input_src:
            meta["muse_input_source"] = norm_input_src
        for _sn, ov in list(seg_ovs.items()):
            if isinstance(ov, dict):
                ov.pop("platform", None)
                if norm_plat in (STORY_PLATFORM_FLOW, STORY_PLATFORM_COLAB_H3) and norm_mode:
                    ov.pop("mode", None)
                if norm_plat == STORY_PLATFORM_PIXVERSE:
                    ov["duration"] = PIXVERSE_DEFAULT_DURATION
                    ov["input_source"] = "keyframes"
                elif norm_plat == STORY_PLATFORM_DOLA:
                    ov["input_source"] = norm_input_src or DOLA_DEFAULT_INPUT_SOURCE
                elif norm_plat == STORY_PLATFORM_MUSE and norm_input_src:
                    ov["input_source"] = norm_input_src
                if model:
                    ov["model"] = str(model).strip()
        if model:
            meta["flow_model" if norm_plat == STORY_PLATFORM_FLOW else "model"] = str(model).strip()
    else:
        sn = str(segment_name or "").strip()
        if not sn:
            raise ValueError("segment_name 不能为空（除非 apply_all=True）。")
        ov = seg_ovs.setdefault(sn, {})
        if not isinstance(ov, dict):
            ov = {}
            seg_ovs[sn] = ov
        ov["platform"] = norm_plat
        if norm_plat == STORY_PLATFORM_MUSE:
            ov.pop("mode", None)
            if norm_input_src:
                ov["input_source"] = norm_input_src
            if duration is not None:
                ov["duration"] = clamp_duration(
                    duration,
                    lo=MUSE_MIN_DURATION,
                    hi=MUSE_MAX_DURATION,
                    default=MUSE_DEFAULT_DURATION,
                )
            elif "duration" not in ov:
                ov["duration"] = MUSE_DEFAULT_DURATION
        elif norm_plat == STORY_PLATFORM_PIXVERSE:
            ov["mode"] = PIXVERSE_DEFAULT_MODE
            ov["input_source"] = "keyframes"
            ov["duration"] = PIXVERSE_DEFAULT_DURATION
        elif norm_plat == STORY_PLATFORM_DOLA:
            ov["mode"] = DOLA_DEFAULT_MODE
            ov["input_source"] = norm_input_src or str(ov.get("input_source") or DOLA_DEFAULT_INPUT_SOURCE)
        elif norm_plat == STORY_PLATFORM_FLOW:
            ov.pop("input_source", None)
            if norm_mode:
                ov["mode"] = norm_mode
            elif not ov.get("mode"):
                ov["mode"] = normalize_flow_story_mode(meta.get("flow_mode"), DEFAULT_FLOW_STORY_MODE)
        elif norm_plat == STORY_PLATFORM_COLAB_H3:
            ov.pop("input_source", None)
            if norm_mode:
                ov["mode"] = norm_mode
            elif not ov.get("mode"):
                ov["mode"] = normalize_colab_h3_mode(meta.get("colab_mode"), DEFAULT_COLAB_H3_MODE)
        else:
            ov.pop("input_source", None)
            if norm_mode:
                ov["mode"] = norm_mode
            else:
                ov.pop("mode", None)
        if duration is not None and norm_plat not in (STORY_PLATFORM_MUSE, STORY_PLATFORM_PIXVERSE):
            if norm_plat == STORY_PLATFORM_FLOW:
                lo, hi = 3, FLOW_OMNI_1_2_MAX_DURATION
            elif norm_plat == STORY_PLATFORM_DOLA:
                lo, hi = DOLA_MIN_DURATION, DOLA_MAX_DURATION
            else:
                lo, hi = 4, 15
            ov["duration"] = clamp_duration(
                duration, lo=lo, hi=hi, default=(DOLA_DEFAULT_DURATION if norm_plat == STORY_PLATFORM_DOLA else 10)
            )
        if model:
            ov["model"] = normalize_flow_story_model(model) if norm_plat == STORY_PLATFORM_FLOW else str(model).strip()

    save_project_meta(project_dir, meta)
    return meta


def allocate_flow_story_tasks_by_points(
    flow_tasks: list[dict],
    flow_clients: list[dict],
    config_manager=None,
    *,
    max_points_per_account: int | None = None,
    allow_pro_fallback: bool = False,
) -> tuple[list[dict], list[dict]]:
    """
    根据每个在线 Flow 浏览器的真实剩余积分最大化分配 Flow 故事分镜任务：
    - 仅分配给已刷新积分（points_known=True）且非副标签页的 Flow 客户端；
    - 按真实剩余积分从低到高排序（先把 18~50 分的普通免费号用光，Pro 高积分号严格排后）；
    - 若配置了 max_points_per_account > 0（或 config_manager.story_flow_max_points > 0），
      首轮每个账号最多按 min(真实剩余积分, max_points_per_account) 分配，避免 Pro 1000+ 高积分账号被一次性塞满；
    - 仅当首轮所有账号都已耗尽、仍有未分配任务且 allow_pro_fallback=True 时，才由剩余高积分(Pro)账号按单轮上限轮流补刀兜底。
    """
    eligible = [
        c for c in (flow_clients or [])
        if c and c.get("client_id") and c.get("points_known") and not c.get("secondary_tab")
    ]
    if not eligible or not flow_tasks:
        return [], list(flow_tasks or [])

    if max_points_per_account is None and config_manager is not None:
        try:
            raw_cm_cap = getattr(config_manager, "story_flow_max_points", 50)
            max_points_per_account = int(50 if raw_cm_cap is None else raw_cm_cap)
        except (TypeError, ValueError):
            max_points_per_account = 50
    try:
        cap_pts = max(0, int(max_points_per_account or 0))
    except (TypeError, ValueError):
        cap_pts = 0

    raw_rem: dict[str, int] = {}
    rem: dict[str, int] = {}
    by_cid: dict[str, dict] = {}
    for c in eligible:
        cid = str(c["client_id"])
        raw_pts = max(0, int(c.get("remaining_points") or 0))
        raw_rem[cid] = raw_pts
        rem[cid] = min(raw_pts, cap_pts) if cap_pts > 0 else raw_pts
        by_cid[cid] = c

    # 严格按真实剩余积分从小到大排（50 分普通号永远排在 1000 分 Pro 号前面！）
    order = sorted(raw_rem.keys(), key=lambda cid: (raw_rem[cid], cid))
    pool = []
    for idx, t in enumerate(flow_tasks):
        t_copy = dict(t)
        eff_m = normalize_flow_story_model(
            str(t_copy.get("model") or "").strip()
            or (str(getattr(config_manager, "story_flow_model", "") or "").strip() if config_manager is not None else "")
            or DEFAULT_FLOW_STORY_MODEL
        )
        t_copy["model"] = eff_m
        dur = clamp_duration(t_copy.get("duration", 10), lo=3, hi=FLOW_OMNI_1_2_MAX_DURATION, default=10)
        eff_res = t_copy.get("resolution") or t_copy.get("_resolution_label")
        pts = int(t_copy.get("points_cost") or flow_points_for_duration(dur, config_manager, model=eff_m, resolution=eff_res))
        t_copy["points_cost"] = pts
        t_copy["_alloc_idx"] = idx
        pool.append(t_copy)

    from services.batch_planner import pack_optimal_subset

    allocated: list[dict] = []
    remaining = list(pool)

    def _assign_picked(cid: str, picked: list[dict], *, is_fallback: bool = False):
        nonlocal remaining
        picked_ids = {id(x) for x in picked}
        remaining = [x for x in remaining if id(x) not in picked_ids]
        c_info = by_cid[cid]
        alias = c_info.get("instance_name") or ""
        iid = c_info.get("instance_id") or cid
        label = f"{iid}（{alias}）" if alias else iid
        for t_assigned in sorted(picked, key=lambda x: x["_alloc_idx"]):
            cost = int(t_assigned["points_cost"])
            rem[cid] = max(0, rem[cid] - cost)
            raw_rem[cid] = max(0, raw_rem[cid] - cost)
            t_assigned.pop("_alloc_idx", None)
            t_assigned["cid"] = cid
            t_assigned["iid"] = c_info.get("instance_id") or ""
            t_assigned["browser_label"] = label
            if is_fallback:
                t_assigned["pro_fallback"] = True
            allocated.append(t_assigned)

    # Pass 1：低积分免费号优先，每号最多在首轮预算 rem[cid]（默认 ≤50 分）内用 0/1 背包精确凑单
    for cid in order:
        if not remaining:
            break
        avail = rem[cid]
        if avail <= 0:
            continue
        picked = pack_optimal_subset(
            remaining,
            lambda x: int(x["points_cost"]),
            avail,
            order_key_fn=lambda x: x["_alloc_idx"],
        )
        if not picked:
            continue
        _assign_picked(cid, picked, is_fallback=False)

    # Pass 2：仅当全部账号首轮额度都已用尽、仍有任务且允许 Pro 兜底时，按单轮上限轮流补刀，绝不把单个 Pro 往死里塞
    if allow_pro_fallback and cap_pts > 0 and remaining:
        progress = True
        while progress and remaining:
            progress = False
            fallback_order = sorted(
                (cid for cid in order if raw_rem[cid] > 0),
                key=lambda cid: (raw_rem[cid], cid),
            )
            for cid in fallback_order:
                if not remaining:
                    break
                budget = min(raw_rem[cid], cap_pts)
                if budget <= 0:
                    continue
                picked = pack_optimal_subset(
                    remaining,
                    lambda x: int(x["points_cost"]),
                    budget,
                    order_key_fn=lambda x: x["_alloc_idx"],
                )
                if not picked:
                    continue
                _assign_picked(cid, picked, is_fallback=True)
                progress = True

    max_acct_cap = max((raw_rem[cid] if (allow_pro_fallback and cap_pts > 0) else rem[cid]) for cid in order) if order else 0
    unallocated = []
    for x in remaining:
        x.pop("_alloc_idx", None)
        pts = int(x.get("points_cost") or 0)
        dur = int(x.get("duration") or 10)
        if pts > max_acct_cap:
            if cap_pts > 0 and pts > cap_pts and any(int(c.get("remaining_points") or 0) >= pts for c in eligible):
                x["unallocated_reason"] = (
                    f"时长 {dur}s 需 {pts} 积分，超过单号单轮积分上限 {cap_pts} 分（可在托管参数中调高上限）"
                )
            elif pts > FLOW_FREE_ACCOUNT_MAX_POINTS:
                x["unallocated_reason"] = (
                    f"时长 {dur}s 需 {pts} 积分，超过免费号 {FLOW_FREE_ACCOUNT_MAX_POINTS} 分上限（最高 13s/48分），且高于当前在线账号上限 {max_acct_cap} 分"
                )
            else:
                x["unallocated_reason"] = f"需 {pts} 积分，高于当前在线账号最高可用额度 {max_acct_cap} 分"
        else:
            x["unallocated_reason"] = f"当前在线账号剩余积分已分配满（该段需 {pts} 分）"
        unallocated.append(x)
    return allocated, unallocated


def _image_sort_key(path: Path) -> tuple[int, int, str]:
    name = path.name
    m = _IMG_SLOT_RE.search(name)
    if m:
        return (0, int(m.group(1)), name.lower())
    m_lead = _LEADING_NUM_RE.match(name)
    if m_lead:
        return (1, int(m_lead.group(1)), name.lower())
    return (2, 10**6, name.lower())


def scan_segment_images(seg_dir: Path, *, max_images: int | None = 10) -> list[dict]:
    """Scans and returns segment reference images strictly sorted by @imageN / @图片N / leading index.
    Passing max_images=0 or None returns all images without an upper cap (used by Muse).
    """
    if not seg_dir.is_dir():
        return []
    files = [
        f for f in seg_dir.iterdir()
        if f.is_file() and f.suffix.lower() in IMAGE_EXTS and not f.name.startswith(".")
    ]
    files.sort(key=_image_sort_key)

    selected = files if (max_images is None or int(max_images) <= 0) else files[:max(1, int(max_images))]
    result = []
    for idx, f in enumerate(selected, start=1):
        m = _IMG_SLOT_RE.search(f.name)
        explicit_num = int(m.group(1)) if m else idx
        result.append({
            "slot": idx,
            "explicit_slot": explicit_num,
            "ref_tag": f"@图片{idx}",
            "orig_tag": f"@image{idx}",
            "name": f.name,
            "path": str(f.resolve()),
        })
    return result


def _backup_segment_image(seg_dir: Path, img_path: Path) -> Path:
    """将分镜原有参考图无损移入 seg_dir/返修/ 备份，绝不永久覆盖丢失原图。"""
    import time as _t
    backup_dir = Path(seg_dir) / "返修"
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = _t.strftime("%Y%m%d_%H%M%S")
    dst = backup_dir / f"{ts}_{img_path.name}"
    seq = 1
    while dst.exists():
        dst = backup_dir / f"{ts}_{seq}_{img_path.name}"
        seq += 1
    shutil.move(str(img_path), str(dst))
    return dst


def _clean_ref_stem(filename: str) -> str:
    stem = Path(strip_ref_prefix(filename)).stem
    stem = re.sub(r"^[_\-\s]+", "", stem).strip()
    stem = sanitize_filename_part(stem, fallback="ref")
    return stem or "ref"


def renumber_segment_ref_images(seg_dir: Path, ordered_files: list[Path] | None = None) -> list[dict]:
    """将分镜目录下的参考图按顺序整理为 @image1_<name>..@imageN_<name>（两阶段重命名防冲突）。"""
    sd = Path(seg_dir)
    if not sd.is_dir():
        return []
    if ordered_files is None:
        files = [
            f for f in sd.iterdir()
            if f.is_file() and f.suffix.lower() in IMAGE_EXTS and not f.name.startswith(".")
        ]
        files.sort(key=_image_sort_key)
    else:
        files = [Path(p) for p in ordered_files if Path(p).is_file()]
    if not files:
        return []

    import os as _os
    temp_pairs: list[tuple[Path, str, str]] = []
    for idx, f in enumerate(files, start=1):
        ext = f.suffix.lower() or ".png"
        clean_stem = _clean_ref_stem(f.name)
        tmp = sd / f".__renum_{idx}_{_os.getpid()}_{f.name}"
        while tmp.exists():
            tmp = sd / f".__renum_{idx}_{_os.getpid()}_x_{f.name}"
        f.rename(tmp)
        temp_pairs.append((tmp, clean_stem, ext))

    for idx, (tmp, clean_stem, ext) in enumerate(temp_pairs, start=1):
        final = sd / f"@image{idx}_{clean_stem}{ext}"
        if final.exists():
            final = sd / f"@image{idx}_{clean_stem}_{idx}{ext}"
        tmp.rename(final)

    return scan_segment_images(sd, max_images=0)


def replace_segment_ref_image(seg_dir: Path, old_image_path: Path | str, new_source_path: Path | str) -> Path:
    """用新图无损替换分镜指定槽位的参考图（原图移入 返修/ 备份，保持 @imageN 序号不变）。"""
    sd = Path(seg_dir)
    old_p = Path(old_image_path)
    src_p = Path(new_source_path)
    if not sd.is_dir():
        raise FileNotFoundError(f"分镜目录不存在: {sd}")
    if not old_p.is_file():
        raise FileNotFoundError(f"待替换参考图不存在: {old_p}")
    if not src_p.is_file():
        raise FileNotFoundError(f"新参考图文件不存在: {src_p}")

    cur_imgs = scan_segment_images(sd, max_images=0)
    slot = next((im["slot"] for im in cur_imgs if Path(im["path"]).resolve() == old_p.resolve()), None)
    if slot is None:
        m = _IMG_SLOT_RE.search(old_p.name)
        slot = int(m.group(1)) if m else (len(cur_imgs) + 1)

    _backup_segment_image(sd, old_p)
    ext = src_p.suffix.lower() if src_p.suffix.lower() in IMAGE_EXTS else ".png"
    clean_stem = _clean_ref_stem(src_p.name)
    dst = sd / f"@image{slot}_{clean_stem}{ext}"
    if dst.exists():
        dst = sd / f"@image{slot}_{clean_stem}_new{ext}"
    shutil.copy2(str(src_p), str(dst))
    renumber_segment_ref_images(sd)
    updated = scan_segment_images(sd, max_images=0)
    for im in updated:
        if im["slot"] == slot:
            return Path(im["path"])
    return dst


def remove_segment_ref_image(seg_dir: Path, image_path: Path | str) -> list[dict]:
    """将指定参考图移出分镜目录（无损移入 返修/ 备份）并重新按 @image1..M 编号。"""
    sd = Path(seg_dir)
    target = Path(image_path)
    if not sd.is_dir() or not target.is_file():
        return scan_segment_images(sd, max_images=0)
    _backup_segment_image(sd, target)
    return renumber_segment_ref_images(sd)


def add_segment_ref_images(seg_dir: Path, source_paths: list[Path | str]) -> list[dict]:
    """向分镜目录追加 1~N 张新参考图并自动编号为 @image{N+1}..。"""
    sd = Path(seg_dir)
    sd.mkdir(parents=True, exist_ok=True)
    cur = scan_segment_images(sd, max_images=0)
    next_slot = len(cur) + 1
    for raw in source_paths or []:
        src = Path(raw)
        if not src.is_file() or src.suffix.lower() not in IMAGE_EXTS:
            continue
        clean_stem = _clean_ref_stem(src.name)
        ext = src.suffix.lower() or ".png"
        dst = sd / f"@image{next_slot}_{clean_stem}{ext}"
        seq = 1
        while dst.exists():
            dst = sd / f"@image{next_slot}_{clean_stem}_{seq}{ext}"
            seq += 1
        shutil.copy2(str(src), str(dst))
        next_slot += 1
    return renumber_segment_ref_images(sd)


def move_segment_ref_image(seg_dir: Path, image_path: Path | str, delta: int) -> list[dict]:
    """将分镜参考图在 @image1..N 顺序中左移 (delta=-1) 或右移 (delta=+1)。"""
    sd = Path(seg_dir)
    imgs = scan_segment_images(sd, max_images=0)
    paths = [Path(im["path"]) for im in imgs]
    target_res = Path(image_path).resolve()
    idx = next((i for i, p in enumerate(paths) if p.resolve() == target_res), -1)
    if idx < 0:
        return imgs
    new_idx = idx + int(delta)
    if not (0 <= new_idx < len(paths)):
        return imgs
    paths[idx], paths[new_idx] = paths[new_idx], paths[idx]
    return renumber_segment_ref_images(sd, ordered_files=paths)


def parse_segment_duration(
    seg_dir: Path,
    prompt_text: str = "",
    readme_text: str = "",
    *,
    max_duration: int = 30,
) -> int:
    """Extracts clip duration in seconds (clamped 4..max_duration): folder name -> readme -> prompt -> 10s."""
    dir_name = seg_dir.name if seg_dir else ""
    matches = _STANDALONE_DUR_RE.findall(dir_name)
    if matches:
        return clamp_duration(int(matches[-1]), lo=3, hi=max_duration)

    if readme_text:
        m = _README_DUR_RE.search(readme_text)
        if m:
            return clamp_duration(int(m.group(1)), lo=3, hi=max_duration)

    if prompt_text:
        m = _PROMPT_DUR_RE.search(prompt_text)
        if m:
            return clamp_duration(int(m.group(1)), lo=3, hi=max_duration)

    return 10


def _segment_sort_key(seg_dir: Path) -> tuple[int, str]:
    name = seg_dir.name
    m_lead = _LEADING_NUM_RE.match(name)
    if m_lead:
        return (int(m_lead.group(1)), name.lower())
    m_seg = _SEG_NUM_RE.findall(name)
    if m_seg:
        return (int(m_seg[-1]), name.lower())
    return (10**6, name.lower())


def _is_valid_video(p: Path) -> bool:
    try:
        return p.is_file() and p.suffix.lower() == ".mp4" and p.stat().st_size >= MIN_VALID_VIDEO_BYTES
    except OSError:
        return False


def _find_segment_video(
    project_dir: Path,
    seg_dir: Path,
    seg_index: int = 1,
    *,
    locked_stem: str = "",
    videos_by_lower: dict[str, Path] | None = None,
    seg_mp4s: list[Path] | None = None,
) -> Path | None:
    """Checks `<project_dir>/videos/<locked_stem|clean_stem>.mp4`, legacy `<seg_name>.mp4`, then direct `<seg_dir>/*.mp4`."""
    clean_stem = build_clean_video_stem(seg_dir.name, seg_index)
    stems: list[str] = []
    for raw_st in (locked_stem, clean_stem, seg_dir.name):
        s = str(raw_st or "").strip()
        if s and s not in stems:
            stems.append(s)

    if videos_by_lower is not None:
        for stem in stems:
            hit = videos_by_lower.get(stem.lower())
            if hit is not None:
                return hit.resolve()
    else:
        videos_dir = project_dir / "videos"
        for stem in stems:
            expected = videos_dir / f"{stem}.mp4"
            if _is_valid_video(expected):
                return expected.resolve()

        if videos_dir.is_dir():
            acceptable = {s.lower() for s in stems}
            for f in sorted(videos_dir.iterdir()):
                if _is_valid_video(f) and f.stem.lower() in acceptable:
                    return f.resolve()

    if seg_mp4s is not None:
        if seg_mp4s:
            return seg_mp4s[0].resolve()
        return None

    if seg_dir.is_dir():
        for f in sorted(seg_dir.iterdir()):
            if _is_valid_video(f) and not f.name.startswith("."):
                return f.resolve()
    return None


def _scan_segment_dir_once(sd: Path) -> tuple[bool, list[Path], list[Path], list[Path], bool]:
    """Single os.scandir() pass over a candidate segment directory.

    Returns `(is_segment, txt_files, image_files, mp4_files, has_readme)`.
    """
    low = sd.name.lower()
    if low in HELPER_DIR_NAMES or low.startswith("."):
        return False, [], [], [], False
    txt_files: list[Path] = []
    image_files: list[Path] = []
    mp4_files: list[Path] = []
    has_readme = False
    try:
        with os.scandir(sd) as it:
            entries = sorted(it, key=lambda e: e.name)
    except OSError:
        return False, [], [], [], False

    for entry in entries:
        nm = entry.name
        if nm.startswith("."):
            continue
        try:
            if not entry.is_file():
                continue
        except OSError:
            continue
        nm_low = nm.lower()
        if nm_low == "读取说明.md":
            has_readme = True
            continue
        ext = os.path.splitext(nm_low)[1]
        if ext in IMAGE_EXTS:
            image_files.append(Path(entry.path))
        elif ext == ".txt" and nm_low != "story_outline.txt":
            txt_files.append(Path(entry.path))
        elif ext == ".mp4":
            try:
                if entry.stat().st_size >= MIN_VALID_VIDEO_BYTES:
                    mp4_files.append(Path(entry.path))
            except OSError:
                pass
    is_seg = bool(image_files or txt_files)
    return is_seg, txt_files, image_files, mp4_files, has_readme


def _is_segment_dir(d: Path) -> bool:
    if not d.is_dir():
        return False
    low = d.name.lower()
    if low in HELPER_DIR_NAMES or low.startswith("."):
        return False
    try:
        for child in d.iterdir():
            if not child.is_file() or child.name.startswith("."):
                continue
            suf = child.suffix.lower()
            if suf in IMAGE_EXTS or (suf == ".txt" and child.name.lower() != "story_outline.txt"):
                return True
    except OSError:
        return False
    return False


def load_project_meta(project_dir: Path) -> dict:
    meta_file = project_dir / ".story_meta.json"
    if meta_file.is_file():
        try:
            data = json.loads(meta_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def save_project_meta(project_dir: Path, meta: dict) -> Path:
    project_dir.mkdir(parents=True, exist_ok=True)
    meta_file = project_dir / ".story_meta.json"
    meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta_file


def save_story_outline(project_dir: Path, outline: str) -> Path:
    project_dir.mkdir(parents=True, exist_ok=True)
    outline_file = project_dir / "story_outline.txt"
    outline_file.write_text(str(outline or "").strip(), encoding="utf-8")
    return outline_file


def save_segment_prompt(seg_dir: Path, new_prompt: str, prompt_file: str = "") -> Path:
    seg_dir.mkdir(parents=True, exist_ok=True)
    if prompt_file:
        target = Path(prompt_file)
        if target.parent.resolve() == seg_dir.resolve() and target.suffix.lower() == ".txt":
            target.write_text(new_prompt, encoding="utf-8")
            return target
    txts = [
        f for f in sorted(seg_dir.iterdir())
        if f.is_file() and f.suffix.lower() == ".txt" and f.name.lower() != "story_outline.txt"
    ]
    target = txts[0] if txts else (seg_dir / f"{seg_dir.name}.txt")
    target.write_text(new_prompt, encoding="utf-8")
    return target


def extract_prompt_ref_slots(prompt_text: str) -> list[int]:
    """Returns sorted unique 1-based image slot indices referenced by @imageN or @图片N in prompt."""
    return sorted({int(m.group(1)) for m in _IMG_SLOT_RE.finditer(prompt_text or "") if int(m.group(1)) > 0})


def read_merged_collected_marker(project_dir: Path) -> dict:
    """Reads `<project_dir>/merged/已完成_已归集移走.txt` if present (records moved-out finished video)."""
    project_dir = Path(project_dir)
    empty = {
        "collected": False,
        "date": "",
        "moved_at": "",
        "filename": "",
        "dest_path": "",
        "size_mb": 0.0,
        "duration_sec": 0.0,
        "marker_path": "",
    }
    marker: Path | None = None
    for sub in ("merged", "成片"):
        cand = project_dir / sub / MERGED_COLLECTED_MARKER_NAME
        if cand.is_file():
            marker = cand
            break
    if marker is None:
        return empty

    info = dict(empty)
    info["collected"] = True
    info["marker_path"] = str(marker.resolve())
    try:
        raw = marker.read_text(encoding="utf-8", errors="replace")
        for ln in raw.splitlines():
            line = ln.strip()
            if not line or ":" not in line and "：" not in line:
                continue
            sep = "：" if ("：" in line and (":" not in line or line.index("：") < line.index(":"))) else ":"
            k, v = line.split(sep, 1)
            k = k.strip()
            v = v.strip()
            if k in ("归位日期", "日期"):
                info["date"] = v
            elif k in ("移动时间", "归位时间"):
                info["moved_at"] = v
            elif k in ("原文件名", "文件名"):
                info["filename"] = v
            elif k in ("目标路径", "移动至", "归位路径"):
                info["dest_path"] = v
            elif k in ("文件大小",):
                m_sz = re.search(r"([\d.]+)", v)
                if m_sz:
                    try:
                        info["size_mb"] = float(m_sz.group(1))
                    except ValueError:
                        pass
            elif k in ("视频时长",):
                m_d = re.search(r"([\d.]+)", v)
                if m_d:
                    try:
                        info["duration_sec"] = float(m_d.group(1))
                    except ValueError:
                        pass
    except Exception:
        pass
    if not info["date"] and info["moved_at"]:
        info["date"] = info["moved_at"][:10]
    if not info["date"]:
        try:
            info["date"] = time.strftime("%Y-%m-%d", time.localtime(marker.stat().st_mtime))
        except OSError:
            pass
    return info


def find_latest_merged_video(project_dir: Path, project_name: str = "") -> dict:
    """Finds the latest rendered MP4 in `<project_dir>/merged/` (preferring `<project_name>_AI精剪成片.mp4`),
    and also inspects `已完成_已归集移走.txt` when the finished MP4 has been moved to the upload folder."""
    project_dir = Path(project_dir)
    pname = str(project_name or project_dir.name)
    merged_dir = project_dir / "merged"
    collected_info = read_merged_collected_marker(project_dir)
    info = {
        "exists": False,
        "path": "",
        "filename": "",
        "merged_dir": str(merged_dir.resolve()),
        "size_bytes": 0,
        "size_mb": 0.0,
        "mtime": 0.0,
        "updated_at": "",
        "duration_sec": 0.0,
        "encoder": "",
        "summary_path": "",
        "collected": False,
        "collected_date": "",
        "collected_dest_path": "",
        "collected_info": collected_info,
    }
    if not merged_dir.is_dir():
        alt_dir = project_dir / "成片"
        if alt_dir.is_dir():
            merged_dir = alt_dir
            info["merged_dir"] = str(merged_dir.resolve())
        else:
            if collected_info.get("collected"):
                info["collected"] = True
                info["collected_date"] = collected_info.get("date") or ""
                info["collected_dest_path"] = collected_info.get("dest_path") or ""
            return info

    preferred = merged_dir / f"{pname}_AI精剪成片.mp4"
    chosen: Path | None = None
    if _is_valid_video(preferred):
        chosen = preferred.resolve()
    else:
        cands = []
        try:
            for f in merged_dir.iterdir():
                if not f.name.startswith(".") and ".part" not in f.name.lower() and _is_valid_video(f):
                    cands.append(f)
        except OSError:
            cands = []
        if cands:
            cands.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            chosen = cands[0].resolve()

    if chosen is None:
        if collected_info.get("collected"):
            info["collected"] = True
            info["collected_date"] = collected_info.get("date") or ""
            info["collected_dest_path"] = collected_info.get("dest_path") or ""
            info["filename"] = collected_info.get("filename") or ""
            info["size_mb"] = float(collected_info.get("size_mb") or 0.0)
            info["duration_sec"] = float(collected_info.get("duration_sec") or 0.0)
            info["updated_at"] = collected_info.get("moved_at") or ""
        return info

    try:
        st = chosen.stat()
        size_b = int(st.st_size)
        mtime = float(st.st_mtime)
    except OSError:
        size_b = 0
        mtime = 0.0

    info.update({
        "exists": True,
        "path": str(chosen),
        "filename": chosen.name,
        "size_bytes": size_b,
        "size_mb": round(size_b / (1024 * 1024), 2) if size_b > 0 else 0.0,
        "mtime": mtime,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mtime)) if mtime > 0 else "",
    })

    for sum_cand in (
        merged_dir / f"{pname}_AI精剪摘要.json",
        chosen.with_name(f"{chosen.stem}_摘要.json"),
    ):
        if sum_cand.is_file():
            info["summary_path"] = str(sum_cand.resolve())
            try:
                sdata = json.loads(sum_cand.read_text(encoding="utf-8"))
                if isinstance(sdata, dict):
                    dur = float(sdata.get("duration_sec") or 0.0)
                    if dur > 0:
                        info["duration_sec"] = round(dur, 2)
                    if sdata.get("encoder"):
                        info["encoder"] = str(sdata.get("encoder"))
            except Exception:
                pass
            break
    return info


def collect_story_merged_videos_by_date(
    projects: list[dict],
    export_root_dir: str | Path,
    *,
    date_str: str = "",
) -> dict:
    """
    Moves finished merged MP4s from story projects into `<export_root_dir>/<YYYY-MM-DD>/<project_name>.mp4`
    (zero extra disk copy!), preserves the original project folder, and writes `<project>/merged/已完成_已归集移走.txt`
    so the UI continues displaying the project as completed/collected.
    """
    exp_root = Path(export_root_dir)
    d_str = str(date_str or "").strip() or datetime.now().strftime("%Y-%m-%d")
    dest_dir = exp_root / d_str
    moved_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    moved: list[dict] = []
    already_collected: list[str] = []
    no_video: list[str] = []
    errors: list[str] = []

    for proj in list(projects or []):
        pdir_str = str((proj or {}).get("dir") or "").strip()
        pname = str((proj or {}).get("name") or (Path(pdir_str).name if pdir_str else "")).strip()
        if not pdir_str or not Path(pdir_str).is_dir():
            continue
        pdir = Path(pdir_str)

        merged_info = find_latest_merged_video(pdir, pname)
        src_path_str = merged_info.get("path") or ""
        if not src_path_str:
            legacy_vid = pdir / "videos" / f"{pdir.name}_完整合并.mp4"
            if _is_valid_video(legacy_vid):
                src_path_str = str(legacy_vid.resolve())

        if not src_path_str or not Path(src_path_str).is_file():
            if merged_info.get("collected"):
                already_collected.append(pname)
            else:
                no_video.append(pname)
            continue

        src = Path(src_path_str)
        try:
            st = src.stat()
            size_mb = round(st.st_size / (1024 * 1024), 2)
        except OSError:
            size_mb = float(merged_info.get("size_mb") or 0.0)
        dur_sec = float(merged_info.get("duration_sec") or 0.0)

        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            base_stem = sanitize_filename_part(pname, src.stem)
            dest_file = dest_dir / f"{base_stem}{src.suffix or '.mp4'}"
            if dest_file.exists():
                idx = 2
                while (dest_dir / f"{base_stem}_{idx}{src.suffix or '.mp4'}").exists():
                    idx += 1
                dest_file = dest_dir / f"{base_stem}_{idx}{src.suffix or '.mp4'}"

            last_exc: Exception | None = None
            for attempt in range(4):
                try:
                    shutil.move(str(src), str(dest_file))
                    last_exc = None
                    break
                except PermissionError as pe:
                    last_exc = pe
                    time.sleep(0.25 * (attempt + 1))
                except OSError as oe:
                    last_exc = oe
                    time.sleep(0.25 * (attempt + 1))
            if last_exc is not None:
                raise last_exc

            marker_dir = pdir / "merged"
            marker_dir.mkdir(parents=True, exist_ok=True)
            marker_file = marker_dir / MERGED_COLLECTED_MARKER_NAME
            lines = [
                "状态: 已完成（成品视频已按日期归位移动至上传汇总目录）",
                f"项目名称: {pname}",
                f"原文件名: {src.name}",
                f"归位日期: {d_str}",
                f"移动时间: {moved_at}",
                f"目标路径: {dest_file.resolve()}",
                f"文件大小: {size_mb:.2f} MB",
            ]
            if dur_sec > 0:
                lines.append(f"视频时长: {dur_sec:.2f} 秒")
            marker_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

            moved.append({
                "project_name": pname,
                "src_path": str(src),
                "dest_path": str(dest_file.resolve()),
                "marker_path": str(marker_file.resolve()),
                "size_mb": size_mb,
                "duration_sec": dur_sec,
            })
        except Exception as exc:
            errors.append(f"{pname}: {exc}")

    return {
        "ok": len(errors) == 0,
        "dest_dir": str(dest_dir.resolve()),
        "date_str": d_str,
        "moved": moved,
        "already_collected": already_collected,
        "no_video": no_video,
        "errors": errors,
    }


import copy as _copy
from collections import OrderedDict as _OrderedDict

_STORY_PROJECT_SCAN_CACHE: _OrderedDict[tuple[str, str], tuple[tuple, dict]] = _OrderedDict()
_MAX_STORY_PROJECT_SCAN_CACHE = 256


def _stat_file_sig(p: Path) -> tuple[int, int] | None:
    try:
        st = os.stat(p)
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return None


def _dir_entries_sig(d: Path) -> tuple:
    try:
        rows = []
        with os.scandir(d) as it:
            for e in it:
                try:
                    st = e.stat(follow_symlinks=False)
                    rows.append((e.name, 1 if e.is_dir(follow_symlinks=False) else 0, int(st.st_size), int(st.st_mtime_ns)))
                except OSError:
                    rows.append((e.name, -1, 0, 0))
        rows.sort()
        return tuple(rows)
    except OSError:
        return ()


def _compute_single_project_fingerprint(project_dir: Path) -> tuple:
    meta_sig = _stat_file_sig(project_dir / ".story_meta.json")
    outline_sig = _stat_file_sig(project_dir / "story_outline.txt")
    top_entries = _dir_entries_sig(project_dir)
    merged_sig = _dir_entries_sig(project_dir / "merged")
    videos_sig = _dir_entries_sig(project_dir / "videos")
    seg_sigs = []
    for nm, is_d, _sz, _mt in top_entries:
        if is_d == 1 and nm.lower() not in ("videos", "merged") and not nm.startswith("."):
            seg_sigs.append((nm, _dir_entries_sig(project_dir / nm)))
    return (meta_sig, outline_sig, top_entries, merged_sig, videos_sig, tuple(seg_sigs))


def scan_story_project(project_dir: Path, *, default_flow_model: str = "") -> dict:
    """Scans a single story project folder into structured segment dicts and completion metrics (with exact fingerprint cache)."""
    project_dir = Path(project_dir)
    cache_key = (os.path.normcase(str(project_dir.resolve())) if project_dir.exists() else os.path.normcase(str(project_dir)), str(default_flow_model or ""))
    fingerprint = _compute_single_project_fingerprint(project_dir) if project_dir.is_dir() else None
    if fingerprint is not None:
        cached = _STORY_PROJECT_SCAN_CACHE.get(cache_key)
        if cached is not None and cached[0] == fingerprint:
            _STORY_PROJECT_SCAN_CACHE.move_to_end(cache_key)
            return _copy.deepcopy(cached[1])
    meta = load_project_meta(project_dir)
    seg_overrides = meta.get("segment_overrides") if isinstance(meta.get("segment_overrides"), dict) else {}
    default_platform = normalize_story_platform(meta.get("default_platform"), STORY_PLATFORM_RUNNINGHUB)

    outline_file = project_dir / "story_outline.txt"
    outline = ""
    if outline_file.is_file():
        try:
            outline = outline_file.read_text(encoding="utf-8", errors="replace").strip()
        except Exception:
            outline = ""

    # Pre-index `<project_dir>/videos/*.mp4` ONCE (eliminates O(S^2) re-scans for pending segments)
    videos_by_lower: dict[str, Path] = {}
    videos_dir = project_dir / "videos"
    if videos_dir.is_dir():
        try:
            with os.scandir(videos_dir) as it:
                v_entries = sorted(it, key=lambda e: e.name)
            for entry in v_entries:
                nm = entry.name
                if not nm.lower().endswith(".mp4"):
                    continue
                try:
                    if entry.is_file() and entry.stat().st_size >= MIN_VALID_VIDEO_BYTES:
                        stem_low = os.path.splitext(nm)[0].lower()
                        videos_by_lower.setdefault(stem_low, Path(entry.path))
                except OSError:
                    pass
        except OSError:
            pass

    seg_records: list[tuple[Path, list[Path], list[Path], list[Path], bool]] = []
    if project_dir.is_dir():
        try:
            with os.scandir(project_dir) as it:
                cand_dirs = [Path(e.path) for e in it if e.is_dir()]
        except OSError:
            cand_dirs = []
        seg_order_raw = meta.get("segment_order") if isinstance(meta.get("segment_order"), list) else []
        order_rank: dict[str, int] = {}
        for o_idx, o_name in enumerate(seg_order_raw):
            on = str(o_name or "").strip()
            if on and on not in order_rank:
                order_rank[on] = o_idx
        if order_rank:
            cand_dirs_sorted = sorted(
                cand_dirs,
                key=lambda d: (
                    0 if d.name in order_rank else 1,
                    order_rank.get(d.name, 10**6),
                    _segment_sort_key(d),
                ),
            )
        else:
            cand_dirs_sorted = sorted(cand_dirs, key=_segment_sort_key)

        for d in cand_dirs_sorted:
            is_seg, txt_files, image_files, mp4_files, has_readme = _scan_segment_dir_once(d)
            if is_seg:
                seg_records.append((d, txt_files, image_files, mp4_files, has_readme))

    segments = []
    completed_count = 0
    for idx, (sd, txt_files, raw_image_files, seg_mp4s, has_readme) in enumerate(seg_records, start=1):
        prompt_path = txt_files[0] if txt_files else None
        prompt_text = ""
        if prompt_path:
            try:
                prompt_text = prompt_path.read_text(encoding="utf-8", errors="replace").strip()
            except Exception:
                prompt_text = ""

        readme_path = sd / "读取说明.md"
        readme_text = ""
        if has_readme:
            try:
                readme_text = readme_path.read_text(encoding="utf-8", errors="replace").strip()
            except Exception:
                readme_text = ""

        parsed_duration = parse_segment_duration(sd, prompt_text, readme_text)
        ov = seg_overrides.get(sd.name) if isinstance(seg_overrides.get(sd.name), dict) else {}
        raw_plat = ov.get("platform")
        platform = normalize_story_platform(raw_plat, default_platform) if raw_plat else default_platform
        platform_overridden = bool(raw_plat and normalize_story_platform(raw_plat, default_platform) != default_platform)
        max_imgs = (
            0 if platform == STORY_PLATFORM_MUSE
            else ((DOLA_MAX_REF_IMAGES + 5) if platform == STORY_PLATFORM_DOLA else 10)
        )
        sorted_imgs = sorted(raw_image_files, key=_image_sort_key)
        selected_imgs = sorted_imgs if (max_imgs is None or int(max_imgs) <= 0) else sorted_imgs[:max(1, int(max_imgs))]
        images = []
        for img_idx, f in enumerate(selected_imgs, start=1):
            m_img = _IMG_SLOT_RE.search(f.name)
            explicit_num = int(m_img.group(1)) if m_img else img_idx
            images.append({
                "slot": img_idx,
                "explicit_slot": explicit_num,
                "ref_tag": f"@图片{img_idx}",
                "orig_tag": f"@image{img_idx}",
                "name": f.name,
                "path": str(f.resolve()),
            })
        if platform == STORY_PLATFORM_MUSE:
            duration = (
                clamp_duration(
                    ov.get("duration", parsed_duration),
                    lo=MUSE_MIN_DURATION,
                    hi=MUSE_MAX_DURATION,
                    default=MUSE_DEFAULT_DURATION,
                )
                if ov.get("duration") is not None
                else clamp_duration(
                    parsed_duration,
                    lo=MUSE_MIN_DURATION,
                    hi=MUSE_MAX_DURATION,
                    default=MUSE_DEFAULT_DURATION,
                )
            )
        elif platform == STORY_PLATFORM_PIXVERSE:
            duration = PIXVERSE_DEFAULT_DURATION
        elif platform == STORY_PLATFORM_DOLA:
            duration = (
                clamp_duration(
                    ov.get("duration", parsed_duration),
                    lo=DOLA_MIN_DURATION,
                    hi=DOLA_MAX_DURATION,
                    default=DOLA_DEFAULT_DURATION,
                )
                if ov.get("duration") is not None
                else clamp_duration(
                    parsed_duration,
                    lo=DOLA_MIN_DURATION,
                    hi=DOLA_MAX_DURATION,
                    default=DOLA_DEFAULT_DURATION,
                )
            )
        else:
            dur_lo = 3 if platform == STORY_PLATFORM_FLOW else 4
            dur_hi = FLOW_OMNI_1_2_MAX_DURATION if platform == STORY_PLATFORM_FLOW else 15
            duration = (
                clamp_duration(ov.get("duration", parsed_duration), lo=dur_lo, hi=dur_hi, default=10)
                if ov.get("duration") is not None
                else clamp_duration(parsed_duration, lo=dur_lo, hi=dur_hi, default=10)
            )
        proj_flow_model = normalize_flow_story_model(meta.get("flow_model") or default_flow_model or DEFAULT_FLOW_STORY_MODEL)
        proj_flow_mode = normalize_flow_story_mode(meta.get("flow_mode"), DEFAULT_FLOW_STORY_MODE)
        proj_colab_mode = normalize_colab_h3_mode(meta.get("colab_mode"), DEFAULT_COLAB_H3_MODE)
        flow_mode = normalize_flow_story_mode(ov.get("mode"), proj_flow_mode) if platform == STORY_PLATFORM_FLOW else ""
        colab_mode = normalize_colab_h3_mode(ov.get("mode"), proj_colab_mode) if platform == STORY_PLATFORM_COLAB_H3 else ""
        if platform == STORY_PLATFORM_DOLA:
            input_source = str(ov.get("input_source") or meta.get("dola_input_source") or DOLA_DEFAULT_INPUT_SOURCE).strip().lower()
        elif platform == STORY_PLATFORM_MUSE:
            input_source = str(ov.get("input_source") or meta.get("muse_input_source") or "keyframes").strip().lower()
        else:
            input_source = "keyframes"
        if input_source not in ("assets", "keyframes"):
            input_source = DOLA_DEFAULT_INPUT_SOURCE if platform == STORY_PLATFORM_DOLA else "keyframes"
        dola_sensitive_hits = detect_dola_sensitive_keywords(prompt_text) if platform == STORY_PLATFORM_DOLA else []
        muse_safety_hits = detect_muse_safety_hits(prompt_text) if platform == STORY_PLATFORM_MUSE else []
        if platform == STORY_PLATFORM_PIXVERSE:
            engine_model = PIXVERSE_DEFAULT_MODEL
            engine_label = "🎞️ PixVerse · 参考4s (540P)"
        elif platform == STORY_PLATFORM_DOLA:
            engine_model = str(ov.get("model") or "").strip() or DOLA_DEFAULT_MODEL
            engine_label = (
                "🌟 Dola · Seedance 2.0 (资产图)"
                if input_source == "assets"
                else "🌟 Dola · Seedance 2.0"
            )
        elif platform == STORY_PLATFORM_MUSE:
            engine_model = f"Muse ({duration}s)"
            engine_label = (
                f"🎨 Muse · {duration}s (资产直出)"
                if input_source == "assets"
                else f"🎨 Muse · {duration}s (表格派单)"
            )
        elif platform == STORY_PLATFORM_FLOW:
            engine_model = normalize_flow_story_model(ov.get("model") or proj_flow_model)
            engine_label = f"🌊 Flow · {flow_mode_short_label(flow_mode)} · {flow_model_short_label(engine_model)}"
        elif platform == STORY_PLATFORM_COLAB_H3:
            engine_model = str(ov.get("model") or "").strip() or str(meta.get("model") or DEFAULT_RH_MODEL)
            engine_label = f"☁️ Colab · {colab_mode_short_label(colab_mode)}"
        else:
            engine_model = str(ov.get("model") or "").strip() or str(meta.get("model") or DEFAULT_RH_MODEL)
            engine_label = "⚡ RH · H3"
        eff_mode_for_check = (
            flow_mode if platform == STORY_PLATFORM_FLOW
            else (colab_mode if platform == STORY_PLATFORM_COLAB_H3 else (PIXVERSE_DEFAULT_MODE if platform == STORY_PLATFORM_PIXVERSE else (DOLA_DEFAULT_MODE if platform == STORY_PLATFORM_DOLA else None)))
        )
        constraint = validate_segment_engine_constraints(
            platform,
            duration,
            len(images),
            model=engine_model,
            mode=eff_mode_for_check,
            prompt_text=prompt_text,
        )

        # Flow 首尾帧单首帧模式（VIDEO_FRAMES）：提示词采用标准纯中文口播模板，无需 @image1 / @图片1 引用，不做缺图强校验
        if platform == STORY_PLATFORM_FLOW and flow_mode == "VIDEO_FRAMES":
            referenced_slots = []
            missing_refs = []
        else:
            referenced_slots = extract_prompt_ref_slots(prompt_text)
            available_count = len(images)
            missing_refs = [n for n in referenced_slots if n > available_count]

        ov_stem = str(ov.get("video_stem") or "").strip()
        is_inserted_seg = bool(ov.get("is_inserted") or is_r_new_segment_name(sd.name))
        clean_stem = ov_stem or build_clean_video_stem(sd.name, idx)
        video_path = _find_segment_video(
            project_dir,
            sd,
            seg_index=idx,
            locked_stem=ov_stem,
            videos_by_lower=videos_by_lower,
            seg_mp4s=seg_mp4s,
        )
        completed = video_path is not None
        if completed:
            completed_count += 1

        target_video_path = (project_dir / "videos" / f"{clean_stem}.mp4").resolve()
        segments.append({
            "index": idx,
            "name": sd.name,
            "clean_stem": clean_stem,
            "video_stem_locked": bool(ov_stem),
            "is_inserted": is_inserted_seg,
            "is_r_new": is_r_new_segment_name(sd.name),
            "video_filename": f"{clean_stem}.mp4",
            "dir": str(sd.resolve()),
            "prompt_file": str(prompt_path.resolve()) if prompt_path else "",
            "prompt": prompt_text,
            "readme": readme_text,
            "duration": duration,
            "parsed_duration": parsed_duration,
            "platform": platform,
            "platform_overridden": platform_overridden,
            "flow_mode": flow_mode,
            "colab_mode": colab_mode,
            "mode": (
                flow_mode if platform == STORY_PLATFORM_FLOW
                else (colab_mode if platform == STORY_PLATFORM_COLAB_H3
                else (PIXVERSE_DEFAULT_MODE if platform == STORY_PLATFORM_PIXVERSE
                else (DOLA_DEFAULT_MODE if platform == STORY_PLATFORM_DOLA
                else ("MUSE_10S" if platform == STORY_PLATFORM_MUSE else str(meta.get("mode") or DEFAULT_RH_MODE)))))
            ),
            "input_source": input_source,
            "dola_sensitive_hits": dola_sensitive_hits,
            "muse_safety_hits": muse_safety_hits,
            "engine_model": engine_model,
            "engine_label": engine_label,
            "engine_warning": constraint["warning"],
            "engine_advisory": constraint.get("advisory", ""),
            "free_account_exceeded": bool(constraint.get("free_account_exceeded", False)),
            "points_cost": int(constraint.get("points_cost") or 0),
            "engine_can_upgrade_10s": bool(constraint["can_upgrade_10s"]),
            "engine_blocked": not bool(constraint["ok"]),
            "max_ref_images": int(constraint["max_ref_images"]),
            "images": images,
            "referenced_slots": referenced_slots,
            "missing_refs": missing_refs,
            "video_path": str(video_path) if video_path else "",
            "target_video_path": str(target_video_path),
            "completed": completed,
        })

    total = len(segments)
    legacy_merged_video = project_dir / "videos" / f"{project_dir.name}_完整合并.mp4"
    ai_merged_info = find_latest_merged_video(project_dir, project_dir.name)
    ai_merged_path = ai_merged_info["path"] if ai_merged_info.get("exists") else ""
    legacy_path = str(legacy_merged_video.resolve()) if _is_valid_video(legacy_merged_video) else ""
    active_merged = ai_merged_path or legacy_path
    merged_collected = bool((not active_merged) and ai_merged_info.get("collected"))
    result_dict = {
        "name": project_dir.name,
        "dir": str(project_dir.resolve()),
        "videos_dir": str((project_dir / "videos").resolve()),
        "merged_dir": str((project_dir / "merged").resolve()),
        "ai_merged_video_path": ai_merged_path,
        "ai_merged_info": ai_merged_info,
        "merged_video_path": active_merged,
        "merged_collected": merged_collected,
        "merged_collected_info": ai_merged_info.get("collected_info") or {},
        "has_completed_merged": bool(active_merged or merged_collected),
        "outline": outline,
        "meta": meta,
        "segments": segments,
        "total_segments": total,
        "completed_segments": completed_count,
        "pending_segments": total - completed_count,
    }
    if fingerprint is not None:
        _STORY_PROJECT_SCAN_CACHE[cache_key] = (fingerprint, _copy.deepcopy(result_dict))
        _STORY_PROJECT_SCAN_CACHE.move_to_end(cache_key)
        while len(_STORY_PROJECT_SCAN_CACHE) > _MAX_STORY_PROJECT_SCAN_CACHE:
            _STORY_PROJECT_SCAN_CACHE.popitem(last=False)
    return result_dict


def _looks_like_story_project_dir(d: Path) -> bool:
    if not d.is_dir():
        return False
    low = d.name.lower()
    if low in HELPER_DIR_NAMES or low.startswith("."):
        return False
    if _LEADING_NUM_RE.match(d.name):
        return True
    if (d / "story_outline.txt").is_file() or (d / ".story_meta.json").is_file():
        return True
    try:
        for child in d.iterdir():
            if _is_segment_dir(child):
                return True
    except OSError:
        return False
    return False


def scan_story_root(root_dir: Path, *, default_flow_model: str = "") -> list[dict]:
    """
    Scans a root directory for story projects:
    1. Prefer two-level structure: root/<01_story_name>/<segment_dirs>/
    2. Fallback: if root itself directly contains segment folders (like a single reference pack)
       and no numbered/nested story projects exist, treat root itself as 1 story project.
    """
    root_dir = Path(root_dir)
    if not root_dir.is_dir():
        return []

    children = sorted(
        [d for d in root_dir.iterdir() if d.is_dir() and d.name.lower() not in HELPER_DIR_NAMES and not d.name.startswith(".")],
        key=_segment_sort_key,
    )

    project_dirs = []
    direct_seg_dirs = []
    for d in children:
        has_nested_segs = False
        try:
            has_nested_segs = any(_is_segment_dir(sub) for sub in d.iterdir())
        except OSError:
            has_nested_segs = False
        if has_nested_segs or _LEADING_NUM_RE.match(d.name) or (d / "story_outline.txt").is_file() or (d / ".story_meta.json").is_file():
            if _is_segment_dir(d) and not has_nested_segs and not (d / "story_outline.txt").is_file() and not _LEADING_NUM_RE.match(d.name):
                direct_seg_dirs.append(d)
            else:
                project_dirs.append(d)
        elif _is_segment_dir(d):
            direct_seg_dirs.append(d)

    if project_dirs:
        return [scan_story_project(d, default_flow_model=default_flow_model) for d in project_dirs]
    if direct_seg_dirs or (root_dir / "story_outline.txt").is_file():
        return [scan_story_project(root_dir, default_flow_model=default_flow_model)]
    return []


def import_story_outlines_from_tsv(root_dir: Path, raw_text: str) -> list[dict]:
    """
    Parses pasted Excel / Google Sheets table rows and creates story skeleton folders:
      <root_dir>/<NN>_<sanitized_name>/
        story_outline.txt
        videos/
        .story_meta.json
    Supported formats per non-empty row:
      - 序号 \\t 任务文件夹名称 \\t 故事大纲 [\\t 语言] [\\t 默认模型/比例]
      - 任务文件夹名称 \\t 故事大纲
    Automatically skips header rows.
    """
    root_dir = Path(root_dir)
    root_dir.mkdir(parents=True, exist_ok=True)
    text = str(raw_text or "").strip()
    if not text:
        return []

    existing_nums = []
    for d in root_dir.iterdir():
        if d.is_dir():
            m = _LEADING_NUM_RE.match(d.name)
            if m:
                existing_nums.append(int(m.group(1)))
    auto_seq = (max(existing_nums) if existing_nums else 0)

    created = []
    lines = [ln for ln in re.split(r"\r?\n", text) if ln.strip()]
    for line_idx, line in enumerate(lines):
        cols = [c.strip() for c in line.split("\t")]
        if line_idx == 0 and cols:
            first_low = cols[0].lower()
            joined_low = " ".join(cols[:3]).lower()
            if any(h in first_low for h in ("序号", "编号", "index", "no")) or (
                any(h in joined_low for h in ("文件夹", "任务名", "项目名")) and any(h in joined_low for h in ("大纲", "故事"))
            ):
                continue

        if len(cols) >= 3 and re.fullmatch(r"\d+", cols[0]):
            seq_str = f"{int(cols[0]):02d}"
            folder_raw = cols[1]
            outline = cols[2]
            extra_lang = cols[3] if len(cols) >= 4 else ""
            extra_note = cols[4] if len(cols) >= 5 else ""
        elif len(cols) >= 2:
            if _LEADING_NUM_RE.match(cols[0]):
                seq_str = ""
                folder_raw = cols[0]
                outline = cols[1]
                extra_lang = cols[2] if len(cols) >= 3 else ""
                extra_note = cols[3] if len(cols) >= 4 else ""
            else:
                auto_seq += 1
                seq_str = f"{auto_seq:02d}"
                folder_raw = cols[0]
                outline = cols[1]
                extra_lang = cols[2] if len(cols) >= 3 else ""
                extra_note = cols[3] if len(cols) >= 4 else ""
        else:
            auto_seq += 1
            seq_str = f"{auto_seq:02d}"
            folder_raw = cols[0]
            outline = ""
            extra_lang = ""
            extra_note = ""

        safe_name = sanitize_filename_part(folder_raw)
        if seq_str and not _LEADING_NUM_RE.match(safe_name):
            dir_name = f"{seq_str}_{safe_name}"
        else:
            dir_name = safe_name

        proj_dir = root_dir / dir_name
        proj_dir.mkdir(parents=True, exist_ok=True)
        (proj_dir / "videos").mkdir(parents=True, exist_ok=True)
        if outline:
            save_story_outline(proj_dir, outline)

        meta = load_project_meta(proj_dir)
        if extra_lang:
            meta["language"] = extra_lang
        if extra_note:
            meta["defaults_note"] = extra_note
        if meta:
            save_project_meta(proj_dir, meta)

        created.append({
            "name": dir_name,
            "dir": str(proj_dir.resolve()),
            "outline": outline,
        })
    return created


def _build_single_task_dict(proj: dict, seg: dict, cfg: dict) -> dict:
    """Builds a single normalized RunningHub or Flow Ingredients task dict from project & segment metadata."""
    proj_name = proj.get("name") or "StoryProject"
    proj_dir = proj.get("dir") or ""
    safe_proj = sanitize_filename_part(proj_name, "StoryProject")
    proj_meta = proj.get("meta") if isinstance(proj.get("meta"), dict) else {}
    default_platform = normalize_story_platform(proj_meta.get("default_platform"), STORY_PLATFORM_RUNNINGHUB)
    platform = normalize_story_platform(seg.get("platform"), default_platform)

    seg_idx = int(seg.get("index", 1))
    seg_name = seg.get("name") or f"SEG_{seg_idx:02d}"
    clean_stem = seg.get("clean_stem") or build_clean_video_stem(seg_name, seg_idx)
    safe_clean = sanitize_filename_part(clean_stem, f"{seg_idx:02d}_SEG")
    video_filename = f"{safe_clean}.mp4"
    images = [
        {
            "slot": img.get("slot", i + 1),
            "ref_tag": img.get("ref_tag", f"@图片{i + 1}"),
            "name": img.get("name", Path(img.get("path", "")).name),
            "path": img.get("path", ""),
        }
        for i, img in enumerate(seg.get("images") or [])
        if img.get("path")
    ]

    if platform == STORY_PLATFORM_PIXVERSE:
        duration = PIXVERSE_DEFAULT_DURATION
        constraint = validate_segment_engine_constraints(
            STORY_PLATFORM_PIXVERSE,
            duration,
            len(images),
            model=PIXVERSE_DEFAULT_MODEL,
            mode=PIXVERSE_DEFAULT_MODE,
        )
        img_paths = [im["path"] for im in images if im.get("path")][:PIXVERSE_MAX_REF_IMAGES]
        first_img = images[0] if images else {}
        return {
            "task_id": f"{safe_proj}::{safe_clean}",
            "platform": STORY_PLATFORM_PIXVERSE,
            "mode": PIXVERSE_DEFAULT_MODE,
            "input_source": "keyframes",
            "project_name": proj_name,
            "project_dir": proj_dir,
            "segment_name": seg_name,
            "clean_stem": safe_clean,
            "video_filename": video_filename,
            "segment_dir": seg.get("dir", ""),
            "segment_index": seg_idx,
            "model": PIXVERSE_DEFAULT_MODEL,
            "aspect_ratio": "9:16",
            "resolution": PIXVERSE_DEFAULT_RESOLUTION,
            "duration": duration,
            "audio": True,
            "points_cost": 30,
            "prompt": seg.get("prompt") or "",
            "images": images,
            "reference_images": img_paths,
            "local_image_path": first_img.get("path", ""),
            "engine_blocked": not bool(constraint["ok"]),
            "engine_can_upgrade_10s": False,
            "engine_warning": constraint["warning"],
            "engine_advisory": constraint.get("advisory", ""),
            "target_video_path": seg.get("target_video_path") or "",
            "download_path": f"FlowCue_PixVerse/{safe_proj}/{video_filename}",
        }

    if platform == STORY_PLATFORM_DOLA:
        duration = clamp_duration(
            seg.get("duration", DOLA_DEFAULT_DURATION),
            lo=DOLA_MIN_DURATION,
            hi=DOLA_MAX_DURATION,
            default=DOLA_DEFAULT_DURATION,
        )
        prompt_s = seg.get("prompt") or ""
        constraint = validate_segment_engine_constraints(
            STORY_PLATFORM_DOLA,
            duration,
            len(images),
            model=DOLA_DEFAULT_MODEL,
            mode=DOLA_DEFAULT_MODE,
            prompt_text=prompt_s,
        )
        img_paths = [im["path"] for im in images if im.get("path")][:DOLA_MAX_REF_IMAGES]
        first_img = images[0] if images else {}
        return {
            "task_id": f"{safe_proj}::{safe_clean}",
            "platform": STORY_PLATFORM_DOLA,
            "mode": DOLA_DEFAULT_MODE,
            "input_source": str(seg.get("input_source") or proj_meta.get("dola_input_source") or DOLA_DEFAULT_INPUT_SOURCE),
            "project_name": proj_name,
            "project_dir": proj_dir,
            "segment_name": seg_name,
            "clean_stem": safe_clean,
            "video_filename": video_filename,
            "segment_dir": seg.get("dir", ""),
            "segment_index": seg_idx,
            "model": str(seg.get("engine_model") or DOLA_DEFAULT_MODEL),
            "aspect_ratio": "9:16",
            "resolution": "1080p",
            "duration": duration,
            "prompt": prompt_s,
            "images": images,
            "reference_images": img_paths,
            "local_image_path": first_img.get("path", ""),
            "dola_sensitive_hits": list(seg.get("dola_sensitive_hits") or detect_dola_sensitive_keywords(prompt_s)),
            "engine_blocked": not bool(constraint["ok"]),
            "engine_can_upgrade_10s": False,
            "engine_warning": constraint["warning"],
            "engine_advisory": constraint.get("advisory", ""),
            "target_video_path": seg.get("target_video_path") or "",
            "download_path": f"FlowCue_Dola/{safe_proj}/{video_filename}",
        }

    if platform == STORY_PLATFORM_MUSE:
        duration = clamp_duration(
            seg.get("duration", MUSE_DEFAULT_DURATION),
            lo=MUSE_MIN_DURATION,
            hi=MUSE_MAX_DURATION,
            default=MUSE_DEFAULT_DURATION,
        )
        constraint = validate_segment_engine_constraints(
            STORY_PLATFORM_MUSE,
            duration,
            len(images),
        )
        img_paths = [im["path"] for im in images if im.get("path")]
        first_img = images[0] if images else {}
        return {
            "task_id": f"{safe_proj}::{safe_clean}",
            "platform": STORY_PLATFORM_MUSE,
            "mode": "MUSE_PLUGIN",
            "input_source": seg.get("input_source") or "keyframes",
            "manual_only": False,
            "project_name": proj_name,
            "project_dir": proj_dir,
            "segment_name": seg_name,
            "clean_stem": safe_clean,
            "video_filename": video_filename,
            "segment_dir": seg.get("dir", ""),
            "segment_index": seg_idx,
            "model": f"muse_{duration}s",
            "aspect_ratio": "9:16",
            "resolution": "1080p",
            "duration": duration,
            "prompt": seg.get("prompt") or "",
            "images": images,
            "reference_images": img_paths,
            "local_image_path": first_img.get("path", ""),
            "engine_blocked": not bool(constraint["ok"]),
            "engine_can_upgrade_10s": False,
            "engine_warning": constraint["warning"],
            "engine_advisory": constraint.get("advisory", ""),
            "target_video_path": seg.get("target_video_path") or "",
            "download_path": f"FlowCue_Story/{safe_proj}/{video_filename}",
        }

    if platform == STORY_PLATFORM_FLOW:
        seg_ovs = proj_meta.get("segment_overrides") if isinstance(proj_meta.get("segment_overrides"), dict) else {}
        seg_ov = seg_ovs.get(seg_name) if isinstance(seg_ovs.get(seg_name), dict) else {}
        flow_model = normalize_flow_story_model(
            seg_ov.get("model")
            or cfg.get("flow_model")
            or proj_meta.get("flow_model")
            or seg.get("engine_model")
            or DEFAULT_FLOW_STORY_MODEL
        )
        duration = clamp_duration(seg.get("duration", 10), lo=3, hi=FLOW_OMNI_1_2_MAX_DURATION, default=10)
        raw_flow_mode = (
            seg_ov.get("mode")
            or seg.get("flow_mode")
            or seg.get("mode")
            or proj_meta.get("flow_mode")
            or cfg.get("flow_mode")
            or DEFAULT_FLOW_STORY_MODE
        )
        flow_mode = normalize_flow_story_mode(raw_flow_mode, DEFAULT_FLOW_STORY_MODE)
        flow_ratio = cfg.get("flow_aspect_ratio") or DEFAULT_FLOW_STORY_RATIO
        flow_res = cfg.get("flow_resolution") or DEFAULT_FLOW_STORY_RESOLUTION
        constraint = validate_segment_engine_constraints(
            STORY_PLATFORM_FLOW,
            duration,
            len(images),
            model=flow_model,
            mode=flow_mode,
        )
        first_img = images[0] if images else {}
        if flow_mode == "VIDEO_FRAMES":
            # 首尾帧模式（仅传首帧）：只挂载目录第 1 张作为首帧，不传尾帧，不附带多图参考数组
            ref_images = []
            task_images = [first_img] if first_img else []
        else:
            ref_images = [
                {
                    "slot": im["slot"],
                    "name": im["name"],
                    "local_image_path": im["path"],
                    "path": im["path"],
                }
                for im in images
            ]
            task_images = images
        return {
            "task_id": f"{safe_proj}::{safe_clean}",
            "platform": STORY_PLATFORM_FLOW,
            "project_name": proj_name,
            "project_dir": proj_dir,
            "segment_name": seg_name,
            "clean_stem": safe_clean,
            "video_filename": video_filename,
            "segment_dir": seg.get("dir", ""),
            "segment_index": seg_idx,
            "model": flow_model,
            "mode": flow_mode,
            "aspect_ratio": flow_ratio,
            "resolution": flow_res,
            "duration": duration,
            "prompt": seg.get("prompt") or "",
            "single_prompt": True,
            "image_name": first_img.get("name", ""),
            "local_image_path": first_img.get("path", ""),
            "end_image_name": "",
            "end_local_image_path": "",
            "images": task_images,
            "reference_images": ref_images,
            "points_cost": flow_points_for_duration(duration, cfg.get("config_manager"), model=flow_model, resolution=flow_res),
            "engine_blocked": not bool(constraint["ok"]),
            "engine_can_upgrade_10s": bool(constraint["can_upgrade_10s"]),
            "engine_warning": constraint["warning"],
            "engine_advisory": constraint.get("advisory", ""),
            "free_account_exceeded": bool(constraint.get("free_account_exceeded", False)),
            "target_video_path": seg.get("target_video_path") or "",
            "download_path": f"Flow/{safe_proj}/{video_filename}",
        }

    if platform == STORY_PLATFORM_COLAB_H3:
        seg_ovs = proj_meta.get("segment_overrides") if isinstance(proj_meta.get("segment_overrides"), dict) else {}
        seg_ov = seg_ovs.get(seg_name) if isinstance(seg_ovs.get(seg_name), dict) else {}
        colab_mode = normalize_colab_h3_mode(
            seg_ov.get("mode")
            or seg.get("colab_mode")
            or seg.get("mode")
            or proj_meta.get("colab_mode")
            or cfg.get("colab_mode")
            or DEFAULT_COLAB_H3_MODE
        )
        duration = clamp_duration(seg.get("duration", 10), lo=4, hi=15, default=10)
        colab_ratio = str(cfg.get("flow_aspect_ratio") or proj_meta.get("aspect_ratio") or "9:16").split("(")[0].strip() or "9:16"
        constraint = validate_segment_engine_constraints(
            STORY_PLATFORM_COLAB_H3,
            duration,
            len(images),
            mode=colab_mode,
        )
        img_paths = [im["path"] for im in images if im.get("path")]
        if colab_mode == COLAB_MODE_FL2VA:
            img_paths = img_paths[:2]
        else:
            img_paths = img_paths[:9]
        first_img = images[0] if images else {}
        last_img = images[1] if (colab_mode == COLAB_MODE_FL2VA and len(images) >= 2) else {}
        return {
            "task_id": f"{safe_proj}::{safe_clean}",
            "platform": STORY_PLATFORM_COLAB_H3,
            "colab_mode": colab_mode,
            "mode": colab_mode,
            "project_name": proj_name,
            "project_dir": proj_dir,
            "segment_name": seg_name,
            "clean_stem": safe_clean,
            "video_filename": video_filename,
            "segment_dir": seg.get("dir", ""),
            "segment_index": seg_idx,
            "model": "minimax_h3_colab",
            "aspect_ratio": colab_ratio,
            "ratio": colab_ratio,
            "resolution": "720p",
            "duration": duration,
            "prompt": seg.get("prompt") or "",
            "images": images,
            "reference_images": img_paths,
            "local_image_path": first_img.get("path", ""),
            "end_local_image_path": last_img.get("path", ""),
            "engine_blocked": not bool(constraint["ok"]),
            "engine_can_upgrade_10s": False,
            "engine_warning": constraint["warning"],
            "target_video_path": seg.get("target_video_path") or "",
        }

    default_model = cfg.get("model") or DEFAULT_RH_MODEL
    default_mode = cfg.get("mode") or DEFAULT_RH_MODE
    default_ratio = cfg.get("aspect_ratio") or DEFAULT_RH_RATIO
    default_res = cfg.get("resolution") or DEFAULT_RH_RESOLUTION

    model = proj_meta.get("model") or default_model
    mode = proj_meta.get("mode") or default_mode
    aspect_ratio = proj_meta.get("aspect_ratio") or default_ratio
    resolution = proj_meta.get("resolution") or default_res
    duration = clamp_duration(seg.get("duration", 10))
    constraint = validate_segment_engine_constraints(STORY_PLATFORM_RUNNINGHUB, duration, len(images))
    return {
        "task_id": f"{safe_proj}::{safe_clean}",
        "platform": STORY_PLATFORM_RUNNINGHUB,
        "project_name": proj_name,
        "project_dir": proj_dir,
        "segment_name": seg_name,
        "clean_stem": safe_clean,
        "video_filename": video_filename,
        "segment_dir": seg.get("dir", ""),
        "segment_index": seg_idx,
        "model": model,
        "mode": mode,
        "aspect_ratio": aspect_ratio,
        "resolution": resolution,
        "duration": duration,
        "prompt": seg.get("prompt") or "",
        "images": images,
        "engine_blocked": not bool(constraint["ok"]),
        "engine_can_upgrade_10s": False,
        "engine_warning": constraint["warning"],
        "target_video_path": seg.get("target_video_path") or "",
        "download_path": f"FlowCue_Story/{safe_proj}/{video_filename}",
    }


def build_single_segment_runninghub_payload(
    project: dict,
    segment: dict,
    *,
    defaults: dict | None = None,
) -> dict:
    """Builds a canonical single-task JSON payload for one segment (1 browser = 1 task)."""
    cfg = defaults or {}
    task = _build_single_task_dict(project or {}, segment or {}, cfg)
    return {
        "platform": task.get("platform", STORY_PLATFORM_RUNNINGHUB),
        "version": "1.0",
        "tasks": [task],
    }


def build_single_segment_story_payload(
    project: dict,
    segment: dict,
    *,
    defaults: dict | None = None,
) -> dict | list:
    """按分镜选定平台构造单条剪贴板 JSON：Flow 分镜返回数组 `[task]`（兼容 ⚡ 一键），RH 分镜返回 `{platform, version, tasks}`。"""
    cfg = defaults or {}
    task = _build_single_task_dict(project or {}, segment or {}, cfg)
    if task.get("platform") == STORY_PLATFORM_FLOW:
        return [task]
    if task.get("platform") == STORY_PLATFORM_PIXVERSE:
        return {
            "platform": STORY_PLATFORM_PIXVERSE,
            "version": "1.0",
            "tasks": [task],
        }
    if task.get("platform") == STORY_PLATFORM_DOLA:
        return {
            "platform": STORY_PLATFORM_DOLA,
            "version": "1.0",
            "tasks": [task],
        }
    if task.get("platform") == STORY_PLATFORM_MUSE:
        return {
            "platform": STORY_PLATFORM_MUSE,
            "version": "1.0",
            "tasks": [task],
        }
    if task.get("platform") == STORY_PLATFORM_COLAB_H3:
        return {
            "platform": STORY_PLATFORM_COLAB_H3,
            "version": "1.0",
            "tasks": [task],
        }
    return {
        "platform": STORY_PLATFORM_RUNNINGHUB,
        "version": "1.0",
        "tasks": [task],
    }


def build_colab_h3_tasks_payload(
    projects: list[dict],
    *,
    only_incomplete: bool = True,
    defaults: dict | None = None,
) -> dict:
    """构造仅针对 Colab H3 算力引擎的故事分镜任务列表。"""
    return build_runninghub_tasks_payload(
        projects,
        only_incomplete=only_incomplete,
        defaults=defaults,
        platform_filter=STORY_PLATFORM_COLAB_H3,
    )


def build_pixverse_tasks_payload(
    projects: list[dict],
    *,
    only_incomplete: bool = True,
    defaults: dict | None = None,
) -> dict:
    """构造仅针对 PixVerse V6 参考模式 (4s/540P) 的故事分镜任务列表。"""
    return build_runninghub_tasks_payload(
        projects,
        only_incomplete=only_incomplete,
        defaults=defaults,
        platform_filter=STORY_PLATFORM_PIXVERSE,
    )


def build_dola_tasks_payload(
    projects: list[dict],
    *,
    only_incomplete: bool = True,
    defaults: dict | None = None,
) -> dict:
    """构造仅针对 Dola Seedance 2.0 (4~10s/资产图直出) 的故事分镜任务列表。"""
    return build_runninghub_tasks_payload(
        projects,
        only_incomplete=only_incomplete,
        defaults=defaults,
        platform_filter=STORY_PLATFORM_DOLA,
    )


def build_muse_tasks_payload(
    projects: list[dict],
    *,
    only_incomplete: bool = True,
    defaults: dict | None = None,
) -> dict:
    """构造仅针对 Muse 智能体插件托管 (10~30s/多图直出落盘) 的故事分镜任务列表。"""
    return build_runninghub_tasks_payload(
        projects,
        only_incomplete=only_incomplete,
        defaults=defaults,
        platform_filter=STORY_PLATFORM_MUSE,
    )


def build_runninghub_tasks_payload(
    projects: list[dict],
    *,
    only_incomplete: bool = True,
    defaults: dict | None = None,
    platform_filter: str = "",
) -> dict:
    """Builds the canonical JSON payload for RunningHub & Flow story hosted dispatch."""
    cfg = defaults or {}
    plat_want = normalize_story_platform(platform_filter) if str(platform_filter or "").strip() else ""
    tasks = []
    for proj in projects or []:
        for seg in proj.get("segments") or []:
            if only_incomplete and seg.get("completed"):
                continue
            t = _build_single_task_dict(proj, seg, cfg)
            if plat_want and t.get("platform") != plat_want:
                continue
            tasks.append(t)

    return {
        "platform": plat_want or "runninghub",
        "version": "1.0",
        "tasks": tasks,
    }


build_story_tasks_payload = build_runninghub_tasks_payload


def strip_ref_prefix(filename: str) -> str:
    """Strips leading `@imageN_` or `@图片N_` prefix to recover logical asset name."""
    raw = str(filename or "").strip()
    stripped = _REF_PREFIX_STRIP_RE.sub("", raw).strip()
    return stripped or raw


def _natural_name_key(text: str) -> tuple:
    parts = re.split(r"(\d+)", str(text or "").lower())
    out = []
    for p in parts:
        if p.isdigit():
            out.append((0, int(p)))
        else:
            out.append((1, p))
    return tuple(out)


def _file_fingerprint(path: Path) -> tuple[int, str]:
    try:
        st = path.stat()
        size = int(st.st_size)
        h = hashlib.sha1()
        with path.open("rb") as fh:
            h.update(fh.read(8192))
        return size, h.hexdigest()[:16]
    except OSError:
        return (-1, "")


def _collect_non_segment_asset_files(project_dir: Path, segment_dirs_resolved: set[Path]) -> list[Path]:
    """Collects image files under project root & non-segment subfolders up to depth 2."""
    found: list[Path] = []
    if not project_dir.is_dir():
        return found

    def _scan_dir(cur: Path, depth: int):
        try:
            children = sorted(cur.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return
        for ch in children:
            if ch.name.startswith("."):
                continue
            if ch.is_file():
                if ch.suffix.lower() in IMAGE_EXTS:
                    found.append(ch)
            elif ch.is_dir() and depth < 2:
                low = ch.name.lower()
                if low in HELPER_DIR_NAMES:
                    continue
                try:
                    resolved = ch.resolve()
                except OSError:
                    resolved = ch
                if resolved in segment_dirs_resolved:
                    continue
                _scan_dir(ch, depth + 1)

    _scan_dir(project_dir, 0)
    return found


def scan_project_assets(project_dir: Path | str, segments: list[dict] | None = None) -> list[dict]:
    """
    Scans all image assets across a story project (project root / asset folders + all segment images),
    deduplicating identical file copies while tracking every disk path and referencing segment.
    """
    proj_dir = Path(project_dir)
    if segments is None:
        segments = scan_story_project(proj_dir).get("segments") or []

    seg_dirs_resolved: set[Path] = set()
    raw_entries: list[dict] = []

    for seg in segments:
        sdir = seg.get("dir")
        if sdir:
            try:
                seg_dirs_resolved.add(Path(sdir).resolve())
            except OSError:
                pass
        seg_idx = int(seg.get("index", 0) or 0)
        seg_name = str(seg.get("name") or f"SEG{seg_idx:02d}")
        seg_label = f"#{seg_idx:02d} {seg_name}" if seg_idx > 0 else seg_name
        for im in (seg.get("images") or []):
            p = Path(im.get("path") or "")
            if not p.is_file():
                continue
            logical = strip_ref_prefix(p.name)
            size, digest = _file_fingerprint(p)
            raw_entries.append({
                "path": p.resolve(),
                "logical": logical,
                "fp": (size, digest),
                "is_master": False,
                "seg_idx": seg_idx,
                "seg_label": seg_label,
            })

    for p in _collect_non_segment_asset_files(proj_dir, seg_dirs_resolved):
        logical = strip_ref_prefix(p.name)
        size, digest = _file_fingerprint(p)
        raw_entries.append({
            "path": p.resolve(),
            "logical": logical,
            "fp": (size, digest),
            "is_master": True,
            "seg_idx": 0,
            "seg_label": "",
        })

    # Group identical copies by (logical_name.lower(), size, head_sha1)
    grouped: dict[tuple[str, int, str], dict] = {}
    logical_variants: dict[str, set[tuple[int, str]]] = {}
    for item in raw_entries:
        lkey = item["logical"].lower()
        fp = item["fp"]
        logical_variants.setdefault(lkey, set()).add(fp)
        gkey = (lkey, fp[0], fp[1])
        grp = grouped.get(gkey)
        if grp is None:
            grp = {
                "logical": item["logical"],
                "lkey": lkey,
                "fp": fp,
                "master_paths": [],
                "seg_paths": [],
                "all_paths": [],
                "seg_labels": set(),
                "seg_indices": set(),
            }
            grouped[gkey] = grp
        p_str = str(item["path"])
        if p_str not in grp["all_paths"]:
            grp["all_paths"].append(p_str)
        if item["is_master"]:
            if p_str not in grp["master_paths"]:
                grp["master_paths"].append(p_str)
        else:
            if p_str not in grp["seg_paths"]:
                grp["seg_paths"].append(p_str)
        if item["seg_label"]:
            grp["seg_labels"].add(item["seg_label"])
        if item["seg_idx"] > 0:
            grp["seg_indices"].add(item["seg_idx"])

    results: list[dict] = []
    for grp in grouped.values():
        has_conflict = len(logical_variants.get(grp["lkey"], ())) > 1
        primary = grp["master_paths"][0] if grp["master_paths"] else grp["seg_paths"][0]
        primary_p = Path(primary)
        try:
            rel_primary = primary_p.relative_to(proj_dir.resolve()).as_posix()
        except Exception:
            rel_primary = primary_p.name

        if has_conflict:
            if grp["seg_indices"]:
                first_idx = min(grp["seg_indices"])
                key = f"S{first_idx:02d}_{grp['logical']}"
            else:
                key = rel_primary
            display_name = f"{grp['logical']} ({rel_primary})"
        else:
            key = grp["logical"]
            display_name = grp["logical"]

        rel_paths = []
        for ap in grp["all_paths"]:
            try:
                rel_paths.append(Path(ap).relative_to(proj_dir.resolve()).as_posix())
            except Exception:
                rel_paths.append(Path(ap).name)

        seg_labels_sorted = sorted(grp["seg_labels"], key=_natural_name_key)
        seg_indices_sorted = sorted(grp["seg_indices"])

        has_master = bool(grp["master_paths"])
        has_seg = bool(grp["seg_paths"])
        if has_master and has_seg:
            source_kind = "项目资产+分镜引用"
        elif has_master:
            source_kind = "项目资产"
        else:
            source_kind = "分镜引用"

        results.append({
            "key": key,
            "name": grp["logical"],
            "display_name": display_name,
            "primary_path": primary,
            "paths": sorted(grp["all_paths"]),
            "rel_paths": sorted(rel_paths),
            "segments": seg_labels_sorted,
            "segment_indices": seg_indices_sorted,
            "is_master": has_master,
            "source_kind": source_kind,
        })

    results.sort(key=lambda r: (
        0 if r["is_master"] else 1,
        -len(r["segment_indices"]),
        _natural_name_key(r["display_name"]),
    ))
    return results


def _invalidate_story_project_cache(project_dir: Path) -> None:
    try:
        norm = os.path.normcase(str(Path(project_dir).resolve())) if Path(project_dir).exists() else os.path.normcase(str(project_dir))
    except OSError:
        norm = os.path.normcase(str(project_dir))
    for k in [k for k in list(_STORY_PROJECT_SCAN_CACHE.keys()) if k[0] == norm]:
        _STORY_PROJECT_SCAN_CACHE.pop(k, None)


def next_r_new_segment_name(project_dir: Path, title: str = "") -> str:
    """
    计算不冲突的新增插入片段名（`R-新增-1`、`R-新增-2`... 或带简述 `R-新增-1_开场补拍`），
    保证绝不与已有分镜目录、元数据记录或 `videos/*.mp4` 冲突。
    """
    pdir = Path(project_dir)
    used_nums: set[int] = set()
    used_names_low: set[str] = set()

    if pdir.is_dir():
        for d in pdir.iterdir():
            if not d.is_dir():
                continue
            used_names_low.add(d.name.lower())
            m = _R_NEW_NUM_RE.search(d.name)
            if m:
                used_nums.add(int(m.group(1)))
            elif d.name.lower() == "r-新增":
                used_nums.add(1)
        vdir = pdir / "videos"
        if vdir.is_dir():
            for f in vdir.iterdir():
                if f.is_file() and f.suffix.lower() == ".mp4":
                    used_names_low.add(f.stem.lower())
                    m = _R_NEW_NUM_RE.search(f.stem)
                    if m:
                        used_nums.add(int(m.group(1)))

    meta = load_project_meta(pdir)
    for nm in list((meta.get("segment_overrides") or {}).keys()) + list(meta.get("segment_order") or []):
        s = str(nm or "").strip()
        if not s:
            continue
        used_names_low.add(s.lower())
        m = _R_NEW_NUM_RE.search(s)
        if m:
            used_nums.add(int(m.group(1)))

    seq = (max(used_nums) + 1) if used_nums else 1
    clean_title = sanitize_filename_part(str(title or "").strip(), "")
    clean_title = re.sub(r"^R-新增(?:[-_]?\d+)?[-_\s]*", "", clean_title, flags=re.IGNORECASE).strip("_- ")
    if clean_title:
        clean_title = clean_title[:28].rstrip("_- ")

    while True:
        cand = f"R-新增-{seq}_{clean_title}" if clean_title else f"R-新增-{seq}"
        if cand.lower() not in used_names_low:
            return cand
        seq += 1


def insert_story_segment(
    project_dir: Path | str,
    *,
    anchor_seg_name: str = "",
    position: str = "after",
    title: str = "",
    prompt: str = "",
    duration: int | None = None,
    platform: str = "",
    input_source: str = "",
    ref_images: list[Path | str] | None = None,
) -> dict:
    """
    在故事项目指定位置（任意片段上方或下方，含第 1 段上方与任意两段之间）插入 `R-新增` 独立片段：
    1. **插入前自动冻结所有已有片段当前的 `clean_stem` 到 `meta['segment_overrides'][name]['video_stem']`**，
       保证插入后原有全部片段的文件夹名、视频文件名及绑定关系一个字符都不改变、绝对零串位；
    2. 新片段命名统一使用 `R-新增-N`（可选追加 `_简述`），不占用原有数字编号；
    3. 精确写入 `meta['segment_order']` 控制审核/播放/导出/合成顺序。
    """
    pdir = Path(project_dir)
    if not pdir.is_dir():
        return {"ok": False, "error": f"项目目录不存在: {pdir}"}

    pos = "before" if str(position or "").strip().lower() == "before" else "after"
    _invalidate_story_project_cache(pdir)
    current = scan_story_project(pdir)
    cur_segs = list(current.get("segments") or [])

    meta = load_project_meta(pdir)
    default_plat = normalize_story_platform(meta.get("default_platform"), STORY_PLATFORM_RUNNINGHUB)
    target_plat = normalize_story_platform(platform, default_plat) if str(platform or "").strip() else default_plat

    if target_plat == STORY_PLATFORM_PIXVERSE:
        eff_dur = PIXVERSE_DEFAULT_DURATION
    elif target_plat == STORY_PLATFORM_DOLA:
        eff_dur = clamp_duration(
            duration if duration is not None else DOLA_DEFAULT_DURATION,
            lo=DOLA_MIN_DURATION,
            hi=DOLA_MAX_DURATION,
            default=DOLA_DEFAULT_DURATION,
        )
    elif target_plat == STORY_PLATFORM_MUSE:
        eff_dur = clamp_duration(
            duration if duration is not None else MUSE_DEFAULT_DURATION,
            lo=MUSE_MIN_DURATION,
            hi=MUSE_MAX_DURATION,
            default=MUSE_DEFAULT_DURATION,
        )
    elif target_plat == STORY_PLATFORM_FLOW:
        eff_dur = clamp_duration(
            duration if duration is not None else 10,
            lo=3,
            hi=FLOW_OMNI_1_2_MAX_DURATION,
            default=10,
        )
    else:
        eff_dur = clamp_duration(duration if duration is not None else 10, lo=4, hi=15, default=10)

    eff_input = str(input_source or "").strip().lower()
    if eff_input not in ("assets", "keyframes"):
        if target_plat == STORY_PLATFORM_DOLA:
            eff_input = str(meta.get("dola_input_source") or DOLA_DEFAULT_INPUT_SOURCE).strip().lower()
        elif target_plat == STORY_PLATFORM_MUSE:
            eff_input = str(meta.get("muse_input_source") or MUSE_DEFAULT_INPUT_SOURCE).strip().lower()
        else:
            eff_input = "keyframes"
    if eff_input not in ("assets", "keyframes"):
        eff_input = "keyframes"

    # 1) Freeze EVERY existing segment's current video_stem BEFORE inserting the new segment!
    overrides = meta.setdefault("segment_overrides", {})
    if not isinstance(overrides, dict):
        overrides = {}
        meta["segment_overrides"] = overrides
    frozen_count = 0
    existing_order: list[str] = []
    for s in cur_segs:
        sname = str(s.get("name") or "").strip()
        if not sname:
            continue
        existing_order.append(sname)
        entry = overrides.setdefault(sname, {})
        if not isinstance(entry, dict):
            entry = {}
            overrides[sname] = entry
        if not str(entry.get("video_stem") or "").strip():
            entry["video_stem"] = str(s.get("clean_stem") or build_clean_video_stem(sname, int(s.get("index") or 1)))
            frozen_count += 1

    # 2) Compute non-conflicting R-新增 name & create segment folder
    new_name = next_r_new_segment_name(pdir, title=title)
    seg_dir = pdir / new_name
    seg_dir.mkdir(parents=True, exist_ok=True)
    prompt_file = seg_dir / f"{new_name}_{eff_dur}s.txt"
    clean_prompt = str(prompt or "").strip()
    if not clean_prompt:
        clean_prompt = f"【{new_name} · 待补充提示词】\n"
    prompt_file.write_text(clean_prompt + ("\n" if not clean_prompt.endswith("\n") else ""), encoding="utf-8")

    # 3) Copy optional reference images
    copied_images: list[dict] = []
    valid_refs = [Path(rp) for rp in (ref_images or []) if rp and Path(rp).is_file()]
    if valid_refs:
        copied_images = add_segment_ref_images(seg_dir, valid_refs)

    # 4) Insert strictly into segment_order without touching any other segment's folder name or video_stem
    anchor = str(anchor_seg_name or "").strip()
    if anchor and anchor in existing_order:
        a_idx = existing_order.index(anchor)
        insert_idx = a_idx if pos == "before" else (a_idx + 1)
    elif pos == "before":
        insert_idx = 0
    else:
        insert_idx = len(existing_order)
    new_order = list(existing_order)
    new_order.insert(insert_idx, new_name)

    meta["segment_order"] = new_order
    overrides[new_name] = {
        "platform": target_plat,
        "input_source": eff_input,
        "duration": eff_dur,
        "video_stem": new_name,
        "is_inserted": True,
        "insert_anchor": anchor,
        "insert_position": pos,
        "inserted_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    save_project_meta(pdir, meta)
    _invalidate_story_project_cache(pdir)

    return {
        "ok": True,
        "project_dir": str(pdir.resolve()),
        "seg_name": new_name,
        "video_filename": f"{new_name}.mp4",
        "seg_dir": str(seg_dir.resolve()),
        "prompt_file": str(prompt_file.resolve()),
        "insert_index": insert_idx,
        "segment_order": new_order,
        "frozen_count": frozen_count,
        "copied_images": len(copied_images),
    }
