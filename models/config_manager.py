# -*- coding: utf-8 -*-
import base64
import ctypes
import ctypes.wintypes as _wt
import json
import sys
from pathlib import Path

_DPAPI_KEY_PREFIX = "dpapi:v1:"


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", _wt.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_byte)),
    ]


def _dpapi_protect_str(plaintext: str) -> str:
    """Encrypts a UTF-8 secret with Windows DPAPI (current-user scope).
    Returns prefixed ciphertext on Windows, or plaintext fallback on non-Windows / error."""
    raw_text = str(plaintext or "")
    if not raw_text or raw_text.startswith(_DPAPI_KEY_PREFIX):
        return raw_text
    if sys.platform != "win32":
        return raw_text
    try:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(_DATA_BLOB),
            _wt.LPCWSTR,
            ctypes.POINTER(_DATA_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            _wt.DWORD,
            ctypes.POINTER(_DATA_BLOB),
        ]
        crypt32.CryptProtectData.restype = _wt.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p

        raw_bytes = raw_text.encode("utf-8")
        buf = (ctypes.c_byte * len(raw_bytes)).from_buffer_copy(raw_bytes)
        blob_in = _DATA_BLOB(len(raw_bytes), buf)
        blob_out = _DATA_BLOB()
        CRYPTPROTECT_UI_FORBIDDEN = 0x01
        if not crypt32.CryptProtectData(
            ctypes.byref(blob_in),
            "FlowCue API Key",
            None,
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(blob_out),
        ):
            return raw_text
        try:
            enc_bytes = ctypes.string_at(blob_out.pbData, blob_out.cbData)
            return _DPAPI_KEY_PREFIX + base64.b64encode(enc_bytes).decode("ascii")
        finally:
            if blob_out.pbData:
                kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))
    except Exception:
        return raw_text


def _dpapi_unprotect_str(stored: str) -> str | None:
    """Decrypts a `dpapi:v1:` secret via Windows DPAPI, or passes legacy plaintext through unchanged."""
    val = str(stored or "").strip()
    if not val:
        return ""
    if not val.startswith(_DPAPI_KEY_PREFIX):
        return val
    if sys.platform != "win32":
        return None
    try:
        enc_bytes = base64.b64decode(val[len(_DPAPI_KEY_PREFIX):], validate=True)
        if not enc_bytes:
            return None
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        crypt32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(_DATA_BLOB),
            ctypes.POINTER(_wt.LPWSTR),
            ctypes.POINTER(_DATA_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            _wt.DWORD,
            ctypes.POINTER(_DATA_BLOB),
        ]
        crypt32.CryptUnprotectData.restype = _wt.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p

        buf = (ctypes.c_byte * len(enc_bytes)).from_buffer_copy(enc_bytes)
        blob_in = _DATA_BLOB(len(enc_bytes), buf)
        blob_out = _DATA_BLOB()
        CRYPTPROTECT_UI_FORBIDDEN = 0x01
        if not crypt32.CryptUnprotectData(
            ctypes.byref(blob_in),
            None,
            None,
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(blob_out),
        ):
            return None
        try:
            dec_bytes = ctypes.string_at(blob_out.pbData, blob_out.cbData)
            return dec_bytes.decode("utf-8")
        finally:
            if blob_out.pbData:
                kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))
    except Exception:
        return None

