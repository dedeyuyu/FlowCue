# -*- coding: utf-8 -*-
"""
🤖 全局托管模式

步骤 1：刷新积分 → 标记低于阈值的浏览器 → 后台拆批后把任务分配给浏览器
        · 按浏览器剩余积分从低到高优先分配，为每个浏览器量身打包不超过其剩余积分（及单批上限）的任务
        · 每轮每个浏览器最多 1 批，多轮循环直到分完，兼顾低积分号优先与多浏览器并行
步骤 2：按浏览器分组上传图片（默认每组 5 个浏览器），一组全部完成或超时后再进入下一组；
        精确记录每张失败的图片，支持「重新上传失败图片」
步骤 3：把每批任务 JSON 直接发送给对应插件并自动开始生成，实时监控每个任务成功/失败，
        视频保存在 Flow 临时下载目录，后续由用户在「批量检查视频」中核对并手动完成归位
"""
import re
from PyQt6.QtCore import pyqtSignal
from views.hosted.common import *  # noqa: F401,F403
from views.hosted.common import logger, GREEN, RED, YELLOW, BLUE, GRAY  # noqa: F401
from views.hosted.cruise_mixin import CruiseMixin
from views.hosted.browser_ops_mixin import BrowserOpsMixin, is_vids_client
from views.hosted.allocation_mixin import AllocationMixin
from views.hosted.upload_mixin import UploadMixin
from views.hosted.run_mixin import RunMixin
from views.ui_widgets import CollapsibleLogDrawer, CompactPaneHeader

_VIDS_QUOTA_EXHAUSTED_RE = re.compile(
    "|".join(
        [
            r"\[VIDS_QUOTA_EXHAUSTED\]",
            # 简体中文 (含官方精确文案: "您在 Vids 中生成视频的次数已达到限额。")
            r"在\s*Vids\s*中生成视频的次数已达(?:到)?(?:限额|上限)",
            r"生成视频的次数已达(?:到)?(?:限额|上限)",
            r"视频生成(?:次数|额度|配额)?已达(?:到)?(?:限额|上限)",
            r"(?:生成|创建)次数已达(?:到)?(?:限额|上限)",
            r"(?:已达(?:到)?|超出|超过)(?:了)?[^。\n]{0,12}(?:视频生成|生成视频)?(?:限额|上限|配额|额度)",
            r"(?:视频)?(?:额度|配额|次数)已(?:用完|用尽|耗尽|满)",
            # 繁體中文
            r"在\s*Vids\s*中(?:產生|生成)影片的次數已達(?:到)?(?:上限|限額)",
            r"(?:產生|生成)影片的次數已達(?:到)?(?:上限|限額)",
            r"影片(?:產生|生成)(?:次數|額度|配額)?已達(?:到)?(?:上限|限額)",
            r"(?:產生|生成|建立)次數已達(?:到)?(?:上限|限額)",
            r"(?:已達(?:到)?|超出|超過)(?:了)?[^。\n]{0,12}(?:限額|上限|配額|額度)",
            r"(?:影片)?(?:額度|配額|次數)已(?:用完|用盡|耗盡|滿)",
            # English
            r"reached\s+(?:your|the)\s+(?:video\s+generation\s+|monthly\s+|daily\s+)?limit",
            r"limit\s+(?:for|on)\s+(?:generating|creating)\s+videos",
            r"video\s+generation\s+limit",
            r"out\s+of\s+(?:video\s+)?(?:generations?|quota|credits?)",
            r"quota\s+(?:has\s+been\s+)?(?:reached|exceeded|exhausted)",
            r"maximum\s+number\s+of\s+videos",
            r"no\s+(?:more\s+)?video\s+generations?\s+(?:left|remaining)",
            # 한국어 (Korean)
            r"(?:동영상|비디오)\s*생성\s*(?:횟수\s*)?한도에\s*도달",
            r"Vids에서\s*(?:동영상|비디오)를?\s*생성할\s*수\s*있는\s*(?:횟수|한도)",
            r"생성\s*한도에\s*도달",
            r"한도에\s*도달했",
            r"한도를\s*초과했",
            r"최대\s*(?:동영상\s*|비디오\s*)?생성\s*횟수에\s*도달",
            r"(?:동영상|비디오)?\s*생성\s*횟수\s*제한에\s*도달",
            r"할당량(?:이|을)?\s*(?:초과|소진|모두\s*사용)",
            # 日本語 / Español / Português
            r"動画の?生成(?:回数)?の?上限に達しました",
            r"生成上限に達しました",
            r"alcanzado\s+el\s+l[ií]mite",
            r"atingiu\s+o\s+limite",
        ]
    ),
    re.IGNORECASE,
)


def is_vids_quota_exhausted_text(text: str) -> bool:
    """Detects Google Vids video generation quota-exhausted notices across zh-CN/zh-TW/en/ko/ja/es/pt."""
    raw = str(text or "").strip()
    if not raw:
        return False
    return bool(_VIDS_QUOTA_EXHAUSTED_RE.search(raw))


class HostedModeWidget(CruiseMixin, BrowserOpsMixin, AllocationMixin, UploadMixin, RunMixin, QWidget):
    channel_status_changed = pyqtSignal(str, bool, str)
    DEFAULT_FLOW_WAVE_SIZE = 3
    DEFAULT_FLOW_WAVE_TIMEOUT = 30
    DEFAULT_MAX_POINTS_PER_ACCOUNT = 50
    DEFAULT_ALLOW_PRO_FALLBACK = True
    ROLLING_MAX_SEG_ATTEMPTS = 2
    ROLLING_PAGE_READY_TIMEOUT_SEC = 30.0
    ROLLING_CLEAR_MEDIA_TIMEOUT_SEC = 30
    ROLLING_UPLOAD_TIMEOUT_SEC = 60
    ROLLING_DISPATCH_ACK_TIMEOUT_SEC = 30.0
    ROLLING_FAIL_FAST_SEC = 5
    ROLLING_GEN_MAX_WAIT_SEC = 90
    ROLLING_GEN_STALL_TIMEOUT_SEC = 135.0
    ROLLING_PROFILE_MAX_CONSEC_FAILS = 2
    MUSE_ROLLING_GEN_STALL_TIMEOUT_SEC = 900.0
    MUSE_NAV_GRACE_SEC = 45.0
    GEMINI_ROLLING_GEN_STALL_TIMEOUT_SEC = 900.0
    GEMINI_NAV_GRACE_SEC = 30.0

    def __init__(
        self,
        plugin_server,
        main_window,
        parent=None,
        *,
        bound_workspace_id: str | None = None,
        channel_id: str | None = None,
        channel_label: str | None = None,
    ):
        super().__init__(parent)
        self.plugin_server = plugin_server
        self.mw = main_window
        self.bound_workspace_id = str(bound_workspace_id or "").strip()
        self.channel_id = str(channel_id or self.bound_workspace_id or "ws_1").strip()
        self.channel_label = str(channel_label or "").strip()
        self._host_container = None
        self._last_emitted_busy_state = None
        ws_dir = Path(main_window.workspace_dir)
        self._legacy_settings_file = ws_dir / "hosted_mode.json"
        if not self.bound_workspace_id or self.channel_id in ("default", "ws_1"):
            self.settings_file = self._legacy_settings_file
        else:
            safe_cid = re.sub(r"[^A-Za-z0-9_-]", "_", self.channel_id)
            self.settings_file = ws_dir / f"hosted_mode_{safe_cid}.json"
        self.aliases_file = ws_dir / "account_aliases.json"
        self.aliases = {}
        self._load_aliases()

        # 设置
        self.threshold = 50
        self.close_threshold = 10
        self.max_subtasks_per_batch = 10
        self.max_points_per_account = self.DEFAULT_MAX_POINTS_PER_ACCOUNT
        self.allow_pro_fallback = self.DEFAULT_ALLOW_PRO_FALLBACK
        self.group_size = 5
        self.upload_timeout = 60
        self.run_group_size = 5
        self.run_wait_seconds = 60
        self.auto_upload_retries = 1
        self.auto_upload_retry_mode = "reupload"
        self.cruise_dwell_seconds = 1.0
        self.cruise_interval_minutes = 5.0
        self.layout_orientation = "horizontal"
        self.hosted_engine = "flow"
        self.flow_wave_group = "__ALL__"
        self.vids_wave_group = "Vids分组"
        self.muse_wave_group = "Muse分组"
        self.gemini_wave_group = "Gemini分组"
        self._dual_phase = "flow"
        self._dual_stop_requested = False
        self._dual_pending_vids_cfg = None
        self._vids_last_activate_ts = {}
        self._vids_dispatched_seg_keys = set()
        self.flow_wave_size = self.DEFAULT_FLOW_WAVE_SIZE
        self._flow_wave_default_v2 = True
        self.flow_wave_timeout = self.DEFAULT_FLOW_WAVE_TIMEOUT
        self._flow_wave_timeout_v3 = True
        self.flow_wave_auto_close = True
        self.flow_wave_all_projects = True
        self._load_settings()

        # 全局巡航状态
        self.cruise_active = False
        self.cruise_loop_mode = False
        self.cruise_round = 0
        self.cruise_queue = []
        self.cruise_total_in_round = 0
        self.cruise_current_idx = 0
        self.cruise_waiting_next_round = False
        self.cruise_next_round_deadline = 0

        self.cruise_step_timer = QTimer(self)
        self.cruise_step_timer.setSingleShot(True)
        self.cruise_step_timer.timeout.connect(self._cruise_step)

        self.cruise_wait_timer = QTimer(self)
        self.cruise_wait_timer.setInterval(500)
        self.cruise_wait_timer.timeout.connect(self._cruise_wait_tick)

        # 精准关闭管理
        self._pending_closes = {}
        self._close_timer = QTimer(self)
        self._close_timer.setInterval(400)
        self._close_timer.timeout.connect(self._poll_pending_closes)

        # 运行数据
        self.batches = []            # list[dict]
        self.plan = {}               # cid -> {"cid","email","label","points","low","remaining","batch_ids":[]}
        self.upload_queue = []       # 待上传的浏览器分组
        self.upload_pending = {}     # request_id -> {"cid","paths"}
        self.upload_group_deadline = 0
        self.upload_group_active = False
        self.upload_retry_only = False
        self.auto_pipeline_active = False
        self.auto_pipeline_max_retries = self.auto_upload_retries
        self.auto_pipeline_retry_mode = self.auto_upload_retry_mode
        self.auto_pipeline_retries_done = 0
        self._auto_pipeline_gen = 0
        self.running = False         # 步骤 3 是否在运行
        self.run_browser_queue = []  # 步骤 3 待启动的浏览器分组队列
        self.run_released_cids = set()  # 步骤 3 已启动组的浏览器 cid 集合
        self.run_total_groups = 0
        self.run_current_group_idx = 0
        self.run_next_group_deadline = 0

        # 分批启停浏览器波次调度状态
        self.flow_wave_active = False
        self._flow_wave_scheduler = None
        self._flow_wave_cfg = {}
        self._flow_wave_ready_cids = set()
        self._post_wave_points_timer = QTimer(self)
        self._post_wave_points_timer.setInterval(400)
        self._post_wave_points_timer.timeout.connect(self._poll_post_wave_points_refresh)
        self._post_wave_points_state = None
        self._flow_wave_points_wait_timer = QTimer(self)
        self._flow_wave_points_wait_timer.setInterval(1000)
        self._flow_wave_points_wait_timer.timeout.connect(self._poll_flow_wave_points_ready)
        self._flow_wave_points_wait_state = None

        # 单窗动态并发滚动池状态（任务级状态机 + 局部容错 + 失败换窗重试1次 + 全链路看门狗 + 高积分自动回池）
        self._flow_rolling_mode = False
        self._flow_rolling_engine = "flow"
        self._muse_nav_wait_until = {}
        self._gemini_nav_wait_until = {}
        self._rolling_max_seg_attempts = self.ROLLING_MAX_SEG_ATTEMPTS
        self._rolling_dispatch_ack_timeout_sec = self.ROLLING_DISPATCH_ACK_TIMEOUT_SEC
        self._rolling_gen_stall_timeout_sec = self.ROLLING_GEN_STALL_TIMEOUT_SEC
        self._rolling_profile_max_consec_fails = self.ROLLING_PROFILE_MAX_CONSEC_FAILS
        self._flow_rolling_probes = {}
        self._flow_rolling_probe_timer = QTimer(self)
        self._flow_rolling_probe_timer.setInterval(400)
        self._flow_rolling_probe_timer.timeout.connect(self._poll_flow_rolling_probes)
        self._flow_rolling_post_points = {}
        self._flow_rolling_post_points_timer = QTimer(self)
        self._flow_rolling_post_points_timer.setInterval(400)
        self._flow_rolling_post_points_timer.timeout.connect(self._poll_flow_rolling_post_points)
        self._flow_rolling_run_watchdogs = {}
        self._flow_rolling_watchdog_timer = QTimer(self)
        self._flow_rolling_watchdog_timer.setInterval(2000)
        self._flow_rolling_watchdog_timer.timeout.connect(self._poll_flow_rolling_watchdogs)
        self._flow_rolling_retired_cids = set()
        self._flow_rolling_closing_cids = set()
        self._flow_rolling_cleaned_cids = set()
        self._flow_rolling_batch_seq = 0
        self._flow_rolling_target_segs = {}
        self._flow_rolling_seg_fails = {}
        self._flow_rolling_seg_fail_reasons = {}
        self._flow_rolling_seg_last_pid = {}
        self._flow_rolling_quarantined_segs = set()
        self._flow_rolling_done_segs = set()
        self._flow_rolling_cid_to_pid = {}
        self._flow_rolling_profile_consec_fails = {}
        self._flow_rolling_client_had_error = set()
        self._flow_rolling_recheck_pending = False
        self._rolling_upload_wait_queue = []
        self._rolling_upload_pending = {}
        self._rolling_upload_retries = {}
        self._rolling_upload_timer = QTimer(self)
        self._rolling_upload_timer.setInterval(500)
        self._rolling_upload_timer.timeout.connect(self._rolling_upload_tick)

        self._init_ui()

        self.upload_timer = QTimer(self)
        self.upload_timer.setInterval(500)
        self.upload_timer.timeout.connect(self._upload_tick)

        self.run_group_timer = QTimer(self)
        self.run_group_timer.setInterval(500)
        self.run_group_timer.timeout.connect(self._run_group_tick)

        if self.plugin_server:
            self.plugin_server.client_connected_signal.connect(self._schedule_refresh)
            self.plugin_server.client_updated_signal.connect(self._schedule_refresh)
            self.plugin_server.client_disconnected_signal.connect(self._on_client_disconnected)
            self.plugin_server.rpc_response_signal.connect(self._on_rpc_response)
            self.plugin_server.hosted_event_signal.connect(self._on_hosted_event)
        self._refresh_pending = False
        self.refresh_workspace_combo()
        self.refresh_browser_group_combo()
        self.refresh_all()

    def _make_batch_id(self, raw_id: str) -> str:
        raw = str(raw_id or "").strip()
        if not raw:
            return raw
        if self.bound_workspace_id or self._host_container is not None:
            prefix = f"{self.channel_id}::"
            return raw if raw.startswith(prefix) else f"{prefix}{raw}"
        return raw

    def get_owned_cids(self) -> set[str]:
        """返回本托管通道当前占用或正在执行中的浏览器 client_id 集合，供多通道并行防抢号。"""
        owned: set[str] = set()
        has_active_plan = (
            self._busy()
            or bool(getattr(self, "flow_wave_active", False))
            or any(
                b.get("run_state") in ("未开始", "已发送", "生成中")
                or b.get("upload_state") in ("等待上传", "上传中")
                for b in (self.batches or [])
            )
        )
        if not has_active_plan:
            return owned
        for cid in (self.plan or {}).keys():
            if cid:
                owned.add(str(cid))
        for cid in (getattr(self, "run_released_cids", None) or set()):
            if cid:
                owned.add(str(cid))
        for cid in (getattr(self, "_flow_rolling_cid_to_pid", None) or {}).keys():
            if cid:
                owned.add(str(cid))
        for b in (self.batches or []):
            cid = b.get("cid")
            if cid and (
                b.get("run_state") in ("未开始", "已发送", "生成中")
                or b.get("upload_state") in ("等待上传", "上传中")
            ):
                owned.add(str(cid))
        return owned

    def _other_channel_busy_cids(self) -> set[str]:
        hc = getattr(self, "_host_container", None)
        if hc is not None and hasattr(hc, "get_other_busy_cids"):
            try:
                return set(hc.get_other_busy_cids(self) or set())
            except Exception:
                return set()
        return set()

    def _emit_channel_status(self) -> None:
        is_active = bool(self._busy() or getattr(self, "flow_wave_active", False))
        summary = "运行中" if is_active else ""
        if not is_active and self.batches:
            pending_cnt = sum(1 for b in self.batches if b.get("run_state") not in ("完成", "已停止", "未登录跳过"))
            if pending_cnt > 0:
                summary = f"待执行{pending_cnt}批"
        state_key = (is_active, summary)
        if state_key != getattr(self, "_last_emitted_busy_state", None):
            self._last_emitted_busy_state = state_key
            try:
                self.channel_status_changed.emit(self.channel_id, is_active, summary)
            except Exception:
                pass

    def refresh_workspace_combo(self):
        """同步全局托管的「目标项目管理工作区」下拉框；若已绑定独立通道工作区则锁定到该工作区。"""
        if not hasattr(self, "combo_workspace"):
            return
        workspaces = self.mw.get_all_workspaces() if hasattr(self.mw, "get_all_workspaces") else []
        prev_id = self.bound_workspace_id or self.combo_workspace.currentData()
        active_ws = getattr(self.mw, "active_workspace", None)
        active_id = getattr(active_ws, "workspace_id", "") if active_ws else ""

        self.combo_workspace.blockSignals(True)
        self.combo_workspace.clear()
        sel_idx = 0
        for i, ws in enumerate(workspaces):
            bp = ws.storage_manager.get_base_path() if ws.storage_manager else None
            label = f"{ws.workspace_name}" + (f" ({bp})" if bp else " (未设路径)")
            self.combo_workspace.addItem(label, ws.workspace_id)
            if prev_id and ws.workspace_id == prev_id:
                sel_idx = i
            elif not prev_id and active_id and ws.workspace_id == active_id:
                sel_idx = i
        if self.combo_workspace.count() > 0:
            self.combo_workspace.setCurrentIndex(sel_idx)
        self.combo_workspace.setEnabled(not bool(self.bound_workspace_id))
        if self.bound_workspace_id:
            self.combo_workspace.setToolTip("本独立托管通道已固定绑定到此工作区，可与其他工作区通道同时并行运行。")
        self.combo_workspace.blockSignals(False)

    def _target_workspace(self):
        workspaces = self.mw.get_all_workspaces() if hasattr(self.mw, "get_all_workspaces") else []
        if self.bound_workspace_id:
            for ws in workspaces:
                if ws.workspace_id == self.bound_workspace_id:
                    return ws
        if hasattr(self, "combo_workspace"):
            sel_id = self.combo_workspace.currentData()
            for ws in workspaces:
                if ws.workspace_id == sel_id:
                    return ws
        return getattr(self.mw, "active_workspace", None)

    def on_open_batch_video_check(self):
        """打开当前所选项目管理工作区的视频核查与一键批量归位弹窗。"""
        if not self.mw or not hasattr(self.mw, "open_batch_video_check_dialog"):
            return
        self.mw.open_batch_video_check_dialog(workspace_page=self._target_workspace())

    # ──────────────────────────────── 设置持久化
    def _load_aliases(self):
        try:
            if self.aliases_file.exists():
                self.aliases = json.loads(self.aliases_file.read_text(encoding="utf-8"))
            else:
                self.aliases = {}
        except Exception as e:
            logger.warning(f"读取账号备注失败: {e}")
            self.aliases = {}

    def _load_settings(self):
        try:
            cm = getattr(self.mw, "config_manager", None)
            cfg_subtasks = int(getattr(cm, "max_subtasks_per_batch", 10)) if cm is not None else 10
            self.max_subtasks_per_batch = max(0, cfg_subtasks)
            if cm is not None:
                cm_eng = str(getattr(cm, "hosted_engine", "flow") or "flow").strip().lower()
                if cm_eng in ("flow", "vids", "flow_then_vids", "muse", "gemini"):
                    self.hosted_engine = cm_eng
                cm_mg = str(getattr(cm, "story_muse_browser_group", "Muse分组") or "Muse分组").strip()
                if cm_mg:
                    self.muse_wave_group = cm_mg
            src_settings = self.settings_file
            if not src_settings.exists():
                legacy_sf = getattr(self, "_legacy_settings_file", None)
                if legacy_sf is not None and legacy_sf.exists():
                    src_settings = legacy_sf
            if src_settings.exists():
                d = json.loads(src_settings.read_text(encoding="utf-8"))
                raw_eng = str(d.get("hosted_engine", self.hosted_engine) or "flow").strip().lower()
                self.hosted_engine = raw_eng if raw_eng in ("flow", "vids", "flow_then_vids", "muse", "gemini") else "flow"
                self.vids_wave_group = str(d.get("vids_wave_group", self.vids_wave_group) or "Vids分组").strip() or "Vids分组"
                self.muse_wave_group = str(d.get("muse_wave_group", self.muse_wave_group) or "Muse分组").strip() or "Muse分组"
                self.gemini_wave_group = str(d.get("gemini_wave_group", self.gemini_wave_group) or "Gemini分组").strip() or "Gemini分组"
                self.threshold = int(d.get("threshold", 50))
                self.close_threshold = max(0, int(d.get("close_threshold", 10)))
                raw_mpa = d.get("max_points_per_account", self.DEFAULT_MAX_POINTS_PER_ACCOUNT)
                self.max_points_per_account = max(
                    0,
                    min(10000, int(self.DEFAULT_MAX_POINTS_PER_ACCOUNT if raw_mpa is None else raw_mpa)),
                )
                self.allow_pro_fallback = bool(d.get("allow_pro_fallback", self.DEFAULT_ALLOW_PRO_FALLBACK))
                # 若规则设置 (.app_config.json) 已保存则以规则设置为准；否则默认 10
                if cm is None and "max_subtasks_per_batch" in d:
                    self.max_subtasks_per_batch = max(0, int(d.get("max_subtasks_per_batch", 10)))
                self.group_size = int(d.get("group_size", 5))
                self.upload_timeout = int(d.get("upload_timeout", 60))
                self.run_group_size = int(d.get("run_group_size", 5))
                self.run_wait_seconds = int(d.get("run_wait_seconds", 60))
                self.auto_upload_retries = max(0, min(10, int(d.get("auto_upload_retries", 1))))
                mode = d.get("auto_upload_retry_mode", "reupload")
                self.auto_upload_retry_mode = mode if mode in ("reupload", "flip_reupload") else "reupload"
                self.cruise_dwell_seconds = max(0.1, float(d.get("cruise_dwell_seconds", 1.0)))
                self.cruise_interval_minutes = max(0.5, float(d.get("cruise_interval_minutes", 5.0)))
                raw_orient = str(d.get("layout_orientation", "horizontal") or "horizontal").lower()
                self.layout_orientation = "vertical" if raw_orient == "vertical" else "horizontal"
                self.flow_wave_group = str(d.get("flow_wave_group", "__ALL__") or "__ALL__")
                raw_fws = int(d.get("flow_wave_size", self.DEFAULT_FLOW_WAVE_SIZE))
                if not d.get("flow_wave_default_v2") and raw_fws == 10:
                    raw_fws = self.DEFAULT_FLOW_WAVE_SIZE
                self.flow_wave_size = max(1, min(50, raw_fws))
                self._flow_wave_default_v2 = True
                raw_fwt = int(d.get("flow_wave_timeout", self.DEFAULT_FLOW_WAVE_TIMEOUT))
                if not d.get("flow_wave_timeout_v3") and raw_fwt in (20, 60):
                    raw_fwt = self.DEFAULT_FLOW_WAVE_TIMEOUT
                self.flow_wave_timeout = max(10, min(300, raw_fwt))
                self._flow_wave_timeout_v3 = True
                self.flow_wave_auto_close = bool(d.get("flow_wave_auto_close", True))
                self.flow_wave_all_projects = bool(d.get("flow_wave_all_projects", True))
        except Exception as e:
            logger.warning(f"读取托管设置失败: {e}")

    def sync_from_config_manager(self):
        """当「⚙️ 规则设置」保存后同步单任务子任务上限到全局托管界面。"""
        cm = getattr(self.mw, "config_manager", None)
        if cm is None:
            return
        new_val = max(0, int(getattr(cm, "max_subtasks_per_batch", 10)))
        self.max_subtasks_per_batch = new_val
        if hasattr(self, "spin_max_subtasks"):
            self.spin_max_subtasks.blockSignals(True)
            self.spin_max_subtasks.setValue(new_val)
            self.spin_max_subtasks.blockSignals(False)
        self._update_param_summary_label()
        self._schedule_refresh()

    def _save_settings(self):
        self.threshold = self.spin_threshold.value()
        self.close_threshold = self.spin_close_threshold.value()
        if hasattr(self, "spin_max_points_per_account"):
            self.max_points_per_account = max(0, min(10000, int(self.spin_max_points_per_account.value())))
        if hasattr(self, "chk_allow_pro_fallback"):
            self.allow_pro_fallback = bool(self.chk_allow_pro_fallback.isChecked())
        if hasattr(self, "spin_max_subtasks"):
            self.max_subtasks_per_batch = self.spin_max_subtasks.value()
            cm = getattr(self.mw, "config_manager", None)
            if cm is not None and getattr(cm, "max_subtasks_per_batch", None) != self.max_subtasks_per_batch:
                cm.max_subtasks_per_batch = self.max_subtasks_per_batch
                try:
                    cm.save()
                except Exception:
                    pass
        self.group_size = self.spin_group.value()
        self.upload_timeout = self.spin_timeout.value()
        self.run_group_size = self.spin_run_group.value()
        self.run_wait_seconds = self.spin_run_wait.value()
        if hasattr(self, "spin_auto_retry"):
            self.auto_upload_retries = self.spin_auto_retry.value()
        if hasattr(self, "combo_auto_retry_mode"):
            self.auto_upload_retry_mode = self.combo_auto_retry_mode.currentData() or "reupload"
        if hasattr(self, "spin_cruise_dwell"):
            self.cruise_dwell_seconds = round(float(self.spin_cruise_dwell.value()), 2)
        if hasattr(self, "spin_cruise_interval"):
            self.cruise_interval_minutes = round(float(self.spin_cruise_interval.value()), 2)
        try:
            cm = getattr(self.mw, "config_manager", None)
            if cm is not None and getattr(cm, "hosted_engine", None) != self.hosted_engine:
                cm.hosted_engine = self.hosted_engine
                try:
                    cm.save()
                except Exception:
                    pass
            self.settings_file.write_text(json.dumps({
                "hosted_engine": self.hosted_engine,
                "vids_wave_group": self.vids_wave_group,
                "muse_wave_group": self.muse_wave_group,
                "gemini_wave_group": self.gemini_wave_group,
                "threshold": self.threshold, "close_threshold": self.close_threshold,
                "max_subtasks_per_batch": self.max_subtasks_per_batch,
                "max_points_per_account": self.max_points_per_account,
                "allow_pro_fallback": self.allow_pro_fallback,
                "group_size": self.group_size, "upload_timeout": self.upload_timeout,
                "run_group_size": self.run_group_size, "run_wait_seconds": self.run_wait_seconds,
                "auto_upload_retries": self.auto_upload_retries,
                "auto_upload_retry_mode": self.auto_upload_retry_mode,
                "cruise_dwell_seconds": self.cruise_dwell_seconds,
                "cruise_interval_minutes": self.cruise_interval_minutes,
                "layout_orientation": self.layout_orientation,
                "flow_wave_group": self.flow_wave_group,
                "flow_wave_size": self.flow_wave_size,
                "flow_wave_default_v2": True,
                "flow_wave_timeout": self.flow_wave_timeout,
                "flow_wave_timeout_v3": True,
                "flow_wave_auto_close": self.flow_wave_auto_close,
                "flow_wave_all_projects": self.flow_wave_all_projects},
                ensure_ascii=False, indent=2),
                encoding="utf-8")
        except Exception as e:
            logger.warning(f"保存托管设置失败: {e}")
        self._update_param_summary_label()
        self._schedule_refresh()

    def _schedule_save_settings(self):
        """参数输入防抖：连续修改数值时不再每按一次就写文件 + 重建两张表格，停止输入 400ms 后统一保存。"""
        if not hasattr(self, "_save_timer"):
            self._save_timer = QTimer(self)
            self._save_timer.setSingleShot(True)
            self._save_timer.timeout.connect(self._save_settings)
        self._save_timer.start(400)

    def _flush_pending_settings(self):
        t = getattr(self, "_save_timer", None)
        if t is not None and t.isActive():
            t.stop()
            self._save_settings()

    def showEvent(self, event):
        super().showEvent(event)
        if getattr(self, "_refresh_dirty", False):
            self._refresh_dirty = False
            self._schedule_refresh()

    # ──────────────────────────────── UI
    @staticmethod
    def _btn(text, color, hover, compact=False):
        b = QPushButton(text)
        pad = "3px 5px" if compact else "5px 10px"
        fs = "11px" if compact else "12px"
        b.setStyleSheet(
            f"QPushButton {{ background-color: {color}; color: white; font-weight: bold; padding: {pad}; font-size: {fs}; border-radius: 4px; border: none; }}"
            f"QPushButton:hover {{ background-color: {hover}; }} QPushButton:disabled {{ background-color: #9CA3AF; color: #E5E7EB; }}"
        )
        return b

    def _spin(self, lo, hi, val, suffix):
        s = QSpinBox()
        s.setRange(lo, hi)
        s.setValue(val)
        s.setSuffix(suffix)
        s.setStyleSheet("padding: 3px 6px; font-size: 12px;")
        s.valueChanged.connect(lambda _: self._schedule_save_settings())
        return s

    def _dspin(self, lo, hi, step, decimals, val, suffix):
        s = QDoubleSpinBox()
        s.setDecimals(decimals)
        s.setRange(lo, hi)
        s.setSingleStep(step)
        s.setValue(val)
        s.setSuffix(suffix)
        s.setStyleSheet("padding: 3px 6px; font-size: 12px;")
        s.valueChanged.connect(lambda _: self._schedule_save_settings())
        return s

    def _init_settings_dialog(self):
        """构建持久化的「⚙️ 全局托管参数设置」独立大窗，参数控件实时绑定到 self 供全部混入类使用。"""
        dlg = QDialog(self)
        dlg.setWindowTitle("⚙️ 全局托管参数设置")
        screen = QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else None
        dlg.resize(min(600, int(avail.width() * 0.88)) if avail else 600, min(520, int(avail.height() * 0.85)) if avail else 520)
        dlg.setMinimumSize(420, 360)

        outer = QVBoxLayout(dlg)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)

        scroll = QScrollArea(dlg)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(2, 2, 2, 2)
        bl.setSpacing(10)

        # ① 积分与分批策略
        g1 = QGroupBox("① 积分阈值与分批分配")
        gl1 = QGridLayout(g1)
        gl1.setSpacing(8)
        gl1.addWidget(QLabel("低积分阈值："), 0, 0)
        self.spin_threshold = self._spin(0, 100000, self.threshold, " 积分")
        gl1.addWidget(self.spin_threshold, 0, 1)
        gl1.addWidget(QLabel("关闭浏览器阈值："), 0, 2)
        self.spin_close_threshold = self._spin(0, 100000, self.close_threshold, " 积分")
        self.spin_close_threshold.setToolTip("在「🔴 一键关闭浏览器」窗口中自动勾选低于此积分的浏览器")
        gl1.addWidget(self.spin_close_threshold, 0, 3)
        gl1.addWidget(QLabel("单任务子任务上限："), 1, 0)
        self.spin_max_subtasks = self._spin(0, 100, self.max_subtasks_per_batch, " 个")
        self.spin_max_subtasks.setSpecialValueText("不限")
        self.spin_max_subtasks.setToolTip("单个批次分配的最大分镜数量（默认 10，0 为不限）")
        gl1.addWidget(self.spin_max_subtasks, 1, 1)
        gl1.addWidget(QLabel("单号每轮最大积分："), 1, 2)
        self.spin_max_points_per_account = self._spin(0, 10000, self.max_points_per_account, " 积分")
        self.spin_max_points_per_account.setSingleStep(10)
        self.spin_max_points_per_account.setSpecialValueText("不限")
        self.spin_max_points_per_account.setToolTip(
            "限制单个账号每轮最多消耗的积分（默认 50 积分）：先耗尽普通免费号每日 50 积分，防止把 Pro 高积分号一次榨干；0=不限"
        )
        gl1.addWidget(self.spin_max_points_per_account, 1, 3)
        self.chk_allow_pro_fallback = QCheckBox(
            "全部普通号首轮用尽后，如仍有剩余任务允许高积分号(Pro)按单轮上限继续补刀"
        )
        self.chk_allow_pro_fallback.setChecked(bool(self.allow_pro_fallback))
        self.chk_allow_pro_fallback.stateChanged.connect(lambda _: self._schedule_save_settings())
        gl1.addWidget(self.chk_allow_pro_fallback, 2, 0, 1, 4)
        bl.addWidget(g1)

        # ② 图片上传分组
        g2 = QGroupBox("② 图片并行上传")
        gl2 = QGridLayout(g2)
        gl2.setSpacing(8)
        gl2.addWidget(QLabel("每组并行浏览器数："), 0, 0)
        self.spin_group = self._spin(1, 50, self.group_size, " 个")
        gl2.addWidget(self.spin_group, 0, 1)
        gl2.addWidget(QLabel("单组上传超时："), 0, 2)
        self.spin_timeout = self._spin(15, 600, self.upload_timeout, " 秒")
        gl2.addWidget(self.spin_timeout, 0, 3)
        bl.addWidget(g2)

        # ③ 分批发送与失败自动重试
        g3 = QGroupBox("③ 分批发送与一键连贯重试")
        gl3 = QGridLayout(g3)
        gl3.setSpacing(8)
        gl3.addWidget(QLabel("每批启动浏览器数："), 0, 0)
        self.spin_run_group = self._spin(1, 50, self.run_group_size, " 个")
        gl3.addWidget(self.spin_run_group, 0, 1)
        gl3.addWidget(QLabel("批次间隔等待："), 0, 2)
        self.spin_run_wait = self._spin(1, 3600, self.run_wait_seconds, " 秒")
        gl3.addWidget(self.spin_run_wait, 0, 3)
        gl3.addWidget(QLabel("上传失败重试次数："), 1, 0)
        self.spin_auto_retry = self._spin(0, 10, self.auto_upload_retries, " 次")
        gl3.addWidget(self.spin_auto_retry, 1, 1)
        gl3.addWidget(QLabel("失败重试方式："), 1, 2)
        self.combo_auto_retry_mode = QComboBox()
        self.combo_auto_retry_mode.addItem("直接重新上传失败图片", "reupload")
        self.combo_auto_retry_mode.addItem("一键翻转失败图片再上传", "flip_reupload")
        mode_idx = self.combo_auto_retry_mode.findData(self.auto_upload_retry_mode)
        self.combo_auto_retry_mode.setCurrentIndex(mode_idx if mode_idx >= 0 else 0)
        self.combo_auto_retry_mode.currentIndexChanged.connect(lambda _: self._schedule_save_settings())
        gl3.addWidget(self.combo_auto_retry_mode, 1, 3)
        bl.addWidget(g3)

        # ④ 防休眠全局巡航
        g4 = QGroupBox("④ 防休眠巡航设置")
        gl4 = QGridLayout(g4)
        gl4.setSpacing(8)
        gl4.addWidget(QLabel("单浏览器前台停留："), 0, 0)
        self.spin_cruise_dwell = self._dspin(0.1, 60.0, 0.1, 1, self.cruise_dwell_seconds, " 秒")
        gl4.addWidget(self.spin_cruise_dwell, 0, 1)
        gl4.addWidget(QLabel("循环巡航间隔："), 0, 2)
        self.spin_cruise_interval = self._dspin(0.5, 180.0, 0.5, 1, self.cruise_interval_minutes, " 分钟")
        gl4.addWidget(self.spin_cruise_interval, 0, 3)
        bl.addWidget(g4)
        bl.addStretch(1)

        scroll.setWidget(body)
        outer.addWidget(scroll, stretch=1)

        foot = QHBoxLayout()
        foot.addWidget(QLabel("💡 修改即时保存并同步摘要"))
        foot.addStretch(1)
        btn_done = self._btn("✅ 完成", "#16A34A", "#15803D")
        btn_done.clicked.connect(lambda: (self._flush_pending_settings(), dlg.accept()))
        foot.addWidget(btn_done)
        outer.addLayout(foot)
        self.settings_dialog = dlg

    def open_settings_dialog(self):
        if hasattr(self, "settings_dialog") and self.settings_dialog:
            self.settings_dialog.exec()
            self._flush_pending_settings()

    def _current_max_points_per_account(self) -> int:
        if hasattr(self, "spin_max_points_per_account"):
            try:
                return max(0, int(self.spin_max_points_per_account.value()))
            except Exception:
                pass
        return max(0, int(getattr(self, "max_points_per_account", self.DEFAULT_MAX_POINTS_PER_ACCOUNT) or 0))

    def _current_allow_pro_fallback(self) -> bool:
        if hasattr(self, "chk_allow_pro_fallback"):
            try:
                return bool(self.chk_allow_pro_fallback.isChecked())
            except Exception:
                pass
        return bool(getattr(self, "allow_pro_fallback", self.DEFAULT_ALLOW_PRO_FALLBACK))

    def _update_param_summary_label(self):
        if not hasattr(self, "lbl_param_summary"):
            return
        if self._is_muse_engine():
            bm_model = self._get_bm_model() if hasattr(self, "_get_bm_model") else None
            cd_h = bm_model.get_default_muse_cooldown_hours() if (bm_model and hasattr(bm_model, "get_default_muse_cooldown_hours")) else 24
            self.lbl_param_summary.setText(
                f"🎨 Muse 引擎 · 单号串行连刷至冷却({cd_h}h)自动换号 · 免预传图 · 直存目标路径(免归位)"
            )
            return
        if self._is_gemini_engine():
            bm_model = self._get_bm_model() if hasattr(self, "_get_bm_model") else None
            cd_h = bm_model.get_default_gemini_cooldown_hours() if (bm_model and hasattr(bm_model, "get_default_gemini_cooldown_hours")) else 24
            self.lbl_param_summary.setText(
                f"💎 Gemini 引擎 · 创作视频(8~10s) · 单号串行连刷至冷却({cd_h}h)自动换号 · 直存免归位"
            )
            return
        if self._is_vids_engine():
            v_norm, v_pro = self._get_vids_monthly_limits()
            self.lbl_param_summary.setText(
                f"🎥 Vids 引擎 · 普通{v_norm}次/月 · Pro{v_pro}次/月(不限时长) · 满额才标本月已满(未满不冷却) · 自动激活窗口"
            )
            return
        if self._is_dual_flow_vids_engine():
            v_norm, v_pro = self._get_vids_monthly_limits()
            phase_txt = "当前:Vids" if getattr(self, "_dual_phase", "flow") == "vids" else "当前:Flow"
            self.lbl_param_summary.setText(
                f"🌊→🎥 双引擎({phase_txt}) · 先Flow后Vids · 阈值{self.threshold} · Vids {v_norm}/{v_pro}次/月"
            )
            return
        sub_txt = "不限" if int(self.max_subtasks_per_batch) == 0 else f"≤{self.max_subtasks_per_batch}"
        cap_pts = self._current_max_points_per_account()
        cap_txt = f"≤{cap_pts}分/轮" if cap_pts > 0 else "不限分"
        fb_txt = "Pro兜底" if self._current_allow_pro_fallback() else "严封顶"
        self.lbl_param_summary.setText(
            f"阈值{self.threshold} · 单号{cap_txt}({fb_txt}) · 子任务{sub_txt} · {self.group_size}/组 · 重试{self.auto_upload_retries}次 · 巡航{self.cruise_interval_minutes:.1f}m"
        )

    def _apply_split_orientation(self, orient: str):
        orient = "vertical" if str(orient).lower() == "vertical" else "horizontal"
        self.layout_orientation = orient
        is_v = (orient == "vertical")
        self.main_split.setOrientation(Qt.Orientation.Vertical if is_v else Qt.Orientation.Horizontal)
        self.main_split.setSizes([240, 320] if is_v else [540, 540])
        if hasattr(self, "btn_toggle_layout"):
            self.btn_toggle_layout.setText("◫ 左右" if is_v else "⬓ 上下")
            self.btn_toggle_layout.setToolTip("当前为上下堆叠，点击切换左右并排" if is_v else "当前为左右并排，点击切换上下堆叠")

    def toggle_split_orientation(self):
        nxt = "vertical" if self.layout_orientation == "horizontal" else "horizontal"
        self._apply_split_orientation(nxt)
        self._save_settings()

    def _init_ui(self):
        self._init_settings_dialog()

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(5)

        # 1) 单行精简主工具栏
        bar = QHBoxLayout()
        bar.setSpacing(3)

        self.btn_recognize = self._btn("🔌 识别", "#0EA5E9", "#0284C7", compact=True)
        self.btn_recognize.setToolTip("开启/停止识别浏览器插件；不使用全局托管时请保持关闭")
        self.btn_recognize.clicked.connect(self.on_toggle_recognition)
        bar.addWidget(self.btn_recognize)

        self.btn_refresh = self._btn("🔄 刷新", "#059669", "#047857", compact=True)
        self.btn_refresh.setToolTip("刷新所有已连接浏览器的实时积分与状态")
        self.btn_refresh.clicked.connect(self.on_refresh_points)
        bar.addWidget(self.btn_refresh)

        self.combo_workspace = QComboBox()
        self.combo_workspace.setSizeAdjustPolicy(self.combo_workspace.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_workspace.setMinimumContentsLength(4)
        self.combo_workspace.setMinimumWidth(75)
        self.combo_workspace.setMaximumWidth(120)
        self.combo_workspace.view().setMinimumWidth(260)
        self.combo_workspace.setToolTip("选择从哪一个「项目管理」页签分配项目（路径与下载归位完全隔离）")
        bar.addWidget(self.combo_workspace)

        self.combo_hosted_engine = QComboBox()
        self.combo_hosted_engine.addItem("🌊 Flow", "flow")
        self.combo_hosted_engine.addItem("🎥 Vids", "vids")
        self.combo_hosted_engine.addItem("🌊→🎥 Flow+Vids", "flow_then_vids")
        self.combo_hosted_engine.addItem("🎨 Muse", "muse")
        self.combo_hosted_engine.addItem("💎 Gemini", "gemini")
        eng_idx = self.combo_hosted_engine.findData(self.hosted_engine)
        self.combo_hosted_engine.setCurrentIndex(eng_idx if eng_idx >= 0 else 0)
        self.combo_hosted_engine.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_hosted_engine.setMinimumContentsLength(4)
        self.combo_hosted_engine.setMinimumWidth(74)
        self.combo_hosted_engine.setMaximumWidth(124)
        self.combo_hosted_engine.view().setMinimumWidth(145)
        self.combo_hosted_engine.setStyleSheet("font-weight: bold; font-size: 11px; padding: 2px 4px;")
        self.combo_hosted_engine.setToolTip(
            "切换口播全局托管的视频引擎：\n"
            "• 🌊 Flow：按剩余积分自动打包、预传图并下载后归位\n"
            "• 🎥 Vids：Google Vids 月度额度模式（普通25次/月，Pro 150次/月，不测实时额度/不限时长），满额才标本月已满（未满不冷却）\n"
            "• 🌊→🎥 Flow+Vids：先跑 Flow；Flow 可用浏览器或积分耗尽后，自动切入 Vids 接力刷完剩余分镜\n"
            "• 🎨 Muse：智能体随任务直传参考图、单号连刷至冷却自动换号、直接落盘项目目录（免归位）\n"
            "• 💎 Gemini：自动点「+ → 创作视频 → 画幅/视频模式」，默认约 8~10 秒，直存项目目录（免归位）"
        )
        self.combo_hosted_engine.currentIndexChanged.connect(self._on_hosted_engine_changed)
        bar.addWidget(self.combo_hosted_engine)

        self.btn_alloc_current = self._btn("📌 分当前", "#2563EB", "#1D4ED8", compact=True)
        self.btn_alloc_current.setToolTip("只分配所选工作区中当前打开的项目")
        self.btn_alloc_current.clicked.connect(lambda: self.on_allocate(all_projects=False))
        bar.addWidget(self.btn_alloc_current)

        self.btn_alloc_all = self._btn("📚 分勾选", "#7C3AED", "#6D28D9", compact=True)
        self.btn_alloc_all.setToolTip("分配所选工作区左侧列表中所有勾选的项目")
        self.btn_alloc_all.clicked.connect(lambda: self.on_allocate(all_projects=True))
        bar.addWidget(self.btn_alloc_all)

        self.btn_upload_and_run = self._btn("⚡ 一键开始", "#4F46E5", "#4338CA", compact=True)
        self.btn_upload_and_run.setToolTip("依次自动执行：分组上传图片 → 按设定重试失败图片 → 分批发送任务并生成")
        self.btn_upload_and_run.clicked.connect(self.start_upload_and_run)
        bar.addWidget(self.btn_upload_and_run)

        self.btn_flow_wave = self._btn("🌐 单窗并发", "#0D9488", "#0F766E", compact=True)
        self.btn_flow_wave.setToolTip(
            "按最大同时在线浏览器数单窗动态调度（直达各分身记忆 Flow 页）：每个浏览器独立运行，完成或异常立即单独关闭并补开下一个分身，互不拖累"
        )
        self.btn_flow_wave.clicked.connect(self.on_flow_wave_start)
        bar.addWidget(self.btn_flow_wave)

        self.btn_stop = self._btn("⏹ 停止", "#DC2626", "#B91C1C", compact=True)
        self.btn_stop.setToolTip("停止当前批量发送生成队列")
        self.btn_stop.clicked.connect(self.stop_run)
        bar.addWidget(self.btn_stop)

        self.btn_batch_check_video = self._btn("🔍 归位", "#EC4899", "#DB2777", compact=True)
        self.btn_batch_check_video.setToolTip("打开当前所选「项目管理」工作区的全项目视频完整性核查与一键批量归位")
        self.btn_batch_check_video.clicked.connect(self.on_open_batch_video_check)
        bar.addWidget(self.btn_batch_check_video)

        self.btn_cruise_loop = self._btn("🔁 巡航", "#7C3AED", "#6D28D9", compact=True)
        self.btn_cruise_loop.setToolTip("定时将执行中浏览器激活到前台，防止长时间后台休眠卡死")
        self.btn_cruise_loop.clicked.connect(lambda: self.start_cruise(loop_mode=True))
        bar.addWidget(self.btn_cruise_loop)

        self.btn_cruise_stop = self._btn("⏹ 停巡", "#DC2626", "#B91C1C", compact=True)
        self.btn_cruise_stop.setEnabled(False)
        self.btn_cruise_stop.setToolTip("立即停止巡航")
        self.btn_cruise_stop.clicked.connect(lambda: self.stop_cruise(finished_naturally=False))
        bar.addWidget(self.btn_cruise_stop)

        self.btn_hosted_settings = self._btn("⚙️ 参数", "#475569", "#334155", compact=True)
        self.btn_hosted_settings.setToolTip("弹出窗口配置积分阈值、分组大小、失败重试与巡航参数")
        self.btn_hosted_settings.clicked.connect(self.open_settings_dialog)
        bar.addWidget(self.btn_hosted_settings)

        # 低频按钮保留实体控件引用于隐藏容器，并通过「🧰 更多 ▾」统一触发
        self._legacy_btn_holder = QWidget(self)
        self._legacy_btn_holder.setVisible(False)
        self.btn_upload = self._btn("📤 仅上传图片", "#0891B2", "#0E7490")
        self.btn_upload.clicked.connect(lambda: self.start_upload(retry_only=False))
        self.btn_reupload = self._btn("🔁 重传失败图片", "#EA580C", "#C2410C")
        self.btn_reupload.clicked.connect(lambda: self.start_upload(retry_only=True))
        self.btn_flip_failed = self._btn("↔️ 一键翻转失败图", "#0D9488", "#0F766E")
        self.btn_flip_failed.clicked.connect(self.flip_failed_upload_images)
        self.btn_run = self._btn("🚀 仅发送任务生成", "#16A34A", "#15803D")
        self.btn_run.clicked.connect(self.start_run)
        self.btn_cruise_once = self._btn("🧭 单次巡航", "#0284C7", "#0369A1")
        self.btn_cruise_once.clicked.connect(lambda: self.start_cruise(loop_mode=False))
        self.btn_clear_media = self._btn("🗑️ 清空Flow媒体", "#475569", "#334155")
        self.btn_clear_media.setToolTip("仅清空各浏览器 Flow 项目页的图片/视频；Google Vids 页面的媒体不会被触碰")
        self.btn_clear_media.clicked.connect(self.on_clear_media_clicked)
        self.btn_clear_tasks = self._btn("🧹 清空插件任务", "#475569", "#334155")
        self.btn_clear_tasks.clicked.connect(self.on_clear_tasks_clicked)
        for hidden_b in (self.btn_upload, self.btn_reupload, self.btn_flip_failed, self.btn_run, self.btn_cruise_once, self.btn_clear_media, self.btn_clear_tasks):
            hidden_b.setParent(self._legacy_btn_holder)

        self.btn_more_ops = self._btn("🧰 更多 ▾", "#64748B", "#475569", compact=True)
        more_menu = QMenu(self.btn_more_ops)
        more_menu.setToolTipsVisible(True)
        act_up = more_menu.addAction("📤 步骤2：仅上传图片")
        act_up.triggered.connect(self.btn_upload.click)
        act_reup = more_menu.addAction("🔁 重新上传失败图片")
        act_reup.triggered.connect(self.btn_reupload.click)
        act_flip = more_menu.addAction("↔️ 一键翻转失败图片")
        act_flip.triggered.connect(self.btn_flip_failed.click)
        act_run = more_menu.addAction("🚀 步骤3：仅发送任务生成")
        act_run.triggered.connect(self.btn_run.click)
        more_menu.addSeparator()
        act_c1 = more_menu.addAction("🧭 单次巡航所有浏览器")
        act_c1.triggered.connect(self.btn_cruise_once.click)
        act_bvids = more_menu.addAction("🎥 批量打开 Vids 页面...")
        act_bvids.setToolTip("打开批量启动对话框，按分组、各自记忆页或多条 Vids 链接依次打开浏览器分身")
        act_bvids.triggered.connect(self._on_open_batch_vids_dialog)
        act_cm = more_menu.addAction("🗑️ 清空所有浏览器 Flow 媒体（不含 Vids）")
        act_cm.setToolTip("仅清空各浏览器 Flow 项目页的图片/视频；Google Vids 页面的媒体不会被触碰")
        act_cm.triggered.connect(self.btn_clear_media.click)
        act_ct = more_menu.addAction("🧹 清空所有浏览器插件任务")
        act_ct.triggered.connect(self.btn_clear_tasks.click)
        more_menu.aboutToShow.connect(lambda: (
            act_up.setEnabled(self.btn_upload.isEnabled()),
            act_reup.setEnabled(self.btn_reupload.isEnabled()),
            act_flip.setEnabled(self.btn_flip_failed.isEnabled()),
            act_run.setEnabled(self.btn_run.isEnabled()),
            act_c1.setEnabled(self.btn_cruise_once.isEnabled()),
        ))
        self.btn_more_ops.setMenu(more_menu)
        bar.addWidget(self.btn_more_ops)

        bar.addStretch(1)
        self.btn_toggle_layout = self._btn("⬓ 上下", "#334155", "#1E293B", compact=True)
        self.btn_toggle_layout.clicked.connect(self.toggle_split_orientation)
        bar.addWidget(self.btn_toggle_layout)
        root.addLayout(bar)

        # 2) 单行状态与参数摘要条
        stat_row = QHBoxLayout()
        stat_row.setSpacing(10)
        self.lbl_conn = QLabel("")
        self.lbl_conn.setStyleSheet("font-size: 11px; font-weight: bold;")
        stat_row.addWidget(self.lbl_conn)

        self.lbl_summary = QLabel("")
        self.lbl_summary.setStyleSheet("font-size: 11px; color: #5D4037;")
        stat_row.addWidget(self.lbl_summary)

        self.lbl_param_summary = QLabel("")
        self.lbl_param_summary.setStyleSheet("font-size: 11px; color: #64748B;")
        self.lbl_param_summary.setMinimumWidth(60)
        from PyQt6.QtWidgets import QSizePolicy
        self.lbl_param_summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        stat_row.addWidget(self.lbl_param_summary, 1)
        self._update_param_summary_label()

        self.lbl_auto_pipeline_status = QLabel("")
        self.lbl_auto_pipeline_status.setStyleSheet("color: #4F46E5; font-weight: bold; font-size: 11px;")
        stat_row.addWidget(self.lbl_auto_pipeline_status)

        self.lbl_run_group_status = QLabel("")
        self.lbl_run_group_status.setStyleSheet("color: #0369A1; font-weight: bold; font-size: 11px;")
        stat_row.addWidget(self.lbl_run_group_status)

        self.lbl_cruise_status = QLabel("")
        self.lbl_cruise_status.setStyleSheet("color: #6D28D9; font-weight: bold; font-size: 11px;")
        stat_row.addWidget(self.lbl_cruise_status)

        self.lbl_flow_wave_status = QLabel("")
        self.lbl_flow_wave_status.setStyleSheet("color: #0D9488; font-weight: bold; font-size: 11px;")
        stat_row.addWidget(self.lbl_flow_wave_status)

        self.lbl_wg = QLabel("🌐分组:")
        self.lbl_wg.setStyleSheet("font-size: 11px; font-weight: bold; color: #0F766E;")
        stat_row.addWidget(self.lbl_wg)
        self.combo_flow_browser_group = QComboBox()
        self.combo_flow_browser_group.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_flow_browser_group.setMinimumContentsLength(5)
        self.combo_flow_browser_group.setMinimumWidth(96)
        self.combo_flow_browser_group.setMaximumWidth(155)
        self.combo_flow_browser_group.view().setMinimumWidth(190)
        self.combo_flow_browser_group.setStyleSheet("font-size: 11px;")
        self.combo_flow_browser_group.setToolTip("选择「🌐 单窗并发」要打开的浏览器分身分组")
        self.combo_flow_browser_group.currentIndexChanged.connect(self._on_flow_browser_group_changed)
        stat_row.addWidget(self.combo_flow_browser_group)

        self.lbl_vids_wg = QLabel("🎥Vids:")
        self.lbl_vids_wg.setStyleSheet("font-size: 11px; font-weight: bold; color: #C2410C;")
        stat_row.addWidget(self.lbl_vids_wg)
        self.combo_vids_browser_group = QComboBox()
        self.combo_vids_browser_group.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_vids_browser_group.setMinimumContentsLength(5)
        self.combo_vids_browser_group.setMinimumWidth(92)
        self.combo_vids_browser_group.setMaximumWidth(140)
        self.combo_vids_browser_group.view().setMinimumWidth(190)
        self.combo_vids_browser_group.setStyleSheet("font-size: 11px;")
        self.combo_vids_browser_group.setToolTip("双引擎模式下，Flow 结束后自动切入 Vids 阶段时要打开的浏览器分身分组（推荐 Vids分组）")
        self.combo_vids_browser_group.currentIndexChanged.connect(self._on_vids_browser_group_changed)
        stat_row.addWidget(self.combo_vids_browser_group)
        self.lbl_vids_wg.setVisible(False)
        self.combo_vids_browser_group.setVisible(False)
        stat_row.addStretch(1)
        root.addLayout(stat_row)

        # 3) 默认左右并排双表工作区（支持一键切换上下）
        self.main_split = QSplitter(Qt.Orientation.Horizontal)

        bw = QWidget()
        bl = QVBoxLayout(bw)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(3)
        bhdr = CompactPaneHeader("🌐 在线浏览器")
        self.btn_locate = self._btn("📍 定位", "#B45309", "#92400E", compact=True)
        self.btn_locate.setToolTip("将选中的浏览器切到前台（也可直接双击表格行）")
        self.btn_locate.clicked.connect(self.on_locate_selected)
        bhdr.add_widget(self.btn_locate)

        self.btn_locate_failed = self._btn("⚠️ 失败", "#DC2626", "#B91C1C", compact=True)
        self.btn_locate_failed.setToolTip("逐个定位存在上传失败图片的浏览器")
        self.btn_locate_failed.clicked.connect(self.on_locate_next_failed)
        bhdr.add_widget(self.btn_locate_failed)

        self.btn_rename = self._btn("✏️ 备注", "#4B5563", "#374151", compact=True)
        self.btn_rename.setToolTip("给选中浏览器设置备注名称并同步到窗口标题")
        self.btn_rename.clicked.connect(self.on_rename_selected)
        bhdr.add_widget(self.btn_rename)

        self.btn_close_marked = self._btn("🔴 一键关闭浏览器", "#DC2626", "#B91C1C", compact=True)
        self.btn_close_marked.setToolTip("打开在线浏览器列表，支持勾选关闭或全选低于阈值的浏览器")
        self.btn_close_marked.clicked.connect(self.on_close_marked)
        bhdr.add_widget(self.btn_close_marked)
        bl.addWidget(bhdr)

        self.tbl_browsers = QTableWidget(0, 8)
        self.tbl_browsers.setHorizontalHeaderLabels(["状态", "浏览器ID", "配置", "账号", "积分", "批次", "预计/余", "进度"])
        self._setup_table(self.tbl_browsers, stretch_cols=(1, 5, 7))
        self.tbl_browsers.cellDoubleClicked.connect(self._on_browser_double_clicked)
        bl.addWidget(self.tbl_browsers)
        self.main_split.addWidget(bw)

        tw = QWidget()
        tl = QVBoxLayout(tw)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(3)
        thdr = CompactPaneHeader("📦 托管任务批次")
        self.btn_clear_plan = self._btn("🧹 清空分配", "#6B7280", "#4B5563", compact=True)
        self.btn_clear_plan.clicked.connect(self.on_clear_plan)
        thdr.add_widget(self.btn_clear_plan)
        tl.addWidget(thdr)

        self.tbl_batches = QTableWidget(0, 7)
        self.tbl_batches.setHorizontalHeaderLabels(["项目", "批次", "分镜", "积分", "分配浏览器（双击定位）", "上传", "生成结果"])
        self._setup_table(self.tbl_batches, stretch_cols=(0, 4, 5, 6))
        self.tbl_batches.cellDoubleClicked.connect(self._on_batch_double_clicked)
        tl.addWidget(self.tbl_batches)
        self.main_split.addWidget(tw)

        self._apply_split_orientation(self.layout_orientation)
        root.addWidget(self.main_split, stretch=1)

        # 4) 默认折叠的底部运行日志抽屉（始终显示最新 1 条动态）
        self.log_drawer = CollapsibleLogDrawer("运行日志", default_expanded=False, max_height=140, parent=self)
        self.log_text = self.log_drawer.text_edit
        root.addWidget(self.log_drawer)
        self._apply_hosted_engine_ui()

    @staticmethod
    def _setup_table(t, stretch_cols):
        hdr = t.horizontalHeader()
        for c in range(t.columnCount()):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.Stretch if c in stretch_cols
                                     else QHeaderView.ResizeMode.ResizeToContents)
        t.verticalHeader().setVisible(False)
        t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        t.setStyleSheet("QTableWidget { background-color: white; border: 1px solid #D7CCC8; border-radius: 4px; font-size: 12px; color: #5D4037; }"
                        "QHeaderView::section { background-color: #EDE0D4; color: #5D4037; font-weight: bold; padding: 4px; border: none; }")

    def _log(self, msg):
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        if hasattr(self, "log_drawer") and self.log_drawer is not None:
            self.log_drawer.append_log(line)
        else:
            self.log_text.append(line)
        logger.info(f"[Hosted] {msg}")

    # ──────────────────────────────── 引擎切换与浏览器信息
    def _is_vids_engine(self) -> bool:
        return str(getattr(self, "hosted_engine", "flow") or "flow").strip().lower() == "vids"

    def _is_dual_flow_vids_engine(self) -> bool:
        return str(getattr(self, "hosted_engine", "flow") or "flow").strip().lower() == "flow_then_vids"

    def _is_muse_engine(self) -> bool:
        return str(getattr(self, "hosted_engine", "flow") or "flow").strip().lower() == "muse"

    def _is_gemini_engine(self) -> bool:
        return str(getattr(self, "hosted_engine", "flow") or "flow").strip().lower() == "gemini"

    def _active_hosted_engine(self) -> str:
        if getattr(self, "flow_wave_active", False) and getattr(self, "_flow_rolling_mode", False):
            re = str(getattr(self, "_flow_rolling_engine", "flow") or "flow").strip().lower()
            if re in ("flow", "vids", "muse", "gemini"):
                return re
        eng = str(getattr(self, "hosted_engine", "flow") or "flow").strip().lower()
        if eng == "vids":
            return "vids"
        if eng == "flow_then_vids":
            return "vids" if str(getattr(self, "_dual_phase", "flow") or "flow").strip().lower() == "vids" else "flow"
        if eng == "muse":
            return "muse"
        if eng == "gemini":
            return "gemini"
        return "flow"

    def _is_rolling_vids(self) -> bool:
        if getattr(self, "flow_wave_active", False) and getattr(self, "_flow_rolling_mode", False):
            return str(getattr(self, "_flow_rolling_engine", "flow") or "flow").strip().lower() == "vids"
        return self._active_hosted_engine() == "vids"

    def _is_rolling_muse(self) -> bool:
        if getattr(self, "flow_wave_active", False) and getattr(self, "_flow_rolling_mode", False):
            return str(getattr(self, "_flow_rolling_engine", "flow") or "flow").strip().lower() == "muse"
        return self._is_muse_engine()

    def _is_rolling_gemini(self) -> bool:
        if getattr(self, "flow_wave_active", False) and getattr(self, "_flow_rolling_mode", False):
            return str(getattr(self, "_flow_rolling_engine", "flow") or "flow").strip().lower() == "gemini"
        return self._is_gemini_engine()

    def _get_vids_monthly_limits(self) -> tuple[int, int]:
        bm_model = self._get_bm_model() if hasattr(self, "_get_bm_model") else None
        if bm_model and callable(getattr(bm_model, "get_vids_monthly_limits", None)):
            try:
                norm_l, pro_l = bm_model.get_vids_monthly_limits()
                return max(1, int(norm_l or 25)), max(1, int(pro_l or 150))
            except Exception:
                pass
        return 25, 150

    def _is_vids_client_available(self, c: dict | None) -> tuple[bool, str]:
        if not isinstance(c, dict):
            return False, "未连接"
        bm_model = self._get_bm_model() if hasattr(self, "_get_bm_model") else None
        if bm_model and callable(getattr(bm_model, "get_vids_status", None)):
            try:
                st, rem, _at, _lim = bm_model.get_vids_status(c)
                if st == "exhausted":
                    fmt_fn = getattr(bm_model, "format_vids_cooldown_short", None)
                    short = fmt_fn(rem) if callable(fmt_fn) else "月末解锁"
                    return False, f"本月次数已满({short})"
            except Exception:
                pass
        return True, ""

    def _get_vids_monthly_limit_for_client(self, c: dict | None) -> int:
        bm_model = self._get_bm_model() if hasattr(self, "_get_bm_model") else None
        if bm_model and callable(getattr(bm_model, "get_vids_monthly_limit", None)):
            try:
                return max(1, int(bm_model.get_vids_monthly_limit(c) or 25))
            except Exception:
                pass
        return 25

    def _mark_muse_nav_grace(self, cid: str | None, seconds: float | None = None):
        import time as _t
        cid_s = str(cid or "").strip()
        if not cid_s:
            return
        dur = float(self.MUSE_NAV_GRACE_SEC if seconds is None else seconds)
        self._muse_nav_wait_until[cid_s] = _t.monotonic() + max(2.0, dur)

    def _clear_muse_nav_grace(self, cid: str | None):
        cid_s = str(cid or "").strip()
        if cid_s:
            self._muse_nav_wait_until.pop(cid_s, None)

    def _is_muse_in_nav_grace(self, cid: str | None) -> bool:
        import time as _t
        cid_s = str(cid or "").strip()
        if not cid_s:
            return False
        until = float(self._muse_nav_wait_until.get(cid_s) or 0.0)
        if until <= 0.0:
            return False
        if _t.monotonic() <= until:
            return True
        self._muse_nav_wait_until.pop(cid_s, None)
        return False

    def _is_muse_profile_busy(self, cid: str | None, *, pid: str = "", iid: str = "", exclude_batch: dict | None = None) -> bool:
        """硬护栏：确保同一个 Muse 账号/分身任何时刻最多只有 1 条在跑口播任务，绝不同号并行！"""
        cid_s = str(cid or "").strip()
        entry = (self.plan or {}).get(cid_s) or {}
        c_live = self._get_rolling_muse_client(cid_s) if cid_s else None
        pid_s = str(
            pid
            or (c_live or {}).get("launch_profile_id")
            or (c_live or {}).get("profile_id")
            or (getattr(self, "_flow_rolling_cid_to_pid", None) or {}).get(cid_s)
            or ""
        ).strip()
        raw_iid = str(iid or (c_live or {}).get("instance_id") or entry.get("iid") or "").strip()
        fc_iid = raw_iid if raw_iid.upper().startswith("FC-") else ""
        if not (pid_s or fc_iid or cid_s):
            return False
        for b in (self.batches or []):
            if b is exclude_batch or b.get("engine") != "muse":
                continue
            if b.get("run_state") not in ("已发送", "生成中"):
                continue
            bcid = str(b.get("cid") or "").strip()
            if cid_s and bcid and bcid == cid_s:
                return True
            bpid = str(b.get("_profile_id") or (getattr(self, "_flow_rolling_cid_to_pid", None) or {}).get(bcid) or "").strip()
            biid = str(b.get("iid") or "").strip()
            if pid_s and bpid and bpid == pid_s:
                return True
            if fc_iid and biid.upper().startswith("FC-") and biid == fc_iid:
                return True
        return False

    def _is_muse_client_available(self, c: dict | None) -> tuple[bool, str]:
        if not isinstance(c, dict):
            return False, "未连接"
        if c.get("logged_in") is False:
            return False, str(c.get("login_reason") or "未登录 Muse")
        bm_model = self._get_bm_model() if hasattr(self, "_get_bm_model") else None
        if bm_model and callable(getattr(bm_model, "get_muse_status", None)):
            try:
                m_st, m_rem, _m_last = bm_model.get_muse_status(c)
                if m_st == "not_logged_in":
                    return False, "未登录 Muse"
                if m_st == "cooldown":
                    fmt_fn = getattr(bm_model, "format_muse_cooldown_short", None)
                    short = fmt_fn(m_rem) if callable(fmt_fn) else f"{max(1, int(m_rem // 3600))}h"
                    return False, f"冷却中({short})"
            except Exception:
                pass
        if c.get("muse_cooldown"):
            until_ts = float(c.get("muse_cooldown_until") or 0.0)
            if until_ts <= 0 or until_ts > time.time():
                return False, str(c.get("muse_cooldown_reason") or "Muse 冷却中")
        return True, ""

    def _mark_gemini_nav_grace(self, cid: str | None, seconds: float | None = None):
        import time as _t
        cid_s = str(cid or "").strip()
        if not cid_s:
            return
        dur = float(self.GEMINI_NAV_GRACE_SEC if seconds is None else seconds)
        self._gemini_nav_wait_until[cid_s] = _t.monotonic() + max(2.0, dur)

    def _clear_gemini_nav_grace(self, cid: str | None):
        cid_s = str(cid or "").strip()
        if cid_s:
            self._gemini_nav_wait_until.pop(cid_s, None)

    def _is_gemini_in_nav_grace(self, cid: str | None) -> bool:
        import time as _t
        cid_s = str(cid or "").strip()
        if not cid_s:
            return False
        until = float(self._gemini_nav_wait_until.get(cid_s) or 0.0)
        if until <= 0.0:
            return False
        if _t.monotonic() <= until:
            return True
        self._gemini_nav_wait_until.pop(cid_s, None)
        return False

    def _is_gemini_profile_busy(self, cid: str | None, *, pid: str = "", iid: str = "", exclude_batch: dict | None = None) -> bool:
        """硬护栏：确保同一个 Gemini 账号/分身任何时刻最多只有 1 条在跑视频任务，绝不同号并行！"""
        cid_s = str(cid or "").strip()
        entry = (self.plan or {}).get(cid_s) or {}
        c_live = self._get_rolling_gemini_client(cid_s) if cid_s else None
        pid_s = str(
            pid
            or (c_live or {}).get("launch_profile_id")
            or (c_live or {}).get("profile_id")
            or (getattr(self, "_flow_rolling_cid_to_pid", None) or {}).get(cid_s)
            or ""
        ).strip()
        raw_iid = str(iid or (c_live or {}).get("instance_id") or entry.get("iid") or "").strip()
        fc_iid = raw_iid if raw_iid.upper().startswith("FC-") else ""
        if not (pid_s or fc_iid or cid_s):
            return False
        for b in (self.batches or []):
            if b is exclude_batch or b.get("engine") != "gemini":
                continue
            if b.get("run_state") not in ("已发送", "生成中"):
                continue
            bcid = str(b.get("cid") or "").strip()
            if cid_s and bcid and bcid == cid_s:
                return True
            bpid = str(b.get("_profile_id") or (getattr(self, "_flow_rolling_cid_to_pid", None) or {}).get(bcid) or "").strip()
            biid = str(b.get("iid") or "").strip()
            if pid_s and bpid and bpid == pid_s:
                return True
            if fc_iid and biid.upper().startswith("FC-") and biid == fc_iid:
                return True
        return False

    def _is_gemini_client_available(self, c: dict | None) -> tuple[bool, str]:
        if not isinstance(c, dict):
            return False, "未连接"
        if c.get("logged_in") is False:
            return False, str(c.get("login_reason") or "未登录 Gemini")
        if c.get("music_busy"):
            return False, "正在生成音乐"
        bm_model = self._get_bm_model() if hasattr(self, "_get_bm_model") else None
        if bm_model and callable(getattr(bm_model, "get_gemini_status", None)):
            try:
                g_st, g_rem, _g_last = bm_model.get_gemini_status(c)
                if g_st == "not_logged_in":
                    return False, "未登录 Gemini"
                if g_st == "cooldown":
                    fmt_fn = getattr(bm_model, "format_gemini_cooldown_short", None)
                    short = fmt_fn(g_rem) if callable(fmt_fn) else f"{max(1, int(g_rem // 3600))}h"
                    return False, f"冷却中({short})"
            except Exception:
                pass
        if c.get("gemini_cooldown"):
            until_ts = float(c.get("gemini_cooldown_until") or 0.0)
            if until_ts <= 0 or until_ts > time.time():
                return False, str(c.get("gemini_cooldown_reason") or "Gemini 冷却中")
        return True, ""

    def _apply_hosted_engine_ui(self):
        is_muse = self._is_muse_engine()
        is_gemini = self._is_gemini_engine()
        is_vids = self._is_vids_engine()
        is_dual = self._is_dual_flow_vids_engine()
        v_norm, v_pro = self._get_vids_monthly_limits()
        if hasattr(self, "lbl_vids_wg"):
            self.lbl_vids_wg.setVisible(is_dual)
        if hasattr(self, "combo_vids_browser_group"):
            self.combo_vids_browser_group.setVisible(is_dual)
        if hasattr(self, "lbl_wg"):
            if is_dual:
                self.lbl_wg.setText("🌊Flow:")
            elif is_vids:
                self.lbl_wg.setText("🎥分组:")
            elif is_muse:
                self.lbl_wg.setText("🎨分组:")
            elif is_gemini:
                self.lbl_wg.setText("💎分组:")
            else:
                self.lbl_wg.setText("🌐分组:")
        if hasattr(self, "btn_refresh"):
            if is_muse:
                tip = "向所有已连接的 Muse 浏览器发送状态自检（登录态与冷却状态）"
            elif is_gemini:
                tip = "向所有已连接的 Gemini 浏览器发送状态自检（登录态、音乐占用与冷却状态）"
            elif is_vids:
                tip = "Vids 不支持实时额度检测；点击仅刷新在线状态与月度已满标记"
            else:
                tip = "刷新所有已连接浏览器的实时积分与状态"
            self.btn_refresh.setToolTip(tip)
        if hasattr(self, "btn_upload_and_run"):
            if is_muse:
                self.btn_upload_and_run.setText("🎨 一键开始")
                self.btn_upload_and_run.setToolTip("Muse 引擎免预传图：直接按序派发口播任务给已分配的 Muse 浏览器并直存目标路径（免归位）")
            elif is_gemini:
                self.btn_upload_and_run.setText("💎 一键开始")
                self.btn_upload_and_run.setToolTip("Gemini 创作视频引擎免预传图：自动点「+ → 创作视频 → 画幅/视频模式」，默认约 8~10 秒，直存目标路径（免归位）")
            elif is_vids:
                self.btn_upload_and_run.setText("🎥 一键开始")
                self.btn_upload_and_run.setToolTip(
                    f"Vids 引擎免预传图：按单项目独立拆批不混批、不重复，每号最多分配 {v_norm}(普通)/{v_pro}(Pro) 个任务（不限时长），"
                    "满额才标本月已满（未满不冷却），派发与传图期间自动激活窗口"
                )
            elif is_dual:
                self.btn_upload_and_run.setText("🌊→🎥 开始")
                self.btn_upload_and_run.setToolTip(
                    "双引擎托管：先执行 Flow；Flow 结束后若仍有未完成分镜且存在可用 Vids 浏览器，自动切入 Vids 接力刷完剩余分镜"
                )
            else:
                self.btn_upload_and_run.setText("⚡ 一键开始")
                self.btn_upload_and_run.setToolTip("依次自动执行：分组上传图片 → 按设定重试失败图片 → 分批发送任务并生成")
        if hasattr(self, "btn_flow_wave"):
            if is_muse:
                self.btn_flow_wave.setText("🎨 单窗并发")
                self.btn_flow_wave.setToolTip(
                    "Muse 单窗动态并发（直达 https://muse.ai/thread/new）：单号连续跑完一条自动切新旁聊跑下一条，直到额度耗尽自动标记冷却并拉起下一个 Muse 分身，视频直存目标路径（免归位）"
                )
            elif is_gemini:
                self.btn_flow_wave.setText("💎 单窗并发")
                self.btn_flow_wave.setToolTip(
                    "Gemini 单窗动态并发（直达 https://gemini.google.com/app）：自动点「+ → 创作视频 → 画幅/视频模式」，单号连刷至冷却自动换号，视频直存目标路径（免归位）"
                )
            elif is_vids:
                self.btn_flow_wave.setText("🎥 单窗并发")
                self.btn_flow_wave.setToolTip(
                    f"Google Vids 单窗动态并发（直达各分身记忆 Vids 页）：每号最多分配 {v_norm}(普通)/{v_pro}(Pro) 个任务，按项目独立拆批不重复；"
                    "满额才标记本月次数已满（未满不冷却），派发与上传期间自动激活窗口"
                )
            elif is_dual:
                self.btn_flow_wave.setText("🌊→🎥 并发")
                self.btn_flow_wave.setToolTip(
                    "Flow+Vids 双引擎单窗动态并发：先用 Flow 分组刷完所有可用 Flow 浏览器；"
                    "若仍有未完成分镜，自动拉起 Vids 分组接力完成剩余任务！"
                )
            else:
                self.btn_flow_wave.setText("🌐 单窗并发")
                self.btn_flow_wave.setToolTip(
                    "按最大同时在线浏览器数单窗动态调度（直达各分身记忆 Flow 页）：每个浏览器独立运行，完成或异常立即单独关闭并补开下一个分身，互不拖累"
                )
        if hasattr(self, "btn_batch_check_video"):
            self.btn_batch_check_video.setToolTip(
                "Muse / Gemini 视频已直接落盘到项目 downloads/videos/ 目录（免归位）；点击此处可快速核查全项目视频完整性"
                if (is_muse or is_gemini) else "打开当前所选「项目管理」工作区的全项目视频完整性核查与一键批量归位"
            )
        if hasattr(self, "combo_flow_browser_group"):
            if is_muse:
                g_tip = "选择「🎨 单窗并发」执行 Muse 口播任务时要打开的浏览器分身分组（推荐 Muse分组）"
            elif is_gemini:
                g_tip = "选择「💎 单窗并发」执行 Gemini 创作视频任务时要打开的浏览器分身分组（推荐 Gemini分组）"
            elif is_vids:
                g_tip = "选择「🎥 单窗并发」执行 Google Vids 任务时要打开的浏览器分身分组（推荐 Vids分组）"
            elif is_dual:
                g_tip = "选择双引擎第 1 阶段（Flow）要打开的浏览器分身分组"
            else:
                g_tip = "选择「🌐 单窗并发」执行 Flow 任务时要打开的浏览器分身分组"
            self.combo_flow_browser_group.setToolTip(g_tip)
        self._update_param_summary_label()

    def _on_hosted_engine_changed(self, _idx: int):
        if not hasattr(self, "combo_hosted_engine"):
            return
        new_eng = str(self.combo_hosted_engine.currentData() or "flow").strip().lower()
        new_eng = new_eng if new_eng in ("flow", "vids", "flow_then_vids", "muse", "gemini") else "flow"
        if new_eng == self.hosted_engine:
            return
        if self._busy() or self.flow_wave_active:
            QMessageBox.warning(self, "提示", "当前托管任务或单窗并发正在运行中，请先点击「⏹ 停止」后再切换视频引擎。")
            self.combo_hosted_engine.blockSignals(True)
            prev_idx = self.combo_hosted_engine.findData(self.hosted_engine)
            self.combo_hosted_engine.setCurrentIndex(prev_idx if prev_idx >= 0 else 0)
            self.combo_hosted_engine.blockSignals(False)
            return
        self.hosted_engine = new_eng
        self._dual_phase = "flow"
        self._dual_stop_requested = False
        self._dual_pending_vids_cfg = None
        if self.batches or self.plan:
            self.batches = []
            self.plan = {}
        self._apply_hosted_engine_ui()
        self.refresh_browser_group_combo()
        self._save_settings()
        log_map = {
            "muse": "🎨 已切换全局托管引擎 → Muse 智能体（直传参考图 · 单号连刷至冷却自动换号 · 直存目标路径免归位）",
            "gemini": "💎 已切换全局托管引擎 → Gemini 创作视频（自动点 + → 创作视频 → 画幅/视频模式 · 默认约8~10s · 直存免归位）",
            "vids": "🎥 已切换全局托管引擎 → Google Vids（不测实时额度 · 普通25/Pro150次每月 · 按项目独立拆批不重复 · 满额才标本月已满）",
            "flow_then_vids": "🌊→🎥 已切换全局托管引擎 → Flow+Vids 双引擎（先跑 Flow，耗尽后自动切入 Vids 接力）",
            "flow": "🌊 已切换全局托管引擎 → Google Flow（按剩余积分拆批 · 分组传图 · 批量归位）",
        }
        self._log(log_map.get(new_eng, log_map["flow"]))
        self.refresh_all()

    def _clients(self):
        try:
            clients = self.plugin_server.get_online_clients() if self.plugin_server else []
            active_eng = self._active_hosted_engine()
            if active_eng == "muse":
                return [c for c in clients if str(c.get("platform") or "").strip().lower() == "muse"]
            if active_eng == "gemini":
                return [c for c in clients if str(c.get("platform") or "").strip().lower() in ("gemini", "gemini_music")]
            if active_eng == "vids":
                return [c for c in clients if is_vids_client(c) or str(c.get("platform") or "").strip().lower() == "vids"]
            excluded = {
                "runninghub", "muse", "vids", "dola", "seedance", "pixverse",
                "chatgpt", "gpt", "colab", "colab_h3", "gemini", "gemini_music",
            }
            return [
                c for c in clients
                if str(c.get("platform") or "flow").strip().lower() not in excluded and not is_vids_client(c)
            ]
        except Exception:
            return []

    @staticmethod
    def _email(c):
        e = c.get("email") or ""
        if e:
            return e
        cid = c.get("client_id", "")
        if c.get("instance_id"):
            return ""
        return cid.split(" (W#")[0] if " (W#" in cid else cid

    @staticmethod
    def _iid(c):
        return (c or {}).get("instance_id") or (c or {}).get("iid") or ""

    def _alias(self, key):
        """备注：优先按浏览器 ID，其次按邮箱（兼容旧数据）。key 可以是 dict 或字符串。"""
        if isinstance(key, dict):
            iid = self._iid(key)
            if iid and self.aliases.get(iid):
                return self.aliases[iid]
            if key.get("instance_name"):
                return key["instance_name"]
            em = key.get("email") or ""
            return self.aliases.get(em, "") if em else ""
        return self.aliases.get(key, "") if key else ""

    def _label(self, x):
        """
        浏览器显示名：FC-XXXXX（备注）· 配置 · 邮箱
        x 可以是在线 client dict、plan entry、batch dict，或旧的邮箱字符串。
        """
        if isinstance(x, dict):
            if x.get("who"):
                # plan entry / batch：用分配时记录的身份，再补上最新备注
                c = self._client_for(x)
                return self._who(c) if c else x["who"]
            return self._who(x)
        a = self._alias(x)
        return f"{x}（{a}）" if a else (x or "")

    def _who(self, c):
        iid = self._iid(c)
        alias = self._alias(c)
        email = self._email(c)
        prof = c.get("profile") or ""
        parts = []
        head = iid or email or c.get("client_id", "")
        if alias:
            head += f"（{alias}）"
        parts.append(head)
        if prof and prof not in ("未知端口",):
            parts.append(prof)
        if iid and email:
            parts.append(email)
        return " · ".join(parts)

    def _client_for(self, entry):
        """只查找，不修改 plan。"""
        clients = self._clients()
        cid = entry.get("cid")
        for c in clients:
            if cid and c.get("client_id") == cid:
                return c
        iid = self._iid(entry)
        if iid:
            for c in clients:
                if c.get("instance_id") == iid and not c.get("secondary_tab"):
                    return c
            for c in clients:
                if c.get("instance_id") == iid:
                    return c
        return None

    def _is_low(self, c):
        return bool(c.get("points_known")) and int(c.get("remaining_points", 0)) < self.threshold

    def _resolve_client(self, entry):
        """按 client_id → 浏览器唯一 ID 找在线浏览器（页面刷新/重连后 ID 不变）；旧版插件才退回按唯一邮箱匹配。"""
        clients = self._clients()
        if (entry.get("engine") == "vids" or is_vids_client(entry)) and hasattr(self, "_get_vids_clients_from_server"):
            v_clients = self._get_vids_clients_from_server()
            if v_clients:
                clients = v_clients
        for c in clients:
            if c.get("client_id") == entry["cid"]:
                return c
        m = []
        iid = self._iid(entry)
        if iid:
            m = [c for c in clients if c.get("instance_id") == iid]
            m.sort(key=lambda c: bool(c.get("secondary_tab")))
            m = m[:1]
        elif entry.get("email"):
            m = [c for c in clients if not c.get("instance_id") and c.get("email") == entry["email"]]
        if len(m) == 1:
            old = entry["cid"]
            entry["cid"] = m[0]["client_id"]
            if old in self.plan and old != entry["cid"]:
                self.plan[entry["cid"]] = self.plan.pop(old)
                if hasattr(self, "run_released_cids") and old in self.run_released_cids:
                    self.run_released_cids.discard(old)
                    self.run_released_cids.add(entry["cid"])
                for b in self.batches:
                    if b.get("cid") == old:
                        b["cid"] = entry["cid"]
            return m[0]
        return None

    # ──────────────────────────────── 刷新 UI
    def _schedule_refresh(self, *a):
        self._emit_channel_status()
        if self._refresh_pending:
            return
        self._refresh_pending = True
        QTimer.singleShot(250, self._do_refresh)

    def _do_refresh(self):
        self._refresh_pending = False
        self._emit_channel_status()
        # 页面不可见时（切到其它标签页）不重建表格，等切回来再统一刷新，避免后台持续卡顿
        if not self.isVisible():
            self._refresh_dirty = True
            return
        self.refresh_all()

    def refresh_all(self):
        # 批量写表期间暂停「按内容自适应列宽」的逐格重算（浏览器/批次多时这是卡顿主因）
        from views.table_delegates import bulk_table_update
        with bulk_table_update(self.tbl_browsers):
            self._refresh_browsers()
        with bulk_table_update(self.tbl_batches):
            self._refresh_batches()

    def _refresh_browsers(self):
        clients = self._clients()
        active_eng = self._active_hosted_engine()
        is_muse = (active_eng == "muse")
        is_gemini = (active_eng == "gemini")
        is_vids = (active_eng == "vids")
        low = sum(1 for c in clients if self._is_low(c)) if (not is_muse and not is_gemini and not is_vids) else 0
        no_id = sum(1 for c in clients if not c.get("instance_id"))
        self._update_recognize_btn()
        if not self._is_recognizing():
            self.lbl_conn.setText("⚪ 未开启识别（插件休眠中，手动模式不受影响）")
        elif is_muse:
            primary_m = [c for c in clients if not c.get("secondary_tab")]
            avail_cnt = sum(1 for c in primary_m if self._is_muse_client_available(c)[0])
            unavail_cnt = len(primary_m) - avail_cnt
            self.lbl_conn.setText(
                f"🟢 识别中(Muse) | 在线 {len(primary_m)} 个 | 可用 {avail_cnt} 个"
                + (f" | ❄️ 冷却/未登录 {unavail_cnt} 个" if unavail_cnt else "")
            )
        elif is_gemini:
            primary_g = [c for c in clients if not c.get("secondary_tab")]
            avail_cnt = sum(1 for c in primary_g if self._is_gemini_client_available(c)[0])
            unavail_cnt = len(primary_g) - avail_cnt
            self.lbl_conn.setText(
                f"🟢 识别中(Gemini) | 在线 {len(primary_g)} 个 | 可用 {avail_cnt} 个"
                + (f" | ❄️ 冷却/占用/未登录 {unavail_cnt} 个" if unavail_cnt else "")
            )
        elif is_vids:
            primary_v = [c for c in clients if not c.get("secondary_tab")]
            avail_cnt = sum(1 for c in primary_v if self._is_vids_client_available(c)[0])
            full_cnt = len(primary_v) - avail_cnt
            self.lbl_conn.setText(
                f"🟢 识别中(Vids) | 在线 {len(primary_v)} 个 | 可用 {avail_cnt} 个"
                + (f" | 📅 本月已满 {full_cnt} 个" if full_cnt else "")
            )
        else:
            dual_tag = "(双引擎·Flow阶段)" if self._is_dual_flow_vids_engine() else ""
            extra_vids_hint = ""
            try:
                v_online = [c for c in self._get_vids_clients_from_server() if not c.get("secondary_tab")]
                if v_online:
                    extra_vids_hint = f" | 🎥 另有{len(v_online)}个Vids(切引擎可见)"
            except Exception:
                pass
            self.lbl_conn.setText(
                f"🟢 识别中{dual_tag} | 在线浏览器 {len(clients)} 个 | 已标记低积分 {low} 个"
                + (f" | ⚠️ {no_id} 个插件为旧版（无浏览器ID）" if no_id else "")
                + extra_vids_hint
            )

        # 同一邮箱出现在多个不同浏览器（邮箱读取不准或真的同号多开）→ 提示
        email_count = {}
        for c in clients:
            em = self._email(c)
            if em and not c.get("secondary_tab"):
                email_count[em] = email_count.get(em, 0) + 1

        rows = sorted(clients, key=lambda c: (bool(c.get("secondary_tab")), (self._alias(c) or "").lower(), self._iid(c) or c.get("client_id", "")))
        online_ids = {c.get("client_id") for c in clients}
        offline = [e for cid, e in self.plan.items() if cid not in online_ids and not self._client_for(e)]
        self._browser_row_cids = [c.get("client_id") for c in rows] + [e["cid"] for e in offline]
        self.tbl_browsers.setUpdatesEnabled(False)
        try:
            self.tbl_browsers.setRowCount(len(rows) + len(offline))
            for i, c in enumerate(rows):
                cid = c.get("client_id")
                email = self._email(c)
                known = bool(c.get("points_known"))
                pts = int(c.get("remaining_points", 0)) if known else None
                entry = self.plan.get(cid)
                pts_col_txt = "-" if pts is None else str(pts)
                if is_muse:
                    ok_m, reason_m = self._is_muse_client_available(c)
                    if ok_m:
                        live_st = str(c.get("status") or "").strip()
                        mark, color = (f"🎨 Muse ({live_st})" if live_st and live_st not in ("idle", "空闲就绪") else "🎨 Muse 就绪"), GREEN
                        pts_col_txt = "可用"
                    elif "未登录" in reason_m:
                        mark, color = f"🔒 {reason_m}", RED
                        pts_col_txt = "未登录"
                    else:
                        mark, color = f"❄️ {reason_m}", YELLOW
                        pts_col_txt = "冷却中"
                elif is_gemini:
                    ok_g, reason_g = self._is_gemini_client_available(c)
                    if ok_g:
                        live_st = str(c.get("status") or "").strip()
                        mark, color = (f"💎 Gemini ({live_st})" if live_st and live_st not in ("idle", "空闲就绪") else "💎 Gemini 就绪"), GREEN
                        pts_col_txt = "可用"
                    elif "未登录" in reason_g:
                        mark, color = f"🔒 {reason_g}", RED
                        pts_col_txt = "未登录"
                    elif "音乐" in reason_g:
                        mark, color = f"🎵 {reason_g}", YELLOW
                        pts_col_txt = "音乐中"
                    else:
                        mark, color = f"❄️ {reason_g}", YELLOW
                        pts_col_txt = "冷却中"
                elif is_vids:
                    ok_v, reason_v = self._is_vids_client_available(c)
                    v_lim = self._get_vids_monthly_limit_for_client(c)
                    bm_model = self._get_bm_model()
                    is_pro_v = bool(bm_model.is_vids_pro(c)) if (bm_model and callable(getattr(bm_model, "is_vids_pro", None))) else False
                    tier_txt = f"Pro({v_lim})" if is_pro_v else f"普通({v_lim})"
                    if ok_v:
                        mark, color = f"🎥 Vids 可用 · {tier_txt}", GREEN
                        pts_col_txt = f"{v_lim}次"
                    else:
                        mark, color = f"📅 {reason_v} · {tier_txt}", YELLOW
                        pts_col_txt = "本月已满"
                else:
                    if not known:
                        mark, color = "⚪ 未读取积分", GRAY
                    elif self._is_low(c):
                        mark, color = "🔴 低积分（已标记）", RED
                    else:
                        mark, color = "🟢 正常", None
                    if c.get("bg_ok") is False:
                        mark, color = mark + " | ⚠️插件后台未更新", YELLOW
                    elif "bg_ok" not in c:
                        mark = mark + " | ❔后台版本未知"
                if c.get("secondary_tab"):
                    if is_muse:
                        mark = "🟡 同一浏览器的第2个 Muse 标签页（不分配任务）"
                    elif is_gemini:
                        mark = "🟡 同一浏览器的第2个 Gemini 标签页（不分配任务）"
                    elif is_vids:
                        mark = "🟡 同一浏览器的第2个 Vids 标签页（不分配任务）"
                    else:
                        mark = "🟡 同一浏览器的第2个Flow标签页（不分配任务）"
                    color = YELLOW
                if not c.get("instance_id"):
                    mark = mark + " | ⚠️旧版插件"
                iid = self._iid(c)
                alias = self._alias(c)
                saved = self.aliases.get(iid) if iid else ""
                if saved and (c.get("instance_name") or "") != saved and not c.get("_name_pushed"):
                    c["_name_pushed"] = True
                    self.plugin_server.set_instance_name(cid, saved)
                id_txt = (iid or "(旧版插件无ID)") + (f"（{alias}）" if alias else "")
                email_txt = email or ("(Muse 浏览器)" if is_muse else ("(Gemini 浏览器)" if is_gemini else ("(Vids 浏览器)" if is_vids else "(未识别账号)")))
                if email and email_count.get(email, 0) > 1:
                    email_txt += "  ⚠️同邮箱多个浏览器"
                tip = f"client_id: {cid}\n浏览器进程 PID: {c.get('browser_pid') or '-'}\n用户数据目录: {c.get('user_data_dir') or '-'}"
                self._put(self.tbl_browsers, i, 0, mark, color)
                self._put(self.tbl_browsers, i, 1, id_txt, color, tip=tip)
                self._put(self.tbl_browsers, i, 2, c.get("profile") or "识别中...", color, tip=c.get("user_data_dir") or None)
                self._put(self.tbl_browsers, i, 3, email_txt, color)
                self._put(self.tbl_browsers, i, 4, pts_col_txt, color, center=True)
                if entry:
                    bl = [b for b in self.batches if b["id"] in entry["batch_ids"]]
                    self._put(self.tbl_browsers, i, 5, "、".join(b["short"] for b in bl), color)
                    if is_muse or is_gemini:
                        self._put(self.tbl_browsers, i, 6, f"{len(bl)} 条", color, center=True)
                    elif is_vids:
                        cnt_v = sum(len(b.get("tasks") or []) for b in bl)
                        self._put(self.tbl_browsers, i, 6, f"{cnt_v} 个", color, center=True)
                    else:
                        planned = sum(b["points"] for b in bl)
                        self._put(self.tbl_browsers, i, 6, f"{planned} / {(pts or 0) - planned}", color, center=True)
                    self._put(self.tbl_browsers, i, 7, self._browser_progress(bl), color)
                else:
                    for col in (5, 6, 7):
                        self._put(self.tbl_browsers, i, col, "", color)
            for j, e in enumerate(offline):
                i = len(rows) + j
                self._put(self.tbl_browsers, i, 0, "⚫ 已断开", GRAY)
                self._put(self.tbl_browsers, i, 1, e.get("who") or e.get("iid") or e["email"], GRAY)
                self._put(self.tbl_browsers, i, 2, "", GRAY)
                self._put(self.tbl_browsers, i, 3, e.get("email", ""), GRAY)
                self._put(self.tbl_browsers, i, 4, str(e.get("points", "-")), GRAY, center=True)
                bl = [b for b in self.batches if b["id"] in e["batch_ids"]]
                self._put(self.tbl_browsers, i, 5, "、".join(b["short"] for b in bl), GRAY)
                self._put(self.tbl_browsers, i, 6, "", GRAY)
                self._put(self.tbl_browsers, i, 7, self._browser_progress(bl), GRAY)
        finally:
            self.tbl_browsers.setUpdatesEnabled(True)

    @staticmethod
    def _browser_progress(bl):
        if not bl:
            return ""
        up_ok = sum(1 for b in bl if b["upload_state"] == "成功")
        up_ing = sum(1 for b in bl if b["upload_state"] == "上传中")
        up_wait = sum(1 for b in bl if b["upload_state"] == "等待上传")
        done = sum(1 for b in bl if b["run_state"] == "完成")
        ok = sum(b["ok"] for b in bl)
        fail = sum(b["fail"] for b in bl)
        if up_ing:
            up_txt = f"📤上传中({up_ok}/{len(bl)}批)"
        elif up_wait:
            up_txt = f"⏳等待上传({up_ok}/{len(bl)}批)"
        else:
            up_txt = f"上传 {up_ok}/{len(bl)} 批"
        return f"{up_txt} | 生成完成 {done}/{len(bl)} 批 | ✅{ok} ❌{fail}"

    def _refresh_batches(self):
        is_muse = self._is_muse_engine()
        is_gemini = self._is_gemini_engine()
        is_vids = (self._active_hosted_engine() == "vids")
        total_pts = sum(b["points"] for b in self.batches)
        unassigned = [b for b in self.batches if not b.get("cid")]
        if is_muse:
            self.lbl_summary.setText(
                f"🎨 Muse 共 {len(self.batches)} 条分镜（直存免归位）"
                + (f" · ⚠️ 未分配 {len(unassigned)} 条" if unassigned else "")
            )
        elif is_gemini:
            self.lbl_summary.setText(
                f"💎 Gemini 共 {len(self.batches)} 条分镜（直存免归位）"
                + (f" · ⚠️ 未分配 {len(unassigned)} 条" if unassigned else "")
            )
        elif is_vids:
            tot_tasks = sum(len(b.get("tasks") or []) for b in self.batches)
            self.lbl_summary.setText(
                f"🎥 Vids 共 {len(self.batches)} 批 · {tot_tasks} 个任务（不限时长）"
                + (f" · ⚠️ 未分配 {len(unassigned)} 批" if unassigned else "")
            )
        else:
            self.lbl_summary.setText(
                f"共 {len(self.batches)} 批 · {total_pts} 积分" + (f" · ⚠️ 未分配 {len(unassigned)} 批" if unassigned else ""))
        self.tbl_batches.setUpdatesEnabled(False)
        try:
            self.tbl_batches.setRowCount(len(self.batches))
            for i, b in enumerate(self.batches):
                is_mb = (b.get("engine") == "muse")
                is_gb = (b.get("engine") == "gemini")
                is_vb = (b.get("engine") == "vids")
                self._put(self.tbl_batches, i, 0, b["project_label"], tip=b["project_path"])
                self._put(self.tbl_batches, i, 1, f"第 {b['batch_no']} 条" if (is_mb or is_gb) else f"第 {b['batch_no']} 批", center=True)
                self._put(self.tbl_batches, i, 2, ", ".join(str(x + 1) for x in b["seg_indices"]))
                self._put(self.tbl_batches, i, 3, "Muse" if is_mb else ("Gemini" if is_gb else ("Vids" if is_vb else f"{b['points']}")), center=True)
                if b.get("cid"):
                    self._put(self.tbl_batches, i, 4, self._label(b) + ("  [低积分号]" if b.get("to_low") else ""))
                else:
                    un_txt = "⚠️ 未分配（没有可用 Muse 浏览器）" if is_mb else (
                        "⚠️ 未分配（没有可用 Gemini 浏览器）" if is_gb else (
                            "⚠️ 未分配（没有本月可用 Vids 浏览器）" if is_vb else "⚠️ 未分配（没有积分足够的浏览器）"
                        )
                    )
                    self._put(self.tbl_batches, i, 4, un_txt, YELLOW)

                # 上传
                st = b["upload_state"]
                fails = b["upload_failed"]
                pending_cnt = b.get("upload_pending_count") or len(b["images"])
                if is_mb:
                    txt, col = f"🎨 随任务直传 ({len(b['images'])} 图)", GREEN
                elif is_gb:
                    txt, col = f"💎 随任务直传 ({len(b['images'])} 图)", GREEN
                elif is_vb:
                    txt, col = f"🎥 运行时自动传图 ({len(b['images'])} 图)", GREEN
                elif st == "成功":
                    txt, col = f"✅ 成功 {len(b['images'])}/{len(b['images'])}", GREEN
                elif st == "失败":
                    names = "、".join(Path(p).name for p in fails)
                    txt, col = f"❌ 失败 {len(fails)} 张：{names}", RED
                elif st == "上传中":
                    txt, col = f"📤 上传中...（{pending_cnt} 张）", BLUE
                elif st == "等待上传":
                    txt, col = f"⏳ 等待上传（{pending_cnt} 张）", YELLOW
                else:
                    txt, col = f"未上传（{len(b['images'])} 张）", None
                tip = "\n".join(f"{Path(p).name}: {r}" for p, r in fails.items()) if fails else "\n".join(b["images"])
                self._put(self.tbl_batches, i, 5, txt, col, tip=tip)

                # 生成
                rs = b["run_state"]
                n = len(b["tasks"])
                col = {"完成": GREEN if b["fail"] == 0 else YELLOW, "生成中": BLUE, "已发送": BLUE,
                       "发送失败": RED, "连接断开": RED, "审核拦截": YELLOW, "额度耗尽(待换号)": YELLOW,
                       "未登录跳过": YELLOW, "超时中断": RED}.get(rs)
                txt = rs
                if is_mb and rs == "生成中" and b.get("muse_live_msg"):
                    txt = f"🎨 {b['muse_live_msg']}"
                elif is_gb and rs == "生成中" and b.get("gemini_live_msg"):
                    txt = f"💎 {b['gemini_live_msg']}"
                elif rs == "未开始" and self.running and b.get("cid") and b["upload_state"] == "成功" and b["cid"] not in self.run_released_cids:
                    txt = "⏳ 排队等待下一批"
                    col = YELLOW
                elif rs in ("生成中", "完成", "连接断开", "已发送"):
                    txt = f"{rs} | ✅{b['ok']} ❌{b['fail']} / {n}"
                fail_tip = "\n".join(f"{Path(k).name}: {v}" for k, v in b["fail_msgs"].items())
                self._put(self.tbl_batches, i, 6, txt, col, tip=fail_tip or None)
        finally:
            self.tbl_batches.setUpdatesEnabled(True)

    def _put(self, table, row, col, text, color=None, center=False, tip=None):
        it = QTableWidgetItem(str(text))
        if center:
            it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        if color:
            from services.theme_manager import ThemeManager
            orig_hex = str(color).lower()
            it.setData(int(Qt.ItemDataRole.UserRole) + 998, orig_hex)
            bg_c, fg_c = ThemeManager.adapt_item_bg_fg(orig_hex)
            it.setBackground(bg_c)
            it.setForeground(fg_c)
        if tip:
            it.setToolTip(str(tip))
        table.setItem(row, col, it)

    def _on_open_batch_vids_dialog(self):
        mw = getattr(self, "mw", None)
        bm_tab = None
        if mw is not None:
            if hasattr(mw, "_ensure_tab_loaded"):
                bm_tab = mw._ensure_tab_loaded("browser_manager")
            elif hasattr(mw, "_get_loaded_tab"):
                bm_tab = mw._get_loaded_tab("browser_manager")
            else:
                bm_tab = getattr(mw, "browser_manager_tab", None)
        if bm_tab is not None and hasattr(bm_tab, "open_batch_vids_dialog"):
            bm_tab.open_batch_vids_dialog(parent=self)
            return
        QMessageBox.information(self, "提示", "请先在左侧「浏览器管理」中添加或管理浏览器分身。")

    # ──────────────────────────────── 分批启停浏览器自动波次托管
    def _browser_group_stats(self) -> tuple[list[str], dict[str, int], int, int]:
        mw = getattr(self, "mw", None)
        bm_tab = (mw._get_loaded_tab("browser_manager") if hasattr(mw, "_get_loaded_tab") else getattr(mw, "browser_manager_tab", None)) if mw else None
        bm_model = (getattr(mw, "browser_manager_model", None) if mw else None) or (getattr(bm_tab, "model", None) if bm_tab else None)
        if not bm_model:
            return ["默认分组"], {}, 0, 0
        enabled_profiles = [p for p in bm_model.profiles if p.get("enabled", True)]
        counts: dict[str, int] = {}
        for g in bm_model.groups:
            counts[g] = 0
        for p in enabled_profiles:
            for g in (bm_model.get_profile_groups(p) if hasattr(bm_model, "get_profile_groups") else [p.get("group") or "默认分组"]):
                counts[g] = counts.get(g, 0) + 1
        checked_cnt = len(bm_tab.get_profiles_for_wave(only_checked=True)) if (bm_tab and getattr(bm_tab, "_checked_ids", None)) else 0
        return list(bm_model.groups), counts, checked_cnt, len(enabled_profiles)

    def refresh_browser_group_combo(self):
        if not hasattr(self, "combo_flow_browser_group"):
            return
        groups, counts, checked_cnt, total_cnt = self._browser_group_stats()
        self.combo_flow_browser_group.blockSignals(True)
        self.combo_flow_browser_group.clear()
        self.combo_flow_browser_group.addItem(f"🌐 全部启用 ({total_cnt})", "__ALL__")
        if checked_cnt > 0:
            self.combo_flow_browser_group.addItem(f"☑️ 已勾选分身 ({checked_cnt})", "__CHECKED__")
        for g in groups:
            self.combo_flow_browser_group.addItem(f"📁 {g} ({counts.get(g, 0)})", g)
        if self._is_muse_engine():
            target_group = self.muse_wave_group
        elif self._is_gemini_engine():
            target_group = self.gemini_wave_group
        elif self._is_vids_engine():
            target_group = self.vids_wave_group
        else:
            target_group = self.flow_wave_group
        idx = self.combo_flow_browser_group.findData(target_group)
        if idx < 0 and self._is_muse_engine():
            idx = self.combo_flow_browser_group.findData("Muse分组")
        elif idx < 0 and self._is_gemini_engine():
            idx = self.combo_flow_browser_group.findData("Gemini分组")
        elif idx < 0 and self._is_vids_engine():
            idx = self.combo_flow_browser_group.findData("Vids分组")
        if idx < 0:
            idx = 0
            if self._is_muse_engine():
                self.muse_wave_group = "__ALL__"
            elif self._is_gemini_engine():
                self.gemini_wave_group = "__ALL__"
            elif self._is_vids_engine():
                self.vids_wave_group = "__ALL__"
            else:
                self.flow_wave_group = "__ALL__"
        self.combo_flow_browser_group.setCurrentIndex(idx)
        self.combo_flow_browser_group.blockSignals(False)

        if hasattr(self, "combo_vids_browser_group"):
            self.combo_vids_browser_group.blockSignals(True)
            self.combo_vids_browser_group.clear()
            self.combo_vids_browser_group.addItem(f"🌐 全部启用 ({total_cnt})", "__ALL__")
            if checked_cnt > 0:
                self.combo_vids_browser_group.addItem(f"☑️ 已勾选分身 ({checked_cnt})", "__CHECKED__")
            for g in groups:
                self.combo_vids_browser_group.addItem(f"📁 {g} ({counts.get(g, 0)})", g)
            v_idx = self.combo_vids_browser_group.findData(self.vids_wave_group)
            if v_idx < 0:
                v_idx = self.combo_vids_browser_group.findData("Vids分组")
            if v_idx < 0:
                v_idx = 0
                self.vids_wave_group = "__ALL__"
            self.combo_vids_browser_group.setCurrentIndex(v_idx)
            self.combo_vids_browser_group.blockSignals(False)

    def _on_flow_browser_group_changed(self, _idx: int):
        if not hasattr(self, "combo_flow_browser_group"):
            return
        val = self.combo_flow_browser_group.currentData()
        if val:
            if self._is_muse_engine():
                self.muse_wave_group = str(val)
            elif self._is_gemini_engine():
                self.gemini_wave_group = str(val)
            elif self._is_vids_engine():
                self.vids_wave_group = str(val)
            else:
                self.flow_wave_group = str(val)
            self._schedule_save_settings()

    def _on_vids_browser_group_changed(self, _idx: int):
        if not hasattr(self, "combo_vids_browser_group"):
            return
        val = self.combo_vids_browser_group.currentData()
        if val:
            self.vids_wave_group = str(val)
            self._schedule_save_settings()

    def _ensure_flow_wave_scheduler(self):
        if self._flow_wave_scheduler is not None:
            if hasattr(self._flow_wave_scheduler, "client_ready") and not getattr(self._flow_wave_scheduler, "_hosted_client_ready_bound", False):
                self._flow_wave_scheduler.client_ready.connect(self._on_flow_rolling_client_ready)
                try:
                    self._flow_wave_scheduler._hosted_client_ready_bound = True
                except Exception:
                    pass
            return self._flow_wave_scheduler
        bm_tab = getattr(self.mw, "browser_manager_tab", None)
        bm_model = getattr(self.mw, "browser_manager_model", None) or (getattr(bm_tab, "model", None) if bm_tab else None)
        if not bm_model:
            return None
        from services.browser_launcher import BrowserWaveScheduler
        ws_obj = self._target_workspace()
        ws_lbl = str(getattr(ws_obj, "workspace_name", "") or self.channel_label or self.channel_id).strip()
        owner_lbl = f"🤖 全局托管[{ws_lbl}]" if (self.bound_workspace_id or self._host_container is not None) else "🤖 全局托管(Flow)"
        sched = BrowserWaveScheduler(bm_model, self.plugin_server, owner_label=owner_lbl, parent=self)
        sched.log_signal.connect(self._log)
        sched.status_changed.connect(self._on_flow_wave_scheduler_status)
        sched.wave_ready.connect(self._on_flow_wave_ready)
        sched.client_ready.connect(self._on_flow_rolling_client_ready)
        try:
            sched._hosted_client_ready_bound = True
        except Exception:
            pass
        sched.all_finished.connect(self._on_flow_wave_all_finished)
        self._flow_wave_scheduler = sched
        return sched

    def _has_pending_flow_projects(self) -> bool:
        try:
            all_p = bool((self._flow_wave_cfg or {}).get("all_projects", True))
            items, _errs = self._collect_project_items(all_p)
            if not items:
                return False
            from models.project_model import ProjectModel
            from services.batch_planner import compute_project_batches
            tm = getattr(self.mw, "template_manager", None)
            cm = getattr(self.mw, "config_manager", None)
            for p_path, _lbl in items:
                res = compute_project_batches(ProjectModel(Path(p_path)), p_path, tm, cm)
                if res.get("batches"):
                    return True
        except Exception:
            pass
        return False

    def _count_pending_flow_batches_for_wave(self, all_projects: bool) -> int | None:
        try:
            batches, errors = self._collect_project_batches(all_projects)
            if errors and not batches:
                return None
            return len(batches)
        except Exception:
            return None

    def _start_vids_rolling_phase(self, cfg: dict, *, from_dual: bool = False) -> bool:
        bm_tab = self._get_bm_tab()
        if not bm_tab:
            if not from_dual:
                QMessageBox.warning(self, "提示", "尚未初始化「🌐 浏览器管理」模块。")
            return False
        bm_model = self._get_bm_model()
        is_dual = self._is_dual_flow_vids_engine()
        if is_dual:
            raw_vg = str(cfg.get("vids_wave_group") or self.vids_wave_group or "Vids分组").strip() or "Vids分组"
            if raw_vg == "__CHECKED__":
                v_grp, v_only_checked = "", True
            elif raw_vg == "__ALL__":
                v_grp, v_only_checked = "", False
            elif bm_model and raw_vg not in (getattr(bm_model, "groups", None) or []):
                v_grp, v_only_checked = "", False
                self._log(f"ℹ️ [双引擎·Vids] 分组「{raw_vg}」不存在，已自动回退到全部启用分身池")
            else:
                v_grp, v_only_checked = raw_vg, False
        else:
            v_grp = str(cfg.get("group_name") or "")
            v_only_checked = bool(cfg.get("only_checked"))

        profiles = bm_tab.get_profiles_for_wave(group_name=v_grp, only_checked=v_only_checked)
        if not profiles:
            if from_dual:
                self._log("⚠️ [双引擎·Vids] 所选 Vids 分身池为空，无法继续接力执行。")
            else:
                QMessageBox.information(
                    self, "暂无可用 Vids 分身",
                    "所选分身池为空，请先到「🌐 浏览器管理」标签页添加或分组 Google Vids 分身。",
                )
            return False
        if bm_model and callable(getattr(bm_model, "filter_and_order_vids_profiles_for_wave", None)):
            kept, skipped = bm_model.filter_and_order_vids_profiles_for_wave(profiles)
            if skipped:
                self._log(
                    f"⏭️ 已自动跳过本月次数已满的 Vids 分身 {len(skipped)} 个；剩余本月可用 Vids 账号 {len(kept)} 个"
                )
            profiles = kept
            if not profiles:
                if from_dual:
                    self._log("⚠️ [双引擎·Vids] 所选分组中的 Vids 分身本月额度均已用满（月末自动解锁），结束本次双引擎托管。")
                else:
                    QMessageBox.information(
                        self, "暂无本月可用 Vids 账号",
                        "所选分组中的 Vids 分身本月均已标记「次数已满」（下月 1 日自动解锁）。\n"
                        "可在「🌐 浏览器管理」右键清除 Vids 本月已满标记，或更换其他分组。",
                    )
                return False

        all_p = bool(cfg.get("all_projects", True))
        items, errors = self._collect_project_items(all_p)
        if errors or not items:
            if from_dual:
                self._log("ℹ️ [双引擎·Vids] 未找到待执行的项目任务，跳过 Vids 阶段。")
            else:
                QMessageBox.information(self, "提示", "\n".join(errors) if errors else "目标工作区没有勾选或打开任何项目。")
            return False
        if not self._is_recognizing():
            if not self.start_recognition():
                return False

        sched = self._ensure_flow_wave_scheduler()
        if not sched:
            return False
        use_rolling = callable(getattr(sched, "complete_single_client", None))
        self._clear_flow_rolling_state()
        if is_dual:
            self._dual_phase = "vids"
        self._flow_wave_cfg = dict(cfg)
        self._flow_wave_ready_cids = set()
        self.flow_wave_active = True
        self._flow_rolling_mode = bool(use_rolling)
        self._flow_rolling_engine = "vids"
        self.batches = []
        self.plan = {}
        self.running = False
        self.run_browser_queue = []
        self.run_released_cids = set()
        self._snapshot_rolling_target_segments(all_p)
        self._apply_hosted_engine_ui()
        self._schedule_refresh()
        tot_seg_cnt = len(self._flow_rolling_target_segs)
        v_norm, v_pro = self._get_vids_monthly_limits()
        self._log(
            f"🎥 启动 Google Vids 单窗动态并发（共 {tot_seg_cnt} 条分镜 · {len(profiles)} 个本月可用 Vids 账号 · 最大同时在线 {cfg['wave_size']} 个；"
            f"每号直分 {v_norm}(普通)/{v_pro}(Pro) 个任务不限时长，按项目独立拆批不重复，满额才标本月已满（未满不冷却），派发与上传期间自动激活窗口！）"
        )
        self._update_rolling_task_status_ui()
        if hasattr(self, "btn_flow_wave"):
            self.btn_flow_wave.setEnabled(False)
        raw_stagger = bm_tab.model.defaults.get("launch_stagger_sec", 1.8)
        stagger = float(1.8 if raw_stagger is None else raw_stagger)
        start_kwargs = dict(
            wave_size=cfg["wave_size"],
            platform="vids",
            stagger_sec=stagger,
            connect_timeout_sec=cfg["connect_timeout_sec"],
            auto_close_wave=cfg["auto_close_wave"],
            max_browsers_fn=(lambda ap=all_p: self._count_unassigned_vids_browsers_for_rolling(ap)),
            profile_filter_fn=(bm_model.is_vids_available if (bm_model and callable(getattr(bm_model, "is_vids_available", None))) else None),
            owner_label="🤖 全局托管(Vids)",
        )
        if use_rolling:
            start_kwargs["rolling_pool"] = True
        started = sched.start(profiles, **start_kwargs)
        if started is False:
            self.flow_wave_active = False
            self._flow_rolling_mode = False
            self._flow_rolling_engine = "flow"
            if is_dual:
                self._dual_phase = "flow"
            self._apply_hosted_engine_ui()
            if hasattr(self, "btn_flow_wave"):
                self.btn_flow_wave.setEnabled(True)
            return False
        return True

    def _maybe_transition_manual_flow_to_vids(self) -> bool:
        """手动双引擎模式下：Flow 阶段结束若仍有未完成分镜且存在在线可用 Vids 浏览器，自动切入 Vids 接力执行。"""
        if not self._is_dual_flow_vids_engine() or getattr(self, "_dual_phase", "flow") != "flow":
            return False
        if getattr(self, "_dual_stop_requested", False):
            return False
        all_p = bool(getattr(self, "_last_alloc_all_projects", True))
        try:
            rem_batches, _errs = self._collect_project_batches(all_p)
            rem_cnt = sum(len(b.get("tasks") or []) for b in (rem_batches or []))
        except Exception:
            rem_cnt = 0
        if rem_cnt <= 0:
            return False
        v_avail = [
            c for c in self._get_vids_clients_from_server()
            if self._is_vids_client_available(c)[0]
        ]
        if not v_avail:
            self._log(f"ℹ️ [双引擎] Flow 阶段结束尚余 {rem_cnt} 条分镜，但当前没有在线且本月可用的 Vids 浏览器，已暂停。")
            return False
        self._dual_phase = "vids"
        self._apply_hosted_engine_ui()
        self._log(f"🌊→🎥 [双引擎] Flow 阶段已结束，尚余 {rem_cnt} 条分镜 → 自动切入 Vids 阶段（可用 {len(v_avail)} 个 Vids 浏览器）！")
        v_cids = {str(c.get("client_id") or "") for c in v_avail if c.get("client_id")}

        def _after_vids_alloc(ok, _data):
            if ok and self.batches:
                self.start_run(skip_confirm=True)
            else:
                self._dual_phase = "flow"
                self._apply_hosted_engine_ui()

        self.on_allocate(all_projects=all_p, silent=True, restrict_cids=v_cids, on_allocated_cb=_after_vids_alloc)
        return True

    def on_flow_wave_start(self):
        self._flush_pending_settings()
        if self.flow_wave_active:
            QMessageBox.information(self, "提示", "分批启停托管正在运行中，点击「⏹ 停止」可立即中止。")
            return
        if self._busy():
            QMessageBox.warning(self, "提示", "当前正在上传或生成中，请等待结束后再开启分批启停。")
            return
        bm_tab = getattr(self.mw, "browser_manager_tab", None)
        if not bm_tab:
            QMessageBox.warning(self, "提示", "尚未初始化「🌐 浏览器管理」模块。")
            return
        from views.browser_manager_tab import WaveRunConfigDialog
        is_muse = self._is_muse_engine()
        is_gemini = self._is_gemini_engine()
        is_vids = self._is_vids_engine()
        is_dual = self._is_dual_flow_vids_engine()
        groups, counts, checked_cnt, total_cnt = self._browser_group_stats()
        if is_muse:
            active_wave_group = self.muse_wave_group
        elif is_gemini:
            active_wave_group = self.gemini_wave_group
        elif is_vids:
            active_wave_group = self.vids_wave_group
        else:
            active_wave_group = self.flow_wave_group
        default_only_checked = (active_wave_group == "__CHECKED__") and checked_cnt > 0
        default_grp = "__ALL__" if active_wave_group in ("__ALL__", "__CHECKED__") else active_wave_group
        if is_muse and default_grp == "__ALL__" and "Muse分组" in groups:
            default_grp = "Muse分组"
        elif is_gemini and default_grp == "__ALL__" and "Gemini分组" in groups:
            default_grp = "Gemini分组"
        elif is_vids and default_grp == "__ALL__" and "Vids分组" in groups:
            default_grp = "Vids分组"
        def_all_p = getattr(self, "flow_wave_all_projects", True)
        if is_muse:
            est_batches = self._count_pending_muse_segments_for_wave(def_all_p)
            plat_lbl = "Muse 全局托管（口播）"
        elif is_gemini:
            est_batches = self._count_pending_gemini_segments_for_wave(def_all_p)
            plat_lbl = "Gemini 全局托管（创作视频）"
        elif is_vids:
            est_batches = self._count_pending_vids_tasks_for_wave(def_all_p)
            plat_lbl = "Google Vids 全局托管（月度额度）"
        elif is_dual:
            est_batches = self._count_pending_flow_batches_for_wave(def_all_p)
            plat_lbl = "Flow+Vids 双引擎（先 Flow 后 Vids）"
        else:
            est_batches = self._count_pending_flow_batches_for_wave(def_all_p)
            plat_lbl = "Flow 全局托管"
        dlg = WaveRunConfigDialog(
            groups=groups,
            checked_count=checked_cnt,
            total_count=total_cnt,
            platform_label=plat_lbl,
            default_group=default_grp,
            default_only_checked=default_only_checked,
            default_wave_size=getattr(self, "flow_wave_size", self.DEFAULT_FLOW_WAVE_SIZE),
            default_timeout=getattr(self, "flow_wave_timeout", self.DEFAULT_FLOW_WAVE_TIMEOUT),
            default_auto_close=getattr(self, "flow_wave_auto_close", True),
            default_all_projects=def_all_p,
            show_max_points_per_account=(not is_muse and not is_gemini and not is_vids),
            default_max_points_per_account=self._current_max_points_per_account(),
            default_allow_pro_fallback=self._current_allow_pro_fallback(),
            group_counts=counts,
            pending_tasks_count=est_batches,
            rolling_mode=True,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        cfg = dlg.values()
        picked_grp = "__CHECKED__" if cfg["only_checked"] else (cfg["group_name"] or "__ALL__")
        if is_muse:
            self.muse_wave_group = picked_grp
        elif is_gemini:
            self.gemini_wave_group = picked_grp
        elif is_vids:
            self.vids_wave_group = picked_grp
        else:
            self.flow_wave_group = picked_grp
        self.flow_wave_size = cfg["wave_size"]
        self.flow_wave_timeout = cfg["connect_timeout_sec"]
        self.flow_wave_auto_close = cfg["auto_close_wave"]
        self.flow_wave_all_projects = cfg["all_projects"]
        if not is_muse and not is_gemini and not is_vids and "max_points_per_account" in cfg:
            mpa_val = max(0, min(10000, int(cfg["max_points_per_account"] or 0)))
            self.max_points_per_account = mpa_val
            if hasattr(self, "spin_max_points_per_account"):
                self.spin_max_points_per_account.blockSignals(True)
                self.spin_max_points_per_account.setValue(mpa_val)
                self.spin_max_points_per_account.blockSignals(False)
        if not is_muse and not is_gemini and not is_vids and "allow_pro_fallback" in cfg:
            fb_val = bool(cfg["allow_pro_fallback"])
            self.allow_pro_fallback = fb_val
            if hasattr(self, "chk_allow_pro_fallback"):
                self.chk_allow_pro_fallback.blockSignals(True)
                self.chk_allow_pro_fallback.setChecked(fb_val)
                self.chk_allow_pro_fallback.blockSignals(False)
        self._save_settings()
        self.refresh_browser_group_combo()
        if cfg.get("save_only"):
            if is_muse:
                self._log(
                    f"💾 已保存 Muse 单窗并发参数（分组={self.muse_wave_group} · 最大同时在线 {self.flow_wave_size} 个 · 超时 {self.flow_wave_timeout}s）"
                )
            elif is_gemini:
                self._log(
                    f"💾 已保存 Gemini 单窗并发参数（分组={self.gemini_wave_group} · 最大同时在线 {self.flow_wave_size} 个 · 超时 {self.flow_wave_timeout}s）"
                )
            elif is_vids:
                self._log(
                    f"💾 已保存 Vids 单窗并发参数（分组={self.vids_wave_group} · 最大同时在线 {self.flow_wave_size} 个 · 超时 {self.flow_wave_timeout}s）"
                )
            else:
                mpa_desc = f"≤{self.max_points_per_account}分/轮" if self.max_points_per_account > 0 else "不限"
                extra_v = f" · Vids接力分组={self.vids_wave_group}" if is_dual else ""
                self._log(
                    f"💾 已保存 Flow{'+Vids' if is_dual else ''} 单窗并发参数（分组={self.flow_wave_group}{extra_v} · 最大同时在线 {self.flow_wave_size} 个 · "
                    f"单号上限 {mpa_desc} · Pro兜底={'开' if self.allow_pro_fallback else '关'} · 超时 {self.flow_wave_timeout}s）"
                )
            return

        if is_vids:
            self._dual_stop_requested = False
            self._dual_pending_vids_cfg = None
            self._start_vids_rolling_phase(cfg, from_dual=False)
            return

        if is_dual:
            cfg["vids_wave_group"] = self.vids_wave_group
            self._dual_phase = "flow"
            self._dual_stop_requested = False
            self._dual_pending_vids_cfg = dict(cfg)

        profiles = bm_tab.get_profiles_for_wave(group_name=cfg["group_name"], only_checked=cfg["only_checked"])
        if not profiles:
            if is_dual:
                self._log("🌊→🎥 [双引擎] Flow 分身池为空，直接切入 Vids 阶段接力执行！")
                self._dual_pending_vids_cfg = None
                self._start_vids_rolling_phase(cfg, from_dual=True)
                return
            QMessageBox.information(
                self, "暂无可用分身",
                "所选分身池为空，请先到「🌐 浏览器管理」标签页扫描本机浏览器、添加目录或导入快捷方式。",
            )
            return
        bm_model = self._get_bm_model()
        if is_gemini:
            if bm_model and callable(getattr(bm_model, "filter_and_order_gemini_profiles_for_wave", None)):
                kept, skipped = bm_model.filter_and_order_gemini_profiles_for_wave(profiles)
                if skipped:
                    self._log(
                        f"⏭️ 已自动跳过处于冷却期或未登录 Gemini 的分身 {len(skipped)} 个；剩余可用 Gemini 账号 {len(kept)} 个"
                    )
                profiles = kept
                if not profiles:
                    QMessageBox.information(
                        self, "暂无可用 Gemini 账号",
                        "所选分组中的 Gemini 分身当前均处于冷却期或标记为未登录。\n"
                        "可在「🌐 浏览器管理」右键清除 Gemini 冷却标记，或更换未冷却分组。",
                    )
                    return
        elif is_muse:
            if bm_model and callable(getattr(bm_model, "filter_and_order_muse_profiles_for_wave", None)):
                kept, skipped = bm_model.filter_and_order_muse_profiles_for_wave(profiles)
                if skipped:
                    self._log(
                        f"⏭️ 已自动跳过处于冷却期或未登录 Muse 的分身 {len(skipped)} 个；剩余可用 Muse 账号 {len(kept)} 个"
                    )
                profiles = kept
                if not profiles:
                    QMessageBox.information(
                        self, "暂无可用 Muse 账号",
                        "所选分组中的 Muse 分身当前均处于冷却期或标记为未登录。\n"
                        "可在「🌐 浏览器管理」右键清除 Muse 冷却标记，或更换未冷却分组。",
                    )
                    return
        else:
            min_pts = self._get_flow_wave_min_points(cfg["all_projects"])
            free_tier_cap = self._current_max_points_per_account() or 50
            if bm_model and callable(getattr(bm_model, "filter_and_order_flow_profiles_for_wave", None)):
                try:
                    kept, skipped = bm_model.filter_and_order_flow_profiles_for_wave(
                        profiles, min_points=min_pts, free_tier_points=free_tier_cap
                    )
                except TypeError:
                    kept, skipped = bm_model.filter_and_order_flow_profiles_for_wave(profiles, min_points=min_pts)
                if skipped:
                    self._log(
                        f"⏭️ 已自动跳过今日积分不足（<{min_pts}分）的分身 {len(skipped)} 个；"
                        f"严格按「≤{free_tier_cap}分免费普通号 → 未检新号 → 高积分Pro号」排序，剩余可用池 {len(kept)} 个"
                    )
                profiles = kept
                if not profiles:
                    if is_dual:
                        self._log(f"🌊→🎥 [双引擎] 当前无今日积分≥{min_pts}分的 Flow 账号，直接切入 Vids 阶段接力执行！")
                        self._dual_pending_vids_cfg = None
                        self._start_vids_rolling_phase(cfg, from_dual=True)
                        return
                    QMessageBox.information(
                        self, "今日可用积分账号已耗尽",
                        f"所选分身今日记录的剩余积分均不足 {min_pts} 分（次日将自动刷新，也可在「🌐 浏览器管理」右键重置今日记录）。",
                    )
                    return
        items, errors = self._collect_project_items(cfg["all_projects"])
        if errors or not items:
            QMessageBox.information(self, "提示", "\n".join(errors) if errors else "目标工作区没有勾选或打开任何项目。")
            return
        if not self._is_recognizing():
            if not self.start_recognition():
                return

        sched = self._ensure_flow_wave_scheduler()
        if not sched:
            return
        use_rolling = callable(getattr(sched, "complete_single_client", None))
        self._clear_flow_rolling_state()
        self._flow_wave_cfg = cfg
        self._flow_wave_ready_cids = set()
        self.flow_wave_active = True
        self._flow_rolling_mode = bool(use_rolling)
        self._flow_rolling_engine = "muse" if is_muse else ("gemini" if is_gemini else "flow")
        if use_rolling:
            self.batches = []
            self.plan = {}
            self.running = False
            self.run_browser_queue = []
            self.run_released_cids = set()
            self._snapshot_rolling_target_segments(cfg["all_projects"])
            self._schedule_refresh()
            tot_seg_cnt = len(self._flow_rolling_target_segs)
            if is_muse:
                cd_h = bm_model.get_default_muse_cooldown_hours() if (bm_model and hasattr(bm_model, "get_default_muse_cooldown_hours")) else 24
                self._log(
                    f"🎨 启动 Muse 口播单窗动态并发（共 {tot_seg_cnt} 条分镜 · {len(profiles)} 个可用 Muse 账号 · 最大同时在线 {cfg['wave_size']} 个；"
                    f"单号连续刷到额度耗尽自动标记 {cd_h}h 冷却并秒换下一号，审核拦截不冷却账号直接跑下一条，视频直存目标路径免归位！）"
                )
            elif is_gemini:
                cd_h = bm_model.get_default_gemini_cooldown_hours() if (bm_model and hasattr(bm_model, "get_default_gemini_cooldown_hours")) else 24
                self._log(
                    f"💎 启动 Gemini 创作视频单窗动态并发（共 {tot_seg_cnt} 条分镜 · {len(profiles)} 个可用 Gemini 账号 · 最大同时在线 {cfg['wave_size']} 个；"
                    f"自动点「+ → 创作视频 → 画幅/视频模式」，单号连刷至额度耗尽自动标记 {cd_h}h 冷却并换号，审核拦截跳过不冷却，视频直存免归位！）"
                )
            else:
                self._log(
                    f"🚩 启动 Flow 全局托管单窗动态并发（共 {tot_seg_cnt} 条分镜任务 · {len(profiles)} 个可用账号 · 最大同时在线 {cfg['wave_size']} 个；"
                    "单条任务失败自动换窗重试 1 次，重试仍失败才最终留置；高积分账号自动回池复用，单窗卡死自动强关补位）"
                )
            self._update_rolling_task_status_ui()
        if hasattr(self, "btn_flow_wave"):
            self.btn_flow_wave.setEnabled(False)
        raw_stagger = bm_tab.model.defaults.get("launch_stagger_sec", 1.8)
        stagger = float(1.8 if raw_stagger is None else raw_stagger)
        if is_muse:
            start_kwargs = dict(
                wave_size=cfg["wave_size"],
                platform="muse",
                stagger_sec=stagger,
                connect_timeout_sec=cfg["connect_timeout_sec"],
                auto_close_wave=cfg["auto_close_wave"],
                max_browsers_fn=(lambda ap=cfg["all_projects"]: self._count_unassigned_muse_segments_for_rolling(ap)),
                profile_filter_fn=(bm_model.is_muse_available if (bm_model and callable(getattr(bm_model, "is_muse_available", None))) else None),
                owner_label="🤖 全局托管(Muse)",
            )
        elif is_gemini:
            start_kwargs = dict(
                wave_size=cfg["wave_size"],
                platform="gemini",
                stagger_sec=stagger,
                connect_timeout_sec=cfg["connect_timeout_sec"],
                auto_close_wave=cfg["auto_close_wave"],
                max_browsers_fn=(lambda ap=cfg["all_projects"]: self._count_unassigned_gemini_segments_for_rolling(ap)),
                profile_filter_fn=(bm_model.is_gemini_available if (bm_model and callable(getattr(bm_model, "is_gemini_available", None))) else None),
                owner_label="🤖 全局托管(Gemini)",
            )
        else:
            start_kwargs = dict(
                wave_size=cfg["wave_size"],
                platform="flow",
                stagger_sec=stagger,
                connect_timeout_sec=cfg["connect_timeout_sec"],
                auto_close_wave=cfg["auto_close_wave"],
                max_browsers_fn=(
                    (lambda ap=cfg["all_projects"]: self._count_unassigned_flow_batches_for_rolling(ap))
                    if use_rolling
                    else (lambda ap=cfg["all_projects"]: self._count_pending_flow_batches_for_wave(ap))
                ),
                owner_label="🤖 全局托管(Flow)",
            )
        if use_rolling:
            start_kwargs["rolling_pool"] = True
        started = sched.start(profiles, **start_kwargs)
        if started is False:
            self.flow_wave_active = False
            self._flow_rolling_mode = False
            self._flow_rolling_engine = "flow"
            if hasattr(self, "btn_flow_wave"):
                self.btn_flow_wave.setEnabled(True)

    def _on_flow_wave_ready(self, wave_idx: int, total_waves: int, matched_cids: list, _wave_profiles: list):
        import time
        if not self.flow_wave_active:
            return
        self._flow_wave_ready_cids = set(matched_cids or [])
        if self.plugin_server:
            try:
                self.plugin_server.query_all_clients_points(platform="flow")
            except TypeError:
                self.plugin_server.query_all_clients_points()
        now = time.monotonic()
        self._flow_wave_points_wait_state = {
            "wave_idx": wave_idx,
            "total_waves": total_waves,
            "started_at": now,
            "deadline": now + 35.0,
            "last_retry_at": now,
            "last_log_at": now,
        }
        self._log(
            f"🔄 [第 {wave_idx}/{total_waves} 批] 已连接 {len(self._flow_wave_ready_cids)} 个 Flow 浏览器，"
            "正在刷新积分（慢加载页面将自动每 4 秒重试，最长等 35 秒，全部刷新后立即开跑）..."
        )
        self._flow_wave_points_wait_timer.start()

    def _poll_flow_wave_points_ready(self):
        import time
        st = self._flow_wave_points_wait_state
        if not st or not self.flow_wave_active:
            self._flow_wave_points_wait_timer.stop()
            self._flow_wave_points_wait_state = None
            return
        now = time.monotonic()
        ready_cids = set(self._flow_wave_ready_cids or set())
        flow_by_cid = {str(c.get("client_id") or ""): c for c in self._get_flow_clients_from_server() if c.get("client_id")}
        online_targets = [cid for cid in ready_cids if cid in flow_by_cid]
        unknown_cids = [cid for cid in online_targets if not (flow_by_cid.get(cid) or {}).get("points_known")]

        all_known = (not online_targets) or (len(unknown_cids) == 0)
        # 至少等待 1.2s 让刚连上来的浏览器把首批积分稳定回传（测试里如全部已 points_known 则立刻放行）
        timed_out = now >= float(st.get("deadline") or 0.0)
        if all_known or timed_out:
            self._flow_wave_points_wait_timer.stop()
            self._flow_wave_points_wait_state = None
            w_idx = int(st.get("wave_idx") or 1)
            t_w = int(st.get("total_waves") or 1)
            if timed_out and unknown_cids:
                self._log(
                    f"⚠️ [第 {w_idx}/{t_w} 批] 等待 35 秒后仍有 {len(unknown_cids)}/{len(online_targets)} 个慢加载浏览器未返回积分，"
                    "先使用已刷新积分的浏览器分配并开跑"
                )
            elif online_targets:
                self._log(f"✅ [第 {w_idx}/{t_w} 批] 全部 {len(online_targets)} 个 Flow 浏览器积分刷新完成，立即分配并开跑！")
            self._flow_wave_allocate_and_run(w_idx, t_w)
            return

        if now - float(st.get("last_retry_at") or 0.0) >= 4.0:
            st["last_retry_at"] = now
            if self.plugin_server:
                sent_any = False
                if callable(getattr(self.plugin_server, "send_rpc_action", None)):
                    for cid in unknown_cids:
                        try:
                            self.plugin_server.send_rpc_action(cid, "get_points", {})
                            sent_any = True
                        except Exception:
                            pass
                if not sent_any and callable(getattr(self.plugin_server, "query_all_clients_points", None)):
                    try:
                        self.plugin_server.query_all_clients_points(platform="flow")
                    except TypeError:
                        self.plugin_server.query_all_clients_points()
            if now - float(st.get("last_log_at") or 0.0) >= 6.0:
                st["last_log_at"] = now
                w_idx = int(st.get("wave_idx") or 1)
                t_w = int(st.get("total_waves") or 1)
                done_cnt = len(online_targets) - len(unknown_cids)
                self._log(
                    f"⏳ [第 {w_idx}/{t_w} 批] 等待慢加载 Flow 页面刷新积分（已就绪 {done_cnt}/{len(online_targets)}，正在重试 {len(unknown_cids)} 个）..."
                )

    def _flow_wave_allocate_and_run(self, wave_idx: int, total_waves: int):
        if not self.flow_wave_active:
            return
        all_p = bool((self._flow_wave_cfg or {}).get("all_projects", True))
        self.on_allocate(
            all_projects=all_p,
            silent=True,
            restrict_cids=self._flow_wave_ready_cids or None,
            on_allocated_cb=lambda ok, _data: self._flow_wave_after_allocate(ok, wave_idx, total_waves),
        )

    def _flow_wave_after_allocate(self, ok: bool, wave_idx: int, total_waves: int):
        if not self.flow_wave_active:
            return
        sched = self._flow_wave_scheduler
        if not ok or not self.batches:
            self._log(f"ℹ️ [第 {wave_idx}/{total_waves} 批] 已无待分配未完成分镜，准备刷新积分并收尾结束分批启停")
            if sched:
                self._refresh_flow_wave_points_then_close(stop_after_close=True)
            return
        max_retries = self.spin_auto_retry.value() if hasattr(self, "spin_auto_retry") else int(getattr(self, "auto_upload_retries", 1))
        retry_mode = (
            self.combo_auto_retry_mode.currentData()
            if hasattr(self, "combo_auto_retry_mode")
            else getattr(self, "auto_upload_retry_mode", "reupload")
        ) or "reupload"
        self._auto_pipeline_gen = getattr(self, "_auto_pipeline_gen", 0) + 1
        self.auto_pipeline_active = True
        self.auto_pipeline_max_retries = max(0, int(max_retries))
        self.auto_pipeline_retry_mode = retry_mode
        self.auto_pipeline_retries_done = 0
        self._log(f"⚡ [第 {wave_idx}/{total_waves} 批] 自动开始上传图片并派发本批任务...")
        started = self.start_upload(retry_only=False, silent_empty=True, from_pipeline=True)
        if not started:
            self._on_auto_pipeline_upload_finished()

    def _get_bm_tab(self):
        if not self.mw:
            return None
        if hasattr(self.mw, "_get_loaded_tab"):
            return self.mw._get_loaded_tab("browser_manager")
        return getattr(self.mw, "browser_manager_tab", None)

    def _get_bm_model(self):
        bm_tab = self._get_bm_tab()
        return (getattr(self.mw, "browser_manager_model", None) if self.mw else None) or (
            getattr(bm_tab, "model", None) if bm_tab else None
        )

    def _get_flow_wave_min_points(self, all_projects: bool) -> int:
        """计算当前待生成 Flow 分镜中单条任务的最小积分（用于分批启停精准跳号，避免按整批积分误跳过仍有 18~30 分的账号）。"""
        try:
            if hasattr(self, "_collect_project_batches"):
                batches, _errs = self._collect_project_batches(all_projects)
                task_pts_list = []
                saw_zero_pts = False
                for b in (batches or []):
                    tasks = b.get("tasks") or []
                    if tasks:
                        for t in tasks:
                            p = int(self._points_of(t) or 0)
                            if p > 0:
                                task_pts_list.append(p)
                            else:
                                saw_zero_pts = True
                    else:
                        bp = int(b.get("points") or 0)
                        if bp > 0:
                            task_pts_list.append(bp)
                        else:
                            saw_zero_pts = True
                if saw_zero_pts and not task_pts_list:
                    return 0
                if task_pts_list:
                    return min(task_pts_list)
        except Exception:
            pass
        cm = getattr(self.mw, "config_manager", None) if getattr(self, "mw", None) else None
        if cm and hasattr(cm, "get_min_video_points"):
            try:
                return int(cm.get_min_video_points())
            except Exception:
                pass
        return 9

    def _get_flow_clients_from_server(self) -> list[dict]:
        ps = getattr(self, "plugin_server", None)
        if not ps:
            return []
        getter = getattr(ps, "get_online_clients", None) or getattr(ps, "get_all_clients", None)
        if not callable(getter):
            return []
        try:
            raw = getter(platform="flow")
        except TypeError:
            raw = getter()
        except Exception:
            return []
        return [
            c for c in (raw or [])
            if isinstance(c, dict) and not c.get("secondary_tab") and str(c.get("platform") or "").lower() == "flow"
        ]

    def _get_muse_clients_from_server(self) -> list[dict]:
        ps = getattr(self, "plugin_server", None)
        if not ps:
            return []
        getter = getattr(ps, "get_online_clients", None) or getattr(ps, "get_all_clients", None)
        if not callable(getter):
            return []
        try:
            raw = getter(platform="muse")
        except TypeError:
            raw = getter()
        except Exception:
            return []
        return [
            c for c in (raw or [])
            if isinstance(c, dict) and not c.get("secondary_tab") and str(c.get("platform") or "").lower() == "muse"
        ]

    def _get_gemini_clients_from_server(self) -> list[dict]:
        ps = getattr(self, "plugin_server", None)
        if not ps:
            return []
        getter = getattr(ps, "get_online_clients", None) or getattr(ps, "get_all_clients", None)
        if not callable(getter):
            return []
        try:
            raw = getter(platform="gemini")
        except TypeError:
            raw = getter()
        except Exception:
            return []
        return [
            c for c in (raw or [])
            if isinstance(c, dict) and not c.get("secondary_tab") and str(c.get("platform") or "").lower() in ("gemini", "gemini_music")
        ]

    def _get_vids_clients_from_server(self) -> list[dict]:
        ps = getattr(self, "plugin_server", None)
        if not ps:
            return []
        getter = getattr(ps, "get_online_clients", None) or getattr(ps, "get_all_clients", None)
        if not callable(getter):
            return []
        try:
            raw = getter(platform="vids")
        except TypeError:
            raw = getter()
        except Exception:
            return []
        return [
            c for c in (raw or [])
            if isinstance(c, dict) and not c.get("secondary_tab") and (
                is_vids_client(c) or str(c.get("platform") or "").lower() == "vids"
            )
        ]

    def _record_wave_flow_points_now(self, cids=None, explicit_points: dict | None = None):
        bm_model = self._get_bm_model()
        if not bm_model or not callable(getattr(bm_model, "record_flow_points", None)):
            return
        cid_set = {str(x).strip() for x in cids if str(x).strip()} if cids else None
        explicit_map = {str(k).strip(): int(v) for k, v in (explicit_points or {}).items() if str(k).strip() and v is not None}

        # 汇总当前在线 Flow 客户端，并补全已知的 profile_id（防止页面重定向丢 #fc_pid 导致浏览器管理表匹配不到对应分身！）
        clients_by_cid: dict[str, dict] = {}
        if self.plugin_server:
            for c in self._get_flow_clients_from_server():
                cid = str(c.get("client_id") or "").strip()
                if cid:
                    clients_by_cid[cid] = dict(c)
            if cid_set and callable(getattr(self.plugin_server, "get_client", None)):
                for cid in cid_set:
                    if cid not in clients_by_cid:
                        c_one = self.plugin_server.get_client(cid)
                        if isinstance(c_one, dict):
                            clients_by_cid[cid] = dict(c_one)

        target_cids = list(cid_set) if cid_set is not None else list(clients_by_cid.keys())
        for ec in explicit_map:
            if ec not in target_cids:
                target_cids.append(ec)

        sched = getattr(self, "_flow_wave_scheduler", None)
        updated = []
        for cid in target_cids:
            c = dict(clients_by_cid.get(cid) or {})
            entry = (self.plan or {}).get(cid) or {}
            pid = str(
                c.get("profile_id")
                or c.get("launch_profile_id")
                or (getattr(self, "_flow_rolling_cid_to_pid", None) or {}).get(cid)
                or ""
            ).strip()
            if not pid and sched is not None:
                try:
                    c2p = getattr(sched, "_rolling_cid_to_pid", None) or getattr(sched, "_client_to_profile", None) or {}
                    pid = str(c2p.get(cid) or "").strip()
                except Exception:
                    pass
            if pid:
                c["profile_id"] = pid
            if not c.get("client_id"):
                c["client_id"] = cid
            if not c.get("email") and entry.get("email"):
                c["email"] = entry.get("email")
            if not c.get("instance_id") and entry.get("iid"):
                c["instance_id"] = entry.get("iid")

            pts = None
            if cid in explicit_map:
                pts = explicit_map[cid]
            elif c.get("points_known") and c.get("remaining_points") is not None:
                try:
                    pts = int(c.get("remaining_points"))
                except (TypeError, ValueError):
                    pts = None
            if pts is None:
                continue
            try:
                if callable(getattr(bm_model, "flush_save", None)):
                    bm_model.record_flow_points(c, pts, deferred=True)
                else:
                    bm_model.record_flow_points(c, pts, force_save=True)
                lbl = c.get("account_alias") or c.get("email") or c.get("profile_name") or (entry.get("who") if entry else "") or cid
                updated.append(f"{lbl}={pts}分")
            except Exception:
                pass
        if updated:
            try:
                if callable(getattr(bm_model, "flush_save", None)):
                    bm_model.flush_save()
                elif callable(getattr(bm_model, "save", None)):
                    bm_model.save()
                bm_tab = self._get_bm_tab()
                if bm_tab:
                    if callable(getattr(bm_tab, "schedule_refresh", None)):
                        bm_tab.schedule_refresh()
                    elif callable(getattr(bm_tab, "refresh_table", None)):
                        bm_tab.refresh_table()
            except Exception:
                pass
            self._log(f"💳 已刷新并保存最新剩余积分至浏览器管理: {', '.join(updated)}")

    def _refresh_flow_wave_points_then_close(self, stop_after_close: bool = False):
        import time
        sched = getattr(self, "_flow_wave_scheduler", None)
        if not self.flow_wave_active or not sched or not sched.is_active():
            return
        if self._post_wave_points_state is not None:
            # 若已在等待刷新，只更新 stop_after_close 为更保守值（仅当两处都要求停才停，或保留 True）
            if stop_after_close:
                self._post_wave_points_state["stop_after_close"] = True
            return
        target_cids = set(str(x) for x in (self._flow_wave_ready_cids or set()) if x)
        baseline = {}
        if self.plugin_server:
            all_flow = self._get_flow_clients_from_server()
            if not target_cids:
                target_cids = {str(c.get("client_id") or "") for c in all_flow if c.get("client_id")}
            for c in all_flow:
                cid = str(c.get("client_id") or "")
                if cid and cid in target_cids:
                    baseline[cid] = float(c.get("points_updated_at") or 0.0)
                    if callable(getattr(self.plugin_server, "send_rpc_action", None)):
                        try:
                            pre_pts = (self.plan.get(cid) or {}).get("points")
                            self.plugin_server.send_rpc_action(
                                cid,
                                "get_points",
                                {"force": True, "expect_change_from": pre_pts, "settle_wait_ms": 1000},
                            )
                        except Exception:
                            pass
        if not baseline:
            self._record_wave_flow_points_now(target_cids or None)
            sched.notify_wave_tasks_done(stop_after_close=stop_after_close)
            return
        self._log(f"🔄 本批任务已完成，关闭浏览器前正在刷新 {len(baseline)} 个 Flow 账号最新积分...")
        self._post_wave_points_state = {
            "baseline": baseline,
            "stop_after_close": bool(stop_after_close),
            "deadline": time.time() + 10.0,
        }
        self._post_wave_points_timer.start()

    def _poll_post_wave_points_refresh(self):
        import time
        st = self._post_wave_points_state
        if not st or not self.flow_wave_active:
            self._post_wave_points_timer.stop()
            self._post_wave_points_state = None
            return
        baseline = st.get("baseline") or {}
        pending = 0
        if self.plugin_server:
            by_cid = None
            has_get_client = callable(getattr(self.plugin_server, "get_client", None))
            for cid, old_ts in baseline.items():
                if has_get_client:
                    c = self.plugin_server.get_client(cid)
                else:
                    if by_cid is None:
                        by_cid = {str(x.get("client_id") or ""): x for x in self._get_flow_clients_from_server()}
                    c = by_cid.get(cid)
                if not c:
                    continue
                if float(c.get("points_updated_at") or 0.0) <= old_ts:
                    pending += 1
        if pending > 0 and time.time() < float(st.get("deadline") or 0.0):
            return
        self._post_wave_points_timer.stop()
        self._post_wave_points_state = None
        if pending > 0:
            self._log(f"⚠️ 收尾刷新积分等待超时（仍有 {pending} 个未回传），先保存已获取积分后继续关闭本批浏览器")
        self._record_wave_flow_points_now(list(baseline.keys()))
        sched = getattr(self, "_flow_wave_scheduler", None)
        if sched and sched.is_active():
            sched.notify_wave_tasks_done(stop_after_close=bool(st.get("stop_after_close")))

    # ──────────────────────────────────────────────
    # 单窗动态并发滚动池（任务级状态机 + 局部容错 + 失败换窗重试1次 + 全链路看门狗 + 高积分自动回池）
    # ──────────────────────────────────────────────
    @staticmethod
    def _norm_proj_key(pp: str) -> str:
        import os
        try:
            return os.path.normcase(str(Path(pp).resolve()))
        except Exception:
            return os.path.normcase(str(pp or "").strip())

    def _clear_flow_rolling_state(self):
        if hasattr(self, "_flow_rolling_probe_timer") and self._flow_rolling_probe_timer:
            self._flow_rolling_probe_timer.stop()
        if hasattr(self, "_flow_rolling_post_points_timer") and self._flow_rolling_post_points_timer:
            self._flow_rolling_post_points_timer.stop()
        if hasattr(self, "_flow_rolling_watchdog_timer") and self._flow_rolling_watchdog_timer:
            self._flow_rolling_watchdog_timer.stop()
        if hasattr(self, "_rolling_upload_timer") and self._rolling_upload_timer:
            self._rolling_upload_timer.stop()
        self._flow_rolling_probes = {}
        self._flow_rolling_post_points = {}
        self._flow_rolling_run_watchdogs = {}
        self._flow_rolling_retired_cids = set()
        self._flow_rolling_closing_cids = set()
        self._flow_rolling_cleaned_cids = set()
        self._flow_rolling_batch_seq = 0
        self._flow_rolling_target_segs = {}
        self._flow_rolling_seg_fails = {}
        self._flow_rolling_seg_fail_reasons = {}
        self._flow_rolling_seg_last_pid = {}
        self._flow_rolling_quarantined_segs = set()
        self._flow_rolling_done_segs = set()
        self._flow_rolling_cid_to_pid = {}
        self._flow_rolling_profile_consec_fails = {}
        self._flow_rolling_client_had_error = set()
        self._flow_rolling_recheck_pending = False
        self._rolling_upload_wait_queue = []
        self._rolling_upload_pending = {}
        self._rolling_upload_retries = {}
        self._muse_nav_wait_until = {}
        self._gemini_nav_wait_until = {}
        self._vids_dispatched_seg_keys = set()
        self._flow_rolling_engine = "flow"
        self._rolling_batches_cache = None
        self._rolling_saving_logged_key = None

    def _invalidate_rolling_batches_cache(self):
        self._rolling_batches_cache = None

    def _get_rolling_project_batches_cached(self, all_projects: bool, ttl_sec: float = 6.0):
        import time as _time
        cache = getattr(self, "_rolling_batches_cache", None)
        now = _time.monotonic()
        if (
            isinstance(cache, tuple)
            and len(cache) == 4
            and bool(cache[1]) == bool(all_projects)
            and (now - float(cache[0] or 0.0)) < ttl_sec
        ):
            return cache[2], cache[3]
        batches, errors = self._collect_project_batches(all_projects)
        self._rolling_batches_cache = (now, bool(all_projects), batches, errors)
        return batches, errors

    def _snapshot_rolling_target_segments(self, all_projects: bool) -> int:
        """记录本次单窗并发的全部初始待生成分镜快照（供任务级状态统计与最终收口汇报）。"""
        try:
            raw_batches, _errors = self._collect_project_batches(all_projects)
        except Exception:
            raw_batches = []
        self._register_rolling_target_batches(raw_batches)
        return len(self._flow_rolling_target_segs)

    def _register_rolling_target_batches(self, raw_batches: list[dict] | None) -> None:
        for b in (raw_batches or []):
            pp = str(b.get("project_path") or "")
            norm_pp = self._norm_proj_key(pp)
            proj_lbl = str(b.get("project_label") or Path(pp).name or pp)
            for t, s in zip(b.get("tasks") or [], b.get("seg_indices") or []):
                key = (norm_pp, int(s))
                if key not in self._flow_rolling_target_segs:
                    self._flow_rolling_target_segs[key] = {
                        "project_path": pp,
                        "project_label": proj_lbl,
                        "seg": int(s),
                        "pts": int(self._points_of(t) or 0),
                    }

    def _match_dp_for_seg(self, t_dp: str, dl_path: str) -> bool:
        if not t_dp or not dl_path:
            return False
        if t_dp == dl_path or self._norm_proj_key(t_dp) == self._norm_proj_key(dl_path):
            return True
        # 含目录分隔符的完整路径严禁退化为仅按文件名（如 01.mp4）匹配，防止跨项目串台！
        if ("/" in t_dp or "\\" in t_dp) and ("/" in dl_path or "\\" in dl_path):
            return False
        return Path(t_dp).name.lower() == Path(dl_path).name.lower()

    def _rolling_in_flight_segment_keys(self) -> set[tuple[str, int]]:
        active = set()
        for b in self.batches:
            bcid = b.get("cid")
            if (
                bcid
                and bcid not in self._flow_rolling_retired_cids
                and b.get("run_state") in ("未开始", "已发送", "生成中")
            ):
                base_pp = b.get("project_path") or ""
                done_paths = b.get("done_paths") or set()
                for t, seg in zip(b.get("tasks") or [], b.get("seg_indices") or []):
                    norm_pp = self._norm_proj_key((t or {}).get("_project_path") or base_pp)
                    seg_i = int(t["_seg_idx"]) if isinstance(t, dict) and t.get("_seg_idx") is not None else int(seg)
                    key = (norm_pp, seg_i)
                    if key in self._flow_rolling_done_segs or key in self._flow_rolling_quarantined_segs:
                        continue
                    t_dp = str((t or {}).get("download_path") or "")
                    if t_dp and any(self._match_dp_for_seg(t_dp, dp) for dp in done_paths if dp):
                        continue
                    active.add(key)
        return active

    def _rolling_task_stats(self) -> dict:
        all_keys = set(self._flow_rolling_target_segs.keys()) | set(self._flow_rolling_done_segs) | set(self._flow_rolling_quarantined_segs)
        in_flight = self._rolling_in_flight_segment_keys()
        all_keys |= in_flight
        done_keys = set(self._flow_rolling_done_segs)
        quarantined_keys = set(self._flow_rolling_quarantined_segs) - done_keys
        active_keys = in_flight - done_keys - quarantined_keys
        unclaimed_keys = all_keys - done_keys - quarantined_keys - active_keys
        retry_waiting = sum(1 for k in unclaimed_keys if int(self._flow_rolling_seg_fails.get(k, 0) or 0) > 0)
        pending_first = len(unclaimed_keys) - retry_waiting
        return {
            "total": len(all_keys),
            "done": len(done_keys),
            "in_flight": len(active_keys),
            "retry_waiting": retry_waiting,
            "pending_first": pending_first,
            "unclaimed": len(unclaimed_keys),
            "quarantined": len(quarantined_keys),
        }

    def _on_flow_wave_scheduler_status(self, txt: str):
        self._flow_wave_last_sched_status = str(txt or "")
        if self._flow_rolling_mode and self.flow_wave_active:
            self._update_rolling_task_status_ui()
        elif hasattr(self, "lbl_flow_wave_status"):
            self.lbl_flow_wave_status.setText(self._flow_wave_last_sched_status)

    def _update_rolling_task_status_ui(self):
        if not hasattr(self, "lbl_flow_wave_status"):
            return
        if not self._flow_rolling_mode or not self.flow_wave_active:
            return
        st = self._rolling_task_stats()
        sched = getattr(self, "_flow_wave_scheduler", None)
        slot_part = ""
        if sched and callable(getattr(sched, "rolling_status_snapshot", None)):
            snap = sched.rolling_status_snapshot()
            res_tail = f" · 兜底{snap['reserve_pool']}" if snap.get("reserve_pool", 0) > 0 else ""
            slot_part = f"⚡ 单窗并发({snap['total_slots']}/{snap['max_online']} · 池余{snap['remaining_pool']}{res_tail})"
        else:
            slot_part = "⚡ 单窗并发"
        self.lbl_flow_wave_status.setText(
            f"{slot_part} | 总{st['total']} · ✅完{st['done']} · 🎬跑{st['in_flight']} · 🔁重试{st['retry_waiting']} · 🛑留置{st['quarantined']}"
        )

    def _recheck_rolling_slots_soon(self):
        if not self.flow_wave_active or not self._flow_rolling_mode:
            return
        if self._flow_rolling_recheck_pending:
            return
        self._flow_rolling_recheck_pending = True

        def _do():
            self._flow_rolling_recheck_pending = False
            if not self.flow_wave_active or not self._flow_rolling_mode:
                return
            sched = getattr(self, "_flow_wave_scheduler", None)
            if sched and callable(getattr(sched, "recheck_rolling_slots", None)):
                sched.recheck_rolling_slots()
            self._update_rolling_task_status_ui()

        QTimer.singleShot(80, _do)

    def _mark_rolling_client_error(self, cid: str | None):
        cid_s = str(cid or "").strip()
        if not cid_s:
            return
        if cid_s not in self._flow_rolling_client_had_error:
            self._flow_rolling_client_had_error.add(cid_s)
            pid = self._flow_rolling_cid_to_pid.get(cid_s, "")
            if pid:
                self._flow_rolling_profile_consec_fails[pid] = int(self._flow_rolling_profile_consec_fails.get(pid, 0) or 0) + 1

    def _arm_rolling_run_watchdog(self, cid: str | None, batch_id: str, task_count: int, *, phase: str = "dispatching"):
        import time as _t
        if not self.flow_wave_active or not self._flow_rolling_mode:
            return
        cid_s = str(cid or "").strip()
        if not cid_s:
            return
        now_m = _t.monotonic()
        n_tasks = max(1, int(task_count or 1))
        if self._is_rolling_muse():
            stall_span = float(getattr(self, "MUSE_ROLLING_GEN_STALL_TIMEOUT_SEC", 900.0) or 900.0)
            hard_span = max(stall_span + 300.0, float(n_tasks) * stall_span)
        elif self._is_rolling_gemini():
            stall_span = float(getattr(self, "GEMINI_ROLLING_GEN_STALL_TIMEOUT_SEC", 900.0) or 900.0)
            hard_span = max(stall_span + 300.0, float(n_tasks) * stall_span)
        elif self._is_rolling_vids():
            stall_span = 480.0
            hard_span = max(900.0, float(n_tasks) * 480.0)
        else:
            per_task_span = max(float(self.ROLLING_GEN_MAX_WAIT_SEC) + 45.0, float(self._rolling_gen_stall_timeout_sec or self.ROLLING_GEN_STALL_TIMEOUT_SEC))
            hard_span = max(180.0, float(n_tasks) * per_task_span, float(self._rolling_gen_stall_timeout_sec or self.ROLLING_GEN_STALL_TIMEOUT_SEC) * 1.5)
        self._flow_rolling_run_watchdogs[cid_s] = {
            "cid": cid_s,
            "batch_id": str(batch_id or ""),
            "phase": str(phase or "dispatching"),
            "sent_at": now_m,
            "last_progress_at": now_m,
            "hard_deadline": now_m + hard_span,
            "task_count": n_tasks,
            "is_muse": self._is_rolling_muse(),
            "is_gemini": self._is_rolling_gemini(),
            "is_vids": self._is_rolling_vids(),
        }
        if not self._flow_rolling_watchdog_timer.isActive():
            self._flow_rolling_watchdog_timer.start()

    def _touch_rolling_run_watchdog(self, cid: str | None, batch_id: str = "", *, phase: str = "generating"):
        import time as _t
        cid_s = str(cid or "").strip()
        if not cid_s:
            return
        wd = self._flow_rolling_run_watchdogs.get(cid_s)
        if not wd:
            if self.flow_wave_active and self._flow_rolling_mode:
                self._arm_rolling_run_watchdog(cid_s, batch_id, 1, phase=phase)
            return
        now_m = _t.monotonic()
        if batch_id:
            wd["batch_id"] = str(batch_id)
        wd["phase"] = str(phase or wd.get("phase") or "generating")
        wd["last_progress_at"] = now_m

    def _clear_rolling_run_watchdog(self, cid: str | None):
        cid_s = str(cid or "").strip()
        if cid_s:
            self._flow_rolling_run_watchdogs.pop(cid_s, None)
        if not self._flow_rolling_run_watchdogs and hasattr(self, "_flow_rolling_watchdog_timer") and self._flow_rolling_watchdog_timer.isActive():
            self._flow_rolling_watchdog_timer.stop()

    def _poll_flow_rolling_watchdogs(self):
        import time as _t
        if not self.flow_wave_active or not self._flow_rolling_mode or not self._flow_rolling_run_watchdogs:
            if hasattr(self, "_flow_rolling_watchdog_timer"):
                self._flow_rolling_watchdog_timer.stop()
            return
        now_m = _t.monotonic()
        ack_limit = max(0.1, float(self._rolling_dispatch_ack_timeout_sec or self.ROLLING_DISPATCH_ACK_TIMEOUT_SEC))
        default_stall_limit = max(0.2, float(self._rolling_gen_stall_timeout_sec or self.ROLLING_GEN_STALL_TIMEOUT_SEC))
        muse_stall_limit = max(60.0, float(getattr(self, "MUSE_ROLLING_GEN_STALL_TIMEOUT_SEC", 900.0) or 900.0))
        gemini_stall_limit = max(60.0, float(getattr(self, "GEMINI_ROLLING_GEN_STALL_TIMEOUT_SEC", 900.0) or 900.0))
        tripped = []
        for cid_s, wd in list(self._flow_rolling_run_watchdogs.items()):
            if cid_s in self._flow_rolling_retired_cids or cid_s in self._flow_rolling_closing_cids:
                self._flow_rolling_run_watchdogs.pop(cid_s, None)
                continue
            phase = str(wd.get("phase") or "dispatching")
            stall_limit = (
                muse_stall_limit if wd.get("is_muse")
                else (gemini_stall_limit if wd.get("is_gemini") else (480.0 if wd.get("is_vids") else default_stall_limit))
            )
            if phase == "dispatching" and (now_m - float(wd.get("sent_at") or now_m)) >= ack_limit:
                tripped.append((cid_s, wd, f"发送任务后 {int(round(ack_limit))} 秒无插件接收确认"))
            elif phase == "generating" and (
                (now_m - float(wd.get("last_progress_at") or now_m)) >= stall_limit
                or now_m >= float(wd.get("hard_deadline") or (now_m + 9999.0))
            ):
                mins_txt = f"{stall_limit / 60.0:.1f} 分钟" if stall_limit >= 60.0 else f"{int(round(stall_limit))} 秒"
                tripped.append((cid_s, wd, f"生成阶段连续 {mins_txt} 无任何新视频进展"))

        for cid_s, wd, reason in tripped:
            self._flow_rolling_run_watchdogs.pop(cid_s, None)
            entry = self.plan.get(cid_s)
            lbl = self._label(entry) if entry else cid_s
            self._log(f"⏱️ [单窗看门狗] {lbl} {reason}，判定窗口卡死 → 立即强关该窗并释放未完成分镜换窗重试！")
            self._mark_rolling_client_error(cid_s)
            if self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
                try:
                    self.plugin_server.send_rpc_action(cid_s, "stop_tasks", {})
                except Exception:
                    pass
            affected = []
            for b in self.batches:
                if b.get("cid") == cid_s and b.get("run_state") in ("未开始", "已发送", "生成中"):
                    b["run_state"] = "超时中断"
                    affected.append(b)
            if affected:
                self._record_rolling_failures_for_batches(affected, default_reason=reason)
            if wd.get("is_muse"):
                self._retire_flow_rolling_client(
                    cid_s,
                    reason=f"Muse 看门狗强关({reason})",
                    close_browser=True,
                    allow_requeue=False,
                )
            elif wd.get("is_vids"):
                self._retire_flow_rolling_client(
                    cid_s,
                    reason=f"Vids 看门狗强关({reason})",
                    close_browser=True,
                    allow_requeue=False,
                )
            elif str(wd.get("phase") or "") == "generating":
                # 生成阶段卡死时，前面可能已有部分视频成功消耗了积分：关窗前先强刷一次最新积分（最长等 5 秒即关窗补位）
                self._refresh_single_rolling_flow_points_then_retire(
                    cid_s,
                    reason=f"看门狗强关({reason})",
                    close_browser=True,
                    allow_requeue=False,
                    timeout_sec=5.0,
                )
            else:
                # 发送阶段从未收到插件确认（未消耗积分且标签页大概率无响应），先落盘现有积分记录并立即强关补位
                self._record_wave_flow_points_now([cid_s])
                self._retire_flow_rolling_client(
                    cid_s,
                    reason=f"看门狗强关({reason})",
                    close_browser=True,
                    allow_requeue=False,
                )
            self._pump_rolling_uploads()

        if not self._flow_rolling_run_watchdogs and hasattr(self, "_flow_rolling_watchdog_timer"):
            self._flow_rolling_watchdog_timer.stop()

    def _mark_rolling_segment_done_for_path(self, b: dict, dl_path: str):
        if not isinstance(b, dict) or not dl_path:
            return
        base_pp = b.get("project_path") or ""
        for t, seg in zip(b.get("tasks") or [], b.get("seg_indices") or []):
            t_dp = str((t or {}).get("download_path") or "")
            if not t_dp:
                continue
            if self._match_dp_for_seg(t_dp, dl_path):
                norm_pp = self._norm_proj_key((t or {}).get("_project_path") or base_pp)
                seg_i = int(t["_seg_idx"]) if isinstance(t, dict) and t.get("_seg_idx") is not None else int(seg)
                key = (norm_pp, seg_i)
                self._flow_rolling_done_segs.add(key)
                self._flow_rolling_seg_fails.pop(key, None)
                self._flow_rolling_seg_fail_reasons.pop(key, None)
                self._flow_rolling_seg_last_pid.pop(key, None)
                self._flow_rolling_quarantined_segs.discard(key)
                bcid = str(b.get("cid") or "")
                pid = self._flow_rolling_cid_to_pid.get(bcid, "")
                if pid:
                    self._flow_rolling_profile_consec_fails[pid] = 0
                self._invalidate_rolling_batches_cache()
                self._update_rolling_task_status_ui()
                return

    def _record_rolling_segment_failure(
        self,
        proj_path: str,
        seg_idx: int,
        batch_short: str = "",
        *,
        reason: str = "失败",
        profile_id: str = "",
        immediate_quarantine: bool = False,
    ) -> tuple[int, bool]:
        norm_pp = self._norm_proj_key(proj_path)
        key = (norm_pp, int(seg_idx))
        if key in self._flow_rolling_done_segs:
            return 0, False
        max_att = max(1, int(getattr(self, "_rolling_max_seg_attempts", self.ROLLING_MAX_SEG_ATTEMPTS) or 2))
        if immediate_quarantine:
            cnt = max(max_att, int(self._flow_rolling_seg_fails.get(key, 0) or 0) + 1)
        else:
            cnt = int(self._flow_rolling_seg_fails.get(key, 0) or 0) + 1
        self._flow_rolling_seg_fails[key] = cnt
        self._invalidate_rolling_batches_cache()
        clean_reason = str(reason or "失败").strip() or "失败"
        self._flow_rolling_seg_fail_reasons[key] = clean_reason
        if profile_id:
            self._flow_rolling_seg_last_pid[key] = str(profile_id)
        if cnt >= max_att:
            already_q = key in self._flow_rolling_quarantined_segs
            self._flow_rolling_quarantined_segs.add(key)
            if not already_q:
                retry_desc = "本地图片缺失无法重试" if immediate_quarantine else f"已重试 {max(0, cnt - 1)} 次仍失败"
                self._log(
                    f"🛑 [单窗并发] {batch_short or Path(proj_path).name} 分镜 #{int(seg_idx) + 1} {retry_desc}（{clean_reason}），已最终留置，不影响其余任务！"
                )
            self._update_rolling_task_status_ui()
            return cnt, True
        self._log(
            f"🔁 [单窗并发] {batch_short or Path(proj_path).name} 分镜 #{int(seg_idx) + 1} 第 {cnt} 次失败（{clean_reason}），已释放回待重试池（将优先换新浏览器重试 1 次）"
        )
        self._update_rolling_task_status_ui()
        return cnt, False

    def _claimed_rolling_segment_keys(self) -> set[tuple[str, int]]:
        claimed = set(self._flow_rolling_done_segs) | set(self._flow_rolling_quarantined_segs)
        if self._is_rolling_vids():
            # Vids 严禁同轮重复分配：已分派过的分镜无论成功/失败/断线，均不再二次派发给其他账号
            claimed |= set(getattr(self, "_vids_dispatched_seg_keys", set()) or set())
        for b in self.batches:
            base_pp = b.get("project_path") or ""
            done_paths = b.get("done_paths") or set()
            if done_paths:
                for t, seg in zip(b.get("tasks") or [], b.get("seg_indices") or []):
                    t_dp = str((t or {}).get("download_path") or "")
                    if t_dp and any(self._match_dp_for_seg(t_dp, dp) for dp in done_paths if dp):
                        norm_pp = self._norm_proj_key((t or {}).get("_project_path") or base_pp)
                        seg_i = int(t["_seg_idx"]) if isinstance(t, dict) and t.get("_seg_idx") is not None else int(seg)
                        claimed.add((norm_pp, seg_i))
            bcid = b.get("cid")
            if (
                bcid
                and bcid not in self._flow_rolling_retired_cids
                and b.get("run_state") in ("未开始", "已发送", "生成中")
            ):
                for t, seg in zip(b.get("tasks") or [], b.get("seg_indices") or []):
                    norm_pp = self._norm_proj_key((t or {}).get("_project_path") or base_pp)
                    seg_i = int(t["_seg_idx"]) if isinstance(t, dict) and t.get("_seg_idx") is not None else int(seg)
                    claimed.add((norm_pp, seg_i))
        return claimed

    def _collect_unclaimed_rolling_segments(self, all_projects: bool) -> list[dict]:
        batches, errors = self._get_rolling_project_batches_cached(all_projects)
        if errors and not batches:
            return []
        self._register_rolling_target_batches(batches)
        claimed = self._claimed_rolling_segment_keys()
        out = []
        seen = set()
        for b in (batches or []):
            pp = str(b.get("project_path") or "")
            norm_pp = self._norm_proj_key(pp)
            proj_lbl = str(b.get("project_label") or Path(pp).name or pp)
            for t, s in zip(b.get("tasks") or [], b.get("seg_indices") or []):
                key = (norm_pp, int(s))
                if key in claimed or key in seen:
                    continue
                seen.add(key)
                out.append({
                    "key": key,
                    "project_path": pp,
                    "project_label": proj_lbl,
                    "short": b.get("short", ""),
                    "task": t,
                    "seg": int(s),
                    "pts": int(self._points_of(t) or 0),
                    "fail_cnt": int(self._flow_rolling_seg_fails.get(key, 0) or 0),
                    "last_pid": str(self._flow_rolling_seg_last_pid.get(key) or ""),
                })
        return out

    def _count_unassigned_flow_batches_for_rolling(self, all_projects: bool) -> int | None:
        import math
        try:
            unclaimed = self._collect_unclaimed_rolling_segments(all_projects)
            if not unclaimed:
                return 0
            cm = getattr(self.mw, "config_manager", None)
            max_batch = max(1, int(getattr(cm, "max_batch_points", 50) or 50) if cm else 50)
            acct_cap = self._current_max_points_per_account()
            eff_cap = min(max_batch, acct_cap) if acct_cap > 0 else max_batch
            default_subtasks = int(getattr(cm, "max_subtasks_per_batch", 10)) if cm is not None else 10
            max_subtasks = int(getattr(self, "max_subtasks_per_batch", default_subtasks) or 0)
            if hasattr(self, "spin_max_subtasks"):
                max_subtasks = int(self.spin_max_subtasks.value() or 0)

            tot_pts = sum(max(1, int(x["pts"] or 0)) for x in unclaimed)
            projs = {x["project_path"] for x in unclaimed}
            slots_by_pts = math.ceil(tot_pts / max(1, eff_cap))
            slots_by_cnt = math.ceil(len(unclaimed) / max_subtasks) if max_subtasks > 0 else 1
            raw_need = max(1, slots_by_pts, slots_by_cnt, len(projs))
            # 若全都是失败待重试分镜，允许按剩余分镜数并发换新窗并行重试（受 wave_size 上限保护）
            if all(int(x.get("fail_cnt") or 0) > 0 for x in unclaimed):
                raw_need = max(raw_need, len(unclaimed))
            probes_cnt = len(self._flow_rolling_probes)
            need = max(0, raw_need - probes_cnt)
            wave_cap = max(1, int((getattr(self, "_flow_wave_cfg", None) or {}).get("wave_size", self.DEFAULT_FLOW_WAVE_SIZE) or self.DEFAULT_FLOW_WAVE_SIZE))
            if 0 < raw_need < wave_cap:
                sig_key = ("flow", int(raw_need), int(wave_cap))
                if getattr(self, "_rolling_saving_logged_key", None) != sig_key:
                    self._rolling_saving_logged_key = sig_key
                    self._log(f"💡 省号模式：当前剩余 {len(unclaimed)} 条分镜（共 {tot_pts} 分）仅需 {raw_need} 个账号即可刷完，已按需开启 {raw_need} 窗（低于并发上限 {wave_cap} 窗）")
            return need
        except Exception:
            return None

    def _count_pending_muse_segments_for_wave(self, all_projects: bool) -> int | None:
        try:
            batches, errors = self._collect_project_batches(all_projects)
            if errors and not batches:
                return None
            return sum(len(b.get("tasks") or []) for b in (batches or []))
        except Exception:
            return None

    def _count_unassigned_muse_segments_for_rolling(self, all_projects: bool) -> int | None:
        try:
            unclaimed = self._collect_unclaimed_rolling_segments(all_projects)
            if not unclaimed:
                return 0
            probes_cnt = len(self._flow_rolling_probes)
            return max(0, len(unclaimed) - probes_cnt)
        except Exception:
            return None

    def _get_rolling_muse_client(self, cid: str):
        cid_s = str(cid or "").strip()
        if not cid_s:
            return None
        for c in self._get_muse_clients_from_server():
            if str(c.get("client_id") or "") == cid_s:
                return c
        ps = getattr(self, "plugin_server", None)
        if ps and callable(getattr(ps, "get_client", None)):
            c = ps.get_client(cid_s)
            if isinstance(c, dict) and not c.get("secondary_tab") and str(c.get("platform") or "").lower() == "muse":
                return c
        for c in self._clients():
            if str(c.get("client_id") or "") == cid_s and not c.get("secondary_tab"):
                return c
        return None

    def _count_pending_gemini_segments_for_wave(self, all_projects: bool) -> int | None:
        try:
            batches, errors = self._collect_project_batches(all_projects)
            if errors and not batches:
                return None
            return sum(len(b.get("tasks") or []) for b in (batches or []))
        except Exception:
            return None

    def _count_unassigned_gemini_segments_for_rolling(self, all_projects: bool) -> int | None:
        try:
            unclaimed = self._collect_unclaimed_rolling_segments(all_projects)
            if not unclaimed:
                return 0
            probes_cnt = len(self._flow_rolling_probes)
            return max(0, len(unclaimed) - probes_cnt)
        except Exception:
            return None

    def _get_rolling_gemini_client(self, cid: str):
        cid_s = str(cid or "").strip()
        if not cid_s:
            return None
        for c in self._get_gemini_clients_from_server():
            if str(c.get("client_id") or "") == cid_s:
                return c
        ps = getattr(self, "plugin_server", None)
        if ps and callable(getattr(ps, "get_client", None)):
            c = ps.get_client(cid_s)
            if isinstance(c, dict) and not c.get("secondary_tab") and str(c.get("platform") or "").lower() in ("gemini", "gemini_music"):
                return c
        for c in self._clients():
            if str(c.get("client_id") or "") == cid_s and not c.get("secondary_tab"):
                return c
        return None

    def _count_pending_vids_tasks_for_wave(self, all_projects: bool) -> int | None:
        try:
            batches, errors = self._collect_project_batches(all_projects)
            if errors and not batches:
                return None
            return sum(len(b.get("tasks") or []) for b in (batches or []))
        except Exception:
            return None

    def _count_unassigned_vids_browsers_for_rolling(self, all_projects: bool) -> int | None:
        import math
        try:
            unclaimed = self._collect_unclaimed_rolling_segments(all_projects)
            rem_cnt = len(unclaimed)
            if rem_cnt <= 0:
                return 0
            v_norm, _v_pro = self._get_vids_monthly_limits()
            bm_model = self._get_bm_model()
            sched = getattr(self, "_flow_wave_scheduler", None)
            rem_profs = list(getattr(sched, "_remaining_profiles", None) or []) if sched is not None else []
            if rem_profs and bm_model and callable(getattr(bm_model, "get_vids_monthly_limit", None)):
                raw_need = 0
                cap_sum = 0
                for p in rem_profs:
                    raw_need += 1
                    cap_sum += max(1, int(bm_model.get_vids_monthly_limit(p) or v_norm))
                    if cap_sum >= rem_cnt:
                        break
                if cap_sum < rem_cnt:
                    raw_need += math.ceil((rem_cnt - cap_sum) / max(1, v_norm))
            else:
                raw_need = max(1, math.ceil(rem_cnt / max(1, v_norm)))
            probes_cnt = len(self._flow_rolling_probes)
            need = max(0, raw_need - probes_cnt)
            wave_cap = max(1, int((getattr(self, "_flow_wave_cfg", None) or {}).get("wave_size", self.DEFAULT_FLOW_WAVE_SIZE) or self.DEFAULT_FLOW_WAVE_SIZE))
            if 0 < raw_need < wave_cap:
                sig_key = ("vids", int(raw_need), int(wave_cap))
                if getattr(self, "_rolling_saving_logged_key", None) != sig_key:
                    self._rolling_saving_logged_key = sig_key
                    self._log(f"💡 省号模式：当前剩余 {rem_cnt} 个 Vids 任务仅需 {raw_need} 个账号即可刷完，已按需开启 {raw_need} 窗（低于并发上限 {wave_cap} 窗）")
            return need
        except Exception:
            return None

    def _get_rolling_vids_client(self, cid: str):
        cid_s = str(cid or "").strip()
        if not cid_s:
            return None
        for c in self._get_vids_clients_from_server():
            if str(c.get("client_id") or "") == cid_s:
                return c
        ps = getattr(self, "plugin_server", None)
        if ps and callable(getattr(ps, "get_client", None)):
            c = ps.get_client(cid_s)
            if isinstance(c, dict) and not c.get("secondary_tab") and (
                is_vids_client(c) or str(c.get("platform") or "").lower() == "vids"
            ):
                return c
        for c in self._clients():
            if str(c.get("client_id") or "") == cid_s and not c.get("secondary_tab"):
                return c
        return None

    def _get_rolling_flow_client(self, cid: str):
        if self._is_rolling_vids():
            return self._get_rolling_vids_client(cid)
        if self._is_rolling_muse():
            return self._get_rolling_muse_client(cid)
        if self._is_rolling_gemini():
            return self._get_rolling_gemini_client(cid)
        cid_s = str(cid or "").strip()
        if not cid_s:
            return None
        for c in self._get_flow_clients_from_server():
            if str(c.get("client_id") or "") == cid_s:
                return c
        ps = getattr(self, "plugin_server", None)
        if ps and callable(getattr(ps, "get_client", None)):
            c = ps.get_client(cid_s)
            if isinstance(c, dict) and not c.get("secondary_tab") and str(c.get("platform") or "flow").lower() == "flow":
                return c
        for c in self._clients():
            if str(c.get("client_id") or "") == cid_s and not c.get("secondary_tab"):
                return c
        return None

    def _on_flow_rolling_client_ready(self, cid: str, prof: dict):
        """单窗动态并发：任意 1 个 Flow 浏览器连线后立即独立查积分、装包、上传、生成，绝不等待兄弟窗口！"""
        import time as _t
        if not self.flow_wave_active or not self._flow_rolling_mode:
            return
        cid_s = str(cid or "").strip()
        if not cid_s:
            return
        # 高积分分身回池后新开窗口可能复用同一 client_id，重新上线时清除上一轮的回收/错误/清理状态
        self._flow_rolling_retired_cids.discard(cid_s)
        self._flow_rolling_closing_cids.discard(cid_s)
        self._flow_rolling_cleaned_cids.discard(cid_s)
        self._flow_rolling_client_had_error.discard(cid_s)
        pid_s = str((prof or {}).get("id") or "").strip()
        if pid_s:
            self._flow_rolling_cid_to_pid[cid_s] = pid_s
        c = self._get_rolling_flow_client(cid_s)
        if not isinstance(c, dict):
            self._mark_rolling_client_error(cid_s)
            self._retire_flow_rolling_client(cid_s, reason="连接已断开", close_browser=True, allow_requeue=False)
            return

        self._flow_wave_ready_cids.add(cid_s)
        is_muse = self._is_rolling_muse()
        is_gemini = self._is_rolling_gemini()
        is_vids = self._is_rolling_vids()
        if not is_vids and self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
            try:
                self.plugin_server.send_rpc_action(cid_s, "get_points", {})
            except Exception:
                pass
        now_mono = _t.monotonic()
        probe_timeout = 12.0 if (is_muse or is_gemini or is_vids) else float(getattr(self, "ROLLING_PAGE_READY_TIMEOUT_SEC", 30.0) or 30.0)
        self._flow_rolling_probes[cid_s] = {
            "cid": cid_s,
            "profile": dict(prof or {}),
            "started_at": now_mono,
            "deadline": now_mono + probe_timeout,
            "last_retry_at": now_mono,
            "is_muse": is_muse,
            "is_gemini": is_gemini,
            "is_vids": is_vids,
        }
        if not self._flow_rolling_probe_timer.isActive():
            self._flow_rolling_probe_timer.start()
        self._poll_flow_rolling_probes()

    def _poll_flow_rolling_probes(self):
        import time as _t
        if not self.flow_wave_active or not self._flow_rolling_mode or not self._flow_rolling_probes:
            self._flow_rolling_probe_timer.stop()
            return
        now_mono = _t.monotonic()
        ready_items = []
        for cid_s, ctx in list(self._flow_rolling_probes.items()):
            c = self._get_rolling_flow_client(cid_s)
            if c is None:
                if now_mono - ctx["started_at"] >= 3.0 or now_mono >= ctx["deadline"]:
                    ready_items.append((cid_s, ctx))
                continue
            if ctx.get("is_vids"):
                ready_items.append((cid_s, ctx))
            elif ctx.get("is_muse") or ctx.get("is_gemini"):
                ready_ok = (c.get("logged_in") is not None) or bool(c.get("page_ready"))
                if ready_ok or now_mono >= ctx["deadline"]:
                    ready_items.append((cid_s, ctx))
                elif now_mono - ctx["last_retry_at"] >= 2.0:
                    ctx["last_retry_at"] = now_mono
                    if self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
                        try:
                            self.plugin_server.send_rpc_action(cid_s, "get_points", {})
                        except Exception:
                            pass
            else:
                if c.get("points_known") or now_mono >= ctx["deadline"]:
                    ready_items.append((cid_s, ctx))
                elif now_mono - ctx["last_retry_at"] >= 2.5:
                    ctx["last_retry_at"] = now_mono
                    if self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
                        try:
                            self.plugin_server.send_rpc_action(cid_s, "get_points", {})
                        except Exception:
                            pass
        for cid_s, ctx in ready_items:
            self._flow_rolling_probes.pop(cid_s, None)
            self._finalize_flow_rolling_client(cid_s, ctx.get("profile") or {})
        if not self._flow_rolling_probes:
            self._flow_rolling_probe_timer.stop()

    def _has_other_rolling_profiles_besides(self, pid: str) -> bool:
        pid_s = str(pid or "").strip()
        if not pid_s:
            return False
        sched = getattr(self, "_flow_wave_scheduler", None)
        if not sched:
            return False
        for p in (getattr(sched, "_remaining_profiles", None) or []):
            if str((p or {}).get("id") or "").strip() != pid_s:
                return True
        for p in (getattr(sched, "_rolling_reserve_profiles", None) or []):
            if str((p or {}).get("id") or "").strip() != pid_s:
                return True
        for p in (getattr(sched, "_rolling_launch_queue", None) or []):
            if str((p or {}).get("id") or "").strip() != pid_s:
                return True
        for e in (getattr(sched, "_rolling_connecting", None) or []):
            if str((e or {}).get("pid") or "").strip() != pid_s:
                return True
        for apid in (getattr(sched, "_rolling_active", None) or {}).keys():
            if str(apid).strip() != pid_s:
                return True
        return False

    def _allocate_batches_for_single_rolling_client(self, client_dict: dict, *, profile_id: str = "") -> tuple[list[dict], bool]:
        """为单个刚就绪的 Flow 浏览器从未认领分镜池中按 0/1 背包精确打包任务批次。
        - 优先认领「🔁 待重试」分镜；
        - 只要池里还有其他健康分身，尽量避免把失败分镜重新分回上次失败的同一个分身。
        """
        all_p = bool((self._flow_wave_cfg or {}).get("all_projects", True))
        unclaimed = self._collect_unclaimed_rolling_segments(all_p)
        had_unclaimed = bool(unclaimed)
        if not had_unclaimed:
            return [], False

        pid_s = str(profile_id or "").strip()
        has_other_profiles = self._has_other_rolling_profiles_besides(pid_s) if pid_s else False

        def _build_pools(items_src: list[dict]):
            p_order, p_map, p_meta, p_has_retry = [], {}, {}, {}
            for x in items_src:
                pp = x["project_path"]
                if pp not in p_map:
                    p_order.append(pp)
                    p_map[pp] = []
                    p_meta[pp] = (x["project_label"], x.get("short", ""))
                    p_has_retry[pp] = False
                is_retry = int(x.get("fail_cnt") or 0) > 0
                if is_retry:
                    p_has_retry[pp] = True
                p_map[pp].append({
                    "task": x["task"],
                    "seg": int(x["seg"]),
                    "pts": int(x["pts"]),
                    "is_retry": is_retry,
                })
            # 含待重试分镜的项目排到前面（Python sort 稳定，天然保留原项目顺序）
            p_order.sort(key=lambda pp: 0 if p_has_retry.get(pp) else 1)
            return p_order, p_map, p_meta

        filtered_items = [
            x for x in unclaimed
            if not (has_other_profiles and pid_s and int(x.get("fail_cnt") or 0) > 0 and x.get("last_pid") == pid_s)
        ]
        # 若过滤同号重试后没有可分任务，且确实没有其他可用分身时才回退允许同号重试，防止死锁
        use_items = filtered_items if filtered_items else ([] if has_other_profiles else unclaimed)
        if not use_items:
            return [], had_unclaimed

        proj_order, pools, proj_meta = _build_pools(use_items)

        from services.batch_planner import pack_optimal_subset

        cm = getattr(self.mw, "config_manager", None)
        max_batch = int(getattr(cm, "max_batch_points", 50) or 50) if cm else 50
        default_subtasks = int(getattr(cm, "max_subtasks_per_batch", 10)) if cm is not None else 10
        max_subtasks = int(getattr(self, "max_subtasks_per_batch", default_subtasks) or 0)
        if hasattr(self, "spin_max_subtasks"):
            max_subtasks = int(self.spin_max_subtasks.value() or 0)

        cid = str(client_dict.get("client_id") or "")
        raw_rem_pts = max(0, int(client_dict.get("remaining_points") or 0))
        acct_cap = self._current_max_points_per_account()
        # 严格按单号每轮积分上限封顶（默认 ≤50 分），避免一次性把 Pro 高积分账号往死里用！
        rem_pts = min(raw_rem_pts, acct_cap) if acct_cap > 0 else raw_rem_pts
        used_subtasks = 0

        def _distinct_imgs_count(items_list):
            imgs = set()
            for x in items_list:
                for k in ("local_image_path", "end_local_image_path"):
                    p = x["task"].get(k)
                    if p:
                        imgs.add(p)
            return len(imgs)

        def _has_free_tasks():
            return any(x["pts"] <= 0 for pool in pools.values() for x in pool)

        def _pack(limit, item_limit=0):
            for pp in proj_order:
                pool = pools[pp]
                if not pool:
                    continue
                paid_pool = [x for x in pool if x["pts"] > 0]
                free_pool = [x for x in pool if x["pts"] <= 0]
                picked = []
                if paid_pool and limit > 0:
                    picked = pack_optimal_subset(
                        paid_pool,
                        lambda x: x["pts"],
                        limit,
                        max_items=item_limit,
                        order_key_fn=lambda x: (0 if x.get("is_retry") else 1, x["seg"]),
                    )
                    if picked and item_limit > 0 and _distinct_imgs_count(picked) > item_limit:
                        picked, used = [], 0
                        picked_imgs = set()
                        for x in sorted(paid_pool, key=lambda x: (0 if x.get("is_retry") else 1, -x["pts"], x["seg"])):
                            if len(picked) >= item_limit:
                                break
                            if used + x["pts"] <= limit:
                                t_imgs = {
                                    p for k in ("local_image_path", "end_local_image_path")
                                    if (p := x["task"].get(k))
                                }
                                if len(picked_imgs | t_imgs) > item_limit and picked:
                                    continue
                                picked_imgs |= t_imgs
                                picked.append(x)
                                used += x["pts"]
                elif free_pool:
                    free_cap = item_limit if item_limit > 0 else (max_subtasks if max_subtasks > 0 else 10)
                    picked_imgs = set()
                    for x in sorted(free_pool, key=lambda x: (0 if x.get("is_retry") else 1, x["seg"])):
                        if len(picked) >= free_cap:
                            break
                        t_imgs = {
                            p for k in ("local_image_path", "end_local_image_path")
                            if (p := x["task"].get(k))
                        }
                        if item_limit > 0 and len(picked_imgs | t_imgs) > item_limit and picked:
                            continue
                        picked_imgs |= t_imgs
                        picked.append(x)
                if picked:
                    ids = {id(x) for x in picked}
                    pools[pp] = [x for x in pool if id(x) not in ids]
                    return pp, picked
            return None, []

        created = []
        to_low = self._is_low(client_dict)
        while any(pools.values()):
            if max_subtasks > 0 and used_subtasks >= max_subtasks:
                break
            rem_items = (max_subtasks - used_subtasks) if max_subtasks > 0 else 0
            limit = min(rem_pts, max_batch)
            if limit <= 0 and not _has_free_tasks():
                break
            pp, picked = _pack(limit, rem_items)
            if not picked:
                break
            picked = sorted(picked, key=lambda x: x["seg"])
            tasks = [x["task"] for x in picked]
            images = []
            for t in tasks:
                for key in ("local_image_path", "end_local_image_path"):
                    p = t.get(key)
                    if p and p not in images:
                        images.append(p)
            self._flow_rolling_batch_seq += 1
            seq = self._flow_rolling_batch_seq
            label = proj_meta[pp][0]
            pid_name = Path(pp).name
            b_pts = sum(x["pts"] for x in picked)
            has_retry_item = any(x.get("is_retry") for x in picked)
            b = {
                "id": self._make_batch_id(f"{pid_name}#R{seq}"),
                "short": f"{label.split()[0] if label else pid_name}-{'重试' if has_retry_item else '单窗'}#{seq}",
                "project_path": pp,
                "project_label": label,
                "batch_no": seq,
                "tasks": tasks,
                "seg_indices": [x["seg"] for x in picked],
                "images": images,
                "points": b_pts,
                "cid": cid,
                "email": self._email(client_dict),
                "iid": self._iid(client_dict),
                "who": self._who(client_dict),
                "to_low": to_low,
                "upload_state": "未上传",
                "upload_failed": {},
                "run_state": "未开始",
                "ok": 0,
                "fail": 0,
                "done_paths": set(),
                "fail_msgs": {},
            }
            created.append(b)
            rem_pts -= b_pts
            used_subtasks += len(tasks)

        if created:
            entry = {
                "cid": cid,
                "email": self._email(client_dict),
                "iid": self._iid(client_dict),
                "who": self._who(client_dict),
                "points": int(client_dict.get("remaining_points") or 0),
                "low": to_low,
                "batch_ids": [b["id"] for b in created],
            }
            self.plan[cid] = entry
            self.batches.extend(created)
        return created, had_unclaimed

    def _allocate_single_muse_rolling_batch(
        self,
        client_dict: dict,
        *,
        profile_id: str = "",
        append_to_entry: bool = False,
    ) -> tuple[dict | None, bool]:
        """为单个健康 Muse 浏览器从未认领口播分镜池中取出 1 条待生成任务，免预上传、直存目标路径（免归位）。"""
        from views.hosted.allocation_mixin import _collect_task_image_paths
        all_p = bool((self._flow_wave_cfg or {}).get("all_projects", True))
        unclaimed = self._collect_unclaimed_rolling_segments(all_p)
        had_unclaimed = bool(unclaimed)
        if not had_unclaimed:
            return None, False

        pid_s = str(profile_id or "").strip()
        has_other_profiles = self._has_other_rolling_profiles_besides(pid_s) if pid_s else False
        # 优先派发待重试分镜（若池中还有其他健康分身则尽量换号重试）
        ordered = sorted(
            unclaimed,
            key=lambda x: (0 if int(x.get("fail_cnt") or 0) > 0 else 1, x["project_path"], int(x["seg"])),
        )
        picked = None
        for x in ordered:
            if has_other_profiles and pid_s and int(x.get("fail_cnt") or 0) > 0 and x.get("last_pid") == pid_s:
                continue
            picked = x
            break
        if picked is None:
            if has_other_profiles:
                return None, had_unclaimed
            picked = ordered[0]

        cid = str(client_dict.get("client_id") or "")
        pp = str(picked["project_path"] or "")
        label = str(picked["project_label"] or Path(pp).name or "项目")
        pid_name = Path(pp).name if pp else "muse"
        seg_idx = int(picked["seg"])
        task_copy = dict(picked["task"])
        dl_path = str(task_copy.get("download_path") or task_copy.get("target_video_path") or "").strip()
        if dl_path:
            task_copy["target_video_path"] = dl_path
            task_copy["download_path"] = dl_path
        task_copy["is_talking_head"] = True
        task_copy["platform"] = "muse"
        task_copy["segment_name"] = Path(dl_path).stem if dl_path else f"seg_{seg_idx + 1:02d}"

        self._flow_rolling_batch_seq += 1
        seq = self._flow_rolling_batch_seq
        is_retry = int(picked.get("fail_cnt") or 0) > 0
        imgs = _collect_task_image_paths(task_copy)
        b = {
            "id": self._make_batch_id(f"{pid_name}#MR{seq}"),
            "short": f"{label.split()[0] if label else pid_name}-{'重试' if is_retry else 'Muse'}#{seg_idx + 1}",
            "project_path": pp,
            "project_label": label,
            "batch_no": seq,
            "tasks": [task_copy],
            "seg_indices": [seg_idx],
            "images": imgs,
            "points": 0,
            "engine": "muse",
            "cid": cid,
            "email": self._email(client_dict),
            "iid": self._iid(client_dict),
            "who": self._who(client_dict),
            "_profile_id": pid_s,
            "to_low": False,
            "upload_state": "成功",
            "upload_failed": {},
            "run_state": "未开始",
            "ok": 0,
            "fail": 0,
            "done_paths": set(),
            "fail_msgs": {},
        }
        entry = self.plan.get(cid) if append_to_entry else None
        if entry is None:
            entry = {
                "cid": cid,
                "email": self._email(client_dict),
                "iid": self._iid(client_dict),
                "who": self._who(client_dict),
                "points": 0,
                "low": False,
                "engine": "muse",
                "batch_ids": [],
            }
            self.plan[cid] = entry
        entry["batch_ids"].append(b["id"])
        self.batches.append(b)
        return b, had_unclaimed

    def _allocate_single_gemini_rolling_batch(
        self,
        client_dict: dict,
        *,
        profile_id: str = "",
        append_to_entry: bool = False,
    ) -> tuple[dict | None, bool]:
        """为单个健康 Gemini 浏览器从未认领口播分镜池中取出 1 条待生成任务，免预上传、直存目标路径（免归位）。"""
        from views.hosted.allocation_mixin import _collect_task_image_paths
        all_p = bool((self._flow_wave_cfg or {}).get("all_projects", True))
        unclaimed = self._collect_unclaimed_rolling_segments(all_p)
        had_unclaimed = bool(unclaimed)
        if not had_unclaimed:
            return None, False

        pid_s = str(profile_id or "").strip()
        has_other_profiles = self._has_other_rolling_profiles_besides(pid_s) if pid_s else False
        ordered = sorted(
            unclaimed,
            key=lambda x: (0 if int(x.get("fail_cnt") or 0) > 0 else 1, x["project_path"], int(x["seg"])),
        )
        picked = None
        for x in ordered:
            if has_other_profiles and pid_s and int(x.get("fail_cnt") or 0) > 0 and x.get("last_pid") == pid_s:
                continue
            picked = x
            break
        if picked is None:
            if has_other_profiles:
                return None, had_unclaimed
            picked = ordered[0]

        cid = str(client_dict.get("client_id") or "")
        pp = str(picked["project_path"] or "")
        label = str(picked["project_label"] or Path(pp).name or "项目")
        pid_name = Path(pp).name if pp else "gemini"
        seg_idx = int(picked["seg"])
        task_copy = dict(picked["task"])
        dl_path = str(task_copy.get("download_path") or task_copy.get("target_video_path") or "").strip()
        if dl_path:
            task_copy["target_video_path"] = dl_path
            task_copy["download_path"] = dl_path
        task_copy["is_talking_head"] = True
        task_copy["platform"] = "gemini"
        task_copy["video_format"] = "video"
        task_copy["segment_name"] = Path(dl_path).stem if dl_path else f"seg_{seg_idx + 1:02d}"

        self._flow_rolling_batch_seq += 1
        seq = self._flow_rolling_batch_seq
        is_retry = int(picked.get("fail_cnt") or 0) > 0
        imgs = _collect_task_image_paths(task_copy)
        b = {
            "id": self._make_batch_id(f"{pid_name}#GR{seq}"),
            "short": f"{label.split()[0] if label else pid_name}-{'重试' if is_retry else 'Gemini'}#{seg_idx + 1}",
            "project_path": pp,
            "project_label": label,
            "batch_no": seq,
            "tasks": [task_copy],
            "seg_indices": [seg_idx],
            "images": imgs,
            "points": 0,
            "engine": "gemini",
            "cid": cid,
            "email": self._email(client_dict),
            "iid": self._iid(client_dict),
            "who": self._who(client_dict),
            "_profile_id": pid_s,
            "to_low": False,
            "upload_state": "成功",
            "upload_failed": {},
            "run_state": "未开始",
            "ok": 0,
            "fail": 0,
            "done_paths": set(),
            "fail_msgs": {},
        }
        entry = self.plan.get(cid) if append_to_entry else None
        if entry is None:
            entry = {
                "cid": cid,
                "email": self._email(client_dict),
                "iid": self._iid(client_dict),
                "who": self._who(client_dict),
                "points": 0,
                "low": False,
                "engine": "gemini",
                "batch_ids": [],
            }
            self.plan[cid] = entry
        entry["batch_ids"].append(b["id"])
        self.batches.append(b)
        return b, had_unclaimed

    def _allocate_vids_rolling_batches_for_client(
        self,
        client_dict: dict,
        profile_id: str = "",
    ) -> tuple[list[dict], bool]:
        """为单个本月可用 Vids 账号取出最多 25(普通)/150(Pro) 条未认领分镜：
        - 严格按「每项目独立一批」拆包，绝不跨项目混批，保证提示词/人物图片/下载归位目录 100% 对应；
        - 所有已分配的 (project_path, seg_idx) 立即写入 _vids_dispatched_seg_keys，同轮绝不重复分配！
        """
        from views.hosted.allocation_mixin import _collect_task_image_paths
        all_p = bool((self._flow_wave_cfg or {}).get("all_projects", True))
        unclaimed = self._collect_unclaimed_rolling_segments(all_p)
        had_unclaimed = bool(unclaimed)
        if not had_unclaimed:
            return [], False

        bm_model = self._get_bm_model()
        c_rec = dict(client_dict)
        pid_s = str(profile_id or "").strip()
        if pid_s:
            c_rec["profile_id"] = pid_s
        limit = int(bm_model.get_vids_monthly_limit(c_rec)) if (bm_model and callable(getattr(bm_model, "get_vids_monthly_limit", None))) else 25
        limit = max(1, limit)

        # 按项目与分镜序号稳定排序并去重（过滤已在 _vids_dispatched_seg_keys 的条目）
        dispatched = getattr(self, "_vids_dispatched_seg_keys", None)
        if not isinstance(dispatched, set):
            dispatched = set()
            self._vids_dispatched_seg_keys = dispatched
        ordered = sorted(
            unclaimed,
            key=lambda x: (x["project_path"], int(x["seg"])),
        )
        picked_items = []
        seen_pick = set()
        for x in ordered:
            norm_k = (self._norm_proj_key(x["project_path"]), int(x["seg"]))
            if norm_k in dispatched or norm_k in seen_pick:
                continue
            seen_pick.add(norm_k)
            picked_items.append(x)
            if len(picked_items) >= limit:
                break
        if not picked_items:
            return [], False

        cid = str(client_dict.get("client_id") or "")
        # 按项目拆分成独立单项目批次！
        proj_order = []
        proj_groups: dict[str, list[dict]] = {}
        for x in picked_items:
            pp_k = str(x["project_path"] or "")
            if pp_k not in proj_groups:
                proj_order.append(pp_k)
                proj_groups[pp_k] = []
            proj_groups[pp_k].append(x)

        created_batches = []
        batch_ids = []
        for pp_k in proj_order:
            items_p = proj_groups[pp_k]
            lbl_p = str(items_p[0]["project_label"] or Path(pp_k).name or "项目")
            pid_name = Path(pp_k).name if pp_k else "vids"
            tasks_p = []
            seg_indices_p = []
            imgs_p = []
            for x in items_p:
                t = dict(x["task"])
                t["platform"] = "vids"
                t["_project_path"] = pp_k
                t["_project_label"] = lbl_p
                t["_seg_idx"] = int(x["seg"])
                tasks_p.append(t)
                seg_indices_p.append(int(x["seg"]))
                dispatched.add((self._norm_proj_key(pp_k), int(x["seg"])))
                for p in _collect_task_image_paths(t):
                    if p not in imgs_p:
                        imgs_p.append(p)
            self._flow_rolling_batch_seq += 1
            seq = self._flow_rolling_batch_seq
            b = {
                "id": f"{pid_name}#VR{seq}",
                "short": f"Vids-{lbl_p.split()[0] if lbl_p else pid_name}({len(tasks_p)}个)",
                "project_path": pp_k,
                "project_label": lbl_p,
                "batch_no": seq,
                "tasks": tasks_p,
                "seg_indices": seg_indices_p,
                "images": imgs_p,
                "points": 0,
                "engine": "vids",
                "vids_limit": limit,
                "cid": cid,
                "email": self._email(client_dict),
                "iid": self._iid(client_dict),
                "who": self._who(client_dict),
                "_profile_id": pid_s,
                "to_low": False,
                "upload_state": "成功",
                "upload_failed": {},
                "run_state": "未开始",
                "ok": 0,
                "fail": 0,
                "done_paths": set(),
                "fail_msgs": {},
            }
            created_batches.append(b)
            batch_ids.append(b["id"])
            self.batches.append(b)

        self.plan[cid] = {
            "cid": cid,
            "email": self._email(client_dict),
            "iid": self._iid(client_dict),
            "who": self._who(client_dict),
            "points": 0,
            "vids_limit": limit,
            "low": False,
            "engine": "vids",
            "batch_ids": batch_ids,
        }
        return created_batches, had_unclaimed

    def _allocate_single_vids_rolling_batch(
        self,
        client_dict: dict,
        profile_id: str = "",
    ) -> tuple[dict | None, bool]:
        created, had_unclaimed = self._allocate_vids_rolling_batches_for_client(client_dict, profile_id=profile_id)
        return (created[0] if created else None), had_unclaimed

    def _finalize_flow_rolling_client(self, cid: str, prof: dict):
        if not self.flow_wave_active or not self._flow_rolling_mode:
            return
        if cid in self._flow_rolling_retired_cids or cid in self._flow_rolling_closing_cids:
            return
        pid_s = str((prof or {}).get("id") or self._flow_rolling_cid_to_pid.get(cid) or "").strip()
        c = self._get_rolling_flow_client(cid)
        if not isinstance(c, dict):
            self._mark_rolling_client_error(cid)
            self._retire_flow_rolling_client(cid, reason="浏览器已离线", close_browser=True, allow_requeue=False)
            return
        lbl = self._label(c)
        if self._is_rolling_vids():
            c_rec = dict(c)
            if pid_s:
                c_rec["profile_id"] = pid_s
            ok_v, reason_v = self._is_vids_client_available(c_rec)
            if not ok_v:
                self._log(f"⛔ [Vids 单窗并发] {lbl} 不可用（{reason_v}），立即关闭并换下一个分身顶上")
                self._retire_flow_rolling_client(cid, reason=f"Vids {reason_v}", close_browser=True, allow_requeue=False)
                return
            v_batches, had_unclaimed = self._allocate_vids_rolling_batches_for_client(c, profile_id=pid_s)
            if not v_batches:
                if had_unclaimed:
                    self._log(f"ℹ️ [Vids 单窗并发] {lbl} 当前无可承接分镜，回收窗口")
                    self._retire_flow_rolling_client(cid, reason="当前无可承接分镜", close_browser=True, allow_requeue=False)
                else:
                    self._log(f"ℹ️ [Vids 单窗并发] {lbl} 已无待生成分镜，立即回收该窗口")
                    self._retire_flow_rolling_client(cid, reason="已无待生成任务", close_browser=True, allow_requeue=False)
                return
            tot_v = sum(len(x.get("tasks") or []) for x in v_batches)
            v_lim = int((self.plan.get(cid) or {}).get("vids_limit") or 25)
            mark_note = "已满额将标本月已满" if tot_v >= v_lim else f"未满({tot_v}/{v_lim})不标冷却"
            self._log(
                f"🎥 [Vids 单窗并发] {lbl} 已认领 {tot_v} 个任务（按 {len(v_batches)} 个独立项目批次拆分 · {mark_note}），"
                "即将激活窗口并依次执行！"
            )
            self.running = True
            self.run_released_cids.add(cid)
            self._update_rolling_task_status_ui()
            self._schedule_refresh()
            self._dispatch_next(self.plan[cid])
            self._recheck_rolling_slots_soon()
            return
        if self._is_rolling_gemini():
            if self._is_gemini_profile_busy(cid, pid=pid_s, iid=str(c.get("instance_id") or "")):
                self._log(f"🛡️ [Gemini 单窗并发] {lbl} 已有在途视频任务，严格单号串行，忽略重复认领 ({cid})")
                return
            ok_g, reason_g = self._is_gemini_client_available(c)
            if not ok_g:
                bm_model = self._get_bm_model()
                if "未登录" in reason_g and bm_model and callable(getattr(bm_model, "record_gemini_not_logged_in", None)):
                    c_rec = dict(c)
                    if pid_s:
                        c_rec["profile_id"] = pid_s
                    bm_model.record_gemini_not_logged_in(c_rec, reason=reason_g)
                    bm_tab = self._get_bm_tab()
                    if bm_tab:
                        if callable(getattr(bm_tab, "schedule_refresh", None)):
                            bm_tab.schedule_refresh()
                        elif callable(getattr(bm_tab, "refresh_table", None)):
                            bm_tab.refresh_table()
                self._log(f"⛔ [Gemini 单窗并发] {lbl} 不可用（{reason_g}），立即关闭并换下一个分身顶上")
                self._retire_flow_rolling_client(cid, reason=f"Gemini {reason_g}", close_browser=True, allow_requeue=False)
                return
            bm_model = self._get_bm_model()
            if bm_model and callable(getattr(bm_model, "clear_gemini_not_logged_in", None)):
                c_rec = dict(c)
                if pid_s:
                    c_rec["profile_id"] = pid_s
                bm_model.clear_gemini_not_logged_in(c_rec)
            gb, had_unclaimed = self._allocate_single_gemini_rolling_batch(c, profile_id=pid_s, append_to_entry=False)
            if not gb:
                if had_unclaimed:
                    self._log(f"ℹ️ [Gemini 单窗并发] {lbl} 当前无可承接分镜，回收窗口")
                    self._retire_flow_rolling_client(cid, reason="当前无可承接分镜", close_browser=True, allow_requeue=False)
                else:
                    self._log(f"ℹ️ [Gemini 单窗并发] {lbl} 已无待生成分镜，立即回收该窗口")
                    self._retire_flow_rolling_client(cid, reason="已无待生成任务", close_browser=True, allow_requeue=False)
                return
            self._log(f"💎 [Gemini 单窗并发] {lbl} 已认领 {gb['short']}（创作视频 8~10s · 直存免归位），立即启动生成！")
            self.running = True
            self.run_released_cids.add(cid)
            self._update_rolling_task_status_ui()
            self._schedule_refresh()
            self._dispatch_next(self.plan[cid])
            self._recheck_rolling_slots_soon()
            return
        if self._is_rolling_muse():
            if self._is_muse_profile_busy(cid, pid=pid_s, iid=str(c.get("instance_id") or "")):
                self._log(f"🛡️ [Muse 单窗并发] {lbl} 已有在途口播任务，严格单号串行，忽略重复认领 ({cid})")
                return
            ok_m, reason_m = self._is_muse_client_available(c)
            if not ok_m:
                bm_model = self._get_bm_model()
                if "未登录" in reason_m and bm_model and callable(getattr(bm_model, "record_muse_not_logged_in", None)):
                    c_rec = dict(c)
                    if pid_s:
                        c_rec["profile_id"] = pid_s
                    bm_model.record_muse_not_logged_in(c_rec, reason=reason_m)
                    bm_tab = self._get_bm_tab()
                    if bm_tab:
                        if callable(getattr(bm_tab, "schedule_refresh", None)):
                            bm_tab.schedule_refresh()
                        elif callable(getattr(bm_tab, "refresh_table", None)):
                            bm_tab.refresh_table()
                self._log(f"⛔ [Muse 单窗并发] {lbl} 不可用（{reason_m}），立即关闭并换下一个分身顶上")
                self._retire_flow_rolling_client(cid, reason=f"Muse {reason_m}", close_browser=True, allow_requeue=False)
                return
            bm_model = self._get_bm_model()
            if bm_model and callable(getattr(bm_model, "clear_muse_not_logged_in", None)):
                c_rec = dict(c)
                if pid_s:
                    c_rec["profile_id"] = pid_s
                bm_model.clear_muse_not_logged_in(c_rec)
            mb, had_unclaimed = self._allocate_single_muse_rolling_batch(c, profile_id=pid_s, append_to_entry=False)
            if not mb:
                if had_unclaimed:
                    self._log(f"ℹ️ [Muse 单窗并发] {lbl} 当前无可承接分镜，回收窗口")
                    self._retire_flow_rolling_client(cid, reason="当前无可承接分镜", close_browser=True, allow_requeue=False)
                else:
                    self._log(f"ℹ️ [Muse 单窗并发] {lbl} 已无待生成分镜，立即回收该窗口")
                    self._retire_flow_rolling_client(cid, reason="已无待生成任务", close_browser=True, allow_requeue=False)
                return
            self._log(f"🎨 [Muse 单窗并发] {lbl} 已认领 {mb['short']}（直传参考图 · 直存目标路径免归位），立即启动生成！")
            self.running = True
            self.run_released_cids.add(cid)
            self._update_rolling_task_status_ui()
            self._schedule_refresh()
            self._dispatch_next(self.plan[cid])
            self._recheck_rolling_slots_soon()
            return
        if not c.get("points_known"):
            self._mark_rolling_client_error(cid)
            self._log(f"⚠️ [单窗并发] {lbl} 读取积分超时，立即单独关闭并换下一个分身顶上")
            self._retire_flow_rolling_client(cid, reason="Flow 积分读取超时", close_browser=True, allow_requeue=False)
            return

        pts = int(c.get("remaining_points") or 0)
        created, had_unclaimed = self._allocate_batches_for_single_rolling_client(c, profile_id=pid_s)
        if not created:
            self._record_wave_flow_points_now([cid])
            if had_unclaimed:
                self._log(f"⛔ [单窗并发] {lbl} 当前无可承接分镜（剩余 {pts} 分），立即单独关闭并换下一个分身顶上")
                self._retire_flow_rolling_client(cid, reason=f"Flow 积分不足或需换号（{pts}分）", close_browser=True, allow_requeue=False)
            else:
                self._log(f"ℹ️ [单窗并发] {lbl} 已无待生成分镜，立即回收该窗口")
                self._retire_flow_rolling_client(cid, reason="已无待生成任务", close_browser=True, allow_requeue=False)
            return

        tot_pts = sum(b.get("points", 0) for b in created)
        tot_tasks = sum(len(b.get("tasks") or []) for b in created)
        acct_cap = self._current_max_points_per_account()
        cap_note = f" · 本轮封顶≤{acct_cap}分" if (acct_cap > 0 and pts > acct_cap) else ""
        self._log(
            f"🚀 [单窗并发] {lbl}（{pts}分{cap_note}）已认领 {len(created)} 批 / {tot_tasks} 条分镜（共 {tot_pts} 积分），立即上传并启动！"
        )
        self._rolling_upload_retries[cid] = 0
        self._update_rolling_task_status_ui()
        self._schedule_refresh()
        self._enqueue_rolling_upload_for_cid(cid, retry_only=False)
        # 认领完后复检一次剩余槽位，确保剩余未认领任务持续打满最大并发数
        self._recheck_rolling_slots_soon()

    def _enqueue_rolling_upload_for_cid(self, cid: str, *, retry_only: bool = False):
        if not self.flow_wave_active or not self._flow_rolling_mode:
            return
        entry = self.plan.get(cid)
        if not entry:
            self._retire_flow_rolling_client(cid, reason="无分配批次", close_browser=True, allow_requeue=False)
            return
        if hasattr(self, "_sync_latest_project_presets"):
            mine_all = [b for b in self.batches if b["id"] in entry["batch_ids"]]
            self._sync_latest_project_presets(mine_all)

        paths = []
        target_batch_ids = []
        for b in self.batches:
            if b["id"] not in entry["batch_ids"] or b["run_state"] in ("完成", "生成中", "已发送"):
                continue
            if retry_only:
                if b["upload_state"] != "失败":
                    continue
                targets = list((b.get("upload_failed") or {}).keys())
            else:
                if b["upload_state"] in ("成功", "上传中", "等待上传"):
                    continue
                targets = list(b.get("images") or [])
                if not targets:
                    b["upload_state"] = "成功"
                    continue
            ok_targets = []
            for p in targets:
                if Path(p).exists():
                    ok_targets.append(p)
                else:
                    b["upload_failed"][p] = "本地文件不存在"
                    b["upload_state"] = "失败"
            for p in ok_targets:
                if p not in paths:
                    paths.append(p)
            if ok_targets:
                b["upload_state"] = "等待上传"
                b["upload_pending_count"] = len(ok_targets)
                target_batch_ids.append(b["id"])

        resolved_c = self._resolve_client(entry)
        is_vids = is_vids_client(
            resolved_c or {"client_id": cid, "platform": entry.get("platform"), "url": entry.get("url")}
        )
        need_clean = (not retry_only) and (not is_vids) and (cid not in self._flow_rolling_cleaned_cids)
        self._schedule_refresh()
        if not paths:
            if need_clean:
                entry["_rolling_clear_before_run"] = True
            self._start_rolling_run_for_cid(cid)
            return

        self._rolling_upload_wait_queue.append({
            "cid": cid,
            "entry": entry,
            "paths": paths,
            "batch_ids": set(target_batch_ids),
            "clear_before_upload": need_clean,
        })
        self._pump_rolling_uploads()

    def _pump_rolling_uploads(self):
        import time as _t
        if not self.flow_wave_active or not self._flow_rolling_mode:
            return
        cfg_group = max(1, int(self.spin_group.value())) if hasattr(self, "spin_group") else max(1, int(getattr(self, "group_size", 5) or 5))
        wave_cap = max(1, int((self._flow_wave_cfg or {}).get("wave_size", self.DEFAULT_FLOW_WAVE_SIZE) or self.DEFAULT_FLOW_WAVE_SIZE))
        # 单窗并发下上传并发度自动跟随最大在线浏览器数，彻底解除“20并发却卡在5个排队上传”的瓶颈
        max_conc = max(cfg_group, wave_cap)
        # 单窗并发阶段 2（上传图片）严格封顶 60 秒（1 分钟），阶段 1（页面加载+清理旧媒体）最长 30 秒
        timeout = int(getattr(self, "ROLLING_UPLOAD_TIMEOUT_SEC", 60) or 60)
        clear_budget = int(getattr(self, "ROLLING_CLEAR_MEDIA_TIMEOUT_SEC", 30) or 30)
        while self._rolling_upload_wait_queue and len(self._rolling_upload_pending) < max_conc:
            item = self._rolling_upload_wait_queue.pop(0)
            cid = item["cid"]
            if cid in self._flow_rolling_retired_cids:
                continue
            entry = item["entry"]
            paths = item["paths"]
            target_id_set = set(item["batch_ids"])
            c = self._resolve_client(entry)
            if not c:
                self._mark_rolling_client_error(cid)
                self._mark_upload_result(entry, [], paths, {p: "浏览器未连接" for p in paths}, batch_ids=target_id_set)
                self._start_rolling_run_for_cid(cid)
                continue
            real_cid = c["client_id"]
            need_clean = (
                bool(item.get("clear_before_upload"))
                and not is_vids_client(c)
                and cid not in self._flow_rolling_cleaned_cids
                and real_cid not in self._flow_rolling_cleaned_cids
            )
            for b in self.batches:
                if b["id"] in target_id_set and b.get("upload_state") == "等待上传":
                    b["upload_state"] = "上传中"
            if len(self._rolling_upload_pending) == 0:
                self._activate_uploading_browser(real_cid)
            rpc_params = {"paths": paths, "timeout_seconds": timeout}
            if need_clean:
                rpc_params["clear_before_upload"] = True
                rpc_params["wait_for_render_ms"] = 1800
                rpc_params["page_ready_timeout_sec"] = clear_budget
            req = self.plugin_server.send_rpc_action(real_cid, "upload_images", rpc_params)
            if req:
                self._rolling_upload_pending[req] = {
                    "cid": cid,
                    "real_cid": real_cid,
                    "entry": entry,
                    "paths": paths,
                    "batch_ids": target_id_set,
                    "clear_before_upload": need_clean,
                    "deadline": _t.time() + timeout + (clear_budget if need_clean else 0) + 6,
                }
                if need_clean:
                    self._log(f"   → [单窗上传] {self._label(entry)}：先自动关闭智能体并清空原有媒体，再上传 {len(paths)} 张图片")
                else:
                    self._log(f"   → [单窗上传] {self._label(entry)}：开始上传 {len(paths)} 张图片")
            else:
                self._mark_rolling_client_error(cid)
                self._mark_upload_result(entry, [], paths, {p: "发送上传指令失败" for p in paths}, batch_ids=target_id_set)
                self._start_rolling_run_for_cid(cid)
        if self._rolling_upload_pending and not self._rolling_upload_timer.isActive():
            self._rolling_upload_timer.start()
        elif not self._rolling_upload_pending and self._rolling_upload_timer.isActive():
            self._rolling_upload_timer.stop()
        self._schedule_refresh()

    def _rolling_upload_tick(self):
        import time as _t
        if not self.flow_wave_active or not self._flow_rolling_mode or not self._rolling_upload_pending:
            self._rolling_upload_timer.stop()
            return
        now = _t.time()
        timed_out = [req for req, job in list(self._rolling_upload_pending.items()) if now > float(job.get("deadline") or 0.0)]
        for req in timed_out:
            job = self._rolling_upload_pending.pop(req, None)
            if not job:
                continue
            entry = job["entry"]
            paths = job["paths"]
            self._log(f"⏱️ [单窗上传] {self._label(entry)} 上传超时无响应，立即放弃该卡死窗口并释放任务换窗重试")
            self._mark_rolling_client_error(job["cid"])
            self._mark_upload_result(
                entry,
                [],
                paths,
                {p: "上传超时（浏览器无响应）" for p in paths},
                batch_ids=job.get("batch_ids"),
            )
            self._after_rolling_upload_for_cid(job["cid"], timed_out=True)
        self._pump_rolling_uploads()

    def _on_rolling_upload_response_for_job(self, job: dict, ok_paths: list, failed: list, errors: dict, data: dict):
        entry = job["entry"]
        cid = job["cid"]
        if job.get("clear_before_upload"):
            self._flow_rolling_cleaned_cids.add(cid)
            if job.get("real_cid"):
                self._flow_rolling_cleaned_cids.add(job["real_cid"])
        self._mark_upload_result(entry, ok_paths, failed, errors, batch_ids=job.get("batch_ids"))
        label = self._label(entry)
        agent_info = (data or {}).get("agent_info") or {}
        clear_info = (data or {}).get("clear_info") or {}
        if agent_info.get("wasOn") or clear_info.get("agentWasOn"):
            if agent_info.get("closed") or clear_info.get("agentClosed"):
                self._log(f"   🤖 [单窗预处理] {label}：检测到「Flow 智能体」已开启，已自动关闭恢复常规模式")
            else:
                self._log(f"   ⚠️ [单窗预处理] {label}：检测到「Flow 智能体」已开启但未能自动关闭，请检查页面")
        if clear_info:
            if clear_info.get("skipped"):
                self._log(f"   🛡️ [单窗预处理] {label}：{clear_info.get('note') or 'Google Vids 页面，已跳过清空媒体'}")
            else:
                c_before = clear_info.get("before", 0)
                c_after = clear_info.get("after", 0)
                try:
                    c_before_i = int(c_before or 0)
                except Exception:
                    c_before_i = 0
                if c_before_i > 0:
                    if clear_info.get("success"):
                        self._log(f"   🧹 [单窗预处理] {label}：上传前已清空页面原有媒体（{c_before} → {c_after}）")
                    else:
                        self._log(f"   ⚠️ [单窗预处理] {label}：上传前清空页面媒体未生效（{c_before} → {c_after}，{clear_info.get('error') or ''}）")
                else:
                    self._log(f"   🧹 [单窗预处理] {label}：页面原有媒体已为空，直接上传")
        plugin_timed_out = (
            bool((data or {}).get("timed_out"))
            or bool(clear_info.get("timedOut"))
            or any(("超时" in str(v) or "timeout" in str(v).lower()) for v in (errors or {}).values())
        )
        if clear_info.get("timedOut"):
            self._log(f"   ⏱️ [单窗预处理] {label}：Flow 页面加载超过 30 秒仍未就绪，立即放弃本窗换新窗重试")
            self._mark_rolling_client_error(cid)
        if failed:
            self._log(f"   ❌ [单窗上传] {label}：成功 {len(ok_paths)} 张，失败 {len(failed)} 张：" + "、".join(Path(p).name for p in failed))
            if plugin_timed_out:
                self._mark_rolling_client_error(cid)
        else:
            self._log(f"   ✅ [单窗上传] {label}：{len(ok_paths)} 张全部上传成功")
        self._pump_rolling_uploads()
        self._after_rolling_upload_for_cid(cid, timed_out=plugin_timed_out)

    def _after_rolling_upload_for_cid(self, cid: str, *, timed_out: bool = False):
        if not self.flow_wave_active or not self._flow_rolling_mode or cid in self._flow_rolling_retired_cids:
            return
        entry = self.plan.get(cid)
        if not entry:
            return
        # 若浏览器本身上传彻底超时无响应，不要在同一卡死窗口里继续浪费时间重传，直接进入局部剥离/换新窗重试
        if not timed_out:
            bad = [
                b for b in self.batches
                if b["id"] in entry["batch_ids"]
                and b.get("upload_state") == "失败"
                and b.get("run_state") not in ("完成", "生成中", "已发送")
            ]
            has_retryable = any(
                Path(p).exists()
                for b in bad
                for p in (b.get("upload_failed") or {}).keys()
            )
            max_retries = self.spin_auto_retry.value() if hasattr(self, "spin_auto_retry") else int(getattr(self, "auto_upload_retries", 1))
            retry_mode = (
                self.combo_auto_retry_mode.currentData()
                if hasattr(self, "combo_auto_retry_mode")
                else getattr(self, "auto_upload_retry_mode", "reupload")
            ) or "reupload"
            done_retries = int(self._rolling_upload_retries.get(cid, 0) or 0)
            if bad and has_retryable and done_retries < max(0, int(max_retries)):
                self._rolling_upload_retries[cid] = done_retries + 1
                mode_txt = "翻转后重传" if retry_mode == "flip_reupload" else "直接重传"
                self._log(
                    f"🔁 [单窗上传] {self._label(entry)} 同窗第 {done_retries + 1}/{max_retries} 次重传（{mode_txt}）..."
                )
                if retry_mode == "flip_reupload":
                    self._flip_failed_upload_images_core(target_batches=bad)
                QTimer.singleShot(300, lambda target_cid=cid: self._enqueue_rolling_upload_for_cid(target_cid, retry_only=True))
                return
        self._start_rolling_run_for_cid(cid)

    def _start_rolling_run_for_cid(self, cid: str):
        """单窗上传完毕后启动生成：支持批内局部容错——仅剥离上传失败的分镜转交新窗重试，其余已上传成功的分镜照常立刻生成！"""
        if not self.flow_wave_active or not self._flow_rolling_mode or cid in self._flow_rolling_retired_cids:
            return
        entry = self.plan.get(cid)
        if not entry:
            return
        pid_s = self._flow_rolling_cid_to_pid.get(cid, "")
        mine = [b for b in self.batches if b["id"] in entry["batch_ids"]]
        peeled_any = False

        for b in mine:
            if b.get("run_state") not in ("未开始", "发送失败", "连接断开"):
                continue
            if b.get("upload_state") != "失败":
                continue
            raw_failed = dict(b.get("upload_failed") or {})
            failed_by_norm = {self._norm_img_path(p): str(r or "上传失败") for p, r in raw_failed.items() if p}
            runnable_pairs = []
            failed_pairs = []
            for t, seg in zip(b.get("tasks") or [], b.get("seg_indices") or []):
                task_fail_reason = ""
                for key in ("local_image_path", "end_local_image_path"):
                    ip = str(t.get(key) or "").strip()
                    if ip:
                        nk = self._norm_img_path(ip)
                        if nk in failed_by_norm:
                            task_fail_reason = failed_by_norm[nk]
                            break
                if task_fail_reason:
                    failed_pairs.append((t, int(seg), task_fail_reason))
                else:
                    runnable_pairs.append((t, int(seg)))

            # 若整批没有任何图片匹配到具体失败原因但整批标了失败，则整批都视作上传失败
            if not failed_pairs and runnable_pairs:
                failed_pairs = [(t, s, "图片上传失败") for t, s in runnable_pairs]
                runnable_pairs = []

            for _t_obj, seg_i, f_reason in failed_pairs:
                is_missing = "本地文件不存在" in f_reason
                self._record_rolling_segment_failure(
                    b.get("project_path") or "",
                    seg_i,
                    b.get("short") or "",
                    reason=f"上传失败: {f_reason}",
                    profile_id=pid_s,
                    immediate_quarantine=is_missing,
                )
                peeled_any = True

            if runnable_pairs:
                # 批内局部容错：保留图片已全部成功的任务继续在本窗立刻生成，不连坐！
                b["tasks"] = [t for t, _s in runnable_pairs]
                b["seg_indices"] = [s for _t, s in runnable_pairs]
                new_imgs = []
                for t in b["tasks"]:
                    for key in ("local_image_path", "end_local_image_path"):
                        ip = str(t.get(key) or "").strip()
                        if ip and ip not in new_imgs:
                            new_imgs.append(ip)
                b["images"] = new_imgs
                b["points"] = sum(self._points_of(t) for t in b["tasks"])
                b["upload_failed"] = {}
                b["upload_state"] = "成功"
                self._log(
                    f"✂️ [单窗局部容错] {b['short']} 已剥离 {len(failed_pairs)} 条上传失败分镜（转交其他浏览器重试），"
                    f"其余 {len(runnable_pairs)} 条已传好图片，立即开始生成！"
                )
            else:
                b["run_state"] = "上传失败"
                b["_rolling_fails_accounted"] = True

        if peeled_any:
            self._recheck_rolling_slots_soon()

        ready = [b for b in mine if b.get("upload_state") == "成功" and b.get("run_state") in ("未开始", "发送失败", "连接断开") and b.get("tasks")]
        if not ready:
            self._record_rolling_failures_for_batches(mine, default_reason="上传失败无可运行任务")
            self._mark_rolling_client_error(cid)
            self._log(f"⚠️ [单窗并发] {self._label(entry)} 上传后无可运行任务，立即单独关闭该窗并补开下一个分身")
            self._refresh_single_rolling_flow_points_then_retire(cid, reason="上传失败无可运行批次", close_browser=True, allow_requeue=False)
            return
        for b in ready:
            b["run_state"] = "未开始"
        self.running = True
        self.run_released_cids.add(cid)
        self._schedule_refresh()
        self._dispatch_next(entry)

    def _record_rolling_failures_for_batches(self, batches_list: list[dict], *, default_reason: str = "生成失败"):
        for b in batches_list:
            if b.get("_rolling_fails_accounted"):
                continue
            b["_rolling_fails_accounted"] = True
            base_pp = str(b.get("project_path") or "")
            done_paths = b.get("done_paths") or set()
            fail_msgs = b.get("fail_msgs") or {}
            bcid = str(b.get("cid") or "")
            pid_s = self._flow_rolling_cid_to_pid.get(bcid, "")
            is_vids_b = (b.get("engine") == "vids")
            for t, seg in zip(b.get("tasks") or [], b.get("seg_indices") or []):
                t_pp = str((t or {}).get("_project_path") or base_pp)
                norm_pp = self._norm_proj_key(t_pp)
                seg_i = int(t["_seg_idx"]) if isinstance(t, dict) and t.get("_seg_idx") is not None else int(seg)
                t_dp = str((t or {}).get("download_path") or "")
                key = (norm_pp, seg_i)
                if key in self._flow_rolling_done_segs or (t_dp and any(self._match_dp_for_seg(t_dp, dp) for dp in done_paths if dp)):
                    self._flow_rolling_done_segs.add(key)
                    continue
                seg_reason = fail_msgs.get(t_dp) or default_reason
                self._record_rolling_segment_failure(
                    t_pp,
                    seg_i,
                    b.get("short") or "",
                    reason=str(seg_reason or default_reason),
                    profile_id=pid_s,
                    immediate_quarantine=is_vids_b,
                )

    def _build_vids_bm_record(self, cid: str | None) -> dict:
        cid_s = str(cid or "").strip()
        c = self._get_rolling_vids_client(cid_s) if cid_s else None
        rec = dict(c) if isinstance(c, dict) else {"client_id": cid_s, "platform": "vids"}
        entry = (self.plan or {}).get(cid_s) or {}
        pid = str(
            rec.get("profile_id")
            or rec.get("launch_profile_id")
            or (getattr(self, "_flow_rolling_cid_to_pid", None) or {}).get(cid_s)
            or ""
        ).strip()
        sched = getattr(self, "_flow_wave_scheduler", None)
        if not pid and sched is not None:
            try:
                c2p = getattr(sched, "_rolling_cid_to_pid", None) or getattr(sched, "_client_to_profile", None) or {}
                pid = str(c2p.get(cid_s) or "").strip()
            except Exception:
                pass
        if pid:
            rec["profile_id"] = pid
        if not rec.get("email") and entry.get("email"):
            rec["email"] = entry["email"]
        if not rec.get("instance_id") and entry.get("iid"):
            rec["instance_id"] = entry["iid"]
        return rec

    def _handle_vids_hosted_batch_finished(self, b: dict, msg: dict):
        """处理 Google Vids 回传的 hosted_batch_finished：
        若同一浏览器下还有其他独立项目批次待执行，继续在原窗口派发下一批；全部完成后才关窗回收。
        """
        cid_s = str(b.get("cid") or msg.get("client_id") or "").strip()
        if getattr(self, "_flow_rolling_mode", False):
            self._clear_rolling_run_watchdog(cid_s)
        for r in (msg.get("results") or []):
            if not isinstance(r, dict):
                continue
            dp = str(r.get("download_path") or r.get("target_video_path") or r.get("saved_path") or "").strip()
            if str(r.get("status") or "").strip().lower() == "success":
                self._record_success(b, dp)
            elif dp and dp not in b["done_paths"]:
                b["fail_msgs"][dp] = str(r.get("message") or "Vids 生成失败")
        b["ok"] = len(b["done_paths"])
        b["fail"] = len([k for k in b["fail_msgs"] if k not in b["done_paths"]])
        entry = self.plan.get(cid_s)

        quota_hit = (
            bool(msg.get("quota_exhausted"))
            or str(msg.get("error_code") or "").strip().upper() == "VIDS_QUOTA_EXHAUSTED"
            or any(is_vids_quota_exhausted_text(m) for m in (b.get("fail_msgs") or {}).values())
        )
        if quota_hit:
            quota_reason = str(msg.get("quota_reason") or "").strip()
            if not quota_reason:
                for fm in (b.get("fail_msgs") or {}).values():
                    if is_vids_quota_exhausted_text(fm):
                        quota_reason = str(fm or "").replace("[VIDS_QUOTA_EXHAUSTED]", "").strip()
                        if quota_reason:
                            break
            if not quota_reason:
                quota_reason = "您在 Vids 中生成视频的次数已达到限额"

            bm_model = self._get_bm_model()
            v_rec = self._build_vids_bm_record(cid_s)
            if entry is not None:
                entry["_vids_marked_exhausted"] = True
            if bm_model and callable(getattr(bm_model, "mark_vids_monthly_exhausted", None)):
                try:
                    bm_model.mark_vids_monthly_exhausted(
                        v_rec,
                        reason=f"Vids 触发额度上限（{quota_reason}），已自动停发并标满",
                    )
                    bm_tab = self._get_bm_tab()
                    if bm_tab:
                        if callable(getattr(bm_tab, "schedule_refresh", None)):
                            bm_tab.schedule_refresh()
                        elif callable(getattr(bm_tab, "refresh_table", None)):
                            bm_tab.refresh_table()
                except Exception as exc:
                    logger.warning(f"标记 Vids 额度上限失败: {exc}")

            b["run_state"] = "额度耗尽(已停发)"
            b["_rolling_fails_accounted"] = True
            affected_batches = [b]
            if entry:
                for other_b in self.batches:
                    if (
                        other_b is not b
                        and other_b.get("id") in (entry.get("batch_ids") or [])
                        and other_b.get("run_state") == "未开始"
                    ):
                        other_b["run_state"] = "额度耗尽(待换号)"
                        other_b["_rolling_fails_accounted"] = True
                        affected_batches.append(other_b)

            released_cnt = 0
            if getattr(self, "_flow_rolling_mode", False):
                dispatched = getattr(self, "_vids_dispatched_seg_keys", None)
                if not isinstance(dispatched, set):
                    dispatched = set()
                    self._vids_dispatched_seg_keys = dispatched
                for ab in affected_batches:
                    base_pp = str(ab.get("project_path") or "")
                    ab_done = ab.get("done_paths") or set()
                    for t, seg in zip(ab.get("tasks") or [], ab.get("seg_indices") or []):
                        t_pp = str((t or {}).get("_project_path") or base_pp)
                        norm_pp = self._norm_proj_key(t_pp)
                        seg_i = int(t["_seg_idx"]) if isinstance(t, dict) and t.get("_seg_idx") is not None else int(seg)
                        t_dp = str((t or {}).get("download_path") or "")
                        key = (norm_pp, seg_i)
                        if key in self._flow_rolling_done_segs or (t_dp and any(self._match_dp_for_seg(t_dp, dp) for dp in ab_done if dp)):
                            self._flow_rolling_done_segs.add(key)
                            continue
                        dispatched.discard(key)
                        self._flow_rolling_quarantined_segs.discard(key)
                        self._flow_rolling_seg_fails.pop(key, None)
                        self._flow_rolling_seg_fail_reasons.pop(key, None)
                        released_cnt += 1
                self._invalidate_rolling_batches_cache()

            self._log(
                f"⛔ [Vids 限额拦截] {b['short']} 检测到账号额度已达上限（{quota_reason}）！"
                f"已立即停发并标记本月已满（成功保留 {b['ok']} 条"
                + (f"，已退回未生成分镜 {released_cnt} 条待换号续跑" if released_cnt else "")
                + "）"
            )
            self._update_rolling_task_status_ui()
            self._schedule_refresh()
            if getattr(self, "_flow_rolling_mode", False):
                self._retire_flow_rolling_client(
                    cid_s,
                    reason=f"Vids 额度已达上限（{quota_reason}），已标本月已满并关闭换号",
                    close_browser=True,
                    allow_requeue=False,
                )
                self._recheck_rolling_slots_soon()
            else:
                self._check_all_done()
            return

        b["run_state"] = "完成"
        self._log(
            f"🏁 [Vids] {b['short']} 完成：✅ 成功 {b['ok']}，❌ 失败 {b['fail']}"
            + (("：" + "、".join(Path(k).name for k in b["fail_msgs"] if k not in b["done_paths"])) if b["fail"] else "")
            + ("（插件被手动停止）" if msg.get("stopped") else "")
        )
        self._schedule_refresh()
        if getattr(self, "_flow_rolling_mode", False):
            self._record_rolling_failures_for_batches([b], default_reason="Vids 未完成")
            self._update_rolling_task_status_ui()
            if entry:
                has_more = any(
                    x.get("run_state") == "未开始"
                    for x in self.batches
                    if x["id"] in (entry.get("batch_ids") or [])
                )
                if has_more and not msg.get("stopped"):
                    QTimer.singleShot(800, lambda e=entry: self._dispatch_next(e))
                    return
            done_reason = "Vids 批次完成（满额已标本月已满，关闭窗口）" if (entry and entry.get("_vids_marked_exhausted")) else "Vids 批次完成（未满额未标冷却，关闭窗口）"
            self._retire_flow_rolling_client(
                cid_s,
                reason=done_reason,
                close_browser=True,
                allow_requeue=False,
            )
            return
        if entry:
            QTimer.singleShot(1500, lambda e=entry: self._dispatch_next(e))
        else:
            self._check_all_done()

    def _build_muse_bm_record(self, cid: str | None) -> dict:
        cid_s = str(cid or "").strip()
        c = self._get_rolling_muse_client(cid_s) if cid_s else None
        rec = dict(c) if isinstance(c, dict) else {"client_id": cid_s, "platform": "muse"}
        entry = (self.plan or {}).get(cid_s) or {}
        pid = str(
            rec.get("profile_id")
            or rec.get("launch_profile_id")
            or (getattr(self, "_flow_rolling_cid_to_pid", None) or {}).get(cid_s)
            or ""
        ).strip()
        sched = getattr(self, "_flow_wave_scheduler", None)
        if not pid and sched is not None:
            try:
                c2p = getattr(sched, "_rolling_cid_to_pid", None) or getattr(sched, "_client_to_profile", None) or {}
                pid = str(c2p.get(cid_s) or "").strip()
            except Exception:
                pass
        if pid:
            rec["profile_id"] = pid
        if not rec.get("email") and entry.get("email"):
            rec["email"] = entry["email"]
        if not rec.get("instance_id") and entry.get("iid"):
            rec["instance_id"] = entry["iid"]
        return rec

    def _failover_manual_muse_batches(self, exhausted_cid: str, reason: str = "Muse 账号不可用"):
        """手动模式下某 Muse 浏览器额度耗尽/未登录时，将其剩余未开始或刚中断的批次自动转移给其他健康在线 Muse 浏览器。"""
        cid_s = str(exhausted_cid or "").strip()
        if not cid_s:
            return
        healthy = [
            c for c in self._get_muse_clients_from_server()
            if str(c.get("client_id") or "") != cid_s and self._is_muse_client_available(c)[0]
        ]
        pending_batches = [
            b for b in self.batches
            if b.get("engine") == "muse"
            and b.get("cid") == cid_s
            and b.get("run_state") in ("未开始", "额度耗尽(待换号)", "未登录跳过")
        ]
        if not pending_batches:
            self._check_all_done()
            return
        if not healthy:
            self._log(f"⚠️ {reason}：剩余 {len(pending_batches)} 条 Muse 口播任务暂无其他可用在线 Muse 浏览器接手，请打开新账号或使用「🎨 单窗并发」自动换号。")
            self._check_all_done()
            return
        old_entry = self.plan.get(cid_s)
        touched_entries = []
        for idx, b in enumerate(pending_batches):
            tgt = healthy[idx % len(healthy)]
            tgt_cid = str(tgt.get("client_id") or "")
            if old_entry and b["id"] in old_entry.get("batch_ids", []):
                old_entry["batch_ids"].remove(b["id"])
            b["cid"] = tgt_cid
            b["email"] = self._email(tgt)
            b["iid"] = self._iid(tgt)
            b["who"] = self._who(tgt)
            b["run_state"] = "未开始"
            b["fail_msgs"] = {}
            tgt_entry = self.plan.setdefault(
                tgt_cid,
                {
                    "cid": tgt_cid,
                    "email": self._email(tgt),
                    "iid": self._iid(tgt),
                    "who": self._who(tgt),
                    "points": 0,
                    "low": False,
                    "engine": "muse",
                    "batch_ids": [],
                },
            )
            if b["id"] not in tgt_entry["batch_ids"]:
                tgt_entry["batch_ids"].append(b["id"])
            if tgt_cid not in self.run_released_cids:
                self.run_released_cids.add(tgt_cid)
            if tgt_entry not in touched_entries:
                touched_entries.append(tgt_entry)
        self._log(f"🔄 [Muse 自动故障转移] 已将 {len(pending_batches)} 条剩余任务从耗尽账号转移至 {len(touched_entries)} 个健康 Muse 浏览器继续生成！")
        self._schedule_refresh()
        for e in touched_entries:
            QTimer.singleShot(800, lambda ent=e: self._dispatch_next(ent))

    def _handle_muse_account_unavailable(
        self,
        cid: str | None,
        *,
        kind: str = "QUOTA_EXHAUSTED",
        reason: str = "",
        reset_at_ts: float = 0.0,
        failed_batch: dict | None = None,
    ):
        """统一处理 Muse 账号额度耗尽 / 未登录 / 账号受限：标记冷却或未登录，释放当前未完成任务（不消耗重试次数），滚池换号或手动故障转移。"""
        cid_s = str(cid or "").strip()
        if not cid_s:
            return
        self._clear_muse_nav_grace(cid_s)
        self._clear_rolling_run_watchdog(cid_s)
        bm_model = self._get_bm_model()
        rec = self._build_muse_bm_record(cid_s)
        lbl = self._label(self.plan.get(cid_s) or rec)
        if bm_model:
            try:
                if kind == "NOT_LOGGED_IN":
                    if callable(getattr(bm_model, "record_muse_not_logged_in", None)):
                        bm_model.record_muse_not_logged_in(rec, reason=reason or "Muse 未登录")
                else:
                    if callable(getattr(bm_model, "mark_muse_cooldown", None)):
                        cd_h = bm_model.get_default_muse_cooldown_hours() if hasattr(bm_model, "get_default_muse_cooldown_hours") else 24
                        bm_model.mark_muse_cooldown(
                            rec,
                            hours=cd_h,
                            until_ts=float(reset_at_ts or 0.0),
                            reason=reason or ("Muse 账号受限" if kind == "ACCOUNT_RESTRICTED" else "Muse 额度耗尽"),
                        )
                bm_tab = self._get_bm_tab()
                if bm_tab:
                    if callable(getattr(bm_tab, "schedule_refresh", None)):
                        bm_tab.schedule_refresh()
                    elif callable(getattr(bm_tab, "refresh_table", None)):
                        bm_tab.refresh_table()
            except Exception as exc:
                logger.warning(f"更新 Muse 账号状态失败: {exc}")

        if failed_batch is not None:
            failed_batch["_rolling_fails_accounted"] = True
            failed_batch["run_state"] = "未登录跳过" if kind == "NOT_LOGGED_IN" else "额度耗尽(待换号)"

        if kind == "NOT_LOGGED_IN":
            self._log(f"🔒 [Muse] {lbl} 未登录（{reason or '请先登录 muse.ai'}），已退回本条任务不消耗重试次数")
        elif kind == "ACCOUNT_RESTRICTED":
            self._log(f"🚫 [Muse] {lbl} 账号受限（{reason or '账号受限'}），已标记冷却并退回本条任务")
        else:
            self._log(f"❄️ [Muse] {lbl} 额度已耗尽（{reason or '无可用额度'}），已标记冷却并退回本条任务准备换号！")

        if getattr(self, "_flow_rolling_mode", False) and getattr(self, "flow_wave_active", False):
            self._retire_flow_rolling_client(
                cid_s,
                reason=f"Muse {'未登录' if kind == 'NOT_LOGGED_IN' else '额度耗尽(冷却)'}",
                close_browser=True,
                allow_requeue=False,
            )
            self._recheck_rolling_slots_soon()
        else:
            self._failover_manual_muse_batches(cid_s, reason=reason or kind)

    def _try_continue_muse_rolling_client(self, cid: str):
        """单窗并发下，健康 Muse 浏览器跑完一条视频（或单条审核跳过）并切回 /thread/new 后，立即继续领下一条任务直到额度耗尽！"""
        if not self.flow_wave_active or not self._flow_rolling_mode or not self._is_rolling_muse():
            return
        cid_s = str(cid or "").strip()
        if not cid_s or cid_s in self._flow_rolling_retired_cids or cid_s in self._flow_rolling_closing_cids:
            return
        entry = self.plan.get(cid_s)
        c = self._resolve_client(entry) if entry else self._get_rolling_muse_client(cid_s)
        if not isinstance(c, dict):
            if self._is_muse_in_nav_grace(cid_s):
                QTimer.singleShot(1200, lambda target_cid=cid_s: self._try_continue_muse_rolling_client(target_cid))
                return
            self._retire_flow_rolling_client(cid_s, reason="Muse 切新旁聊后连接断开", close_browser=True, allow_requeue=False)
            return

        real_cid = str(c.get("client_id") or cid_s)
        if real_cid != cid_s and cid_s in self._flow_rolling_cid_to_pid:
            self._flow_rolling_cid_to_pid[real_cid] = self._flow_rolling_cid_to_pid[cid_s]
        pid_s = self._flow_rolling_cid_to_pid.get(real_cid) or self._flow_rolling_cid_to_pid.get(cid_s, "")

        # 防重复派发：同一 Muse 账号/分身若已有任何在跑任务则绝对跳过（严格单号串行！）
        if self._is_muse_profile_busy(real_cid, pid=pid_s, iid=str(c.get("instance_id") or "")):
            return
        cur_entry = self.plan.get(real_cid) or entry
        if cur_entry:
            mine = [b for b in self.batches if b["id"] in cur_entry["batch_ids"]]
            if any(b.get("run_state") in ("已发送", "生成中") for b in mine):
                return

        ok_m, reason_m = self._is_muse_client_available(c)
        if not ok_m:
            self._log(f"❄️ [Muse 单窗并发] {self._label(c)} 状态变更为不可用（{reason_m}），关闭并换下一号")
            self._retire_flow_rolling_client(real_cid, reason=f"Muse {reason_m}", close_browser=True, allow_requeue=False)
            return

        mb, had_unclaimed = self._allocate_single_muse_rolling_batch(c, profile_id=pid_s, append_to_entry=True)
        if not mb:
            if had_unclaimed:
                self._log(f"ℹ️ [Muse 单窗并发] {self._label(c)} 暂无适合本号承接的分镜，回收窗口让其他账号接力")
            else:
                self._log(f"✅ [Muse 单窗并发] {self._label(c)} 已将全部待生成口播任务跑完，回收该窗口")
            self._retire_flow_rolling_client(real_cid, reason="Muse 任务已全部完成", close_browser=None, allow_requeue=False)
            return

        self._clear_muse_nav_grace(cid_s)
        self._clear_muse_nav_grace(real_cid)
        self._log(f"🔁 [Muse 连刷] {self._label(c)} 已切至新旁聊，自动接续下一条：{mb['short']}")
        self.running = True
        self.run_released_cids.add(real_cid)
        self._update_rolling_task_status_ui()
        self._schedule_refresh()
        self._dispatch_next(self.plan[real_cid])
        self._recheck_rolling_slots_soon()

    def _handle_muse_hosted_batch_finished(self, b: dict, msg: dict):
        """处理 Muse 插件回传的 hosted_batch_finished：支持直存验收、审核拦截不冷却续跑、额度耗尽冷却换号、单号连刷 /thread/new 续派。"""
        cid_s = str(b.get("cid") or msg.get("client_id") or "").strip()
        b.pop("muse_live_msg", None)
        if getattr(self, "_flow_rolling_mode", False):
            self._clear_rolling_run_watchdog(cid_s)

        results = msg.get("results") or []
        quota_exhausted = bool(msg.get("quota_exhausted")) or str(msg.get("error_code") or "").upper() == "QUOTA_EXHAUSTED"
        not_logged_in = (str(msg.get("error_code") or "").upper() == "NOT_LOGGED_IN") or (msg.get("logged_in") is False)
        account_restricted = str(msg.get("error_code") or "").upper() == "ACCOUNT_RESTRICTED"
        moderation_blocked = False
        reset_at_ts = float(msg.get("reset_at_ts") or 0.0)
        special_reason = str(msg.get("message") or msg.get("login_reason") or "").strip()

        for r in results:
            if not isinstance(r, dict):
                continue
            dp = str(r.get("download_path") or r.get("target_video_path") or r.get("saved_path") or "").strip()
            if not dp and b.get("tasks"):
                dp = str((b["tasks"][0] or {}).get("download_path") or (b["tasks"][0] or {}).get("target_video_path") or "").strip()
            r_status = str(r.get("status") or "").strip().lower()
            r_code = str(r.get("error_code") or "").strip().upper()
            r_msg = str(r.get("message") or "").strip()

            if r_status == "success":
                self._record_success(b, dp, direct_saved=bool(r.get("direct_saved", True)))
            else:
                if r.get("quota_exhausted") or r_code == "QUOTA_EXHAUSTED":
                    quota_exhausted = True
                    reset_at_ts = max(reset_at_ts, float(r.get("reset_at_ts") or 0.0))
                    if r_msg:
                        special_reason = r_msg
                elif r_code == "NOT_LOGGED_IN" or r.get("logged_in") is False:
                    not_logged_in = True
                    if r_msg:
                        special_reason = r_msg
                elif r.get("account_restricted") or r_code == "ACCOUNT_RESTRICTED":
                    account_restricted = True
                    if r_msg:
                        special_reason = r_msg
                elif r.get("moderation_blocked") or r_code == "MODERATION_BLOCKED":
                    moderation_blocked = True
                    if r_msg:
                        special_reason = r_msg
                if dp and dp not in b["done_paths"]:
                    b["fail_msgs"][dp] = r_msg or r_code or "Muse 生成失败"

        b["ok"] = len(b["done_paths"])
        b["fail"] = len([k for k in b["fail_msgs"] if k not in b["done_paths"]])

        # 刷新项目管理列表（直存落盘即刻变绿可播！）
        if b["ok"] > 0 and b.get("project_path"):
            self._after_project_change(b["project_path"], reload_list=True)

        # 1) 额度耗尽 / 未登录 / 账号受限 → 标记冷却/未登录，退回任务（不消耗重试次数），自动换号或故障转移
        if quota_exhausted or not_logged_in or account_restricted:
            kind = "NOT_LOGGED_IN" if not_logged_in else ("ACCOUNT_RESTRICTED" if account_restricted else "QUOTA_EXHAUSTED")
            self._handle_muse_account_unavailable(
                cid_s,
                kind=kind,
                reason=special_reason,
                reset_at_ts=reset_at_ts,
                failed_batch=b,
            )
            self._schedule_refresh()
            return

        # 2) 内容审核拦截 → 绝不冷却账号！仅跳过/留置该条分镜，同一健康浏览器立刻继续跑下一条
        if moderation_blocked and b["ok"] == 0:
            b["run_state"] = "审核拦截"
            b["_rolling_fails_accounted"] = True
            bm_model = self._get_bm_model()
            if bm_model and callable(getattr(bm_model, "record_muse_moderation_blocked", None)):
                bm_model.record_muse_moderation_blocked(self._build_muse_bm_record(cid_s), reason=special_reason or "内容审核拦截")
            self._log(f"⚠️ [Muse 审核拦截·不冷却账号] {b['short']} 触发内容审核（{special_reason or '审核拦截'}），跳过该分镜并立即继续下一条！")
            if getattr(self, "_flow_rolling_mode", False):
                pid_s = self._flow_rolling_cid_to_pid.get(cid_s, "")
                for seg_i in (b.get("seg_indices") or []):
                    self._record_rolling_segment_failure(
                        b.get("project_path") or "",
                        int(seg_i),
                        b.get("short") or "",
                        reason=f"Muse 审核拦截: {special_reason or '内容审核'}",
                        profile_id=pid_s,
                        immediate_quarantine=True,
                    )
                self._mark_muse_nav_grace(cid_s)
                QTimer.singleShot(2500, lambda target_cid=cid_s: self._try_continue_muse_rolling_client(target_cid))
            else:
                self._mark_muse_nav_grace(cid_s)
                entry = self.plan.get(cid_s)
                if entry:
                    QTimer.singleShot(2500, lambda e=entry: self._dispatch_next(e))
                else:
                    self._check_all_done()
            self._schedule_refresh()
            return

        # 3) 正常完成（或普通临时失败）
        b["run_state"] = "完成"
        self._log(
            f"🏁 [Muse] {b['short']} 完成：✅ 成功 {b['ok']}，❌ 失败 {b['fail']}"
            + (("：" + "、".join(f"{Path(k).name}({v})" for k, v in b["fail_msgs"].items() if k not in b["done_paths"])) if b["fail"] else "")
            + ("（插件被手动停止）" if msg.get("stopped") else "")
        )
        if msg.get("stopped"):
            self._schedule_refresh()
            if getattr(self, "_flow_rolling_mode", False) and getattr(self, "flow_wave_active", False):
                self._retire_flow_rolling_client(cid_s, reason="插件已手动停止", close_browser=False, allow_requeue=False)
            else:
                self._check_all_done()
            return

        if getattr(self, "_flow_rolling_mode", False) and getattr(self, "flow_wave_active", False):
            if b["fail"] > 0:
                self._record_rolling_failures_for_batches([b], default_reason="Muse 生成失败")
                self._mark_rolling_client_error(cid_s)
                pid_s = self._flow_rolling_cid_to_pid.get(cid_s, "")
                consec = int(self._flow_rolling_profile_consec_fails.get(pid_s, 0) or 0) if pid_s else 1
                if consec >= int(self._rolling_profile_max_consec_fails or 2):
                    self._log(f"⚠️ [Muse 单窗并发] {self._label(b)} 连续失败 {consec} 次，关闭该窗并换新分身重试")
                    self._retire_flow_rolling_client(cid_s, reason=f"Muse 连续失败 {consec} 次", close_browser=True, allow_requeue=False)
                    self._recheck_rolling_slots_soon()
                    self._schedule_refresh()
                    return
                self._recheck_rolling_slots_soon()
            # 正常跑完（或首次临时报错）：Muse 插件 800ms 后自动跳转 /thread/new，开启 18s 导航宽限期并 2.5s 后无缝续派下一条！
            self._mark_muse_nav_grace(cid_s)
            self._update_rolling_task_status_ui()
            self._schedule_refresh()
            QTimer.singleShot(2500, lambda target_cid=cid_s: self._try_continue_muse_rolling_client(target_cid))
            return

        # 手动模式：开启 18s /thread/new 跳转宽限期并在 2.5s 后派发本浏览器队列的下一条
        self._mark_muse_nav_grace(cid_s)
        self._schedule_refresh()
        entry = self.plan.get(cid_s)
        if entry:
            QTimer.singleShot(2500, lambda e=entry: self._dispatch_next(e))
        else:
            self._check_all_done()

    def _build_gemini_bm_record(self, cid: str | None) -> dict:
        cid_s = str(cid or "").strip()
        c = self._get_rolling_gemini_client(cid_s) if cid_s else None
        rec = dict(c) if isinstance(c, dict) else {"client_id": cid_s, "platform": "gemini"}
        entry = (self.plan or {}).get(cid_s) or {}
        pid = str(
            rec.get("profile_id")
            or rec.get("launch_profile_id")
            or (getattr(self, "_flow_rolling_cid_to_pid", None) or {}).get(cid_s)
            or ""
        ).strip()
        sched = getattr(self, "_flow_wave_scheduler", None)
        if not pid and sched is not None:
            try:
                c2p = getattr(sched, "_rolling_cid_to_pid", None) or getattr(sched, "_client_to_profile", None) or {}
                pid = str(c2p.get(cid_s) or "").strip()
            except Exception:
                pass
        if pid:
            rec["profile_id"] = pid
        if not rec.get("email") and entry.get("email"):
            rec["email"] = entry["email"]
        if not rec.get("instance_id") and entry.get("iid"):
            rec["instance_id"] = entry["iid"]
        return rec

    def _failover_manual_gemini_batches(self, exhausted_cid: str, reason: str = "Gemini 账号不可用"):
        cid_s = str(exhausted_cid or "").strip()
        if not cid_s:
            return
        healthy = [
            c for c in self._get_gemini_clients_from_server()
            if str(c.get("client_id") or "") != cid_s and self._is_gemini_client_available(c)[0]
        ]
        pending_batches = [
            b for b in self.batches
            if b.get("engine") == "gemini"
            and b.get("cid") == cid_s
            and b.get("run_state") in ("未开始", "额度耗尽(待换号)", "未登录跳过")
        ]
        if not pending_batches:
            self._check_all_done()
            return
        if not healthy:
            self._log(f"⚠️ {reason}：剩余 {len(pending_batches)} 条 Gemini 视频任务暂无其他可用在线 Gemini 浏览器接手，请打开新账号或使用「💎 单窗并发」自动换号。")
            self._check_all_done()
            return
        old_entry = self.plan.get(cid_s)
        touched_entries = []
        for idx, b in enumerate(pending_batches):
            tgt = healthy[idx % len(healthy)]
            tgt_cid = str(tgt.get("client_id") or "")
            if old_entry and b["id"] in old_entry.get("batch_ids", []):
                old_entry["batch_ids"].remove(b["id"])
            b["cid"] = tgt_cid
            b["email"] = self._email(tgt)
            b["iid"] = self._iid(tgt)
            b["who"] = self._who(tgt)
            b["run_state"] = "未开始"
            b["fail_msgs"] = {}
            tgt_entry = self.plan.setdefault(
                tgt_cid,
                {
                    "cid": tgt_cid,
                    "email": self._email(tgt),
                    "iid": self._iid(tgt),
                    "who": self._who(tgt),
                    "points": 0,
                    "low": False,
                    "engine": "gemini",
                    "batch_ids": [],
                },
            )
            if b["id"] not in tgt_entry["batch_ids"]:
                tgt_entry["batch_ids"].append(b["id"])
            if tgt_cid not in self.run_released_cids:
                self.run_released_cids.add(tgt_cid)
            if tgt_entry not in touched_entries:
                touched_entries.append(tgt_entry)
        self._log(f"🔄 [Gemini 自动故障转移] 已将 {len(pending_batches)} 条剩余任务从耗尽账号转移至 {len(touched_entries)} 个健康 Gemini 浏览器继续生成！")
        self._schedule_refresh()
        for e in touched_entries:
            QTimer.singleShot(800, lambda ent=e: self._dispatch_next(ent))

    def _handle_gemini_account_unavailable(
        self,
        cid: str | None,
        *,
        kind: str = "QUOTA_EXHAUSTED",
        reason: str = "",
        reset_at_ts: float = 0.0,
        failed_batch: dict | None = None,
    ):
        cid_s = str(cid or "").strip()
        if not cid_s:
            return
        self._clear_gemini_nav_grace(cid_s)
        self._clear_rolling_run_watchdog(cid_s)
        bm_model = self._get_bm_model()
        rec = self._build_gemini_bm_record(cid_s)
        lbl = self._label(self.plan.get(cid_s) or rec)
        if bm_model:
            try:
                if kind == "NOT_LOGGED_IN":
                    if callable(getattr(bm_model, "record_gemini_not_logged_in", None)):
                        bm_model.record_gemini_not_logged_in(rec, reason=reason or "Gemini 未登录")
                else:
                    if callable(getattr(bm_model, "mark_gemini_cooldown", None)):
                        cd_h = bm_model.get_default_gemini_cooldown_hours() if hasattr(bm_model, "get_default_gemini_cooldown_hours") else 24
                        bm_model.mark_gemini_cooldown(
                            rec,
                            hours=cd_h,
                            until_ts=float(reset_at_ts or 0.0),
                            reason=reason or ("Gemini 账号受限" if kind == "ACCOUNT_RESTRICTED" else "Gemini 视频额度耗尽"),
                        )
                bm_tab = self._get_bm_tab()
                if bm_tab:
                    if callable(getattr(bm_tab, "schedule_refresh", None)):
                        bm_tab.schedule_refresh()
                    elif callable(getattr(bm_tab, "refresh_table", None)):
                        bm_tab.refresh_table()
            except Exception as exc:
                logger.warning(f"更新 Gemini 账号状态失败: {exc}")

        if failed_batch is not None:
            failed_batch["_rolling_fails_accounted"] = True
            failed_batch["run_state"] = "未登录跳过" if kind == "NOT_LOGGED_IN" else "额度耗尽(待换号)"

        if kind == "NOT_LOGGED_IN":
            self._log(f"🔒 [Gemini] {lbl} 未登录（{reason or '请先登录 gemini.google.com'}），已退回本条任务不消耗重试次数")
        elif kind == "ACCOUNT_RESTRICTED":
            self._log(f"🚫 [Gemini] {lbl} 账号受限（{reason or '账号受限'}），已标记冷却并退回本条任务")
        else:
            self._log(f"❄️ [Gemini] {lbl} 额度已耗尽（{reason or '无可用额度'}），已标记冷却并退回本条任务准备换号！")

        if getattr(self, "_flow_rolling_mode", False) and getattr(self, "flow_wave_active", False):
            self._retire_flow_rolling_client(
                cid_s,
                reason=f"Gemini {'未登录' if kind == 'NOT_LOGGED_IN' else '额度耗尽(冷却)'}",
                close_browser=True,
                allow_requeue=False,
            )
            self._recheck_rolling_slots_soon()
        else:
            self._failover_manual_gemini_batches(cid_s, reason=reason or kind)

    def _try_continue_gemini_rolling_client(self, cid: str):
        if not self.flow_wave_active or not self._flow_rolling_mode or not self._is_rolling_gemini():
            return
        cid_s = str(cid or "").strip()
        if not cid_s or cid_s in self._flow_rolling_retired_cids or cid_s in self._flow_rolling_closing_cids:
            return
        entry = self.plan.get(cid_s)
        c = self._resolve_client(entry) if entry else self._get_rolling_gemini_client(cid_s)
        if not isinstance(c, dict):
            if self._is_gemini_in_nav_grace(cid_s):
                QTimer.singleShot(1200, lambda target_cid=cid_s: self._try_continue_gemini_rolling_client(target_cid))
                return
            self._retire_flow_rolling_client(cid_s, reason="Gemini 切新对话后连接断开", close_browser=True, allow_requeue=False)
            return

        real_cid = str(c.get("client_id") or cid_s)
        if real_cid != cid_s and cid_s in self._flow_rolling_cid_to_pid:
            self._flow_rolling_cid_to_pid[real_cid] = self._flow_rolling_cid_to_pid[cid_s]
        pid_s = self._flow_rolling_cid_to_pid.get(real_cid) or self._flow_rolling_cid_to_pid.get(cid_s, "")

        if self._is_gemini_profile_busy(real_cid, pid=pid_s, iid=str(c.get("instance_id") or "")):
            return
        cur_entry = self.plan.get(real_cid) or entry
        if cur_entry:
            mine = [b for b in self.batches if b["id"] in cur_entry["batch_ids"]]
            if any(b.get("run_state") in ("已发送", "生成中") for b in mine):
                return

        ok_g, reason_g = self._is_gemini_client_available(c)
        if not ok_g:
            self._log(f"❄️ [Gemini 单窗并发] {self._label(c)} 状态变更为不可用（{reason_g}），关闭并换下一号")
            self._retire_flow_rolling_client(real_cid, reason=f"Gemini {reason_g}", close_browser=True, allow_requeue=False)
            return

        gb, had_unclaimed = self._allocate_single_gemini_rolling_batch(c, profile_id=pid_s, append_to_entry=True)
        if not gb:
            if had_unclaimed:
                self._log(f"ℹ️ [Gemini 单窗并发] {self._label(c)} 暂无适合本号承接的分镜，回收窗口让其他账号接力")
            else:
                self._log(f"✅ [Gemini 单窗并发] {self._label(c)} 已将全部待生成视频任务跑完，回收该窗口")
            self._retire_flow_rolling_client(real_cid, reason="Gemini 任务已全部完成", close_browser=None, allow_requeue=False)
            return

        self._clear_gemini_nav_grace(cid_s)
        self._clear_gemini_nav_grace(real_cid)
        self._log(f"🔁 [Gemini 连刷] {self._label(c)} 已准备新对话，自动接续下一条：{gb['short']}")
        self.running = True
        self.run_released_cids.add(real_cid)
        self._update_rolling_task_status_ui()
        self._schedule_refresh()
        self._dispatch_next(self.plan[real_cid])
        self._recheck_rolling_slots_soon()

    def _handle_gemini_hosted_batch_finished(self, b: dict, msg: dict):
        """处理 Gemini 插件回传的 hosted_batch_finished：直存验收、审核拦截不冷却续跑、额度耗尽冷却换号。"""
        cid_s = str(b.get("cid") or msg.get("client_id") or "").strip()
        b.pop("gemini_live_msg", None)
        if getattr(self, "_flow_rolling_mode", False):
            self._clear_rolling_run_watchdog(cid_s)

        results = msg.get("results") or []
        quota_exhausted = bool(msg.get("quota_exhausted")) or str(msg.get("error_code") or "").upper() == "QUOTA_EXHAUSTED"
        not_logged_in = (str(msg.get("error_code") or "").upper() == "NOT_LOGGED_IN") or (msg.get("logged_in") is False)
        account_restricted = str(msg.get("error_code") or "").upper() == "ACCOUNT_RESTRICTED"
        moderation_blocked = False
        reset_at_ts = float(msg.get("reset_at_ts") or 0.0)
        special_reason = str(msg.get("message") or msg.get("login_reason") or "").strip()

        for r in results:
            if not isinstance(r, dict):
                continue
            dp = str(r.get("download_path") or r.get("target_video_path") or r.get("saved_path") or "").strip()
            if not dp and b.get("tasks"):
                dp = str((b["tasks"][0] or {}).get("download_path") or (b["tasks"][0] or {}).get("target_video_path") or "").strip()
            r_status = str(r.get("status") or "").strip().lower()
            r_code = str(r.get("error_code") or "").strip().upper()
            r_msg = str(r.get("message") or "").strip()

            if r_status == "success":
                self._record_success(b, dp, direct_saved=bool(r.get("direct_saved", True)))
            else:
                if r.get("quota_exhausted") or r_code == "QUOTA_EXHAUSTED":
                    quota_exhausted = True
                    reset_at_ts = max(reset_at_ts, float(r.get("reset_at_ts") or 0.0))
                    if r_msg:
                        special_reason = r_msg
                elif r_code == "NOT_LOGGED_IN" or r.get("logged_in") is False:
                    not_logged_in = True
                    if r_msg:
                        special_reason = r_msg
                elif r.get("account_restricted") or r_code == "ACCOUNT_RESTRICTED":
                    account_restricted = True
                    if r_msg:
                        special_reason = r_msg
                elif r.get("moderation_blocked") or r_code == "MODERATION_BLOCKED":
                    moderation_blocked = True
                    if r_msg:
                        special_reason = r_msg
                if dp and dp not in b["done_paths"]:
                    b["fail_msgs"][dp] = r_msg or r_code or "Gemini 生成失败"

        b["ok"] = len(b["done_paths"])
        b["fail"] = len([k for k in b["fail_msgs"] if k not in b["done_paths"]])

        if b["ok"] > 0 and b.get("project_path"):
            self._after_project_change(b["project_path"], reload_list=True)

        if quota_exhausted or not_logged_in or account_restricted:
            kind = "NOT_LOGGED_IN" if not_logged_in else ("ACCOUNT_RESTRICTED" if account_restricted else "QUOTA_EXHAUSTED")
            self._handle_gemini_account_unavailable(
                cid_s,
                kind=kind,
                reason=special_reason,
                reset_at_ts=reset_at_ts,
                failed_batch=b,
            )
            self._schedule_refresh()
            return

        if moderation_blocked and b["ok"] == 0:
            b["run_state"] = "审核拦截"
            b["_rolling_fails_accounted"] = True
            bm_model = self._get_bm_model()
            if bm_model and callable(getattr(bm_model, "record_gemini_moderation_blocked", None)):
                bm_model.record_gemini_moderation_blocked(self._build_gemini_bm_record(cid_s), reason=special_reason or "内容审核拦截")
            self._log(f"⚠️ [Gemini 审核拦截·不冷却账号] {b['short']} 触发内容审核（{special_reason or '审核拦截'}），跳过该分镜并立即继续下一条！")
            if getattr(self, "_flow_rolling_mode", False):
                pid_s = self._flow_rolling_cid_to_pid.get(cid_s, "")
                for seg_i in (b.get("seg_indices") or []):
                    self._record_rolling_segment_failure(
                        b.get("project_path") or "",
                        int(seg_i),
                        b.get("short") or "",
                        reason=f"Gemini 审核拦截: {special_reason or '内容审核'}",
                        profile_id=pid_s,
                        immediate_quarantine=True,
                    )
                self._mark_gemini_nav_grace(cid_s)
                QTimer.singleShot(2500, lambda target_cid=cid_s: self._try_continue_gemini_rolling_client(target_cid))
            else:
                self._mark_gemini_nav_grace(cid_s)
                entry = self.plan.get(cid_s)
                if entry:
                    QTimer.singleShot(2500, lambda e=entry: self._dispatch_next(e))
                else:
                    self._check_all_done()
            self._schedule_refresh()
            return

        b["run_state"] = "完成"
        self._log(
            f"🏁 [Gemini] {b['short']} 完成：✅ 成功 {b['ok']}，❌ 失败 {b['fail']}"
            + (("：" + "、".join(f"{Path(k).name}({v})" for k, v in b["fail_msgs"].items() if k not in b["done_paths"])) if b["fail"] else "")
            + ("（插件被手动停止）" if msg.get("stopped") else "")
        )
        if msg.get("stopped"):
            self._schedule_refresh()
            if getattr(self, "_flow_rolling_mode", False) and getattr(self, "flow_wave_active", False):
                self._retire_flow_rolling_client(cid_s, reason="插件已手动停止", close_browser=False, allow_requeue=False)
            else:
                self._check_all_done()
            return

        if getattr(self, "_flow_rolling_mode", False) and getattr(self, "flow_wave_active", False):
            if b["fail"] > 0:
                self._record_rolling_failures_for_batches([b], default_reason="Gemini 生成失败")
                self._mark_rolling_client_error(cid_s)
                pid_s = self._flow_rolling_cid_to_pid.get(cid_s, "")
                consec = int(self._flow_rolling_profile_consec_fails.get(pid_s, 0) or 0) if pid_s else 1
                if consec >= int(self._rolling_profile_max_consec_fails or 2):
                    self._log(f"⚠️ [Gemini 单窗并发] {self._label(b)} 连续失败 {consec} 次，关闭该窗并换新分身重试")
                    self._retire_flow_rolling_client(cid_s, reason=f"Gemini 连续失败 {consec} 次", close_browser=True, allow_requeue=False)
                    self._recheck_rolling_slots_soon()
                    self._schedule_refresh()
                    return
                self._recheck_rolling_slots_soon()
            self._mark_gemini_nav_grace(cid_s)
            self._update_rolling_task_status_ui()
            self._schedule_refresh()
            QTimer.singleShot(2500, lambda target_cid=cid_s: self._try_continue_gemini_rolling_client(target_cid))
            return

        self._mark_gemini_nav_grace(cid_s)
        self._schedule_refresh()
        entry = self.plan.get(cid_s)
        if entry:
            QTimer.singleShot(2500, lambda e=entry: self._dispatch_next(e))
        else:
            self._check_all_done()

    def _maybe_complete_rolling_flow_client(self, cid: str, *, reason: str = "单窗任务完成", force_close_browser: bool | None = None):
        if not self.flow_wave_active or not self._flow_rolling_mode:
            return
        cid_s = str(cid or "").strip()
        if (
            not cid_s
            or cid_s in self._flow_rolling_retired_cids
            or cid_s in self._flow_rolling_closing_cids
            or cid_s in self._flow_rolling_probes
            or cid_s in self._flow_rolling_post_points
        ):
            return
        if self._is_rolling_vids():
            entry = self.plan.get(cid_s)
            if not entry:
                return
            mine = [b for b in self.batches if b["id"] in entry["batch_ids"]]
            if any(b.get("run_state") in ("已发送", "生成中") or (b.get("run_state") == "未开始" and b.get("upload_state") == "成功") for b in mine):
                return
            self._clear_rolling_run_watchdog(cid_s)
            self._record_rolling_failures_for_batches(mine, default_reason="Vids 未完成")
            self._retire_flow_rolling_client(
                cid_s,
                reason="Vids 月度任务完成（本月已满，关闭窗口）",
                close_browser=force_close_browser,
                allow_requeue=False,
            )
            return
        if self._is_rolling_muse():
            entry = self.plan.get(cid_s)
            if not entry:
                return
            mine = [b for b in self.batches if b["id"] in entry["batch_ids"]]
            if any(b.get("run_state") in ("已发送", "生成中") or (b.get("run_state") == "未开始" and b.get("upload_state") == "成功") for b in mine):
                return
            self._try_continue_muse_rolling_client(cid_s)
            return
        if self._is_rolling_gemini():
            entry = self.plan.get(cid_s)
            if not entry:
                return
            mine = [b for b in self.batches if b["id"] in entry["batch_ids"]]
            if any(b.get("run_state") in ("已发送", "生成中") or (b.get("run_state") == "未开始" and b.get("upload_state") == "成功") for b in mine):
                return
            self._try_continue_gemini_rolling_client(cid_s)
            return
        if any(item.get("cid") == cid_s for item in self._rolling_upload_wait_queue):
            return
        if any(job.get("cid") == cid_s for job in self._rolling_upload_pending.values()):
            return
        entry = self.plan.get(cid_s)
        if not entry:
            return
        mine = [b for b in self.batches if b["id"] in entry["batch_ids"]]
        still_active = any(
            b.get("run_state") in ("已发送", "生成中")
            or (b.get("run_state") == "未开始" and b.get("upload_state") in ("上传中", "等待上传", "成功"))
            for b in mine
        )
        if still_active:
            return
        self._clear_rolling_run_watchdog(cid_s)
        self._record_rolling_failures_for_batches(mine)
        allow_rq = cid_s not in self._flow_rolling_client_had_error
        self._refresh_single_rolling_flow_points_then_retire(
            cid_s,
            reason=reason,
            close_browser=force_close_browser,
            allow_requeue=allow_rq,
        )

    def _should_requeue_rolling_client(self, cid_s: str, client_dict: dict | None, *, allow_requeue: bool) -> bool:
        """判断刚完单的浏览器是否应进入「高积分兜底池」：仅当用户允许 Pro 兜底、账号健康且剩余积分充足时排入兜底池（首轮普通号全部用完才启用）。"""
        if not allow_requeue or not self._current_allow_pro_fallback() or cid_s in self._flow_rolling_client_had_error:
            return False
        pid_s = self._flow_rolling_cid_to_pid.get(cid_s, "")
        if not pid_s:
            return False
        if int(self._flow_rolling_profile_consec_fails.get(pid_s, 0) or 0) >= int(self._rolling_profile_max_consec_fails or 2):
            return False
        if not isinstance(client_dict, dict) or not client_dict.get("points_known"):
            return False
        pts = int(client_dict.get("remaining_points") or 0)
        if pts <= 0:
            return False
        st = self._rolling_task_stats()
        unfinished_cnt = max(0, st["total"] - st["done"] - st["quarantined"])
        if unfinished_cnt <= 0:
            return False
        # 计算当前未完成任务（未认领 + 进行中）所需的最小单条积分
        min_pts_candidates = []
        done_or_q = self._flow_rolling_done_segs | self._flow_rolling_quarantined_segs
        for k, meta in self._flow_rolling_target_segs.items():
            if k not in done_or_q:
                p = int(meta.get("pts") or 0)
                if p > 0:
                    min_pts_candidates.append(p)
        min_needed = min(min_pts_candidates) if min_pts_candidates else 9
        return pts >= min_needed

    def _refresh_single_rolling_flow_points_then_retire(
        self,
        cid: str,
        *,
        reason: str = "单窗任务完成",
        close_browser: bool | None = None,
        allow_requeue: bool = True,
        timeout_sec: float = 8.0,
    ):
        import time as _t
        cid_s = str(cid or "").strip()
        if not cid_s or cid_s in self._flow_rolling_retired_cids or cid_s in self._flow_rolling_closing_cids:
            return
        self._flow_rolling_closing_cids.add(cid_s)
        c = self._get_rolling_flow_client(cid_s)
        if not isinstance(c, dict):
            self._record_wave_flow_points_now([cid_s])
            self._flow_rolling_closing_cids.discard(cid_s)
            self._retire_flow_rolling_client(cid_s, reason=reason, close_browser=close_browser, allow_requeue=False)
            return
        baseline_ts = float(c.get("points_updated_at") or 0.0)
        entry = (self.plan or {}).get(cid_s) or {}
        pre_pts = entry.get("points")
        sent = False
        if self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
            try:
                sent = bool(self.plugin_server.send_rpc_action(
                    cid_s,
                    "get_points",
                    {"force": True, "expect_change_from": pre_pts, "settle_wait_ms": 1000},
                ))
            except Exception:
                sent = False
        if not sent:
            self._record_wave_flow_points_now([cid_s])
            requeue = self._should_requeue_rolling_client(cid_s, c, allow_requeue=allow_requeue)
            self._flow_rolling_closing_cids.discard(cid_s)
            self._retire_flow_rolling_client(cid_s, reason=reason, close_browser=close_browser, allow_requeue=requeue)
            return
        lbl = self._label(entry) if entry else self._label(c)
        self._log(f"🔄 [关窗前刷新积分] {lbl}（{reason}），正在强制向 Flow 读取最新剩余积分并写入浏览器管理...")
        self._flow_rolling_post_points[cid_s] = {
            "baseline_ts": baseline_ts,
            "deadline": _t.monotonic() + max(2.0, float(timeout_sec or 8.0)),
            "reason": reason,
            "close_browser": close_browser,
            "allow_requeue": bool(allow_requeue),
        }
        if not self._flow_rolling_post_points_timer.isActive():
            self._flow_rolling_post_points_timer.start()

    def _poll_flow_rolling_post_points(self):
        import time as _t
        if not self.flow_wave_active or not self._flow_rolling_mode or not self._flow_rolling_post_points:
            self._flow_rolling_post_points_timer.stop()
            return
        now_mono = _t.monotonic()
        done_items = []
        for cid_s, ctx in list(self._flow_rolling_post_points.items()):
            c = self._get_rolling_flow_client(cid_s)
            if c is None or float(c.get("points_updated_at") or 0.0) > float(ctx.get("baseline_ts") or 0.0) or now_mono >= float(ctx.get("deadline") or 0.0):
                done_items.append((cid_s, ctx, c))
        for cid_s, ctx, c in done_items:
            self._flow_rolling_post_points.pop(cid_s, None)
            self._record_wave_flow_points_now([cid_s])
            requeue = self._should_requeue_rolling_client(
                cid_s,
                c,
                allow_requeue=bool(ctx.get("allow_requeue", True)),
            )
            self._flow_rolling_closing_cids.discard(cid_s)
            self._retire_flow_rolling_client(
                cid_s,
                reason=str(ctx.get("reason") or "单窗任务完成"),
                close_browser=ctx.get("close_browser"),
                allow_requeue=requeue,
            )
        if not self._flow_rolling_post_points:
            self._flow_rolling_post_points_timer.stop()

    def _retire_flow_rolling_client(
        self,
        cid: str,
        *,
        reason: str = "单窗任务完成",
        close_browser: bool | None = None,
        allow_requeue: bool = False,
    ):
        """单窗动态并发核心回收口：单独关闭该 1 个 Flow 浏览器并立即补开下一个分身；健康高积分号自动排回池尾复用。"""
        cid_s = str(cid or "").strip()
        if not cid_s or cid_s in self._flow_rolling_retired_cids:
            return
        self._flow_rolling_retired_cids.add(cid_s)
        self._flow_rolling_closing_cids.discard(cid_s)
        self._flow_rolling_probes.pop(cid_s, None)
        self._flow_rolling_post_points.pop(cid_s, None)
        self._clear_rolling_run_watchdog(cid_s)
        if not self._flow_rolling_probes and self._flow_rolling_probe_timer.isActive():
            self._flow_rolling_probe_timer.stop()
        if not self._flow_rolling_post_points and self._flow_rolling_post_points_timer.isActive():
            self._flow_rolling_post_points_timer.stop()
        self._flow_wave_ready_cids.discard(cid_s)
        self._rolling_upload_wait_queue = [x for x in self._rolling_upload_wait_queue if x.get("cid") != cid_s]
        for req_k in [k for k, j in list(self._rolling_upload_pending.items()) if j.get("cid") == cid_s]:
            self._rolling_upload_pending.pop(req_k, None)
        sched = getattr(self, "_flow_wave_scheduler", None)
        if sched and callable(getattr(sched, "complete_single_client", None)):
            try:
                sched.complete_single_client(
                    cid_s,
                    reason=reason,
                    close_browser=close_browser,
                    requeue_profile=bool(allow_requeue),
                    max_requeues=0 if allow_requeue else None,
                    requeue_to_reserve=bool(allow_requeue),
                )
            except TypeError:
                sched.complete_single_client(
                    cid_s,
                    reason=reason,
                    close_browser=close_browser,
                    requeue_profile=bool(allow_requeue),
                )
        self._update_rolling_task_status_ui()
        self._schedule_refresh()

    def _on_flow_rolling_client_disconnected(self, client_id: str):
        cid_s = str(client_id or "").strip()
        if not cid_s or cid_s in self._flow_rolling_retired_cids:
            return
        sched = getattr(self, "_flow_wave_scheduler", None)
        sched_cids = getattr(sched, "_rolling_cid_to_pid", None) if sched is not None else None
        is_mine = (
            cid_s in (self.plan or {})
            or cid_s in (self._flow_wave_ready_cids or set())
            or cid_s in (self._flow_rolling_cid_to_pid or {})
            or cid_s in (self._flow_rolling_probes or {})
            or cid_s in (self._flow_rolling_post_points or {})
            or (isinstance(sched_cids, dict) and cid_s in sched_cids)
            or any(b.get("cid") == cid_s for b in (self.batches or []))
        )
        if not is_mine:
            # 忽略其他并发模块（故事视频 / 全自动生图等）的浏览器断线信号，绝不跨模块误判或误回收
            return
        if self._is_muse_in_nav_grace(cid_s):
            self._log(f"🔄 [Muse 单窗并发] 浏览器正在自动跳转 /thread/new 空白旁聊，等待短瞬重连（{cid_s}）...")
            return
        if self._is_gemini_in_nav_grace(cid_s):
            self._log(f"🔄 [Gemini 单窗并发] 浏览器正在自动切换新对话，等待短瞬重连（{cid_s}）...")
            return
        self._clear_rolling_run_watchdog(cid_s)
        if cid_s in self._flow_rolling_probes:
            self._flow_rolling_probes.pop(cid_s, None)
            if not self._flow_rolling_probes:
                self._flow_rolling_probe_timer.stop()
            self._mark_rolling_client_error(cid_s)
            self._retire_flow_rolling_client(cid_s, reason="探测期间连接断开", close_browser=True, allow_requeue=False)
            return
        if cid_s in self._flow_rolling_post_points:
            ctx = self._flow_rolling_post_points.pop(cid_s, None) or {}
            if not self._flow_rolling_post_points:
                self._flow_rolling_post_points_timer.stop()
            # 即使关窗前刷积分期间连接断开，也立刻落盘已同步到的最新积分
            self._record_wave_flow_points_now([cid_s])
            self._retire_flow_rolling_client(
                cid_s,
                reason=str(ctx.get("reason") or "单窗任务完成"),
                close_browser=ctx.get("close_browser"),
                allow_requeue=False,
            )
            return
        self._mark_rolling_client_error(cid_s)
        affected = []
        for b in self.batches:
            if b.get("cid") == cid_s and b.get("run_state") in ("未开始", "已发送", "生成中"):
                b["run_state"] = "连接断开"
                affected.append(b)
                self._log(f"⚠️ [单窗并发] {self._label(b)} 断开连接，{b['short']} 已释放，立即单独关闭并补开新浏览器接续")
        if affected:
            self._record_rolling_failures_for_batches(affected, default_reason="浏览器连接断开")
        self._retire_flow_rolling_client(cid_s, reason="浏览器连接断开", close_browser=True, allow_requeue=False)
        self._pump_rolling_uploads()

    def _on_flow_wave_all_finished(self, _ok: bool, _summary: str):
        was_rolling = bool(self._flow_rolling_mode)
        was_muse_rolling = was_rolling and self._is_rolling_muse()
        was_gemini_rolling = was_rolling and self._is_rolling_gemini()
        was_vids_rolling = was_rolling and self._is_rolling_vids()
        final_stats = self._rolling_task_stats() if was_rolling else None
        quarantined_report = []
        if was_rolling and self._flow_rolling_quarantined_segs:
            for k in sorted(self._flow_rolling_quarantined_segs):
                meta = self._flow_rolling_target_segs.get(k) or {}
                lbl = str(meta.get("project_label") or Path(meta.get("project_path") or "").name or "项目")
                reason = self._flow_rolling_seg_fail_reasons.get(k) or "重试后仍失败"
                quarantined_report.append(f"{lbl} #{k[1] + 1}（{reason}）")

        self._flow_wave_points_wait_timer.stop()
        self._flow_wave_points_wait_state = None
        self._post_wave_points_timer.stop()
        self._post_wave_points_state = None
        self._clear_flow_rolling_state()
        self._flow_rolling_mode = False
        self.flow_wave_active = False
        self._flow_wave_ready_cids = set()
        if was_rolling:
            self.running = False
            st = final_stats or {"total": 0, "done": 0, "quarantined": 0, "unclaimed": 0, "in_flight": 0}
            rem_left = max(0, st["total"] - st["done"] - st["quarantined"])
            if (
                not was_vids_rolling
                and not was_muse_rolling
                and not was_gemini_rolling
                and self._is_dual_flow_vids_engine()
                and not getattr(self, "_dual_stop_requested", False)
                and rem_left > 0
                and self._dual_pending_vids_cfg
            ):
                pending_cfg = dict(self._dual_pending_vids_cfg)
                self._dual_pending_vids_cfg = None
                self._log(
                    f"🌊→🎥 [双引擎] Flow 阶段已结束（完成 {st['done']}/{st['total']}），尚余 {rem_left} 条未完成分镜 → 自动切入 Vids 阶段接力执行！"
                )
                if self._start_vids_rolling_phase(pending_cfg, from_dual=True):
                    return
                self._dual_phase = "flow"
                self._apply_hosted_engine_ui()

            self._dual_pending_vids_cfg = None
            self._dual_phase = "flow"
            self._apply_hosted_engine_ui()
            tail_parts = []
            if st["quarantined"] > 0:
                if was_muse_rolling or was_gemini_rolling:
                    tail_parts.append(f"🛑 审核拦截/重试后留置 {st['quarantined']} 条")
                else:
                    tail_parts.append(f"🛑 重试 1 次后仍失败留置 {st['quarantined']} 条")
            if rem_left > 0:
                if was_muse_rolling:
                    tail_parts.append(f"⚠️ 另有 {rem_left} 条因可用 Muse 账号均已冷却/耗尽未执行")
                elif was_gemini_rolling:
                    tail_parts.append(f"⚠️ 另有 {rem_left} 条因可用 Gemini 账号均已冷却/耗尽未执行")
                elif was_vids_rolling:
                    tail_parts.append(f"⚠️ 另有 {rem_left} 条因本月可用 Vids 账号均已用满未执行")
                else:
                    tail_parts.append(f"⚠️ 另有 {rem_left} 条因可用浏览器或积分耗尽未执行")
            if tail_parts:
                tail_txt = "，" + "，".join(tail_parts)
            elif was_muse_rolling or was_gemini_rolling:
                tail_txt = "（全部视频已直存项目目录，免归位！）"
            else:
                tail_txt = "（全部任务 100% 完成！）"
            eng_name = "Muse 口播" if was_muse_rolling else ("Gemini 创作视频" if was_gemini_rolling else ("Google Vids" if was_vids_rolling else "Flow"))
            summary_line = f"🎉 {eng_name} 单窗动态并发全部结束（总计 {st['total']} 条分镜）：✅ 完成 {st['done']} 条{tail_txt}"
            self._log(summary_line)
            if quarantined_report:
                self._log("   📋 最终留置清单（重试 1 次后仍失败，可核查图片/提示词后单独补跑）：\n      - " + "\n      - ".join(quarantined_report))
            if hasattr(self, "lbl_flow_wave_status"):
                self.lbl_flow_wave_status.setText(
                    f"🎉 结束：总{st['total']} · ✅完{st['done']} · 🛑留置{st['quarantined']}"
                    + (f" · ⚠️余{rem_left}" if rem_left else "")
                )
            self._schedule_refresh()
        else:
            self._dual_pending_vids_cfg = None
            self._dual_phase = "flow"
            self._apply_hosted_engine_ui()
        if hasattr(self, "btn_flow_wave"):
            self.btn_flow_wave.setEnabled(True)

    def stop_flow_wave(self):
        self._dual_stop_requested = True
        self._dual_pending_vids_cfg = None
        self._dual_phase = "flow"
        self._flow_wave_points_wait_timer.stop()
        self._flow_wave_points_wait_state = None
        self._post_wave_points_timer.stop()
        self._post_wave_points_state = None
        self._clear_flow_rolling_state()
        self._flow_rolling_mode = False
        self.flow_wave_active = False
        self._flow_wave_ready_cids = set()
        if self._flow_wave_scheduler:
            self._flow_wave_scheduler.stop()
        self._apply_hosted_engine_ui()
        if hasattr(self, "btn_flow_wave"):
            self.btn_flow_wave.setEnabled(True)

    def cleanup(self):
        self.stop_flow_wave()