class ConfigManager:
    """Manages application-wide settings in .app_config.json."""
    
    CONFIG_FILE_NAME = ".app_config.json"
    
    DEFAULT_MAX_BATCH_POINTS = 50
    DEFAULT_MAX_SUBTASKS_PER_BATCH = 10  # Default max subtasks per batch/account in hosted mode (0 means unlimited)
    DEFAULT_MIN_SEGMENT_CHARS = 45  # Default 45 chars (0 means disabled)
    DEFAULT_PREFER_6_7S_SEGMENTS = False
    DEFAULT_RESEGMENT_MIN_SEC = 8
    DEFAULT_RESEGMENT_MAX_SEC = 10
    DEFAULT_EDGE_EXTRA_DURATION = 1  # Default extra seconds for first & last segments (capped at max 10s)

    # Smooth per-second (3~10s) char-count -> duration rules for Omni 1.2 Flash
    OMNI_1_2_CHAR_DURATION_RULES = [
        {"max_chars": 30, "duration": 3},
        {"max_chars": 45, "duration": 4},
        {"max_chars": 65, "duration": 5},
        {"max_chars": 90, "duration": 6},
        {"max_chars": 110, "duration": 7},
        {"max_chars": 130, "duration": 8},
        {"max_chars": 150, "duration": 9},
        {"max_chars": 170, "duration": 10},
    ]
    # Fixed 8s char-count -> duration rules for Non-Ultra Veo 3.1 - Lite (cannot select 4s/6s; fixed 8s / 10 pts)
    VEO_3_1_LITE_FIXED_CHAR_DURATION_RULES = [
        {"max_chars": 130, "duration": 8},
    ]
    # Discrete 4s / 6s / 8s char-count -> duration rules for Ultra Veo 3.1 - Lite (5 pts) & Lower Priority (0 pts)
    VEO_3_1_LITE_ULTRA_CHAR_DURATION_RULES = [
        {"max_chars": 45, "duration": 4},
        {"max_chars": 90, "duration": 6},
        {"max_chars": 130, "duration": 8},
    ]
    VEO_3_1_LITE_CHAR_DURATION_RULES = [dict(r) for r in VEO_3_1_LITE_FIXED_CHAR_DURATION_RULES]
    LEGACY_CHAR_DURATION_RULES = [
        {"max_chars": 40, "duration": 4},
        {"max_chars": 90, "duration": 6},
        {"max_chars": 130, "duration": 8},
        {"max_chars": 170, "duration": 10},
    ]
    DEFAULT_CHAR_DURATION_RULES = [dict(r) for r in OMNI_1_2_CHAR_DURATION_RULES]

    # Model-specific duration -> points cost tables:
    # - Omni 1.2: 3~10s 3pts/s, 11~15s +6pts/s
    # - Non-Ultra Veo 3.1 - Lite: fixed 8s, 10 pts (5 tasks per 50-pt account)
    # - Ultra Veo 3.1 - Lite: 4/6/8s, flat 5 pts (10 tasks per 50-pt account)
    # - Ultra Free Veo 3.1 - Lite [Lower Priority]: 4/6/8s, 0 pts
    OMNI_1_2_FREE_ACCOUNT_POINTS = 50
    OMNI_1_2_FREE_MAX_DURATION = 13
    OMNI_1_2_MAX_DURATION = 15

    OMNI_1_2_DURATION_POINTS_RULES = [
        {"duration": 3, "points": 9},
        {"duration": 4, "points": 12},
        {"duration": 5, "points": 15},
        {"duration": 6, "points": 18},
        {"duration": 7, "points": 21},
        {"duration": 8, "points": 24},
        {"duration": 9, "points": 27},
        {"duration": 10, "points": 30},
        {"duration": 11, "points": 36},
        {"duration": 12, "points": 42},
        {"duration": 13, "points": 48},
        {"duration": 14, "points": 54},
        {"duration": 15, "points": 60},
    ]
    # Omni 1.2 360P duration -> points cost table:
    # 3~10s 1pt/s (3..10 pts), 11~15s +2pts/s (12/14/16/18/20 pts)
    OMNI_1_2_DURATION_POINTS_RULES_360P = [
        {"duration": 3, "points": 3},
        {"duration": 4, "points": 4},
        {"duration": 5, "points": 5},
        {"duration": 6, "points": 6},
        {"duration": 7, "points": 7},
        {"duration": 8, "points": 8},
        {"duration": 9, "points": 9},
        {"duration": 10, "points": 10},
        {"duration": 11, "points": 12},
        {"duration": 12, "points": 14},
        {"duration": 13, "points": 16},
        {"duration": 14, "points": 18},
        {"duration": 15, "points": 20},
    ]
    VEO_3_1_LITE_FIXED_DURATION_POINTS_RULES = [
        {"duration": 8, "points": 10},
    ]
    VEO_3_1_LITE_ULTRA_DURATION_POINTS_RULES = [
        {"duration": 4, "points": 5},
        {"duration": 6, "points": 5},
        {"duration": 8, "points": 5},
    ]
    VEO_3_1_LITE_DURATION_POINTS_RULES = [dict(r) for r in VEO_3_1_LITE_FIXED_DURATION_POINTS_RULES]
    VEO_3_1_LITE_LOW_PRIORITY_DURATION_POINTS_RULES = [
        {"duration": 4, "points": 0},
        {"duration": 6, "points": 0},
        {"duration": 8, "points": 0},
    ]
    OMNI_1_1_DURATION_POINTS_RULES = [
        {"duration": 4, "points": 7},
        {"duration": 6, "points": 10},
        {"duration": 8, "points": 12},
        {"duration": 10, "points": 15},
    ]
    DEFAULT_DURATION_POINTS_RULES = [dict(r) for r in OMNI_1_2_DURATION_POINTS_RULES]
    DEFAULT_DURATION_POINTS_RULES_360P = [dict(r) for r in OMNI_1_2_DURATION_POINTS_RULES_360P]
    
    DEFAULT_FORCED_SPLIT_MARKER = "///"
    
    # Speech extraction defaults
    DEFAULT_SPEECH_LANGUAGE = "es"  # Default: Spanish
    SUPPORTED_LANGUAGES = [
        ("es", "西班牙语 (Spanish)"),
        ("en", "英语 (English)"),
        ("zh", "中文 (Chinese)"),
        ("pt", "葡萄牙语 (Portuguese)"),
        ("fr", "法语 (French)"),
        ("de", "德语 (German)"),
        ("it", "意大利语 (Italian)"),
        ("ro", "罗马尼亚语 (Romanian)"),
        ("el", "希腊语 (Greek)"),
        ("uk", "乌克兰语 (Ukrainian)"),
        ("ru", "俄语 (Russian)"),
        ("sk", "斯洛伐克语 (Slovak)"),
        ("ja", "日语 (Japanese)"),
        ("ko", "韩语 (Korean)"),
        ("ar", "阿拉伯语 (Arabic)"),
        ("ne", "尼泊尔语 (Nepali)"),
    ]

    # Auto breath-trimming default padding (前留白 / 后留白, seconds)
    DEFAULT_BREATH_PAD_BEFORE = 0.10
    DEFAULT_BREATH_PAD_AFTER = 0.15

    # Speech-verify concurrency defaults
    # Each Gladia API key supports at most 3 concurrent requests → max total = num_keys * 3
    SPEECH_MAX_CONCURRENT_PER_KEY = 3
    DEFAULT_VERIFY_PARALLEL_TASKS = 4      # 任务并行数 (1..4)
    DEFAULT_VERIFY_PARALLEL_SEGMENTS = 10  # 分段并行数 (1..40)
    MAX_VERIFY_PARALLEL_TASKS = 4
    MAX_VERIFY_PARALLEL_SEGMENTS = 40

    # Batch splice concurrency defaults
    DEFAULT_SPLICE_PARALLEL_TASKS = 4      # 并行线程数 (1..4)
    MAX_SPLICE_PARALLEL_TASKS = 4
    
    # Video generation default rules
    DEFAULT_TASK_INTERVAL = 5
    DEFAULT_USE_FIXED_WAIT_INTERVAL = False
    DEFAULT_FIXED_WAIT_INTERVAL = 20
    DEFAULT_GENERATION_MODE = "VIDEO_FRAMES"
    DEFAULT_ASPECT_RATIO = "9:16"
    DEFAULT_BATCH_ASPECT_RATIO = "9:16"
    DEFAULT_VIDEO_MODEL = "omni_1_2_flash"
    DEFAULT_VIDEO_RESOLUTION = "720p"
    DEFAULT_HEAD_720P_COUNT = 3
    FREE_ULTRA_VIDEO_MODEL = "veo_3_1_lite_low_priority"
    DEFAULT_BATCH_GENERATE_DIR = ""
    DEFAULT_BATCH_BROWSER_DOWNLOAD_DIR = ""
    DEFAULT_THEME_MODE = "light"

    # RunningHub International Story Video defaults
    DEFAULT_STORY_ROOT_DIR = ""
    DEFAULT_RH_MODEL = "Minimax H3-RH Enhanced"
    DEFAULT_RH_MODE = "多模态参考"
    DEFAULT_RH_ASPECT_RATIO = "9:16 (Portrait Widescreen)"
    DEFAULT_RH_RESOLUTION = "1080p"
    DEFAULT_RH_CRUISE_DWELL = 1.5
    DEFAULT_RH_CRUISE_INTERVAL = 5.0
    DEFAULT_RH_AUTO_CRUISE = True
    DEFAULT_RH_HOSTED_ORIENTATION = "horizontal"
    DEFAULT_STORY_FLOW_MODEL = "omni_1_2_flash"
    DEFAULT_STORY_FLOW_ASPECT_RATIO = "9:16"
    DEFAULT_STORY_FLOW_RESOLUTION = "720p"
    DEFAULT_STORY_RH_BROWSER_GROUP = "__ALL__"
    DEFAULT_STORY_FLOW_BROWSER_GROUP = "__ALL__"
    DEFAULT_STORY_PIXVERSE_BROWSER_GROUP = "__ALL__"
    DEFAULT_STORY_DOLA_BROWSER_GROUP = "__ALL__"
    DEFAULT_STORY_MUSE_BROWSER_GROUP = "Muse分组"
    DEFAULT_STORY_WAVE_SIZE = 10
    DEFAULT_STORY_FLOW_WAVE_SIZE = 3
    DEFAULT_STORY_PIXVERSE_WAVE_SIZE = 6
    DEFAULT_STORY_DOLA_WAVE_SIZE = 4
    DEFAULT_STORY_MUSE_WAVE_SIZE = 3
    DEFAULT_DOLA_COOLDOWN_DAYS = 7
    DEFAULT_MUSE_COOLDOWN_HOURS = 24
    DEFAULT_HOSTED_ENGINE = "flow"
    DEFAULT_DOLA_KEYFRAME_POLICY = "full_keyframes"  # "full_keyframes" (方案A: 全量出关键帧兜底) | "selective_keyframes" (方案B: 跳过Dola段关键帧省图)
    DEFAULT_STORY_MIXED_RES_720P = True
    DEFAULT_STORY_FLOW_MAX_POINTS = 50  # 默认每号每轮最多消耗 50 积分（先用完普通免费号，避免把 Pro 高积分号一次榨干；0=不限）
    DEFAULT_STORY_FLOW_ALLOW_PRO_FALLBACK = True  # 普通免费号首轮用尽后，如仍有任务是否允许剩余高积分(Pro)号按单轮上限继续补刀
    DEFAULT_STORY_ADOPT_ROOT_DIR = ""  # 固定视频归位根目录（目录下按各任务名称分文件夹存放视频）
    DEFAULT_STORY_EXPORT_ROOT_DIR = ""  # 成品视频汇总上传根目录（按 YYYY-MM-DD 日期夹自动移动归位）
    DEFAULT_STORY_WAVE_TIMEOUT = 60
    DEFAULT_STORY_WAVE_AUTO_CLOSE = True
    DEFAULT_STORY_WAVE_ALL_PROJECTS = True
    DEFAULT_STORY_STEP6_STRATEGY = {
        "mode": "muse_primary",
        "h3_backend": "colab_h3",
        "colab_h3_mode": "R2VA_MULTI_REF",
        "colab_max_duration": 10,
        "dola_fallback_engine": "pixverse",
        "dola_input_source": "assets",
        "dola_keyframe_policy": "full_keyframes",
        "force_child_h3": True,
        "free_account_50pt_guard": True,
    }
    DEFAULT_MUSE_SHEET_URL = ""
    DEFAULT_MUSE_SHEET_TAB = "故事视频"
    DEFAULT_MUSE_DRIVE_ROOT_URL = ""
    DEFAULT_MUSE_DEFAULT_MODEL = ""
    DEFAULT_MUSE_SHEET_AUTO_POLL = False
    DEFAULT_MUSE_SHEET_POLL_MINUTES = 5
    DEFAULT_MUSE_EXEC_MODE = "direct"  # "direct" | "fast_async" | "sheet_patrol"
    DEFAULT_MUSE_FAST_SHEET_TAB = "Muse快派"
    DEFAULT_MUSE_CLOUD_PROVIDER = "cloudflare_r2"  # "cloudflare_r2" | "google_drive"
    DEFAULT_MUSE_R2_WORKER_URL = "https://flowcue-muse-relay.dedeyu.workers.dev"
    DEFAULT_MUSE_R2_SIGNING_KEY = ""
    DEFAULT_MUSE_DRIVE_OUTPUT_URL = ""
    DEFAULT_MUSE_FAST_OBSERVE_SEC = 20
    DEFAULT_MUSE_FAST_SEND_NUDGE = True
    DEFAULT_MUSE_FAST_NUDGE_TEXT = (
        "请不要偷懒，尽快完成刚才派发的视频生成任务，生成完毕后立即按要求上传到云端并把视频链接与状态准确填入表格指定行。"
        "中间出现任何常规步骤都不需要向我请示或等待确认，请一口气全部完成直到填表结束。"
    )
    DEFAULT_MUSE_FAST_TIMEOUT_MIN = 30
    DEFAULT_ATLAS_ROOT_DIR = ""
    DEFAULT_GPT_IMPORT_AUTO_START_AI = True
    DEFAULT_GPT_IMPORT_ATLAS_MODE = "ai_auto"
    DEFAULT_GPT_IMPORT_ATLAS_MAX_CARDS = 3
    DEFAULT_BGM_LIBRARY_DIR = ""
    DEFAULT_BGM_BROWSER_GROUP = "Flow Pro分组"
    DEFAULT_BGM_MAX_CONCURRENCY = 3
    DEFAULT_BGM_LAUNCH_WARMUP_SEC = 15
    DEFAULT_BGM_MAX_RETRIES = 2
    DEFAULT_BGM_MAX_TASKS_PER_BROWSER = 0
    DEFAULT_BGM_AUTO_CLOSE_WINDOW = True
    DEFAULT_BGM_ACTIVATE_ON_DISPATCH = True
    DEFAULT_BGM_AUTO_CRUISE = True
    DEFAULT_BGM_CRUISE_DWELL_SEC = 1.5
    DEFAULT_BGM_CRUISE_INTERVAL_MIN = 2.0
    DEFAULT_BGM_CONNECT_TIMEOUT_SEC = 60
    DEFAULT_BGM_LAYOUT_ORIENTATION = "horizontal"
    DEFAULT_REELS_TITLE_CARDS_DIR = ""
    DEFAULT_REELS_PHONE_CARDS_DIR = ""
    DEFAULT_DUET_VIRAL_LIBRARY_DIR = ""
    DEFAULT_DUET_WORKSPACE_DIR = ""
    DEFAULT_DUET_PERSON_MODEL = "omni_1_2_flash"
    DEFAULT_DUET_PERSON_RESOLUTION = "720p"
    DEFAULT_DUET_PERSON_DURATION = 8
    DEFAULT_DUET_PERSON_ASPECT = "9:16"
    DEFAULT_DUET_LOOP_MODE = "pingpong"  # "pingpong" | "direct" | "crossfade"
    DEFAULT_DUET_SHORT_PHONE_RULE = "adaptive_55"  # "adaptive_55" | "last_8s" | "hide"
    DEFAULT_DUET_FLOW_BROWSER_GROUP = "__ALL__"
    DEFAULT_GDRIVE_COOKIES_FILE = ""
    DEFAULT_BROWSER_DOCK_ENABLED = True
    DEFAULT_BROWSER_DOCK_MODE = "right_4"
    DEFAULT_BROWSER_DOCK_ZOOM_PCT = 50

    DEFAULT_UI_SCALE = 1.0
    SUPPORTED_UI_SCALES = [
        (0.75, "75%（超紧凑 · 适合 1K / 1366 小屏）"),
        (0.85, "85%（紧凑 · 适合 1080p 屏幕）"),
        (0.90, "90%（略紧凑）"),
        (1.00, "100%（标准 · 默认）"),
        (1.10, "110%（稍大）"),
        (1.25, "125%（大号 · 适合 2K / 4K 屏幕）"),
        (1.50, "150%（超大号 · 4K 远观）"),
    ]

    SUPPORTED_THEME_MODES = [
        ("light", "☀️ 亮色模式 (Light)"),
        ("dark", "🌙 暗色模式 (Dark)"),
    ]
    
    SUPPORTED_GENERATION_MODES = [
        ("VIDEO_FRAMES", "帧模式 (First Frame / 影格)"),
        ("VIDEO_REFERENCES", "素材模式 (Ingredients / 素材)"),
    ]
    
    SUPPORTED_ASPECT_RATIOS = [
        ("9:16", "9:16 (竖屏)"),
        ("16:9", "16:9 (横屏)"),
    ]

    SUPPORTED_VIDEO_RESOLUTIONS = [
        ("720p", "720p (高清 · 默认)"),
        ("360p", "360p (极速省流)"),
    ]

    SUPPORTED_VIDEO_RESOLUTION_POLICIES = [
        ("720p", "全部 720p（高清 · 默认）"),
        ("360p", "全部 360p（极速省流）"),
        ("head_720p", "前 N 个片段 720p，其余 360p"),
    ]
    
    SUPPORTED_VIDEO_MODELS = [
        ("omni_1_2_flash", "Omni 1.2 Flash (默认 · 3~15秒 / ≤10图 / 免费号50分上限13秒)"),
        ("veo_3_1_lite", "Veo 3.1 - Lite (普通号 · 固定8秒 · 10积分 · 50分可配5任务)"),
        ("veo_3_1_lite_ultra", "Veo 3.1 - Lite (Ultra号 · 4/6/8秒 · 5积分 · 50分可配10任务)"),
        ("veo_3_1_lite_low_priority", "Veo 3.1 - Lite [Lower Priority] (Ultra免费 · 4/6/8秒 · 0积分)"),
    ]

    # Built-in Google Flow Ingredients voice catalog (matches Flow's 语音 tab)
    DEFAULT_FLOW_VOICES = [
        ("Achernar", "Female, soft, high pitch"),
        ("Achird", "Male, friendly, mid pitch"),
        ("Algenib", "Male, gravelly, low pitch"),
        ("Algieba", "Male, easy-going, mid-low pitch"),
        ("Alnilam", "Male, firm, mid-low pitch"),
        ("Aoede", "Female, breezy, mid pitch"),
        ("Autonoe", "Female, bright, mid pitch"),
        ("Callirrhoe", "Female, easy-going, mid pitch"),
        ("Charon", "Male, informative, lower pitch"),
        ("Despina", "Female, smooth, mid pitch"),
        ("Enceladus", "Male, breathy, lower pitch"),
        ("Erinome", "Female, clear, mid pitch"),
        ("Fenrir", "Male, excitable, younger pitch"),
        ("Gacrux", "Female, mature, mid pitch"),
        ("Iapetus", "Male, clear, mid-low pitch"),
    ]
    
    # New Import column mapping defaults & supported types
    LEGACY_DEFAULT_IMPORT_COLUMNS = [
        "name",      # 第 1 列：名字
        "empty",     # 第 2 列：空列
        "empty",     # 第 3 列：空列
        "chinese",   # 第 4 列：中文文案
        "original",  # 第 5 列：原文文案
        "link",      # 第 6 列：链接
        "name",      # 第 7 列：名字（补充）
    ]
    DEFAULT_IMPORT_COLUMNS = [
        "name",       # 第 1 列：名字
        "empty",      # 第 2 列：空列
        "empty",      # 第 3 列：空列
        "chinese",    # 第 4 列：中文文案
        "original",   # 第 5 列：原文文案
        "link",       # 第 6 列：链接
        "name",       # 第 7 列：名字（补充）
        "srt_lines",  # 第 8 列：断行文本（可选，用于最终拼接生成 SRT 字幕）
    ]
    
    SUPPORTED_IMPORT_COLUMN_TYPES = [
        ("name", "🏷️ 名字 (任务名称)"),
        ("chinese", "🇨🇳 中文 (中文文案)"),
        ("original", "📝 原文 (外语文案)"),
        ("link", "🔗 链接 (云盘链接 / 本地路径)"),
        ("srt_lines", "✂️ 断行文本 (SRT字幕断行文案)"),
        ("title_brief", "🎨 标题与备注 (Reels标题文案+设计备注)"),
        ("phone_card", "📞 电话卡片 (本地电话卡片名称)"),
        ("empty", "⬜ 空列 (忽略不读取)"),
    ]
    
    REQUIRED_IMPORT_COLUMN_TYPES = [
        ("name", "名字"),
        ("chinese", "中文"),
        ("original", "原文"),
        ("link", "链接"),
    ]

    # GPT 生图表格导入：默认 7 列（序号/编号、管理员、参考链接、中文文案、外语文案、老板备注、关键帧链接），可自定义列数与顺序
    DEFAULT_GPT_IMPORT_COLUMNS = [
        "task_code",         # 第 1 列：序号 / 编号
        "manager",           # 第 2 列：管理员
        "ref_url",           # 第 3 列：参考链接
        "chinese_script",    # 第 4 列：中文文案（可忽略）
        "foreign_script",    # 第 5 列：外语文案（结尾口播原文，必须一字不差使用）
        "boss_note",         # 第 6 列：老板备注
        "keyframe_ref_url",  # 第 7 列：关键帧链接（用户截取的参考图/云盘链接）
    ]

    SUPPORTED_GPT_IMPORT_COLUMN_TYPES = [
        ("task_code", "🔢 序号/编号"),
        ("manager", "👤 管理员"),
        ("ref_url", "🔗 参考链接"),
        ("chinese_script", "🇨🇳 中文文案 (可忽略)"),
        ("foreign_script", "🌍 外语文案 (结尾口播)"),
        ("boss_note", "📝 老板备注"),
        ("keyframe_ref_url", "🖼️ 关键帧链接"),
        ("empty", "⬜ 空列 (忽略不读取)"),
    ]
    
    def __init__(self, workspace_dir):
        self.workspace_dir = Path(workspace_dir)
        self.config_path = self.workspace_dir / self.CONFIG_FILE_NAME
        
        self.base_path = ""
        self.max_batch_points = self.DEFAULT_MAX_BATCH_POINTS
        self.max_subtasks_per_batch = self.DEFAULT_MAX_SUBTASKS_PER_BATCH
        self.min_segment_chars = self.DEFAULT_MIN_SEGMENT_CHARS
        self.prefer_6_7s_segments = self.DEFAULT_PREFER_6_7S_SEGMENTS
        self.resegment_min_sec = self.DEFAULT_RESEGMENT_MIN_SEC
        self.resegment_max_sec = self.DEFAULT_RESEGMENT_MAX_SEC
        self.edge_extra_duration = self.DEFAULT_EDGE_EXTRA_DURATION
        self.forced_split_marker = self.DEFAULT_FORCED_SPLIT_MARKER
        self.char_duration_rules = [dict(r) for r in self.DEFAULT_CHAR_DURATION_RULES]
        self.duration_points_rules = [dict(r) for r in self.DEFAULT_DURATION_POINTS_RULES]
        self.duration_points_rules_360p = [dict(r) for r in self.DEFAULT_DURATION_POINTS_RULES_360P]
        self.model_char_duration_rules = {}
        self.model_duration_points_rules = {}
        self.omni_rules_v2_15_synced = True
        self.omni_rules_v2_17_synced = True
        self.custom_flow_voices = []
        
        # Speech extraction settings
        self.gladia_api_keys = []      # List of Gladia API keys for round-robin
        self.elevenlabs_api_keys = []   # List of ElevenLabs API keys for round-robin
        self.speech_language = self.DEFAULT_SPEECH_LANGUAGE
        self._gladia_key_index = 0     # Current rotation index
        self._elevenlabs_key_index = 0 # Current rotation index

        # Auto breath-trimming default padding (前留白 / 后留白)
        self.breath_pad_before = self.DEFAULT_BREATH_PAD_BEFORE
        self.breath_pad_after = self.DEFAULT_BREATH_PAD_AFTER

        # Speech-verify / batch-splice concurrency settings
        self.verify_parallel_tasks = self.DEFAULT_VERIFY_PARALLEL_TASKS
        self.verify_parallel_segments = self.DEFAULT_VERIFY_PARALLEL_SEGMENTS
        self.splice_parallel_tasks = self.DEFAULT_SPLICE_PARALLEL_TASKS
        
        # Plugin server settings
        self.enable_plugin_server = True
        self.plugin_server_port = 18188
        
        # End frame settings
        self.DEFAULT_ENABLE_END_FRAME = False
        self.enable_end_frame = self.DEFAULT_ENABLE_END_FRAME
        
        # Video generation default rules
        self.task_interval = self.DEFAULT_TASK_INTERVAL
        self.use_fixed_wait_interval = self.DEFAULT_USE_FIXED_WAIT_INTERVAL
        self.fixed_wait_interval = self.DEFAULT_FIXED_WAIT_INTERVAL
        self.default_generation_mode = self.DEFAULT_GENERATION_MODE
        self.default_aspect_ratio = self.DEFAULT_ASPECT_RATIO
        self.batch_default_aspect_ratio = self.DEFAULT_BATCH_ASPECT_RATIO
        self.default_video_model = self.DEFAULT_VIDEO_MODEL
        self.default_video_resolution = self.DEFAULT_VIDEO_RESOLUTION
        self.default_head_720p_count = self.DEFAULT_HEAD_720P_COUNT
        self.batch_generate_dir = self.DEFAULT_BATCH_GENERATE_DIR
        self.batch_browser_download_dir = self.DEFAULT_BATCH_BROWSER_DOWNLOAD_DIR
        
        # Import columns mapping
        self.import_columns = list(self.DEFAULT_IMPORT_COLUMNS)
        self.gpt_import_columns = list(self.DEFAULT_GPT_IMPORT_COLUMNS)

        # UI Theme mode ("light" or "dark")
        self.theme_mode = self.DEFAULT_THEME_MODE

        # Remembered local unpacked browser extension directory for auto-sync
        self.custom_extension_dir = ""

        # RunningHub International Story Video defaults
        self.story_root_dir = self.DEFAULT_STORY_ROOT_DIR
        self.rh_model = self.DEFAULT_RH_MODEL
        self.rh_mode = self.DEFAULT_RH_MODE
        self.rh_aspect_ratio = self.DEFAULT_RH_ASPECT_RATIO
        self.rh_resolution = self.DEFAULT_RH_RESOLUTION
        self.rh_res_default_1080p_migrated = True
        self.rh_cruise_dwell = self.DEFAULT_RH_CRUISE_DWELL
        self.rh_cruise_interval = self.DEFAULT_RH_CRUISE_INTERVAL
        self.rh_auto_cruise = self.DEFAULT_RH_AUTO_CRUISE
        self.rh_hosted_orientation = self.DEFAULT_RH_HOSTED_ORIENTATION
        self.story_flow_model = self.DEFAULT_STORY_FLOW_MODEL
        self.story_flow_aspect_ratio = self.DEFAULT_STORY_FLOW_ASPECT_RATIO
        self.story_flow_resolution = self.DEFAULT_STORY_FLOW_RESOLUTION
        self.story_rh_browser_group = self.DEFAULT_STORY_RH_BROWSER_GROUP
        self.story_flow_browser_group = self.DEFAULT_STORY_FLOW_BROWSER_GROUP
        self.story_pixverse_browser_group = self.DEFAULT_STORY_PIXVERSE_BROWSER_GROUP
        self.story_dola_browser_group = self.DEFAULT_STORY_DOLA_BROWSER_GROUP
        self.story_muse_browser_group = self.DEFAULT_STORY_MUSE_BROWSER_GROUP
        self.story_wave_size = self.DEFAULT_STORY_WAVE_SIZE
        self.story_flow_wave_size = self.DEFAULT_STORY_FLOW_WAVE_SIZE
        self.story_pixverse_wave_size = self.DEFAULT_STORY_PIXVERSE_WAVE_SIZE
        self.story_dola_wave_size = self.DEFAULT_STORY_DOLA_WAVE_SIZE
        self.story_muse_wave_size = self.DEFAULT_STORY_MUSE_WAVE_SIZE
        self.dola_cooldown_days = self.DEFAULT_DOLA_COOLDOWN_DAYS
        self.muse_cooldown_hours = self.DEFAULT_MUSE_COOLDOWN_HOURS
        self.hosted_engine = self.DEFAULT_HOSTED_ENGINE
        self.dola_keyframe_policy = self.DEFAULT_DOLA_KEYFRAME_POLICY
        self.story_mixed_res_720p = self.DEFAULT_STORY_MIXED_RES_720P
        self.story_flow_max_points = self.DEFAULT_STORY_FLOW_MAX_POINTS
        self.story_flow_allow_pro_fallback = self.DEFAULT_STORY_FLOW_ALLOW_PRO_FALLBACK
        self.story_adopt_root_dir = self.DEFAULT_STORY_ADOPT_ROOT_DIR
        self.story_export_root_dir = self.DEFAULT_STORY_EXPORT_ROOT_DIR
        self.story_wave_timeout = self.DEFAULT_STORY_WAVE_TIMEOUT
        self.story_wave_auto_close = self.DEFAULT_STORY_WAVE_AUTO_CLOSE
        self.story_wave_all_projects = self.DEFAULT_STORY_WAVE_ALL_PROJECTS
        self.story_step6_strategy = dict(self.DEFAULT_STORY_STEP6_STRATEGY)
        self.muse_sheet_url = self.DEFAULT_MUSE_SHEET_URL
        self.muse_sheet_tab = self.DEFAULT_MUSE_SHEET_TAB
        self.muse_drive_root_url = self.DEFAULT_MUSE_DRIVE_ROOT_URL
        self.muse_default_model = self.DEFAULT_MUSE_DEFAULT_MODEL
        self.muse_sheet_auto_poll = self.DEFAULT_MUSE_SHEET_AUTO_POLL
        self.muse_sheet_poll_minutes = self.DEFAULT_MUSE_SHEET_POLL_MINUTES
        self.muse_exec_mode = self.DEFAULT_MUSE_EXEC_MODE
        self.muse_fast_sheet_tab = self.DEFAULT_MUSE_FAST_SHEET_TAB
        self.muse_cloud_provider = self.DEFAULT_MUSE_CLOUD_PROVIDER
        self.muse_r2_worker_url = self.DEFAULT_MUSE_R2_WORKER_URL
        self.muse_r2_signing_key = self.DEFAULT_MUSE_R2_SIGNING_KEY
        self.muse_drive_output_url = self.DEFAULT_MUSE_DRIVE_OUTPUT_URL
        self.muse_fast_observe_sec = self.DEFAULT_MUSE_FAST_OBSERVE_SEC
        self.muse_fast_send_nudge = self.DEFAULT_MUSE_FAST_SEND_NUDGE
        self.muse_fast_nudge_text = self.DEFAULT_MUSE_FAST_NUDGE_TEXT
        self.muse_fast_timeout_min = self.DEFAULT_MUSE_FAST_TIMEOUT_MIN
        self.atlas_root_dir = self.DEFAULT_ATLAS_ROOT_DIR
        self.gpt_import_auto_start_ai = self.DEFAULT_GPT_IMPORT_AUTO_START_AI
        self.gpt_import_atlas_mode = self.DEFAULT_GPT_IMPORT_ATLAS_MODE
        self.gpt_import_atlas_max_cards = self.DEFAULT_GPT_IMPORT_ATLAS_MAX_CARDS
        self.bgm_library_dir = self.DEFAULT_BGM_LIBRARY_DIR
        self.bgm_browser_group = self.DEFAULT_BGM_BROWSER_GROUP
        self.bgm_max_concurrency = self.DEFAULT_BGM_MAX_CONCURRENCY
        self.bgm_launch_warmup_sec = self.DEFAULT_BGM_LAUNCH_WARMUP_SEC
        self.bgm_max_retries = self.DEFAULT_BGM_MAX_RETRIES
        self.bgm_max_tasks_per_browser = self.DEFAULT_BGM_MAX_TASKS_PER_BROWSER
        self.bgm_auto_close_window = self.DEFAULT_BGM_AUTO_CLOSE_WINDOW
        self.bgm_activate_on_dispatch = self.DEFAULT_BGM_ACTIVATE_ON_DISPATCH
        self.bgm_auto_cruise = self.DEFAULT_BGM_AUTO_CRUISE
        self.bgm_cruise_dwell_sec = self.DEFAULT_BGM_CRUISE_DWELL_SEC
        self.bgm_cruise_interval_min = self.DEFAULT_BGM_CRUISE_INTERVAL_MIN
        self.bgm_connect_timeout_sec = self.DEFAULT_BGM_CONNECT_TIMEOUT_SEC
        self.bgm_layout_orientation = self.DEFAULT_BGM_LAYOUT_ORIENTATION
        self.reels_title_cards_dir = self.DEFAULT_REELS_TITLE_CARDS_DIR
        self.reels_phone_cards_dir = self.DEFAULT_REELS_PHONE_CARDS_DIR
        self.duet_viral_library_dir = self.DEFAULT_DUET_VIRAL_LIBRARY_DIR
        self.duet_workspace_dir = self.DEFAULT_DUET_WORKSPACE_DIR
        self.duet_person_default_model = self.DEFAULT_DUET_PERSON_MODEL
        self.duet_person_default_resolution = self.DEFAULT_DUET_PERSON_RESOLUTION
        self.duet_person_default_duration = self.DEFAULT_DUET_PERSON_DURATION
        self.duet_person_default_aspect = self.DEFAULT_DUET_PERSON_ASPECT
        self.duet_loop_mode = self.DEFAULT_DUET_LOOP_MODE
        self.duet_short_phone_rule = self.DEFAULT_DUET_SHORT_PHONE_RULE
        self.duet_flow_browser_group = self.DEFAULT_DUET_FLOW_BROWSER_GROUP
        self.gdrive_cookies_file = self.DEFAULT_GDRIVE_COOKIES_FILE
        self.browser_dock_enabled = self.DEFAULT_BROWSER_DOCK_ENABLED
        self.browser_dock_mode = self.DEFAULT_BROWSER_DOCK_MODE
        self.browser_dock_zoom_pct = self.DEFAULT_BROWSER_DOCK_ZOOM_PCT
        self.ui_scale = self.DEFAULT_UI_SCALE
        
        # Multi-workspace project management tabs (each workspace owns an independent base_path)
        self.project_workspaces = []
        self.active_workspace_id = ""

        self._load_dotenv()
        self._last_loaded_stat: tuple[int, int] | None = None
        self.load()
        if not self.project_workspaces:
            self.project_workspaces = self._normalize_workspaces(None, self.base_path)
            self.active_workspace_id = self.project_workspaces[0]["id"]

    def _load_dotenv(self):
        """Loads environment variables from .env file if it exists."""
        env_file = self.workspace_dir / ".env"
        if env_file.exists():
            try:
                import os
                for line in env_file.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        k, v = k.strip(), v.strip().strip("'\"")
                        if k and k not in os.environ:
                            os.environ[k] = v
            except Exception:
                pass

    @classmethod
    def _is_legacy_46810_char_rules(cls, rules) -> bool:
        """Detects legacy 4/6/8/10s-only char_duration_rules (any threshold variant missing 3/5/7/9s)."""
        if not isinstance(rules, list) or not rules:
            return True
        if rules == cls.LEGACY_CHAR_DURATION_RULES:
            return True
        try:
            durs = {int(r.get("duration", 0)) for r in rules if isinstance(r, dict) and int(r.get("duration", 0)) > 0}
        except (TypeError, ValueError):
            return False
        return bool(durs) and durs.issubset({4, 6, 8, 10})

    @classmethod
    def _is_legacy_omni_points_rules(cls, rules) -> bool:
        """Detects legacy Omni 1.1 or 4/6/8/10s-only points tables missing smooth per-second 3/5/7/9s entries."""
        if not isinstance(rules, list) or not rules:
            return True
        if rules == cls.OMNI_1_1_DURATION_POINTS_RULES:
            return True
        try:
            durs = {int(r.get("duration", 0)) for r in rules if isinstance(r, dict) and int(r.get("duration", 0)) > 0}
        except (TypeError, ValueError):
            return False
        if not durs:
            return True
        # Legacy 4/6/8/10 tables (or ones that only appended 11..15) lack 3, 5, 7, 9
        return not {3, 5, 7, 9}.issubset(durs)

    def load(self, force: bool = False):
        """Loads configuration from .app_config.json (mtime+size cached)."""
        needs_persist_after_load = False
        cur_stat: tuple[int, int] | None = None
        if self.config_path.exists():
            try:
                st = self.config_path.stat()
                cur_stat = (int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))), int(st.st_size))
            except OSError:
                cur_stat = None
            if not force and cur_stat is not None and cur_stat == getattr(self, "_last_loaded_stat", None):
                return
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if cur_stat is not None:
                        self._last_loaded_stat = cur_stat
                    self.base_path = data.get("base_path", self.base_path)
                    self.max_batch_points = data.get("max_batch_points", self.DEFAULT_MAX_BATCH_POINTS)
                    self.max_subtasks_per_batch = self._clamp_int(
                        data.get("max_subtasks_per_batch", self.DEFAULT_MAX_SUBTASKS_PER_BATCH),
                        0, 100, self.DEFAULT_MAX_SUBTASKS_PER_BATCH,
                    )
                    self.min_segment_chars = data.get("min_segment_chars", self.DEFAULT_MIN_SEGMENT_CHARS)
                    self.prefer_6_7s_segments = bool(
                        data.get("prefer_6_7s_segments", self.DEFAULT_PREFER_6_7S_SEGMENTS)
                    )
                    rmin = self._clamp_int(
                        data.get("resegment_min_sec", self.DEFAULT_RESEGMENT_MIN_SEC),
                        3, 15, self.DEFAULT_RESEGMENT_MIN_SEC,
                    )
                    rmax = self._clamp_int(
                        data.get("resegment_max_sec", self.DEFAULT_RESEGMENT_MAX_SEC),
                        3, 15, self.DEFAULT_RESEGMENT_MAX_SEC,
                    )
                    if rmin > rmax:
                        rmin, rmax = rmax, rmin
                    self.resegment_min_sec = rmin
                    self.resegment_max_sec = rmax
                    try:
                        raw_edge_extra = data.get("edge_extra_duration", self.DEFAULT_EDGE_EXTRA_DURATION)
                        self.edge_extra_duration = max(0, min(10, int(raw_edge_extra)))
                    except (ValueError, TypeError):
                        self.edge_extra_duration = self.DEFAULT_EDGE_EXTRA_DURATION
                    self.forced_split_marker = data.get("forced_split_marker", self.DEFAULT_FORCED_SPLIT_MARKER)
                    
                    char_rules = data.get("char_duration_rules")
                    if char_rules and isinstance(char_rules, list):
                        self.char_duration_rules = char_rules
                    else:
                        self.char_duration_rules = [dict(r) for r in self.DEFAULT_CHAR_DURATION_RULES]
                        
                    dur_rules = data.get("duration_points_rules")
                    if dur_rules and isinstance(dur_rules, list):
                        self.duration_points_rules = dur_rules
                    else:
                        self.duration_points_rules = [dict(r) for r in self.DEFAULT_DURATION_POINTS_RULES]

                    raw_dur_rules_360p = data.get("duration_points_rules_360p")
                    cleaned_360p = []
                    if isinstance(raw_dur_rules_360p, list):
                        for r in raw_dur_rules_360p:
                            if isinstance(r, dict):
                                try:
                                    du, pt = int(r.get("duration", 0)), int(r.get("points", 0))
                                    if du > 0 and pt >= 0:
                                        cleaned_360p.append({"duration": du, "points": pt})
                                except (TypeError, ValueError):
                                    pass
                    if cleaned_360p:
                        cleaned_360p.sort(key=lambda x: x["duration"])
                        self.duration_points_rules_360p = cleaned_360p
                    else:
                        self.duration_points_rules_360p = [dict(r) for r in self.DEFAULT_DURATION_POINTS_RULES_360P]
                    
                    # Load speech extraction settings
                    # (backward compatible: legacy single-key fields "gladia_api_key" / "elevenlabs_api_key"
                    #  and string values are merged into the key lists and count as one key each)
                    self.gladia_api_keys = self._normalize_key_list(
                        data.get("gladia_api_keys", []), data.get("gladia_api_key", "")
                    )
                    self.elevenlabs_api_keys = self._normalize_key_list(
                        data.get("elevenlabs_api_keys", []), data.get("elevenlabs_api_key", "")
                    )
                    self.speech_language = data.get("speech_language", self.DEFAULT_SPEECH_LANGUAGE)

                    # Auto breath-trimming default padding (前留白 / 后留白)
                    self.breath_pad_before = self._clamp_float(
                        data.get("breath_pad_before", self.DEFAULT_BREATH_PAD_BEFORE),
                        0.0, 2.0, self.DEFAULT_BREATH_PAD_BEFORE,
                    )
                    self.breath_pad_after = self._clamp_float(
                        data.get("breath_pad_after", self.DEFAULT_BREATH_PAD_AFTER),
                        0.0, 2.0, self.DEFAULT_BREATH_PAD_AFTER,
                    )

                    # Speech-verify / batch-splice concurrency settings
                    self.verify_parallel_tasks = self._clamp_int(
                        data.get("verify_parallel_tasks", self.DEFAULT_VERIFY_PARALLEL_TASKS),
                        1, self.MAX_VERIFY_PARALLEL_TASKS, self.DEFAULT_VERIFY_PARALLEL_TASKS,
                    )
                    self.verify_parallel_segments = self._clamp_int(
                        data.get("verify_parallel_segments", self.DEFAULT_VERIFY_PARALLEL_SEGMENTS),
                        1, self.MAX_VERIFY_PARALLEL_SEGMENTS, self.DEFAULT_VERIFY_PARALLEL_SEGMENTS,
                    )
                    self.splice_parallel_tasks = self._clamp_int(
                        data.get("splice_parallel_tasks", self.DEFAULT_SPLICE_PARALLEL_TASKS),
                        1, self.MAX_SPLICE_PARALLEL_TASKS, self.DEFAULT_SPLICE_PARALLEL_TASKS,
                    )
                    
                    # Environment variable overrides (supports comma- or newline-separated keys)
                    import os
                    env_gladia = os.environ.get("GLADIA_API_KEYS") or os.environ.get("GLADIA_API_KEY")
                    if env_gladia:
                        k_list = self._normalize_key_list(env_gladia)
                        if k_list:
                            self.gladia_api_keys = k_list
                            self._gladia_from_env = True

                    env_eleven = os.environ.get("ELEVENLABS_API_KEYS") or os.environ.get("ELEVENLABS_API_KEY")
                    if env_eleven:
                        k_list = self._normalize_key_list(env_eleven)
                        if k_list:
                            self.elevenlabs_api_keys = k_list
                            self._eleven_from_env = True

                    # Load plugin server settings
                    self.enable_plugin_server = data.get("enable_plugin_server", True)
                    self.plugin_server_port = data.get("plugin_server_port", 18188)
                    
                    # Load end frame setting
                    self.enable_end_frame = data.get("enable_end_frame", getattr(self, "DEFAULT_ENABLE_END_FRAME", False))
                    
                    # Load video generation default rules
                    try:
                        raw_interval = data.get("task_interval", self.DEFAULT_TASK_INTERVAL)
                        self.task_interval = max(0, int(raw_interval))
                    except (ValueError, TypeError):
                        self.task_interval = self.DEFAULT_TASK_INTERVAL
                    self.use_fixed_wait_interval = bool(
                        data.get("use_fixed_wait_interval", self.DEFAULT_USE_FIXED_WAIT_INTERVAL)
                    )
                    self.fixed_wait_interval = self._clamp_int(
                        data.get("fixed_wait_interval", self.DEFAULT_FIXED_WAIT_INTERVAL),
                        1,
                        600,
                        self.DEFAULT_FIXED_WAIT_INTERVAL,
                    )
                        
                    mode_val = data.get("default_generation_mode", self.DEFAULT_GENERATION_MODE)
                    valid_modes = {m[0] for m in self.SUPPORTED_GENERATION_MODES}
                    self.default_generation_mode = mode_val if mode_val in valid_modes else self.DEFAULT_GENERATION_MODE
                    
                    aspect_val = data.get("default_aspect_ratio", self.DEFAULT_ASPECT_RATIO)
                    valid_aspects = {a[0] for a in self.SUPPORTED_ASPECT_RATIOS}
                    self.default_aspect_ratio = aspect_val if aspect_val in valid_aspects else self.DEFAULT_ASPECT_RATIO
                    
                    batch_aspect_val = data.get("batch_default_aspect_ratio", self.default_aspect_ratio)
                    self.batch_default_aspect_ratio = batch_aspect_val if batch_aspect_val in valid_aspects else self.DEFAULT_BATCH_ASPECT_RATIO
                    
                    model_val = data.get("default_video_model", self.DEFAULT_VIDEO_MODEL)
                    if self.is_omni_1_1_model(model_val):
                        model_val = self.DEFAULT_VIDEO_MODEL
                    elif self.is_free_video_model(model_val):
                        model_val = self.FREE_ULTRA_VIDEO_MODEL
                    valid_models = {m[0] for m in self.SUPPORTED_VIDEO_MODELS}
                    self.default_video_model = model_val if model_val in valid_models else self.DEFAULT_VIDEO_MODEL
                    self.default_video_resolution = self.normalize_video_resolution(
                        data.get("default_video_resolution", self.DEFAULT_VIDEO_RESOLUTION),
                        allow_head_rule=True,
                        default=self.DEFAULT_VIDEO_RESOLUTION,
                    )
                    self.default_head_720p_count = self._clamp_int(
                        data.get("default_head_720p_count", self.DEFAULT_HEAD_720P_COUNT),
                        0,
                        100,
                        self.DEFAULT_HEAD_720P_COUNT,
                    )
                    self.batch_generate_dir = str(data.get("batch_generate_dir", self.DEFAULT_BATCH_GENERATE_DIR) or "").strip()
                    self.batch_browser_download_dir = str(
                        data.get("batch_browser_download_dir", self.DEFAULT_BATCH_BROWSER_DOWNLOAD_DIR) or ""
                    ).strip()

                    # 迁移退役的 Omni 1.1 规则，并为老 Omni 1.2 / Veo 3.1 Lite 配置自动同步分档与积分规则
                    raw_m_char = data.get("model_char_duration_rules")
                    self.model_char_duration_rules = {}
                    if isinstance(raw_m_char, dict):
                        for mk, mv in raw_m_char.items():
                            if isinstance(mv, list) and mv:
                                cleaned_mv = []
                                for r in mv:
                                    if isinstance(r, dict):
                                        try:
                                            mc, du = int(r.get("max_chars", 0)), int(r.get("duration", 0))
                                            if mc > 0 and du > 0:
                                                cleaned_mv.append({"max_chars": mc, "duration": du})
                                        except (TypeError, ValueError):
                                            pass
                                if cleaned_mv:
                                    cleaned_mv.sort(key=lambda x: x["max_chars"])
                                    self.model_char_duration_rules[self.model_rule_profile_key(mk)] = cleaned_mv

                    raw_m_pts = data.get("model_duration_points_rules")
                    self.model_duration_points_rules = {}
                    if isinstance(raw_m_pts, dict):
                        for mk, mv in raw_m_pts.items():
                            if isinstance(mv, list) and mv:
                                cleaned_pv = []
                                for r in mv:
                                    if isinstance(r, dict):
                                        try:
                                            du, pt = int(r.get("duration", 0)), int(r.get("points", 0))
                                            if du > 0 and pt >= 0:
                                                cleaned_pv.append({"duration": du, "points": pt})
                                        except (TypeError, ValueError):
                                            pass
                                if cleaned_pv:
                                    cleaned_pv.sort(key=lambda x: x["duration"])
                                    self.model_duration_points_rules[self.model_rule_profile_key(mk)] = cleaned_pv

                    self.custom_flow_voices = self.normalize_custom_flow_voices(data.get("custom_flow_voices"))

                    # 一次性全员统一同步 v2.0.17 标准字符数分段(3~10s: 30/45/65/90/110/130/150/170)、首尾扩余(1秒)与时长积分表(3~15s: 9..60分)
                    # 确保所有从旧版本(v2.0.14 / v2.0.15 / v2.0.16 及更早版本)升级的老用户与新用户都自动统一最新标准规则；
                    # 同步落盘后记下 omni_rules_v2_17_synced 标记，后续用户若再按个人需求修改则完整保留用户自定义。
                    synced_omni_v217 = bool(data.get("omni_rules_v2_17_synced", False))
                    if not synced_omni_v217:
                        self.model_char_duration_rules["omni_1_2_flash"] = [dict(r) for r in self.OMNI_1_2_CHAR_DURATION_RULES]
                        self.model_duration_points_rules["omni_1_2_flash"] = [dict(r) for r in self.OMNI_1_2_DURATION_POINTS_RULES]
                        self.model_char_duration_rules["veo_3_1_lite"] = [dict(r) for r in self.VEO_3_1_LITE_FIXED_CHAR_DURATION_RULES]
                        self.model_duration_points_rules["veo_3_1_lite"] = [dict(r) for r in self.VEO_3_1_LITE_FIXED_DURATION_POINTS_RULES]
                        self.model_char_duration_rules["veo_3_1_lite_ultra"] = [dict(r) for r in self.VEO_3_1_LITE_ULTRA_CHAR_DURATION_RULES]
                        self.model_duration_points_rules["veo_3_1_lite_ultra"] = [dict(r) for r in self.VEO_3_1_LITE_ULTRA_DURATION_POINTS_RULES]
                        self.model_char_duration_rules["veo_3_1_lite_low_priority"] = [dict(r) for r in self.VEO_3_1_LITE_ULTRA_CHAR_DURATION_RULES]
                        self.model_duration_points_rules["veo_3_1_lite_low_priority"] = [dict(r) for r in self.VEO_3_1_LITE_LOW_PRIORITY_DURATION_POINTS_RULES]
                        if self.is_veo_3_1_lite_model(self.default_video_model):
                            self.char_duration_rules = self.default_char_rules_for_model(self.default_video_model)
                            self.duration_points_rules = self.default_points_rules_for_model(self.default_video_model)
                        else:
                            self.char_duration_rules = [dict(r) for r in self.OMNI_1_2_CHAR_DURATION_RULES]
                            self.duration_points_rules = [dict(r) for r in self.OMNI_1_2_DURATION_POINTS_RULES]
                        self.edge_extra_duration = self.DEFAULT_EDGE_EXTRA_DURATION
                        self.omni_rules_v2_15_synced = True
                        self.omni_rules_v2_17_synced = True
                        self.veo_lite_tier_v2_20_synced = True
                        needs_persist_after_load = True
                    else:
                        self.omni_rules_v2_15_synced = True
                        self.omni_rules_v2_17_synced = True
                        # 一次性迁移 v2.0.20：区分普通号 Veo 3.1 - Lite（固定8秒·10积分）与 Ultra号 Veo 3.1 - Lite（4/6/8秒·5积分）
                        if not bool(data.get("veo_lite_tier_v2_20_synced", False)):
                            self.model_char_duration_rules["veo_3_1_lite"] = [dict(r) for r in self.VEO_3_1_LITE_FIXED_CHAR_DURATION_RULES]
                            self.model_duration_points_rules["veo_3_1_lite"] = [dict(r) for r in self.VEO_3_1_LITE_FIXED_DURATION_POINTS_RULES]
                            self.model_char_duration_rules.setdefault(
                                "veo_3_1_lite_ultra", [dict(r) for r in self.VEO_3_1_LITE_ULTRA_CHAR_DURATION_RULES]
                            )
                            self.model_duration_points_rules.setdefault(
                                "veo_3_1_lite_ultra", [dict(r) for r in self.VEO_3_1_LITE_ULTRA_DURATION_POINTS_RULES]
                            )
                            self.model_char_duration_rules.setdefault(
                                "veo_3_1_lite_low_priority", [dict(r) for r in self.VEO_3_1_LITE_ULTRA_CHAR_DURATION_RULES]
                            )
                            self.model_duration_points_rules.setdefault(
                                "veo_3_1_lite_low_priority", [dict(r) for r in self.VEO_3_1_LITE_LOW_PRIORITY_DURATION_POINTS_RULES]
                            )
                            if self.is_veo_3_1_lite_fixed_model(self.default_video_model):
                                self.char_duration_rules = [dict(r) for r in self.VEO_3_1_LITE_FIXED_CHAR_DURATION_RULES]
                                self.duration_points_rules = [dict(r) for r in self.VEO_3_1_LITE_FIXED_DURATION_POINTS_RULES]
                            self.veo_lite_tier_v2_20_synced = True
                            needs_persist_after_load = True
                        else:
                            self.veo_lite_tier_v2_20_synced = True

                    if self.is_omni_1_2_model(self.default_video_model):
                        if self._is_legacy_omni_points_rules(self.duration_points_rules):
                            self.duration_points_rules = [dict(r) for r in self.OMNI_1_2_DURATION_POINTS_RULES]
                            needs_persist_after_load = True
                        else:
                            existing_durs = {int(r.get("duration", 0)) for r in self.duration_points_rules if isinstance(r, dict)}
                            for r in self.OMNI_1_2_DURATION_POINTS_RULES:
                                if r["duration"] >= 11 and r["duration"] not in existing_durs:
                                    self.duration_points_rules.append(dict(r))
                                    needs_persist_after_load = True
                            self.duration_points_rules.sort(key=lambda r: int(r.get("duration", 0)))
                        if self._is_legacy_46810_char_rules(self.char_duration_rules):
                            self.char_duration_rules = [dict(r) for r in self.OMNI_1_2_CHAR_DURATION_RULES]
                            needs_persist_after_load = True
                        if "omni_1_2_flash" in self.model_char_duration_rules and self._is_legacy_46810_char_rules(self.model_char_duration_rules["omni_1_2_flash"]):
                            self.model_char_duration_rules["omni_1_2_flash"] = [dict(r) for r in self.OMNI_1_2_CHAR_DURATION_RULES]
                            needs_persist_after_load = True
                        if "omni_1_2_flash" in self.model_duration_points_rules and self._is_legacy_omni_points_rules(self.model_duration_points_rules["omni_1_2_flash"]):
                            self.model_duration_points_rules["omni_1_2_flash"] = [dict(r) for r in self.OMNI_1_2_DURATION_POINTS_RULES]
                            needs_persist_after_load = True
                    elif self.is_veo_3_1_lite_fixed_model(self.default_video_model):
                        active_durs = {int(r.get("duration", 0)) for r in (self.char_duration_rules or []) if isinstance(r, dict)}
                        if active_durs != {8}:
                            self.char_duration_rules = self._derive_veo_lite_fixed_char_rules(self.char_duration_rules)
                        pts_durs = {int(r.get("duration", 0)) for r in (self.duration_points_rules or []) if isinstance(r, dict)}
                        if pts_durs != {8}:
                            self.duration_points_rules = self.default_points_rules_for_model(self.default_video_model)
                    elif self.is_veo_3_1_lite_model(self.default_video_model):
                        # Ultra 付费(5分) 与 Ultra 免费(0分) 支持 4/6/8 秒三档
                        active_durs = {int(r.get("duration", 0)) for r in (self.char_duration_rules or []) if isinstance(r, dict)}
                        if not active_durs or not active_durs.issubset({4, 6, 8}):
                            self.char_duration_rules = self._derive_veo_lite_char_rules(self.char_duration_rules)
                        if (
                            self.duration_points_rules == self.OMNI_1_2_DURATION_POINTS_RULES
                            or self.duration_points_rules == self.OMNI_1_1_DURATION_POINTS_RULES
                            or not {int(r.get("duration", 0)) for r in (self.duration_points_rules or []) if isinstance(r, dict)}.issubset({4, 6, 8})
                        ):
                            self.duration_points_rules = self.default_points_rules_for_model(self.default_video_model)

                    raw_cols = data.get("import_columns")
                    valid_col_types = {c[0] for c in self.SUPPORTED_IMPORT_COLUMN_TYPES}
                    required_col_types = {c[0] for c in self.REQUIRED_IMPORT_COLUMN_TYPES}
                    if (
                        isinstance(raw_cols, list)
                        and len(raw_cols) >= 4
                        and all(c in valid_col_types for c in raw_cols)
                        and required_col_types.issubset(set(raw_cols))
                    ):
                        if raw_cols == self.LEGACY_DEFAULT_IMPORT_COLUMNS:
                            self.import_columns = list(self.DEFAULT_IMPORT_COLUMNS)
                        else:
                            self.import_columns = list(raw_cols)
                    else:
                        self.import_columns = list(self.DEFAULT_IMPORT_COLUMNS)

                    raw_gpt_cols = data.get("gpt_import_columns")
                    valid_gpt_col_types = {c[0] for c in self.SUPPORTED_GPT_IMPORT_COLUMN_TYPES}
                    if (
                        isinstance(raw_gpt_cols, list)
                        and 1 <= len(raw_gpt_cols) <= 15
                        and all(c in valid_gpt_col_types for c in raw_gpt_cols)
                    ):
                        self.gpt_import_columns = list(raw_gpt_cols)
                    else:
                        self.gpt_import_columns = list(self.DEFAULT_GPT_IMPORT_COLUMNS)

                    raw_theme = str(data.get("theme_mode", self.DEFAULT_THEME_MODE)).lower()
                    self.theme_mode = "dark" if raw_theme == "dark" else "light"
                    self.custom_extension_dir = str(data.get("custom_extension_dir", "") or "").strip()

                    self.story_root_dir = str(data.get("story_root_dir", self.DEFAULT_STORY_ROOT_DIR) or "").strip()
                    self.rh_model = str(data.get("rh_model", self.DEFAULT_RH_MODEL) or self.DEFAULT_RH_MODEL).strip()
                    if self.rh_model != self.DEFAULT_RH_MODEL:
                        from models.story_project_model import RUNNINGHUB_MODELS
                        if self.rh_model not in RUNNINGHUB_MODELS:
                            self.rh_model = self.DEFAULT_RH_MODEL
                    self.rh_mode = str(data.get("rh_mode", self.DEFAULT_RH_MODE) or self.DEFAULT_RH_MODE).strip()
                    self.rh_aspect_ratio = str(data.get("rh_aspect_ratio", self.DEFAULT_RH_ASPECT_RATIO) or self.DEFAULT_RH_ASPECT_RATIO).strip()
                    self.rh_resolution = str(data.get("rh_resolution", self.DEFAULT_RH_RESOLUTION) or self.DEFAULT_RH_RESOLUTION).strip()
                    self.rh_res_default_1080p_migrated = bool(data.get("rh_res_default_1080p_migrated", False))
                    if not self.rh_res_default_1080p_migrated:
                        if self.rh_resolution == "768p":
                            self.rh_resolution = "1080p"
                        self.rh_res_default_1080p_migrated = True
                    self.rh_cruise_dwell = self._clamp_float(
                        data.get("rh_cruise_dwell", self.DEFAULT_RH_CRUISE_DWELL),
                        0.5, 30.0, self.DEFAULT_RH_CRUISE_DWELL,
                    )
                    self.rh_cruise_interval = self._clamp_float(
                        data.get("rh_cruise_interval", self.DEFAULT_RH_CRUISE_INTERVAL),
                        0.5, 180.0, self.DEFAULT_RH_CRUISE_INTERVAL,
                    )
                    self.rh_auto_cruise = bool(data.get("rh_auto_cruise", self.DEFAULT_RH_AUTO_CRUISE))
                    raw_rh_orient = str(data.get("rh_hosted_orientation", self.DEFAULT_RH_HOSTED_ORIENTATION) or "horizontal").lower()
                    self.rh_hosted_orientation = "vertical" if raw_rh_orient == "vertical" else "horizontal"
                    raw_sfm = str(data.get("story_flow_model", self.DEFAULT_STORY_FLOW_MODEL) or self.DEFAULT_STORY_FLOW_MODEL).strip()
                    self.story_flow_model = self.DEFAULT_STORY_FLOW_MODEL if self.is_omni_1_1_model(raw_sfm) else raw_sfm
                    self.story_flow_aspect_ratio = str(data.get("story_flow_aspect_ratio", self.DEFAULT_STORY_FLOW_ASPECT_RATIO) or self.DEFAULT_STORY_FLOW_ASPECT_RATIO).strip()
                    self.story_flow_resolution = str(data.get("story_flow_resolution", self.DEFAULT_STORY_FLOW_RESOLUTION) or self.DEFAULT_STORY_FLOW_RESOLUTION).strip()
                    self.story_rh_browser_group = str(data.get("story_rh_browser_group", self.DEFAULT_STORY_RH_BROWSER_GROUP) or self.DEFAULT_STORY_RH_BROWSER_GROUP).strip()
                    self.story_flow_browser_group = str(data.get("story_flow_browser_group", self.DEFAULT_STORY_FLOW_BROWSER_GROUP) or self.DEFAULT_STORY_FLOW_BROWSER_GROUP).strip()
                    try:
                        self.story_wave_size = max(1, min(50, int(data.get("story_wave_size", self.DEFAULT_STORY_WAVE_SIZE) or self.DEFAULT_STORY_WAVE_SIZE)))
                    except (TypeError, ValueError):
                        self.story_wave_size = self.DEFAULT_STORY_WAVE_SIZE
                    try:
                        raw_fws = data.get("story_flow_wave_size", self.DEFAULT_STORY_FLOW_WAVE_SIZE)
                        self.story_flow_wave_size = max(1, min(20, int(raw_fws or self.DEFAULT_STORY_FLOW_WAVE_SIZE)))
                    except (TypeError, ValueError):
                        self.story_flow_wave_size = self.DEFAULT_STORY_FLOW_WAVE_SIZE
                    try:
                        raw_fmp = data.get("story_flow_max_points", self.DEFAULT_STORY_FLOW_MAX_POINTS)
                        parsed_fmp = max(0, min(10000, int(raw_fmp if raw_fmp is not None else self.DEFAULT_STORY_FLOW_MAX_POINTS)))
                        # 旧版默认 0（不限）容易一次性榨干 Pro 账号积分；未迁移过 v2 标记时自动升级为默认 50 分/轮
                        if not data.get("story_flow_max_points_default_v2") and parsed_fmp == 0:
                            parsed_fmp = self.DEFAULT_STORY_FLOW_MAX_POINTS
                        self.story_flow_max_points = parsed_fmp
                    except (TypeError, ValueError):
                        self.story_flow_max_points = self.DEFAULT_STORY_FLOW_MAX_POINTS
                    self.story_flow_allow_pro_fallback = bool(
                        data.get("story_flow_allow_pro_fallback", self.DEFAULT_STORY_FLOW_ALLOW_PRO_FALLBACK)
                    )
                    self.story_adopt_root_dir = str(data.get("story_adopt_root_dir", self.DEFAULT_STORY_ADOPT_ROOT_DIR) or "").strip()
                    self.story_export_root_dir = str(data.get("story_export_root_dir", self.DEFAULT_STORY_EXPORT_ROOT_DIR) or "").strip()
                    try:
                        self.story_wave_timeout = max(10, min(300, int(data.get("story_wave_timeout", self.DEFAULT_STORY_WAVE_TIMEOUT) or self.DEFAULT_STORY_WAVE_TIMEOUT)))
                    except (TypeError, ValueError):
                        self.story_wave_timeout = self.DEFAULT_STORY_WAVE_TIMEOUT
                    self.story_wave_auto_close = bool(data.get("story_wave_auto_close", self.DEFAULT_STORY_WAVE_AUTO_CLOSE))
                    self.story_wave_all_projects = bool(data.get("story_wave_all_projects", self.DEFAULT_STORY_WAVE_ALL_PROJECTS))
                    self.story_pixverse_browser_group = str(
                        data.get("story_pixverse_browser_group", self.DEFAULT_STORY_PIXVERSE_BROWSER_GROUP) or self.DEFAULT_STORY_PIXVERSE_BROWSER_GROUP
                    ).strip() or self.DEFAULT_STORY_PIXVERSE_BROWSER_GROUP
                    self.story_dola_browser_group = str(
                        data.get("story_dola_browser_group", self.DEFAULT_STORY_DOLA_BROWSER_GROUP) or self.DEFAULT_STORY_DOLA_BROWSER_GROUP
                    ).strip() or self.DEFAULT_STORY_DOLA_BROWSER_GROUP
                    self.story_muse_browser_group = str(
                        data.get("story_muse_browser_group", self.DEFAULT_STORY_MUSE_BROWSER_GROUP) or self.DEFAULT_STORY_MUSE_BROWSER_GROUP
                    ).strip() or self.DEFAULT_STORY_MUSE_BROWSER_GROUP
                    try:
                        self.story_pixverse_wave_size = max(1, min(50, int(data.get("story_pixverse_wave_size", self.DEFAULT_STORY_PIXVERSE_WAVE_SIZE) or self.DEFAULT_STORY_PIXVERSE_WAVE_SIZE)))
                    except (TypeError, ValueError):
                        self.story_pixverse_wave_size = self.DEFAULT_STORY_PIXVERSE_WAVE_SIZE
                    try:
                        self.story_dola_wave_size = max(1, min(30, int(data.get("story_dola_wave_size", self.DEFAULT_STORY_DOLA_WAVE_SIZE) or self.DEFAULT_STORY_DOLA_WAVE_SIZE)))
                    except (TypeError, ValueError):
                        self.story_dola_wave_size = self.DEFAULT_STORY_DOLA_WAVE_SIZE
                    try:
                        self.story_muse_wave_size = max(1, min(20, int(data.get("story_muse_wave_size", self.DEFAULT_STORY_MUSE_WAVE_SIZE) or self.DEFAULT_STORY_MUSE_WAVE_SIZE)))
                    except (TypeError, ValueError):
                        self.story_muse_wave_size = self.DEFAULT_STORY_MUSE_WAVE_SIZE
                    try:
                        self.dola_cooldown_days = max(1, min(30, int(data.get("dola_cooldown_days", self.DEFAULT_DOLA_COOLDOWN_DAYS) or self.DEFAULT_DOLA_COOLDOWN_DAYS)))
                    except (TypeError, ValueError):
                        self.dola_cooldown_days = self.DEFAULT_DOLA_COOLDOWN_DAYS
                    try:
                        self.muse_cooldown_hours = max(1, min(168, int(data.get("muse_cooldown_hours", self.DEFAULT_MUSE_COOLDOWN_HOURS) or self.DEFAULT_MUSE_COOLDOWN_HOURS)))
                    except (TypeError, ValueError):
                        self.muse_cooldown_hours = self.DEFAULT_MUSE_COOLDOWN_HOURS
                    raw_he = str(data.get("hosted_engine", self.DEFAULT_HOSTED_ENGINE) or "").strip().lower()
                    self.hosted_engine = raw_he if raw_he in ("flow", "vids", "flow_then_vids", "muse", "gemini") else self.DEFAULT_HOSTED_ENGINE
                    raw_dkp = str(data.get("dola_keyframe_policy", self.DEFAULT_DOLA_KEYFRAME_POLICY) or "").strip()
                    self.dola_keyframe_policy = raw_dkp if raw_dkp in ("full_keyframes", "selective_keyframes") else self.DEFAULT_DOLA_KEYFRAME_POLICY
                    self.story_mixed_res_720p = bool(data.get("story_mixed_res_720p", self.DEFAULT_STORY_MIXED_RES_720P))
                    raw_strat = data.get("story_step6_strategy")
                    if isinstance(raw_strat, dict):
                        merged_strat = dict(self.DEFAULT_STORY_STEP6_STRATEGY)
                        merged_strat.update(raw_strat)
                        self.story_step6_strategy = merged_strat
                    else:
                        self.story_step6_strategy = dict(self.DEFAULT_STORY_STEP6_STRATEGY)
                    self.muse_sheet_url = str(data.get("muse_sheet_url", self.DEFAULT_MUSE_SHEET_URL) or "").strip()
                    self.muse_sheet_tab = str(data.get("muse_sheet_tab", self.DEFAULT_MUSE_SHEET_TAB) or "").strip() or self.DEFAULT_MUSE_SHEET_TAB
                    self.muse_drive_root_url = str(data.get("muse_drive_root_url", self.DEFAULT_MUSE_DRIVE_ROOT_URL) or "").strip()
                    self.muse_default_model = str(data.get("muse_default_model", self.DEFAULT_MUSE_DEFAULT_MODEL) or "").strip()
                    self.muse_sheet_auto_poll = bool(data.get("muse_sheet_auto_poll", self.DEFAULT_MUSE_SHEET_AUTO_POLL))
                    try:
                        self.muse_sheet_poll_minutes = max(1, min(120, int(data.get("muse_sheet_poll_minutes", self.DEFAULT_MUSE_SHEET_POLL_MINUTES) or self.DEFAULT_MUSE_SHEET_POLL_MINUTES)))
                    except (TypeError, ValueError):
                        self.muse_sheet_poll_minutes = self.DEFAULT_MUSE_SHEET_POLL_MINUTES
                    _raw_mem = str(data.get("muse_exec_mode", self.DEFAULT_MUSE_EXEC_MODE) or "").strip().lower()
                    self.muse_exec_mode = _raw_mem if _raw_mem in ("direct", "fast_async", "sheet_patrol") else self.DEFAULT_MUSE_EXEC_MODE
                    self.muse_fast_sheet_tab = str(data.get("muse_fast_sheet_tab", self.DEFAULT_MUSE_FAST_SHEET_TAB) or "").strip() or self.DEFAULT_MUSE_FAST_SHEET_TAB
                    _raw_mcp = str(data.get("muse_cloud_provider", self.DEFAULT_MUSE_CLOUD_PROVIDER) or "").strip().lower()
                    self.muse_cloud_provider = _raw_mcp if _raw_mcp in ("cloudflare_r2", "google_drive") else self.DEFAULT_MUSE_CLOUD_PROVIDER
                    self.muse_r2_worker_url = str(data.get("muse_r2_worker_url", self.DEFAULT_MUSE_R2_WORKER_URL) or "").strip() or self.DEFAULT_MUSE_R2_WORKER_URL
                    self.muse_r2_signing_key = str(data.get("muse_r2_signing_key", self.DEFAULT_MUSE_R2_SIGNING_KEY) or "").strip()
                    self.muse_drive_output_url = str(data.get("muse_drive_output_url", self.DEFAULT_MUSE_DRIVE_OUTPUT_URL) or "").strip()
                    try:
                        self.muse_fast_observe_sec = max(5, min(60, int(data.get("muse_fast_observe_sec", self.DEFAULT_MUSE_FAST_OBSERVE_SEC) or self.DEFAULT_MUSE_FAST_OBSERVE_SEC)))
                    except (TypeError, ValueError):
                        self.muse_fast_observe_sec = self.DEFAULT_MUSE_FAST_OBSERVE_SEC
                    _raw_nudge = data.get("muse_fast_send_nudge", self.DEFAULT_MUSE_FAST_SEND_NUDGE)
                    self.muse_fast_send_nudge = self.DEFAULT_MUSE_FAST_SEND_NUDGE if _raw_nudge is None else bool(_raw_nudge)
                    _raw_nudge_txt = str(data.get("muse_fast_nudge_text", self.DEFAULT_MUSE_FAST_NUDGE_TEXT) or "").strip()
                    self.muse_fast_nudge_text = _raw_nudge_txt or self.DEFAULT_MUSE_FAST_NUDGE_TEXT
                    try:
                        self.muse_fast_timeout_min = max(10, min(180, int(data.get("muse_fast_timeout_min", self.DEFAULT_MUSE_FAST_TIMEOUT_MIN) or self.DEFAULT_MUSE_FAST_TIMEOUT_MIN)))
                    except (TypeError, ValueError):
                        self.muse_fast_timeout_min = self.DEFAULT_MUSE_FAST_TIMEOUT_MIN
                    self.atlas_root_dir = str(data.get("atlas_root_dir", self.DEFAULT_ATLAS_ROOT_DIR) or "").strip()
                    _raw_auto_ai = data.get("gpt_import_auto_start_ai", self.DEFAULT_GPT_IMPORT_AUTO_START_AI)
                    self.gpt_import_auto_start_ai = self.DEFAULT_GPT_IMPORT_AUTO_START_AI if _raw_auto_ai is None else bool(_raw_auto_ai)
                    _raw_am = str(data.get("gpt_import_atlas_mode", self.DEFAULT_GPT_IMPORT_ATLAS_MODE) or "").strip().lower()
                    self.gpt_import_atlas_mode = _raw_am if _raw_am in ("ai_auto", "manual", "none") else self.DEFAULT_GPT_IMPORT_ATLAS_MODE
                    try:
                        _raw_amc = data.get("gpt_import_atlas_max_cards", self.DEFAULT_GPT_IMPORT_ATLAS_MAX_CARDS)
                        self.gpt_import_atlas_max_cards = max(1, min(5, self.DEFAULT_GPT_IMPORT_ATLAS_MAX_CARDS if _raw_amc is None or _raw_amc == "" else int(_raw_amc)))
                    except (TypeError, ValueError):
                        self.gpt_import_atlas_max_cards = self.DEFAULT_GPT_IMPORT_ATLAS_MAX_CARDS
                    self.bgm_library_dir = str(data.get("bgm_library_dir", self.DEFAULT_BGM_LIBRARY_DIR) or "").strip()
                    self.bgm_browser_group = str(data.get("bgm_browser_group", self.DEFAULT_BGM_BROWSER_GROUP) or "").strip() or self.DEFAULT_BGM_BROWSER_GROUP
                    try:
                        _raw_conc = data.get("bgm_max_concurrency", self.DEFAULT_BGM_MAX_CONCURRENCY)
                        self.bgm_max_concurrency = max(1, min(12, self.DEFAULT_BGM_MAX_CONCURRENCY if _raw_conc is None or _raw_conc == "" else int(_raw_conc)))
                    except (TypeError, ValueError):
                        self.bgm_max_concurrency = self.DEFAULT_BGM_MAX_CONCURRENCY
                    try:
                        _raw_warm = data.get("bgm_launch_warmup_sec", self.DEFAULT_BGM_LAUNCH_WARMUP_SEC)
                        self.bgm_launch_warmup_sec = max(0, min(120, self.DEFAULT_BGM_LAUNCH_WARMUP_SEC if _raw_warm is None or _raw_warm == "" else int(_raw_warm)))
                    except (TypeError, ValueError):
                        self.bgm_launch_warmup_sec = self.DEFAULT_BGM_LAUNCH_WARMUP_SEC
                    try:
                        _raw_ret = data.get("bgm_max_retries", self.DEFAULT_BGM_MAX_RETRIES)
                        self.bgm_max_retries = max(0, min(5, self.DEFAULT_BGM_MAX_RETRIES if _raw_ret is None or _raw_ret == "" else int(_raw_ret)))
                    except (TypeError, ValueError):
                        self.bgm_max_retries = self.DEFAULT_BGM_MAX_RETRIES
                    try:
                        _raw_mtb = data.get("bgm_max_tasks_per_browser", self.DEFAULT_BGM_MAX_TASKS_PER_BROWSER)
                        self.bgm_max_tasks_per_browser = max(0, min(50, self.DEFAULT_BGM_MAX_TASKS_PER_BROWSER if _raw_mtb is None or _raw_mtb == "" else int(_raw_mtb)))
                    except (TypeError, ValueError):
                        self.bgm_max_tasks_per_browser = self.DEFAULT_BGM_MAX_TASKS_PER_BROWSER
                    self.bgm_auto_close_window = bool(data.get("bgm_auto_close_window", self.DEFAULT_BGM_AUTO_CLOSE_WINDOW))
                    self.bgm_activate_on_dispatch = bool(data.get("bgm_activate_on_dispatch", self.DEFAULT_BGM_ACTIVATE_ON_DISPATCH))
                    self.bgm_auto_cruise = bool(data.get("bgm_auto_cruise", self.DEFAULT_BGM_AUTO_CRUISE))
                    try:
                        _raw_cdw = data.get("bgm_cruise_dwell_sec", self.DEFAULT_BGM_CRUISE_DWELL_SEC)
                        self.bgm_cruise_dwell_sec = max(0.5, min(30.0, float(self.DEFAULT_BGM_CRUISE_DWELL_SEC if _raw_cdw is None or _raw_cdw == "" else _raw_cdw)))
                    except (TypeError, ValueError):
                        self.bgm_cruise_dwell_sec = self.DEFAULT_BGM_CRUISE_DWELL_SEC
                    try:
                        _raw_ci = data.get("bgm_cruise_interval_min", self.DEFAULT_BGM_CRUISE_INTERVAL_MIN)
                        self.bgm_cruise_interval_min = max(0.5, min(60.0, float(self.DEFAULT_BGM_CRUISE_INTERVAL_MIN if _raw_ci is None or _raw_ci == "" else _raw_ci)))
                    except (TypeError, ValueError):
                        self.bgm_cruise_interval_min = self.DEFAULT_BGM_CRUISE_INTERVAL_MIN
                    try:
                        _raw_ct = data.get("bgm_connect_timeout_sec", self.DEFAULT_BGM_CONNECT_TIMEOUT_SEC)
                        self.bgm_connect_timeout_sec = max(15, min(300, int(self.DEFAULT_BGM_CONNECT_TIMEOUT_SEC if _raw_ct is None or _raw_ct == "" else _raw_ct)))
                    except (TypeError, ValueError):
                        self.bgm_connect_timeout_sec = self.DEFAULT_BGM_CONNECT_TIMEOUT_SEC
                    _raw_lo = str(data.get("bgm_layout_orientation", self.DEFAULT_BGM_LAYOUT_ORIENTATION) or "horizontal").strip().lower()
                    self.bgm_layout_orientation = "vertical" if _raw_lo == "vertical" else "horizontal"
                    self.reels_title_cards_dir = str(data.get("reels_title_cards_dir", self.DEFAULT_REELS_TITLE_CARDS_DIR) or "").strip()
                    self.reels_phone_cards_dir = str(data.get("reels_phone_cards_dir", self.DEFAULT_REELS_PHONE_CARDS_DIR) or "").strip()
                    self.duet_viral_library_dir = str(data.get("duet_viral_library_dir", self.DEFAULT_DUET_VIRAL_LIBRARY_DIR) or "").strip()
                    self.duet_workspace_dir = str(data.get("duet_workspace_dir", self.DEFAULT_DUET_WORKSPACE_DIR) or "").strip()
                    self.duet_person_default_model = self.normalize_video_model(
                        data.get("duet_person_default_model", self.DEFAULT_DUET_PERSON_MODEL),
                        default=self.DEFAULT_DUET_PERSON_MODEL,
                    )
                    self.duet_person_default_resolution = self.normalize_video_resolution(
                        data.get("duet_person_default_resolution", self.DEFAULT_DUET_PERSON_RESOLUTION),
                        allow_empty=False,
                        allow_head_rule=False,
                        default=self.DEFAULT_DUET_PERSON_RESOLUTION,
                    )
                    self.duet_person_default_duration = self._clamp_int(
                        data.get("duet_person_default_duration", self.DEFAULT_DUET_PERSON_DURATION),
                        3,
                        15,
                        self.DEFAULT_DUET_PERSON_DURATION,
                    )
                    _duet_asp = str(data.get("duet_person_default_aspect", self.DEFAULT_DUET_PERSON_ASPECT) or "").strip()
                    self.duet_person_default_aspect = _duet_asp if _duet_asp in ("9:16", "16:9") else self.DEFAULT_DUET_PERSON_ASPECT
                    _duet_lm = str(data.get("duet_loop_mode", self.DEFAULT_DUET_LOOP_MODE) or "").strip().lower()
                    self.duet_loop_mode = _duet_lm if _duet_lm in ("pingpong", "direct", "crossfade") else self.DEFAULT_DUET_LOOP_MODE
                    _duet_spr = str(data.get("duet_short_phone_rule", self.DEFAULT_DUET_SHORT_PHONE_RULE) or "").strip().lower()
                    self.duet_short_phone_rule = _duet_spr if _duet_spr in ("adaptive_55", "last_8s", "hide") else self.DEFAULT_DUET_SHORT_PHONE_RULE
                    self.duet_flow_browser_group = str(data.get("duet_flow_browser_group", self.DEFAULT_DUET_FLOW_BROWSER_GROUP) or "").strip() or self.DEFAULT_DUET_FLOW_BROWSER_GROUP
                    self.gdrive_cookies_file = str(data.get("gdrive_cookies_file", self.DEFAULT_GDRIVE_COOKIES_FILE) or "").strip()
                    self.browser_dock_enabled = bool(
                        data.get("browser_dock_enabled", self.DEFAULT_BROWSER_DOCK_ENABLED)
                    )
                    from services.browser_dock_manager import BrowserDockSlotManager
                    self.browser_dock_mode = BrowserDockSlotManager.normalize_mode(
                        data.get("browser_dock_mode", self.DEFAULT_BROWSER_DOCK_MODE)
                    )
                    self.browser_dock_zoom_pct = self._clamp_int(
                        data.get("browser_dock_zoom_pct", self.DEFAULT_BROWSER_DOCK_ZOOM_PCT),
                        30,
                        100,
                        self.DEFAULT_BROWSER_DOCK_ZOOM_PCT,
                    )
                    self.ui_scale = round(
                        self._clamp_float(data.get("ui_scale", self.DEFAULT_UI_SCALE), 0.65, 1.75, self.DEFAULT_UI_SCALE),
                        2,
                    )

                    self.project_workspaces = self._normalize_workspaces(
                        data.get("project_workspaces"), self.base_path
                    )
                    raw_active = str(data.get("active_workspace_id") or "").strip()
                    valid_ws_ids = {w["id"] for w in self.project_workspaces}
                    self.active_workspace_id = raw_active if raw_active in valid_ws_ids else self.project_workspaces[0]["id"]
                    active_ws = next((w for w in self.project_workspaces if w["id"] == self.active_workspace_id), None)
                    if active_ws is not None:
                        self.base_path = active_ws.get("base_path", "") or ""
            except Exception as e:
                print(f"Error loading config: {e}")
        if needs_persist_after_load:
            try:
                self.save()
            except Exception:
                pass

    @staticmethod
    def _normalize_workspaces(raw_ws, fallback_base_path=""):
        """Normalizes persisted project workspace definitions while preserving backward compatibility."""
        fallback = str(fallback_base_path or "").strip()
        out = []
        seen_ids = set()
        if isinstance(raw_ws, list):
            for idx, item in enumerate(raw_ws, start=1):
                if not isinstance(item, dict):
                    continue
                ws_id = str(item.get("id") or f"ws_{idx}").strip()
                while not ws_id or ws_id in seen_ids:
                    ws_id = f"ws_{len(out) + 1}_{idx}"
                seen_ids.add(ws_id)
                ws_name = str(item.get("name") or (f"项目管理" if idx == 1 else f"项目管理 {idx}")).strip()
                if not ws_name:
                    ws_name = "项目管理" if idx == 1 else f"项目管理 {idx}"
                ws_path = str(item.get("base_path") or "").strip()
                out.append({"id": ws_id, "name": ws_name, "base_path": ws_path})
        if not out:
            out.append({"id": "ws_1", "name": "项目管理", "base_path": fallback})
        return out

    def save(self):
        """Saves current configuration to .app_config.json without losing existing keys."""
        data = {}
        if self.config_path.exists():
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}

        # Do not persist keys back into .app_config.json if they are managed via .env
        # Encrypt persisted keys with Windows DPAPI (`dpapi:v1:...`); legacy plaintext keys remain seamlessly readable on load.
        gladia_to_save = [] if getattr(self, "_gladia_from_env", False) else [_dpapi_protect_str(k) for k in self.gladia_api_keys]
        eleven_to_save = [] if getattr(self, "_eleven_from_env", False) else [_dpapi_protect_str(k) for k in self.elevenlabs_api_keys]

        # Legacy single-key fields were merged into the key lists on load; drop them so a key
        # removed by the user in settings does not re-appear from the legacy field.
        if not getattr(self, "_gladia_from_env", False):
            data.pop("gladia_api_key", None)
        if not getattr(self, "_eleven_from_env", False):
            data.pop("elevenlabs_api_key", None)

        self.project_workspaces = self._normalize_workspaces(
            getattr(self, "project_workspaces", None), self.base_path
        )
        valid_ws_ids = {w["id"] for w in self.project_workspaces}
        if getattr(self, "active_workspace_id", "") not in valid_ws_ids:
            self.active_workspace_id = self.project_workspaces[0]["id"]
        active_ws = next((w for w in self.project_workspaces if w["id"] == self.active_workspace_id), None)
        if active_ws is not None:
            self.base_path = active_ws.get("base_path", "") or ""

        data.update({
            "base_path": self.base_path if active_ws is not None else (self.base_path or data.get("base_path", "")),
            "project_workspaces": list(self.project_workspaces),
            "active_workspace_id": self.active_workspace_id,
            "max_batch_points": self.max_batch_points,
            "max_subtasks_per_batch": int(getattr(self, "max_subtasks_per_batch", self.DEFAULT_MAX_SUBTASKS_PER_BATCH)),
            "min_segment_chars": self.min_segment_chars,
            "prefer_6_7s_segments": bool(getattr(self, "prefer_6_7s_segments", self.DEFAULT_PREFER_6_7S_SEGMENTS)),
            "resegment_min_sec": int(min(
                self._clamp_int(getattr(self, "resegment_min_sec", self.DEFAULT_RESEGMENT_MIN_SEC), 3, 15, self.DEFAULT_RESEGMENT_MIN_SEC),
                self._clamp_int(getattr(self, "resegment_max_sec", self.DEFAULT_RESEGMENT_MAX_SEC), 3, 15, self.DEFAULT_RESEGMENT_MAX_SEC),
            )),
            "resegment_max_sec": int(max(
                self._clamp_int(getattr(self, "resegment_min_sec", self.DEFAULT_RESEGMENT_MIN_SEC), 3, 15, self.DEFAULT_RESEGMENT_MIN_SEC),
                self._clamp_int(getattr(self, "resegment_max_sec", self.DEFAULT_RESEGMENT_MAX_SEC), 3, 15, self.DEFAULT_RESEGMENT_MAX_SEC),
            )),
            "edge_extra_duration": getattr(self, "edge_extra_duration", self.DEFAULT_EDGE_EXTRA_DURATION),
            "forced_split_marker": self.forced_split_marker,
            "char_duration_rules": self.char_duration_rules,
            "duration_points_rules": self.duration_points_rules,
            "duration_points_rules_360p": self.get_duration_points_rules_360p(),
            "model_char_duration_rules": dict(getattr(self, "model_char_duration_rules", None) or {}),
            "model_duration_points_rules": dict(getattr(self, "model_duration_points_rules", None) or {}),
            "omni_rules_v2_15_synced": True,
            "omni_rules_v2_17_synced": True,
            "veo_lite_tier_v2_20_synced": True,
            "custom_flow_voices": self.normalize_custom_flow_voices(getattr(self, "custom_flow_voices", None)),
            "gladia_api_keys": gladia_to_save,
            "elevenlabs_api_keys": eleven_to_save,
            "speech_language": self.speech_language,
            "breath_pad_before": round(float(getattr(self, "breath_pad_before", self.DEFAULT_BREATH_PAD_BEFORE)), 3),
            "breath_pad_after": round(float(getattr(self, "breath_pad_after", self.DEFAULT_BREATH_PAD_AFTER)), 3),
            "verify_parallel_tasks": int(getattr(self, "verify_parallel_tasks", self.DEFAULT_VERIFY_PARALLEL_TASKS)),
            "verify_parallel_segments": int(getattr(self, "verify_parallel_segments", self.DEFAULT_VERIFY_PARALLEL_SEGMENTS)),
            "splice_parallel_tasks": int(getattr(self, "splice_parallel_tasks", self.DEFAULT_SPLICE_PARALLEL_TASKS)),
            "enable_plugin_server": self.enable_plugin_server,
            "plugin_server_port": self.plugin_server_port,
            "enable_end_frame": self.enable_end_frame,
            "task_interval": self.task_interval,
            "use_fixed_wait_interval": bool(
                getattr(self, "use_fixed_wait_interval", self.DEFAULT_USE_FIXED_WAIT_INTERVAL)
            ),
            "fixed_wait_interval": self._clamp_int(
                getattr(self, "fixed_wait_interval", self.DEFAULT_FIXED_WAIT_INTERVAL),
                1,
                600,
                self.DEFAULT_FIXED_WAIT_INTERVAL,
            ),
            "default_generation_mode": self.default_generation_mode,
            "default_aspect_ratio": self.default_aspect_ratio,
            "batch_default_aspect_ratio": getattr(self, "batch_default_aspect_ratio", self.DEFAULT_BATCH_ASPECT_RATIO),
            "default_video_model": self.default_video_model,
            "default_video_resolution": self.normalize_video_resolution(
                getattr(self, "default_video_resolution", self.DEFAULT_VIDEO_RESOLUTION),
                allow_head_rule=True,
                default=self.DEFAULT_VIDEO_RESOLUTION,
            ),
            "default_head_720p_count": self._clamp_int(
                getattr(self, "default_head_720p_count", self.DEFAULT_HEAD_720P_COUNT),
                0,
                100,
                self.DEFAULT_HEAD_720P_COUNT,
            ),
            "batch_generate_dir": str(getattr(self, "batch_generate_dir", self.DEFAULT_BATCH_GENERATE_DIR) or "").strip(),
            "batch_browser_download_dir": str(
                getattr(self, "batch_browser_download_dir", self.DEFAULT_BATCH_BROWSER_DOWNLOAD_DIR) or ""
            ).strip(),
            "import_columns": list(self.import_columns) if getattr(self, "import_columns", None) else list(self.DEFAULT_IMPORT_COLUMNS),
            "gpt_import_columns": (
                list(self.gpt_import_columns)
                if getattr(self, "gpt_import_columns", None)
                else list(self.DEFAULT_GPT_IMPORT_COLUMNS)
            ),
            "theme_mode": getattr(self, "theme_mode", self.DEFAULT_THEME_MODE),
            "custom_extension_dir": getattr(self, "custom_extension_dir", "") or data.get("custom_extension_dir", ""),
            "story_root_dir": getattr(self, "story_root_dir", self.DEFAULT_STORY_ROOT_DIR),
            "rh_model": getattr(self, "rh_model", self.DEFAULT_RH_MODEL),
            "rh_mode": getattr(self, "rh_mode", self.DEFAULT_RH_MODE),
            "rh_aspect_ratio": getattr(self, "rh_aspect_ratio", self.DEFAULT_RH_ASPECT_RATIO),
            "rh_resolution": getattr(self, "rh_resolution", self.DEFAULT_RH_RESOLUTION),
            "rh_res_default_1080p_migrated": True,
            "rh_cruise_dwell": round(self._clamp_float(getattr(self, "rh_cruise_dwell", self.DEFAULT_RH_CRUISE_DWELL), 0.5, 30.0, self.DEFAULT_RH_CRUISE_DWELL), 2),
            "rh_cruise_interval": round(self._clamp_float(getattr(self, "rh_cruise_interval", self.DEFAULT_RH_CRUISE_INTERVAL), 0.5, 180.0, self.DEFAULT_RH_CRUISE_INTERVAL), 2),
            "rh_auto_cruise": bool(getattr(self, "rh_auto_cruise", self.DEFAULT_RH_AUTO_CRUISE)),
            "rh_hosted_orientation": getattr(self, "rh_hosted_orientation", self.DEFAULT_RH_HOSTED_ORIENTATION),
            "story_flow_model": getattr(self, "story_flow_model", self.DEFAULT_STORY_FLOW_MODEL),
            "story_flow_aspect_ratio": getattr(self, "story_flow_aspect_ratio", self.DEFAULT_STORY_FLOW_ASPECT_RATIO),
            "story_flow_resolution": getattr(self, "story_flow_resolution", self.DEFAULT_STORY_FLOW_RESOLUTION),
            "story_rh_browser_group": getattr(self, "story_rh_browser_group", self.DEFAULT_STORY_RH_BROWSER_GROUP),
            "story_flow_browser_group": getattr(self, "story_flow_browser_group", self.DEFAULT_STORY_FLOW_BROWSER_GROUP),
            "story_pixverse_browser_group": getattr(self, "story_pixverse_browser_group", self.DEFAULT_STORY_PIXVERSE_BROWSER_GROUP),
            "story_dola_browser_group": getattr(self, "story_dola_browser_group", self.DEFAULT_STORY_DOLA_BROWSER_GROUP),
            "story_muse_browser_group": getattr(self, "story_muse_browser_group", self.DEFAULT_STORY_MUSE_BROWSER_GROUP),
            "story_wave_size": max(1, min(50, int(getattr(self, "story_wave_size", self.DEFAULT_STORY_WAVE_SIZE) or self.DEFAULT_STORY_WAVE_SIZE))),
            "story_flow_wave_size": max(1, min(20, int(getattr(self, "story_flow_wave_size", self.DEFAULT_STORY_FLOW_WAVE_SIZE) or self.DEFAULT_STORY_FLOW_WAVE_SIZE))),
            "story_pixverse_wave_size": max(1, min(50, int(getattr(self, "story_pixverse_wave_size", self.DEFAULT_STORY_PIXVERSE_WAVE_SIZE) or self.DEFAULT_STORY_PIXVERSE_WAVE_SIZE))),
            "story_dola_wave_size": max(1, min(30, int(getattr(self, "story_dola_wave_size", self.DEFAULT_STORY_DOLA_WAVE_SIZE) or self.DEFAULT_STORY_DOLA_WAVE_SIZE))),
            "story_muse_wave_size": max(1, min(20, int(getattr(self, "story_muse_wave_size", self.DEFAULT_STORY_MUSE_WAVE_SIZE) or self.DEFAULT_STORY_MUSE_WAVE_SIZE))),
            "dola_cooldown_days": max(1, min(30, int(getattr(self, "dola_cooldown_days", self.DEFAULT_DOLA_COOLDOWN_DAYS) or self.DEFAULT_DOLA_COOLDOWN_DAYS))),
            "muse_cooldown_hours": max(1, min(168, int(getattr(self, "muse_cooldown_hours", self.DEFAULT_MUSE_COOLDOWN_HOURS) or self.DEFAULT_MUSE_COOLDOWN_HOURS))),
            "hosted_engine": str(getattr(self, "hosted_engine", self.DEFAULT_HOSTED_ENGINE) or self.DEFAULT_HOSTED_ENGINE),
            "dola_keyframe_policy": str(getattr(self, "dola_keyframe_policy", self.DEFAULT_DOLA_KEYFRAME_POLICY) or self.DEFAULT_DOLA_KEYFRAME_POLICY),
            "story_mixed_res_720p": bool(getattr(self, "story_mixed_res_720p", self.DEFAULT_STORY_MIXED_RES_720P)),
            "story_flow_max_points": max(0, min(10000, int(getattr(self, "story_flow_max_points", self.DEFAULT_STORY_FLOW_MAX_POINTS) if getattr(self, "story_flow_max_points", None) is not None else self.DEFAULT_STORY_FLOW_MAX_POINTS))),
            "story_flow_max_points_default_v2": True,
            "story_flow_allow_pro_fallback": bool(getattr(self, "story_flow_allow_pro_fallback", self.DEFAULT_STORY_FLOW_ALLOW_PRO_FALLBACK)),
            "story_adopt_root_dir": str(getattr(self, "story_adopt_root_dir", self.DEFAULT_STORY_ADOPT_ROOT_DIR) or "").strip(),
            "story_export_root_dir": str(getattr(self, "story_export_root_dir", self.DEFAULT_STORY_EXPORT_ROOT_DIR) or "").strip(),
            "story_wave_timeout": max(10, min(300, int(getattr(self, "story_wave_timeout", self.DEFAULT_STORY_WAVE_TIMEOUT) or self.DEFAULT_STORY_WAVE_TIMEOUT))),
            "story_wave_auto_close": bool(getattr(self, "story_wave_auto_close", self.DEFAULT_STORY_WAVE_AUTO_CLOSE)),
            "story_wave_all_projects": bool(getattr(self, "story_wave_all_projects", self.DEFAULT_STORY_WAVE_ALL_PROJECTS)),
            "story_step6_strategy": dict(getattr(self, "story_step6_strategy", self.DEFAULT_STORY_STEP6_STRATEGY) or self.DEFAULT_STORY_STEP6_STRATEGY),
            "muse_sheet_url": str(getattr(self, "muse_sheet_url", self.DEFAULT_MUSE_SHEET_URL) or "").strip(),
            "muse_sheet_tab": str(getattr(self, "muse_sheet_tab", self.DEFAULT_MUSE_SHEET_TAB) or "").strip() or self.DEFAULT_MUSE_SHEET_TAB,
            "muse_drive_root_url": str(getattr(self, "muse_drive_root_url", self.DEFAULT_MUSE_DRIVE_ROOT_URL) or "").strip(),
            "muse_default_model": str(getattr(self, "muse_default_model", self.DEFAULT_MUSE_DEFAULT_MODEL) or "").strip(),
            "muse_sheet_auto_poll": bool(getattr(self, "muse_sheet_auto_poll", self.DEFAULT_MUSE_SHEET_AUTO_POLL)),
            "muse_sheet_poll_minutes": max(1, min(120, int(getattr(self, "muse_sheet_poll_minutes", self.DEFAULT_MUSE_SHEET_POLL_MINUTES) or self.DEFAULT_MUSE_SHEET_POLL_MINUTES))),
            "muse_exec_mode": (
                str(getattr(self, "muse_exec_mode", self.DEFAULT_MUSE_EXEC_MODE) or "").strip().lower()
                if str(getattr(self, "muse_exec_mode", self.DEFAULT_MUSE_EXEC_MODE) or "").strip().lower() in ("direct", "fast_async", "sheet_patrol")
                else self.DEFAULT_MUSE_EXEC_MODE
            ),
            "muse_fast_sheet_tab": str(getattr(self, "muse_fast_sheet_tab", self.DEFAULT_MUSE_FAST_SHEET_TAB) or "").strip() or self.DEFAULT_MUSE_FAST_SHEET_TAB,
            "muse_cloud_provider": (
                str(getattr(self, "muse_cloud_provider", self.DEFAULT_MUSE_CLOUD_PROVIDER) or "").strip().lower()
                if str(getattr(self, "muse_cloud_provider", self.DEFAULT_MUSE_CLOUD_PROVIDER) or "").strip().lower() in ("cloudflare_r2", "google_drive")
                else self.DEFAULT_MUSE_CLOUD_PROVIDER
            ),
            "muse_r2_worker_url": str(getattr(self, "muse_r2_worker_url", self.DEFAULT_MUSE_R2_WORKER_URL) or "").strip() or self.DEFAULT_MUSE_R2_WORKER_URL,
            "muse_r2_signing_key": str(getattr(self, "muse_r2_signing_key", self.DEFAULT_MUSE_R2_SIGNING_KEY) or "").strip(),
            "muse_drive_output_url": str(getattr(self, "muse_drive_output_url", self.DEFAULT_MUSE_DRIVE_OUTPUT_URL) or "").strip(),
            "muse_fast_observe_sec": max(5, min(60, int(getattr(self, "muse_fast_observe_sec", self.DEFAULT_MUSE_FAST_OBSERVE_SEC) or self.DEFAULT_MUSE_FAST_OBSERVE_SEC))),
            "muse_fast_send_nudge": bool(getattr(self, "muse_fast_send_nudge", self.DEFAULT_MUSE_FAST_SEND_NUDGE)),
            "muse_fast_nudge_text": str(getattr(self, "muse_fast_nudge_text", self.DEFAULT_MUSE_FAST_NUDGE_TEXT) or "").strip() or self.DEFAULT_MUSE_FAST_NUDGE_TEXT,
            "muse_fast_timeout_min": max(10, min(180, int(getattr(self, "muse_fast_timeout_min", self.DEFAULT_MUSE_FAST_TIMEOUT_MIN) or self.DEFAULT_MUSE_FAST_TIMEOUT_MIN))),
            "atlas_root_dir": str(getattr(self, "atlas_root_dir", self.DEFAULT_ATLAS_ROOT_DIR) or "").strip(),
            "gpt_import_auto_start_ai": bool(getattr(self, "gpt_import_auto_start_ai", self.DEFAULT_GPT_IMPORT_AUTO_START_AI)),
            "gpt_import_atlas_mode": (
                str(getattr(self, "gpt_import_atlas_mode", self.DEFAULT_GPT_IMPORT_ATLAS_MODE) or "").strip().lower()
                if str(getattr(self, "gpt_import_atlas_mode", self.DEFAULT_GPT_IMPORT_ATLAS_MODE) or "").strip().lower() in ("ai_auto", "manual", "none")
                else self.DEFAULT_GPT_IMPORT_ATLAS_MODE
            ),
            "gpt_import_atlas_max_cards": max(1, min(5, self.DEFAULT_GPT_IMPORT_ATLAS_MAX_CARDS if getattr(self, "gpt_import_atlas_max_cards", None) is None else int(getattr(self, "gpt_import_atlas_max_cards")))),
            "bgm_library_dir": str(getattr(self, "bgm_library_dir", self.DEFAULT_BGM_LIBRARY_DIR) or "").strip(),
            "bgm_browser_group": str(getattr(self, "bgm_browser_group", self.DEFAULT_BGM_BROWSER_GROUP) or self.DEFAULT_BGM_BROWSER_GROUP).strip(),
            "bgm_max_concurrency": max(1, min(12, self.DEFAULT_BGM_MAX_CONCURRENCY if getattr(self, "bgm_max_concurrency", None) is None else int(getattr(self, "bgm_max_concurrency")))),
            "bgm_launch_warmup_sec": max(0, min(120, self.DEFAULT_BGM_LAUNCH_WARMUP_SEC if getattr(self, "bgm_launch_warmup_sec", None) is None else int(getattr(self, "bgm_launch_warmup_sec")))),
            "bgm_max_retries": max(0, min(5, self.DEFAULT_BGM_MAX_RETRIES if getattr(self, "bgm_max_retries", None) is None else int(getattr(self, "bgm_max_retries")))),
            "bgm_max_tasks_per_browser": max(0, min(50, self.DEFAULT_BGM_MAX_TASKS_PER_BROWSER if getattr(self, "bgm_max_tasks_per_browser", None) is None else int(getattr(self, "bgm_max_tasks_per_browser")))),
            "bgm_auto_close_window": bool(getattr(self, "bgm_auto_close_window", self.DEFAULT_BGM_AUTO_CLOSE_WINDOW)),
            "bgm_activate_on_dispatch": bool(getattr(self, "bgm_activate_on_dispatch", self.DEFAULT_BGM_ACTIVATE_ON_DISPATCH)),
            "bgm_auto_cruise": bool(getattr(self, "bgm_auto_cruise", self.DEFAULT_BGM_AUTO_CRUISE)),
            "bgm_cruise_dwell_sec": max(0.5, min(30.0, float(self.DEFAULT_BGM_CRUISE_DWELL_SEC if getattr(self, "bgm_cruise_dwell_sec", None) is None else getattr(self, "bgm_cruise_dwell_sec")))),
            "bgm_cruise_interval_min": max(0.5, min(60.0, float(self.DEFAULT_BGM_CRUISE_INTERVAL_MIN if getattr(self, "bgm_cruise_interval_min", None) is None else getattr(self, "bgm_cruise_interval_min")))),
            "bgm_connect_timeout_sec": max(15, min(300, int(self.DEFAULT_BGM_CONNECT_TIMEOUT_SEC if getattr(self, "bgm_connect_timeout_sec", None) is None else getattr(self, "bgm_connect_timeout_sec")))),
            "bgm_layout_orientation": "vertical" if str(getattr(self, "bgm_layout_orientation", self.DEFAULT_BGM_LAYOUT_ORIENTATION) or "horizontal").strip().lower() == "vertical" else "horizontal",
            "reels_title_cards_dir": str(getattr(self, "reels_title_cards_dir", self.DEFAULT_REELS_TITLE_CARDS_DIR) or "").strip(),
            "reels_phone_cards_dir": str(getattr(self, "reels_phone_cards_dir", self.DEFAULT_REELS_PHONE_CARDS_DIR) or "").strip(),
            "duet_viral_library_dir": str(getattr(self, "duet_viral_library_dir", self.DEFAULT_DUET_VIRAL_LIBRARY_DIR) or "").strip(),
            "duet_workspace_dir": str(getattr(self, "duet_workspace_dir", self.DEFAULT_DUET_WORKSPACE_DIR) or "").strip(),
            "duet_person_default_model": self.normalize_video_model(
                getattr(self, "duet_person_default_model", self.DEFAULT_DUET_PERSON_MODEL),
                default=self.DEFAULT_DUET_PERSON_MODEL,
            ),
            "duet_person_default_resolution": self.normalize_video_resolution(
                getattr(self, "duet_person_default_resolution", self.DEFAULT_DUET_PERSON_RESOLUTION),
                allow_empty=False,
                allow_head_rule=False,
                default=self.DEFAULT_DUET_PERSON_RESOLUTION,
            ),
            "duet_person_default_duration": self._clamp_int(
                getattr(self, "duet_person_default_duration", self.DEFAULT_DUET_PERSON_DURATION),
                3,
                15,
                self.DEFAULT_DUET_PERSON_DURATION,
            ),
            "duet_person_default_aspect": (
                str(getattr(self, "duet_person_default_aspect", self.DEFAULT_DUET_PERSON_ASPECT) or "").strip()
                if str(getattr(self, "duet_person_default_aspect", self.DEFAULT_DUET_PERSON_ASPECT) or "").strip() in ("9:16", "16:9")
                else self.DEFAULT_DUET_PERSON_ASPECT
            ),
            "duet_loop_mode": (
                str(getattr(self, "duet_loop_mode", self.DEFAULT_DUET_LOOP_MODE) or "").strip().lower()
                if str(getattr(self, "duet_loop_mode", self.DEFAULT_DUET_LOOP_MODE) or "").strip().lower() in ("pingpong", "direct", "crossfade")
                else self.DEFAULT_DUET_LOOP_MODE
            ),
            "duet_short_phone_rule": (
                str(getattr(self, "duet_short_phone_rule", self.DEFAULT_DUET_SHORT_PHONE_RULE) or "").strip().lower()
                if str(getattr(self, "duet_short_phone_rule", self.DEFAULT_DUET_SHORT_PHONE_RULE) or "").strip().lower() in ("adaptive_55", "last_8s", "hide")
                else self.DEFAULT_DUET_SHORT_PHONE_RULE
            ),
            "duet_flow_browser_group": str(getattr(self, "duet_flow_browser_group", self.DEFAULT_DUET_FLOW_BROWSER_GROUP) or self.DEFAULT_DUET_FLOW_BROWSER_GROUP).strip(),
            "gdrive_cookies_file": str(getattr(self, "gdrive_cookies_file", self.DEFAULT_GDRIVE_COOKIES_FILE) or "").strip(),
            "browser_dock_enabled": bool(getattr(self, "browser_dock_enabled", self.DEFAULT_BROWSER_DOCK_ENABLED)),
            "browser_dock_mode": __import__(
                "services.browser_dock_manager", fromlist=["BrowserDockSlotManager"]
            ).BrowserDockSlotManager.normalize_mode(
                getattr(self, "browser_dock_mode", self.DEFAULT_BROWSER_DOCK_MODE)
            ),
            "browser_dock_zoom_pct": self._clamp_int(
                getattr(self, "browser_dock_zoom_pct", self.DEFAULT_BROWSER_DOCK_ZOOM_PCT),
                30,
                100,
                self.DEFAULT_BROWSER_DOCK_ZOOM_PCT,
            ),
            "ui_scale": round(self._clamp_float(getattr(self, "ui_scale", self.DEFAULT_UI_SCALE), 0.65, 1.75, self.DEFAULT_UI_SCALE), 2),
        })
        try:
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=4, ensure_ascii=False)
            try:
                st = self.config_path.stat()
                self._last_loaded_stat = (int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))), int(st.st_size))
            except OSError:
                self._last_loaded_stat = None
            return True
        except Exception as e:
            print(f"Error saving config: {e}")
            return False

    def reset_to_defaults(self):
        self.max_batch_points = self.DEFAULT_MAX_BATCH_POINTS
        self.max_subtasks_per_batch = self.DEFAULT_MAX_SUBTASKS_PER_BATCH
        self.min_segment_chars = self.DEFAULT_MIN_SEGMENT_CHARS
        self.prefer_6_7s_segments = self.DEFAULT_PREFER_6_7S_SEGMENTS
        self.resegment_min_sec = self.DEFAULT_RESEGMENT_MIN_SEC
        self.resegment_max_sec = self.DEFAULT_RESEGMENT_MAX_SEC
        self.edge_extra_duration = self.DEFAULT_EDGE_EXTRA_DURATION
        self.char_duration_rules = [dict(r) for r in self.DEFAULT_CHAR_DURATION_RULES]
        self.duration_points_rules = [dict(r) for r in self.DEFAULT_DURATION_POINTS_RULES]
        self.duration_points_rules_360p = [dict(r) for r in self.DEFAULT_DURATION_POINTS_RULES_360P]
        self.model_char_duration_rules = {}
        self.model_duration_points_rules = {}
        self.enable_end_frame = getattr(self, "DEFAULT_ENABLE_END_FRAME", False)
        self.task_interval = self.DEFAULT_TASK_INTERVAL
        self.use_fixed_wait_interval = self.DEFAULT_USE_FIXED_WAIT_INTERVAL
        self.fixed_wait_interval = self.DEFAULT_FIXED_WAIT_INTERVAL
        self.default_generation_mode = self.DEFAULT_GENERATION_MODE
        self.default_aspect_ratio = self.DEFAULT_ASPECT_RATIO
        self.batch_default_aspect_ratio = self.DEFAULT_BATCH_ASPECT_RATIO
        self.default_video_model = self.DEFAULT_VIDEO_MODEL
        self.default_video_resolution = self.DEFAULT_VIDEO_RESOLUTION
        self.default_head_720p_count = self.DEFAULT_HEAD_720P_COUNT
        self.batch_generate_dir = self.DEFAULT_BATCH_GENERATE_DIR
        self.batch_browser_download_dir = self.DEFAULT_BATCH_BROWSER_DOWNLOAD_DIR
        self.import_columns = list(self.DEFAULT_IMPORT_COLUMNS)
        self.gpt_import_columns = list(self.DEFAULT_GPT_IMPORT_COLUMNS)
        self.breath_pad_before = self.DEFAULT_BREATH_PAD_BEFORE
        self.breath_pad_after = self.DEFAULT_BREATH_PAD_AFTER
        self.browser_dock_enabled = self.DEFAULT_BROWSER_DOCK_ENABLED
        self.browser_dock_mode = self.DEFAULT_BROWSER_DOCK_MODE
        self.browser_dock_zoom_pct = self.DEFAULT_BROWSER_DOCK_ZOOM_PCT
        self.save()

    @staticmethod
    def _normalize_key_list(*sources) -> list:
        """Merges API keys from lists / comma- or newline-separated strings into a de-duplicated list
        (order preserved). Used for backward-compatible loading of single-key and multi-key configs."""
        keys = []
        seen = set()
        for src in sources:
            if not src:
                continue
            if isinstance(src, str):
                items = src.replace(",", "\n").splitlines()
            elif isinstance(src, (list, tuple)):
                items = []
                for it in src:
                    if isinstance(it, str):
                        items.extend(it.replace(",", "\n").splitlines())
            else:
                continue
            for k in items:
                k = str(k).strip().strip("'\"").strip()
                if not k:
                    continue
                if k.startswith(_DPAPI_KEY_PREFIX):
                    dec = _dpapi_unprotect_str(k)
                    if not dec:
                        continue
                    k = dec.strip()
                if k and k not in seen:
                    seen.add(k)
                    keys.append(k)
        return keys

    @staticmethod
    def _clamp_int(value, lo, hi, default):
        try:
            return max(lo, min(hi, int(value)))
        except (ValueError, TypeError):
            return default

    @staticmethod
    def _clamp_float(value, lo, hi, default):
        try:
            return max(lo, min(hi, float(value)))
        except (ValueError, TypeError):
            return default

    @classmethod
    def normalize_video_resolution(
        cls,
        value,
        *,
        allow_empty: bool = False,
        allow_head_rule: bool = False,
        default: str = "720p",
    ) -> str:
        """Normalizes Flow video resolution values to canonical '720p', '360p', 'head_720p', or ''."""
        raw = str(value or "").strip().lower()
        if not raw:
            return "" if allow_empty else default
        if raw in ("follow", "inherit", "default", "auto", "rule", "global", "跟随", "跟随全局", "跟随规则", "遵循规则设置"):
            return "" if allow_empty else default
        if allow_head_rule and raw in ("head_720p", "head720p", "head", "first_n_720p", "prefix_720p", "mixed_head_720p"):
            return "head_720p"
        if "360" in raw or raw in ("sd", "low", "fast"):
            return "360p"
        if "720" in raw or raw in ("hd", "high"):
            return "720p"
        return "" if allow_empty else default

    @classmethod
    def to_flow_resolution_code(cls, value) -> str:
        """Converts canonical resolution ('360p' / '720p') to Flow extension code ('VIDEO_RESOLUTION_360P' / 'VIDEO_RESOLUTION_720P')."""
        norm = cls.normalize_video_resolution(value, allow_empty=False, allow_head_rule=False, default=cls.DEFAULT_VIDEO_RESOLUTION)
        return "VIDEO_RESOLUTION_360P" if norm == "360p" else "VIDEO_RESOLUTION_720P"

    @classmethod
    def is_360p_resolution(cls, value) -> bool:
        """Returns True if `value` represents 360p (e.g. '360p', '360P', 'VIDEO_RESOLUTION_360P')."""
        return cls.normalize_video_resolution(
            value, allow_empty=True, allow_head_rule=False, default=""
        ) == "360p"

    @classmethod
    def resolve_segment_resolution(cls, seg, seg_index: int = 0, project_model=None, config_manager=None) -> str:
        """Resolves effective Flow video resolution ('720p' or '360p') for a segment.
        Precedence:
        1. Per-segment explicit override: seg['resolution'] in ('720p', '360p')
        2. Per-project override: project_model.selected_resolution ('720p' | '360p' | 'head_720p' + head_720p_count)
        3. Global default rule: config_manager.default_video_resolution ('720p' | '360p' | 'head_720p' + default_head_720p_count)
        4. Hard fallback: '720p'
        """
        idx = max(0, int(seg_index or 0))
        if isinstance(seg, dict):
            seg_res = cls.normalize_video_resolution(seg.get("resolution"), allow_empty=True, allow_head_rule=False, default="")
            if seg_res in ("720p", "360p"):
                return seg_res

        if project_model is not None:
            proj_raw = (
                project_model.get("selected_resolution") if isinstance(project_model, dict)
                else getattr(project_model, "selected_resolution", "")
            )
            proj_policy = cls.normalize_video_resolution(proj_raw, allow_empty=True, allow_head_rule=True, default="")
            if proj_policy == "720p":
                return "720p"
            if proj_policy == "360p":
                return "360p"
            if proj_policy == "head_720p":
                raw_n = (
                    project_model.get("head_720p_count", cls.DEFAULT_HEAD_720P_COUNT) if isinstance(project_model, dict)
                    else getattr(project_model, "head_720p_count", cls.DEFAULT_HEAD_720P_COUNT)
                )
                n = cls._clamp_int(raw_n, 0, 100, cls.DEFAULT_HEAD_720P_COUNT)
                return "720p" if idx < n else "360p"

        if config_manager is not None:
            glob_policy = cls.normalize_video_resolution(
                getattr(config_manager, "default_video_resolution", cls.DEFAULT_VIDEO_RESOLUTION),
                allow_empty=False,
                allow_head_rule=True,
                default=cls.DEFAULT_VIDEO_RESOLUTION,
            )
            if glob_policy == "360p":
                return "360p"
            if glob_policy == "head_720p":
                n = cls._clamp_int(
                    getattr(config_manager, "default_head_720p_count", cls.DEFAULT_HEAD_720P_COUNT),
                    0,
                    100,
                    cls.DEFAULT_HEAD_720P_COUNT,
                )
                return "720p" if idx < n else "360p"

        return cls.DEFAULT_VIDEO_RESOLUTION

    @classmethod
    def describe_resolution_policy(cls, policy: str, head_count: int = 3) -> str:
        norm = cls.normalize_video_resolution(policy, allow_empty=True, allow_head_rule=True, default="")
        n = cls._clamp_int(head_count, 0, 100, cls.DEFAULT_HEAD_720P_COUNT)
        if norm == "360p":
            return "全部 360p"
        if norm == "head_720p":
            return f"前 {n} 句 720p，其余 360p"
        if norm == "720p":
            return "全部 720p"
        return "跟随全局"

    @classmethod
    def format_resolution_summary(cls, tasks: list) -> str:
        c720 = 0
        c360 = 0
        for t in (tasks or []):
            if not isinstance(t, dict):
                continue
            r = cls.normalize_video_resolution(
                t.get("resolution") or t.get("_resolution_label"),
                allow_empty=False,
                allow_head_rule=False,
                default=cls.DEFAULT_VIDEO_RESOLUTION,
            )
            if r == "360p":
                c360 += 1
            else:
                c720 += 1
        if c720 and c360:
            return f"混合（720p × {c720} + 360p × {c360}）"
        if c360 and not c720:
            return f"全部 360p（{c360} 条）"
        if c720:
            return f"全部 720p（{c720} 条）"
        return "720p"

    def get_speech_keys(self, engine: str = "gladia") -> list:
        """Returns the configured API key list for the given speech engine ("gladia" / "elevenlabs")."""
        if engine == "elevenlabs":
            return list(self.elevenlabs_api_keys or [])
        return list(self.gladia_api_keys or [])

    @classmethod
    def _derive_veo_lite_char_rules(cls, source_rules=None) -> list[dict]:
        """Builds clean 4/6/8s char rules for Ultra Veo 3.1 Lite & Lower Priority, inheriting user's 4/6/8s limits if present."""
        by_dur = {}
        for r in (source_rules or []):
            if isinstance(r, dict):
                try:
                    d = int(r.get("duration", 0))
                    mc = int(r.get("max_chars", 0))
                    if d in (4, 6, 8) and mc > 0:
                        by_dur[d] = mc
                except (TypeError, ValueError):
                    pass
        out = []
        for default_r in cls.VEO_3_1_LITE_ULTRA_CHAR_DURATION_RULES:
            d = default_r["duration"]
            out.append({"max_chars": by_dur.get(d, default_r["max_chars"]), "duration": d})
        out.sort(key=lambda x: x["max_chars"])
        return out

    @classmethod
    def _derive_veo_lite_fixed_char_rules(cls, source_rules=None) -> list[dict]:
        """Builds fixed-8s char rule for Non-Ultra Veo 3.1 Lite, preserving user's 8s max_chars if present."""
        max_8 = 130
        for r in (source_rules or []):
            if isinstance(r, dict):
                try:
                    if int(r.get("duration", 0)) == 8 and int(r.get("max_chars", 0)) > 0:
                        max_8 = int(r["max_chars"])
                except (TypeError, ValueError):
                    pass
        return [{"max_chars": max_8, "duration": 8}]

    def get_char_duration_rules(self, model=None) -> list[dict]:
        """Returns the effective char_count -> duration rules for the active (or specified) model.
        - Non-Ultra Veo 3.1 - Lite (veo_3_1_lite): fixed 8s tier
        - Ultra Veo 3.1 - Lite (veo_3_1_lite_ultra) & Lower Priority: discrete 4s / 6s / 8s tiers."""
        eff_model = model or getattr(self, "default_video_model", self.DEFAULT_VIDEO_MODEL)
        eff_key = self.model_rule_profile_key(eff_model)
        cur_key = self.model_rule_profile_key(getattr(self, "default_video_model", self.DEFAULT_VIDEO_MODEL))
        is_fixed_lite = self.is_veo_3_1_lite_fixed_model(eff_model)
        is_lite = self.is_veo_3_1_lite_model(eff_model)

        saved_map = getattr(self, "model_char_duration_rules", None) or {}
        if eff_key == cur_key:
            rules = list(self.char_duration_rules or [])
        elif eff_key in saved_map:
            rules = [dict(r) for r in saved_map[eff_key]]
        elif is_lite and not is_fixed_lite and "veo_3_1_lite_ultra" in saved_map:
            rules = [dict(r) for r in saved_map["veo_3_1_lite_ultra"]]
        elif is_lite and not is_fixed_lite and "veo_3_1_lite_low_priority" in saved_map:
            rules = [dict(r) for r in saved_map["veo_3_1_lite_low_priority"]]
        else:
            rules = self.default_char_rules_for_model(eff_model)

        if is_fixed_lite:
            durs = {int(r.get("duration", 0)) for r in rules if isinstance(r, dict)}
            if durs != {8}:
                rules = self._derive_veo_lite_fixed_char_rules(rules)
        elif is_lite:
            durs = {int(r.get("duration", 0)) for r in rules if isinstance(r, dict)}
            if not rules or not durs.issubset({4, 6, 8}):
                rules = self._derive_veo_lite_char_rules(rules)
        if not rules:
            rules = self.default_char_rules_for_model(eff_model)
        return sorted(rules, key=lambda x: int(x.get("max_chars", 0)))

    @classmethod
    def default_points_rules_360p(cls) -> list[dict]:
        """Returns the default 360P duration -> points cost table (Omni 1.2 3~15s)."""
        return [dict(r) for r in cls.OMNI_1_2_DURATION_POINTS_RULES_360P]

    def get_duration_points_rules_360p(self) -> list[dict]:
        """Returns the effective 360P duration -> points cost rules (3~15s), falling back to defaults if empty."""
        raw = getattr(self, "duration_points_rules_360p", None)
        cleaned = []
        if isinstance(raw, list):
            for r in raw:
                if isinstance(r, dict):
                    try:
                        du, pt = int(r.get("duration", 0)), int(r.get("points", 0))
                        if du > 0 and pt >= 0:
                            cleaned.append({"duration": du, "points": pt})
                    except (TypeError, ValueError):
                        pass
        if not cleaned:
            cleaned = self.default_points_rules_360p()
        return sorted(cleaned, key=lambda x: int(x["duration"]))

    def get_duration_points_rules(self, model=None, resolution=None) -> list[dict]:
        """Returns the effective duration -> points cost rules for the active (or specified) model and resolution."""
        eff_model = model or getattr(self, "default_video_model", self.DEFAULT_VIDEO_MODEL)
        if self.is_free_video_model(eff_model):
            return [dict(r) for r in self.VEO_3_1_LITE_LOW_PRIORITY_DURATION_POINTS_RULES]
        if self.is_360p_resolution(resolution) and not self.is_veo_3_1_lite_model(eff_model):
            return self.get_duration_points_rules_360p()
        eff_key = self.model_rule_profile_key(eff_model)
        cur_key = self.model_rule_profile_key(getattr(self, "default_video_model", self.DEFAULT_VIDEO_MODEL))
        saved_map = getattr(self, "model_duration_points_rules", None) or {}
        if eff_key == cur_key:
            rules = list(self.duration_points_rules or [])
            if eff_key == "veo_3_1_lite":
                durs = {int(r.get("duration", 0)) for r in rules if isinstance(r, dict)}
                if durs != {8}:
                    rules = self.default_points_rules_for_model(eff_model)
            elif eff_key == "veo_3_1_lite_ultra":
                durs = {int(r.get("duration", 0)) for r in rules if isinstance(r, dict)}
                if not rules or not durs.issubset({4, 6, 8}):
                    rules = self.default_points_rules_for_model(eff_model)
        elif eff_key in saved_map:
            rules = [dict(r) for r in saved_map[eff_key]]
        else:
            rules = self.default_points_rules_for_model(eff_model)
        if not rules:
            rules = self.default_points_rules_for_model(eff_model)
        return sorted(rules, key=lambda x: int(x.get("duration", 0)))

    def get_duration_for_length(self, length, is_edge=False, model=None):
        """Calculates duration in seconds for a given character length under active/given model rules.
        When is_edge=True (first or last segment), adds edge_extra_duration and snaps to valid model durations."""
        eff_model = model or getattr(self, "default_video_model", self.DEFAULT_VIDEO_MODEL)
        if self.is_veo_3_1_lite_fixed_model(eff_model):
            return 8
        sorted_rules = self.get_char_duration_rules(eff_model)
        max_rule_dur = sorted_rules[-1]["duration"] if sorted_rules else (8 if self.is_veo_3_1_lite_model(eff_model) else 10)
        base_dur = max_rule_dur
        matched = False
        for r in sorted_rules:
            if length <= r["max_chars"]:
                base_dur = int(r["duration"])
                matched = True
                break
        if not matched and sorted_rules:
            base_dur = int(sorted_rules[-1]["duration"])

        if self.is_veo_3_1_lite_model(eff_model):
            allowed = sorted({int(r["duration"]) for r in sorted_rules if int(r.get("duration", 0)) in (4, 6, 8)}) or [4, 6, 8]
            base_dur = self.snap_duration_for_model(base_dur, eff_model, allowed=allowed)
            if is_edge:
                extra = max(0, int(getattr(self, "edge_extra_duration", 0) or 0))
                if extra > 0 and base_dur < allowed[-1]:
                    return self.snap_duration_for_model(base_dur + extra, eff_model, allowed=allowed)
            return base_dur

        if is_edge:
            extra = max(0, int(getattr(self, "edge_extra_duration", 0) or 0))
            cap_dur = max(10, int(max_rule_dur))
            if extra > 0 and base_dur < cap_dur:
                return min(cap_dur, base_dur + extra)
        return base_dur

    def get_duration_label(self, length, is_edge=False, model=None):
        """Calculates duration label (e.g. '4s', '6s', '8s', '超时 (>8s)' / '超时 (>10s)') for a length."""
        eff_model = model or getattr(self, "default_video_model", self.DEFAULT_VIDEO_MODEL)
        sorted_rules = self.get_char_duration_rules(eff_model)
        for r in sorted_rules:
            if length <= r["max_chars"]:
                dur = self.get_duration_for_length(length, is_edge=is_edge, model=eff_model)
                return f"{dur}s"
        if sorted_rules:
            max_dur = sorted_rules[-1]["duration"]
            return f"超时 (>{max_dur}s)"
        return "8s" if self.is_veo_3_1_lite_model(eff_model) else "10s"

    def get_max_chars(self, model=None):
        """Returns the maximum character threshold defined in effective char_duration_rules."""
        eff_rules = self.get_char_duration_rules(model)
        if eff_rules:
            return max(int(r["max_chars"]) for r in eff_rules)
        return 130 if self.is_veo_3_1_lite_model(model or getattr(self, "default_video_model", self.DEFAULT_VIDEO_MODEL)) else 170

    @staticmethod
    def is_omni_1_2_model(model=None) -> bool:
        raw = str(model or "").strip().lower()
        if not raw:
            return False
        return (
            "omni_1_2" in raw
            or "omni 1.2" in raw
            or "omni-1.2" in raw
            or "omni1.2" in raw
            or "omni12" in raw
            or ("omni" in raw and ("1.2" in raw or "1_2" in raw))
        )

    @staticmethod
    def is_omni_1_1_model(model=None) -> bool:
        raw = str(model or "").strip().lower()
        if not raw:
            return False
        return (
            "omni_1_1" in raw
            or "omni 1.1" in raw
            or "omni-1.1" in raw
            or "omni1.1" in raw
            or "omni11" in raw
            or ("omni" in raw and ("1.1" in raw or "1_1" in raw))
        )

    @classmethod
    def is_veo_3_1_lite_ultra_model(cls, model=None) -> bool:
        """Returns True for Ultra-tier paid Veo 3.1 - Lite (4/6/8s, 5 points)."""
        raw = str(model or "").strip().lower()
        if not raw or cls.is_free_video_model(raw):
            return False
        return (
            raw == "veo_3_1_lite_ultra"
            or "veo_3_1_lite_ultra" in raw
            or ("lite" in raw and ("ultra" in raw or "5pt" in raw or "5积分" in raw))
        )

    @classmethod
    def is_veo_3_1_lite_fixed_model(cls, model=None) -> bool:
        """Returns True for Non-Ultra Veo 3.1 - Lite (fixed 8s, 10 points, no duration selector on Flow)."""
        raw = str(model or "").strip().lower()
        if not raw or cls.is_free_video_model(raw) or cls.is_veo_3_1_lite_ultra_model(raw):
            return False
        return cls.is_veo_3_1_lite_model(raw)

    @classmethod
    def is_veo_3_1_lite_model(cls, model=None) -> bool:
        """Returns True for any Veo 3.1 - Lite variant (Non-Ultra fixed-8s 10pt, Ultra 4/6/8s 5pt, or Ultra free Lower Priority)."""
        raw = str(model or "").strip().lower()
        if not raw:
            return False
        if cls.is_free_video_model(raw):
            return True
        return (
            raw == "veo_3_1_lite"
            or raw == "veo_3_1_lite_ultra"
            or "veo_3_1_lite" in raw
            or "veo-3.1-lite" in raw
            or "veo 3.1 - lite" in raw
            or "veo 3.1 lite" in raw
            or "video 3.1 lite" in raw
            or ("lite" in raw and ("veo" in raw or "3.1" in raw or "3_1" in raw))
        )

    @classmethod
    def model_rule_profile_key(cls, model=None) -> str:
        if cls.is_free_video_model(model):
            return cls.FREE_ULTRA_VIDEO_MODEL
        if cls.is_veo_3_1_lite_ultra_model(model):
            return "veo_3_1_lite_ultra"
        if cls.is_veo_3_1_lite_model(model):
            return "veo_3_1_lite"
        return "omni_1_2_flash"

    @classmethod
    def omni_1_2_points_for_duration(cls, duration: int, resolution=None) -> int:
        """Omni 1.2 官方精确阶梯计费：
        - 720p（默认）：3~10s 按 3分/秒 (9~30分)，11~15s 按 +6分/秒 (36/42/48/54/60分)。
        - 360p：3~10s 按 1分/秒 (3~10分)，11~15s 按 +2分/秒 (12/14/16/18/20分)。
        """
        raw_d = duration.strip().rstrip("sS") if isinstance(duration, str) else duration
        try:
            d = max(3, min(15, int(round(float(raw_d)))))
        except (ValueError, TypeError):
            d = 10
        if cls.is_360p_resolution(resolution):
            return d if d <= 10 else 10 + (d - 10) * 2
        return d * 3 if d <= 10 else 30 + (d - 10) * 6

    @classmethod
    def default_points_rules_for_model(cls, model=None) -> list[dict]:
        """Returns the default duration->points table for a given Flow video model."""
        if cls.is_free_video_model(model):
            return [dict(r) for r in cls.VEO_3_1_LITE_LOW_PRIORITY_DURATION_POINTS_RULES]
        if cls.is_veo_3_1_lite_ultra_model(model):
            return [dict(r) for r in cls.VEO_3_1_LITE_ULTRA_DURATION_POINTS_RULES]
        if cls.is_veo_3_1_lite_model(model):
            return [dict(r) for r in cls.VEO_3_1_LITE_FIXED_DURATION_POINTS_RULES]
        return [dict(r) for r in cls.OMNI_1_2_DURATION_POINTS_RULES]

    @classmethod
    def default_char_rules_for_model(cls, model=None) -> list[dict]:
        """Returns the default char_count->duration table for a given Flow video model."""
        if cls.is_veo_3_1_lite_fixed_model(model):
            return [dict(r) for r in cls.VEO_3_1_LITE_FIXED_CHAR_DURATION_RULES]
        if cls.is_veo_3_1_lite_model(model):
            return [dict(r) for r in cls.VEO_3_1_LITE_ULTRA_CHAR_DURATION_RULES]
        return [dict(r) for r in cls.OMNI_1_2_CHAR_DURATION_RULES]

    @classmethod
    def supported_durations_for_model(cls, model=None) -> list[int]:
        if cls.is_veo_3_1_lite_fixed_model(model):
            return [8]
        if cls.is_veo_3_1_lite_model(model):
            return [4, 6, 8]
        return list(range(3, 16))

    @classmethod
    def snap_duration_for_model(cls, duration, model=None, allowed=None) -> int:
        """Snaps a requested duration to the model's supported discrete duration choices.
        For Veo 3.1 Lite ([4, 6, 8]), rounds UP to the smallest allowed tier >= duration (capped at max tier)
        so spoken dialogue is never truncated."""
        try:
            d_val = int(round(float(duration)))
        except (ValueError, TypeError):
            d_val = 6
        tiers = sorted(int(x) for x in (allowed or cls.supported_durations_for_model(model)))
        if not tiers:
            return max(3, min(15, d_val))
        if d_val in tiers:
            return d_val
        for t in tiers:
            if t >= d_val:
                return t
        return tiers[-1]

    @classmethod
    def is_free_video_model(cls, model) -> bool:
        """Returns True if the given video model is the free Ultra Veo 3.1 Lite [Lower Priority] model (0 points)."""
        raw = str(model or "").strip().lower()
        if not raw:
            return False
        return (
            raw == cls.FREE_ULTRA_VIDEO_MODEL
            or raw == "veo_3_1_lite_low_priority"
            or "lower priority" in raw
            or "low_priority" in raw
            or "lowpriority" in raw
            or "lower_priority" in raw
            or "低优先级" in raw
            or "低優先" in raw
            or "no-watermark" in raw
            or "no_watermark" in raw
            or "no watermark" in raw
            or "nowatermark" in raw
            or "无水印" in raw
            or "無水印" in raw
        )

    @classmethod
    def normalize_video_model(cls, model, default=None) -> str:
        """Normalizes arbitrary model aliases to one of the active Google Flow models
        (omni_1_2_flash, veo_3_1_lite, veo_3_1_lite_ultra, veo_3_1_lite_low_priority)."""
        fallback = default or cls.DEFAULT_VIDEO_MODEL
        raw = str(model or "").strip()
        if not raw:
            return fallback
        low = raw.lower()
        if cls.is_free_video_model(low):
            return cls.FREE_ULTRA_VIDEO_MODEL
        if cls.is_omni_1_2_model(low) or cls.is_omni_1_1_model(low) or "omni" in low or "flash" in low:
            return "omni_1_2_flash"
        if cls.is_veo_3_1_lite_ultra_model(low):
            return "veo_3_1_lite_ultra"
        if "lite" in low or low in ("veo_3_1", "veo 3.1", "veo-3.1", "video 3.1"):
            return "veo_3_1_lite"
        valid_models = {m[0] for m in cls.SUPPORTED_VIDEO_MODELS}
        if raw in valid_models:
            return raw
        if low in valid_models:
            return low
        return fallback

    def get_points_for_duration(self, duration, model=None, resolution=None):
        """Calculates points cost for a given duration in seconds and optional resolution ('720p' / '360p' / Flow code).
        - Omni 1.2 (720p): 3~15s tiered (default 9..60 pts)
        - Omni 1.2 (360p): 3~15s tiered (default 3..20 pts, editable via duration_points_rules_360p)
        - Non-Ultra Veo 3.1 Lite: fixed 8s / 10 pts
        - Ultra Veo 3.1 Lite: 4/6/8s / 5 pts
        - Lower Priority: 0 pts
        """
        raw_d = duration.strip().rstrip("sS") if isinstance(duration, str) else duration
        try:
            dur_val = int(round(float(raw_d)))
        except (ValueError, TypeError):
            dur_val = 6
        eff_model = model or getattr(self, "default_video_model", self.DEFAULT_VIDEO_MODEL)
        if self.is_free_video_model(eff_model):
            return 0
        use_360p = self.is_360p_resolution(resolution) and not self.is_veo_3_1_lite_model(eff_model)
        rules = self.get_duration_points_rules(eff_model, resolution=("360p" if use_360p else None))
        if self.is_veo_3_1_lite_model(eff_model):
            dur_val = self.snap_duration_for_model(dur_val, eff_model)
        for r in rules:
            if int(r["duration"]) == dur_val:
                return int(r["points"])
        sorted_pts = sorted(rules, key=lambda x: int(x["duration"]))
        for r in sorted_pts:
            if dur_val <= int(r["duration"]):
                return int(r["points"])
        if sorted_pts:
            if dur_val > int(sorted_pts[-1]["duration"]) and (self.is_omni_1_2_model(eff_model) or self.is_omni_1_1_model(eff_model)):
                if int(sorted_pts[-1]["duration"]) >= self.OMNI_1_2_MAX_DURATION:
                    return int(sorted_pts[-1]["points"])
                return self.omni_1_2_points_for_duration(dur_val, resolution=("360p" if use_360p else None))
            return int(sorted_pts[-1]["points"])
        if self.is_veo_3_1_lite_ultra_model(eff_model):
            return 5
        if self.is_veo_3_1_lite_model(eff_model):
            return 10
        if self.is_omni_1_2_model(eff_model) or self.is_omni_1_1_model(eff_model):
            return self.omni_1_2_points_for_duration(dur_val, resolution=("360p" if use_360p else None))
        return 3 if use_360p else 9

    def get_task_points(self, task: dict) -> int:
        """Convenience helper: calculates credit cost for a task dict respecting duration, model, and resolution."""
        if not isinstance(task, dict):
            return self.get_points_for_duration(6)
        dur = task.get("duration", task.get("_raw_duration", 6))
        m = task.get("model")
        res = task.get("resolution") or task.get("_resolution_label")
        return int(self.get_points_for_duration(dur, model=m, resolution=res))

    def get_segment_points(self, seg, seg_index: int = 0, project_model=None, model=None, duration=None) -> int:
        """Convenience helper: resolves a segment's effective resolution and returns its credit cost."""
        eff_res = self.resolve_segment_resolution(seg, seg_index, project_model=project_model, config_manager=self)
        dur = duration if duration is not None else (seg.get("duration", 6) if isinstance(seg, dict) else 6)
        return int(self.get_points_for_duration(dur, model=model, resolution=eff_res))

    def get_min_video_points(self, model=None, resolution=None) -> int:
        """Returns the minimum points required to generate one video under current (or given) model & resolution rules."""
        eff_model = model or getattr(self, "default_video_model", self.DEFAULT_VIDEO_MODEL)
        if self.is_free_video_model(eff_model):
            return 0
        if self.is_veo_3_1_lite_model(eff_model):
            rules = self.get_duration_points_rules(eff_model)
            pts_vals = [int(r.get("points") or 0) for r in (rules or []) if int(r.get("points") or 0) > 0]
            if pts_vals:
                return min(pts_vals)
            return 5 if self.is_veo_3_1_lite_ultra_model(eff_model) else 10

        raw_res = getattr(self, "default_video_resolution", self.DEFAULT_VIDEO_RESOLUTION) if resolution is None else resolution
        eff_res = self.normalize_video_resolution(
            raw_res,
            allow_empty=False,
            allow_head_rule=True,
            default=self.DEFAULT_VIDEO_RESOLUTION,
        )

        def _min_pos(rule_list, fallback):
            vals = [int(r.get("points") or 0) for r in (rule_list or []) if int(r.get("points") or 0) > 0]
            return min(vals) if vals else fallback

        if eff_res == "360p":
            return _min_pos(self.get_duration_points_rules_360p(), 3)
        if eff_res == "head_720p":
            m720 = _min_pos(self.get_duration_points_rules(eff_model, resolution="720p"), 9)
            m360 = _min_pos(self.get_duration_points_rules_360p(), 3)
            return min(m720, m360)
        rules = self.get_duration_points_rules(eff_model, resolution="720p")
        return _min_pos(rules, 9 if self.is_omni_1_2_model(eff_model) else 7)

    # ── Google Flow Ingredients Voice Library (Built-in + User Custom Voices) ──
    @staticmethod
    def normalize_custom_flow_voices(raw_list) -> list[dict]:
        """Normalizes persisted custom Flow voice entries into `[{'name': str, 'style': str, 'desc': str}]`."""
        out: list[dict] = []
        seen: set[str] = set()
        if not isinstance(raw_list, (list, tuple)):
            return out
        for item in raw_list:
            if isinstance(item, str):
                name = item.strip()
                style = ""
                desc = ""
            elif isinstance(item, dict):
                name = str(item.get("name") or "").strip()
                style = str(item.get("style") or "").strip()
                desc = str(item.get("desc") or "").strip()
            else:
                continue
            if not name:
                continue
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            entry = {"name": name}
            if style:
                entry["style"] = style
            if desc:
                entry["desc"] = desc
            out.append(entry)
        return out

    def get_flow_voices(self) -> list[dict]:
        """Returns combined Flow voice catalog: custom voices first, then built-in Flow voices (case-insensitive dedup)."""
        out: list[dict] = []
        seen: set[str] = set()
        for item in self.normalize_custom_flow_voices(getattr(self, "custom_flow_voices", None)):
            key = item["name"].lower()
            seen.add(key)
            out.append({
                "name": item["name"],
                "desc": item.get("desc", ""),
                "style": item.get("style", ""),
                "custom": True,
            })
        for v_name, v_desc in self.DEFAULT_FLOW_VOICES:
            key = v_name.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append({
                "name": v_name,
                "desc": v_desc,
                "style": "",
                "custom": False,
            })
        return out

    def add_custom_flow_voice(self, name: str, style: str = "", desc: str = "", save: bool = True) -> dict | None:
        """Adds or updates a custom Google Flow voice entry and persists it to config."""
        clean_name = str(name or "").strip()
        if not clean_name:
            return None
        clean_style = str(style or "").strip()
        clean_desc = str(desc or "").strip()
        cur = self.normalize_custom_flow_voices(getattr(self, "custom_flow_voices", None))
        entry = {"name": clean_name}
        if clean_style:
            entry["style"] = clean_style
        if clean_desc:
            entry["desc"] = clean_desc
        replaced = False
        for i, it in enumerate(cur):
            if it["name"].lower() == clean_name.lower():
                cur[i] = entry
                replaced = True
                break
        if not replaced:
            cur.insert(0, entry)
        self.custom_flow_voices = cur
        if save:
            self.save()
        return entry

    def remove_custom_flow_voice(self, name: str, save: bool = True) -> bool:
        """Removes a custom Google Flow voice entry by name (case-insensitive)."""
        clean_name = str(name or "").strip().lower()
        if not clean_name:
            return False
        cur = self.normalize_custom_flow_voices(getattr(self, "custom_flow_voices", None))
        new_list = [it for it in cur if it["name"].lower() != clean_name]
        if len(new_list) == len(cur):
            return False
        self.custom_flow_voices = new_list
        if save:
            self.save()
        return True

    def get_next_gladia_key(self):
        """Returns the next Gladia API key using round-robin rotation.
        Returns None if no keys are configured."""
        if not self.gladia_api_keys:
            return None
        key = self.gladia_api_keys[self._gladia_key_index % len(self.gladia_api_keys)]
        self._gladia_key_index += 1
        return key

    def get_next_elevenlabs_key(self):
        """Returns the next ElevenLabs API key using round-robin rotation.
        Returns None if no keys are configured."""
        if not self.elevenlabs_api_keys:
            return None
        key = self.elevenlabs_api_keys[self._elevenlabs_key_index % len(self.elevenlabs_api_keys)]
        self._elevenlabs_key_index += 1
        return key

    def reset_key_rotation(self):
        """Resets the round-robin key rotation indices to 0."""
        self._gladia_key_index = 0
        self._elevenlabs_key_index = 0

    def get_oral_segmentation_summary(self) -> str:
        """Returns a human-readable summary of FlowCue's active oral char-to-duration segmentation rules."""
        rules = self.get_char_duration_rules()
        tiers = ", ".join(f"{int(r['duration'])}s≤{int(r['max_chars'])}字" for r in rules if r.get("duration") and r.get("max_chars"))
        min_c = int(getattr(self, "min_segment_chars", self.DEFAULT_MIN_SEGMENT_CHARS) or 0)
        edge_s = int(getattr(self, "edge_extra_duration", self.DEFAULT_EDGE_EXTRA_DURATION) or 0)
        return f"时长分档({tiers})｜最小分段≥{min_c}字符｜首尾段加时+{edge_s}s"

    def segment_foreign_oral_script(self, foreign_script: str) -> list[dict]:
        """Segments a foreign oral script strictly according to FlowCue's oral video char/duration settings."""
        return segment_oral_script_with_config(foreign_script, self)

    def get_effective_muse_r2_signing_key(self) -> str:
        """返回生效的 Cloudflare R2 签名密钥：优先用户配置 -> 环境变量 -> 本地 .env（绝不写入日志）。"""
        import os as _os
        direct = str(getattr(self, "muse_r2_signing_key", "") or "").strip()
        if direct:
            return direct
        env_val = str(_os.environ.get("FLOWCUE_MUSE_R2_SIGNING_KEY") or "").strip()
        if env_val:
            return env_val
        cand_files: list[Path] = []
        cfg_file = getattr(self, "config_path", None) or getattr(self, "file_path", None)
        if cfg_file:
            cand_files.append(Path(cfg_file).parent / ".env")
        cand_files.append(Path.cwd() / ".env")
        try:
            cand_files.append(Path(__file__).resolve().parent.parent / ".env")
        except Exception:
            pass
        for env_p in cand_files:
            try:
                if not env_p.is_file():
                    continue
                for line in env_p.read_text(encoding="utf-8", errors="ignore").splitlines():
                    s = line.strip()
                    if not s or s.startswith("#"):
                        continue
                    if s.startswith("FLOWCUE_MUSE_R2_SIGNING_KEY="):
                        val = s.split("=", 1)[1].strip().strip('"').strip("'")
                        if val:
                            return val
            except Exception:
                continue
        return ""


def segment_oral_script_with_config(foreign_script: str, config_manager=None) -> list[dict]:
    """Splits `foreign_script` into balanced oral video segments synced with FlowCue's oral rules
    (`char_duration_rules`, `min_segment_chars`, `edge_extra_duration`).
    Returns list of dicts: `[{'index': 1, 'text': ..., 'length': ..., 'duration': ...}, ...]`.
    """
    raw = str(foreign_script or "").strip()
    if not raw:
        return []
    from services.text_processor import TextProcessor

    segs = TextProcessor.segment_spanish_text(raw, config_manager)
    total = len(segs)
    out: list[dict] = []
    for idx, seg in enumerate(segs):
        txt = str(seg.get("text") or "").strip()
        if not txt:
            continue
        length = len(txt)
        is_edge = (idx == 0 or idx == total - 1)
        if config_manager is not None and hasattr(config_manager, "get_duration_for_length"):
            dur = int(config_manager.get_duration_for_length(length, is_edge=is_edge))
        else:
            dur = int(seg.get("duration") or 6)
        out.append({
            "index": len(out) + 1,
            "text": txt,
            "length": length,
            "duration": dur,
        })
    return out
