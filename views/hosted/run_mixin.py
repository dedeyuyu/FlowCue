# -*- coding: utf-8 -*-
"""步骤 3：同步最新预设、分批发送任务并监控生成结果。

由 HostedModeWidget 通过多重继承组合使用，方法内的 self 即 HostedModeWidget 实例。"""
from views.hosted.common import *  # noqa: F401,F403
from views.hosted.common import logger  # noqa: F401


class RunMixin:
    # ──────────────────────────────── 步骤 3：发送任务并监控
    def _sync_latest_project_presets(self, batches):
        """
        在步骤 3 发送任务前，实时从各项目的最新配置（统一提示词模板、统一运镜预设、
        片段专属模板/运镜/生成模式、修改后的分句文案）重新计算并同步每个任务的 prompt 与参数，
        同时完全保留步骤 2 已上传成功的图片状态。
        """
        import re
        from models.project_model import ProjectModel
        from services.text_processor import TextProcessor

        cm = getattr(self.mw, "config_manager", None)
        if cm:
            cm.load()
        tm = getattr(self.mw, "template_manager", None)
        workspaces = self.mw.get_all_workspaces() if hasattr(self.mw, "get_all_workspaces") else []
        for ws in workspaces:
            d = getattr(ws, "detail_widget", None)
            if d and getattr(d, "project_model", None):
                try:
                    d.project_model.save()
                except Exception:
                    pass
        if not workspaces:
            detail = getattr(self.mw, "detail_widget", None)
            if detail and getattr(detail, "project_model", None):
                try:
                    detail.project_model.save()
                except Exception:
                    pass

        from models.config_manager import ConfigManager
        default_aspect = getattr(cm, "default_aspect_ratio", "9:16") if cm else "9:16"
        default_model = getattr(cm, "default_video_model", ConfigManager.DEFAULT_VIDEO_MODEL) if cm else ConfigManager.DEFAULT_VIDEO_MODEL
        default_mode = getattr(cm, "default_generation_mode", "VIDEO_FRAMES") if cm else "VIDEO_FRAMES"
        task_interval = getattr(cm, "task_interval", 5) if cm else 5
        use_fixed_wait = bool(getattr(cm, "use_fixed_wait_interval", False)) if cm else False
        fixed_wait_interval = max(1, min(600, int(getattr(cm, "fixed_wait_interval", 20) or 20))) if cm else 20

        proj_cache = {}
        updated_prompts_count = 0

        for b in batches:
            if b.get("_external_batch"):
                # 外部模块（如「合拍人物生成」）已自行锁定每条任务的模型/分辨率/时长/提示词与下载路径，绝不覆写
                new_images = []
                seen_imgs = set()
                for t in b.get("tasks") or []:
                    for key in ("local_image_path", "end_local_image_path"):
                        ip = (t.get(key) or "").strip()
                        if ip and ip not in seen_imgs:
                            seen_imgs.add(ip)
                            new_images.append(ip)
                b["images"] = new_images
                b["points"] = sum(self._points_of(t) for t in (b.get("tasks") or []))
                continue
            proj_path_str = b.get("project_path", "")
            proj_model = None
            if proj_path_str:
                if proj_path_str not in proj_cache:
                    try:
                        p_obj = Path(proj_path_str)
                        if p_obj.exists():
                            proj_cache[proj_path_str] = ProjectModel(p_obj)
                        else:
                            proj_cache[proj_path_str] = None
                    except Exception:
                        proj_cache[proj_path_str] = None
                proj_model = proj_cache.get(proj_path_str)

            enable_end = False
            downloads_dir = Path(proj_path_str) / "downloads" if proj_path_str else None
            if proj_model is not None:
                if proj_model.enable_end_frame is not None:
                    enable_end = bool(proj_model.enable_end_frame)
                else:
                    enable_end = bool(getattr(cm, "enable_end_frame", False)) if cm else False

            for t in b.get("tasks") or []:
                t["aspect_ratio"] = default_aspect
                t["model"] = default_model
                t["interval"] = task_interval
                t["use_fixed_wait"] = use_fixed_wait
                t["fixed_wait_interval"] = fixed_wait_interval
                t["single_prompt"] = True

                # 严格使用任务自身所属项目路径（防御性隔离，严禁跨项目串图/串词/串路径）
                task_pp_str = str(t.get("_project_path") or proj_path_str or "")
                t_proj_model = proj_model
                t_downloads_dir = downloads_dir
                if task_pp_str and task_pp_str != proj_path_str:
                    if task_pp_str not in proj_cache:
                        try:
                            tp_obj = Path(task_pp_str)
                            proj_cache[task_pp_str] = ProjectModel(tp_obj) if tp_obj.exists() else None
                        except Exception:
                            proj_cache[task_pp_str] = None
                    t_proj_model = proj_cache.get(task_pp_str)
                    t_downloads_dir = Path(task_pp_str) / "downloads"
                t_enable_end = enable_end
                if t_proj_model is not None and t_proj_model is not proj_model:
                    if t_proj_model.enable_end_frame is not None:
                        t_enable_end = bool(t_proj_model.enable_end_frame)
                    else:
                        t_enable_end = bool(getattr(cm, "enable_end_frame", False)) if cm else False

                seg_idx = int(t["_seg_idx"]) if t.get("_seg_idx") is not None else (int(t.get("segment_index", 1)) - 1)
                if t_proj_model and 0 <= seg_idx < len(t_proj_model.spanish_segments):
                    seg = t_proj_model.spanish_segments[seg_idx]
                    raw_text = seg.get("text", "")
                    text = TextProcessor.remove_punctuation(raw_text)

                    # 解析最新模板（优先片段专属模板，否则使用项目统一模板）
                    tpl_id = seg.get("template_id", "") or getattr(t_proj_model, "selected_template_id", "")
                    tpl = tm.get_template(tpl_id) if (tm and tpl_id) else None

                    # 解析最新运镜（优先片段专属运镜，否则使用项目统一运镜）
                    motion_id = seg.get("motion_id", "") or getattr(t_proj_model, "selected_motion_id", "")
                    motion = tm.get_motion(motion_id) if (tm and motion_id) else None

                    template_content = tpl["content"] if tpl else "{spanish_text}"
                    motion_content = motion["content"] if motion else ""
                    from services.batch_planner import compose_segment_final_prompt
                    new_prompt = compose_segment_final_prompt(seg, template_content, motion_content, text)

                    if new_prompt and t.get("prompt") != new_prompt:
                        t["prompt"] = new_prompt
                        updated_prompts_count += 1

                    # 同步片段专属/项目/全局分辨率
                    eff_res = ConfigManager.resolve_segment_resolution(
                        seg, seg_idx, project_model=t_proj_model, config_manager=cm
                    )
                    t["resolution"] = ConfigManager.to_flow_resolution_code(eff_res)
                    t["_resolution_label"] = eff_res

                    # 同步片段专属生成模式、项目语音模式或全局默认生成模式
                    proj_voice = str(getattr(t_proj_model, "selected_voice", "") or "").strip()
                    proj_voice_style = str(getattr(t_proj_model, "selected_voice_style", "") or "").strip()
                    if proj_voice:
                        t["voice_name"] = proj_voice
                        if proj_voice_style:
                            t["voice_style"] = proj_voice_style
                        else:
                            t.pop("voice_style", None)
                    else:
                        t.pop("voice_name", None)
                        t.pop("voice_style", None)

                    if seg.get("mode_overridden") and seg.get("mode") in ("VIDEO_FRAMES", "VIDEO_REFERENCES"):
                        t["mode"] = seg.get("mode")
                        t["_mode_overridden"] = True
                    elif proj_voice:
                        t["mode"] = "VIDEO_REFERENCES"
                        t["_mode_overridden"] = False
                    else:
                        t["mode"] = default_mode
                        t["_mode_overridden"] = False

                    # 同步首帧图片素材
                    seg_img_name = (seg.get("image_name") or "").strip()
                    if seg_img_name and t_downloads_dir is not None:
                        cand_start = t_downloads_dir / seg_img_name
                        if cand_start.is_file():
                            new_start_path = str(cand_start.resolve())
                            if t.get("local_image_path") != new_start_path:
                                t.pop("image_data_url", None)
                                t.pop("imageDataUrl", None)
                            t["image_name"] = seg_img_name
                            t["local_image_path"] = new_start_path

                    # 同步尾帧图片素材（开启首尾帧且已选尾帧时强制使用 VIDEO_FRAMES）
                    seg_end_name = (seg.get("end_image_name") or "").strip() if t_enable_end else ""
                    cand_end = (t_downloads_dir / seg_end_name) if (seg_end_name and t_downloads_dir is not None) else None
                    if cand_end is not None and cand_end.is_file():
                        new_end_path = str(cand_end.resolve())
                        if t.get("end_local_image_path") != new_end_path:
                            t.pop("end_image_data_url", None)
                            t.pop("endImageDataUrl", None)
                        t["end_image_name"] = seg_end_name
                        t["end_local_image_path"] = new_end_path
                        t["mode"] = "VIDEO_FRAMES"
                    else:
                        t.pop("end_image_name", None)
                        t.pop("end_local_image_path", None)
                        t.pop("end_image_data_url", None)
                        t.pop("endImageDataUrl", None)

                    # 同步素材模式多参考图（VIDEO_REFERENCES 时保留完整有序数组；VIDEO_FRAMES 时移除）
                    if t.get("mode") == "VIDEO_REFERENCES" and t_downloads_dir is not None:
                        from services.batch_planner import list_project_images, resolve_reference_images
                        ref_names, ref_objs = resolve_reference_images(
                            seg, list_project_images(Path(task_pp_str)), t_downloads_dir
                        )
                        if ref_objs:
                            t["reference_images"] = ref_objs
                            t["image_name"] = ref_names[0]
                            t["local_image_path"] = ref_objs[0]["local_image_path"]
                        else:
                            t.pop("reference_images", None)
                    else:
                        t.pop("reference_images", None)

                    if cm:
                        is_edge = (seg_idx == 0 or seg_idx == len(t_proj_model.spanish_segments) - 1)
                        t["duration"] = cm.get_duration_for_length(len(text), is_edge=is_edge)
                    elif seg.get("duration"):
                        t["duration"] = seg.get("duration")
                else:
                    if not t.get("resolution"):
                        eff_res = ConfigManager.resolve_segment_resolution(
                            {}, max(0, seg_idx), project_model=None, config_manager=cm
                        )
                        t["resolution"] = ConfigManager.to_flow_resolution_code(eff_res)
                        t["_resolution_label"] = eff_res
                    if t.get("end_image_name") or t.get("end_local_image_path"):
                        t["mode"] = "VIDEO_FRAMES"
                    elif not t.get("_mode_overridden"):
                        t["mode"] = default_mode

            # 重新汇总本批次需要上传的全部首帧 + 尾帧 + 多参考图路径
            new_images = []
            seen_imgs = set()
            for t in b.get("tasks") or []:
                for key in ("local_image_path", "end_local_image_path"):
                    ip = (t.get(key) or "").strip()
                    if ip and ip not in seen_imgs:
                        seen_imgs.add(ip)
                        new_images.append(ip)
                for rf in (t.get("reference_images") or []):
                    rp = (rf.get("local_image_path") or rf.get("path") or "").strip() if isinstance(rf, dict) else str(rf or "").strip()
                    if rp and rp not in seen_imgs:
                        seen_imgs.add(rp)
                        new_images.append(rp)
            prev_images = set(b.get("images") or [])
            if b.get("engine") == "muse":
                for t in b.get("tasks") or []:
                    dl_p = str(t.get("download_path") or t.get("target_video_path") or "").strip()
                    if dl_p:
                        t["target_video_path"] = dl_p
                        t["download_path"] = dl_p
                    t["is_talking_head"] = True
                    t["platform"] = "muse"
                b["images"] = new_images
                b["upload_state"] = "成功"
                b["points"] = 0
            elif b.get("engine") == "gemini":
                for t in b.get("tasks") or []:
                    dl_p = str(t.get("download_path") or t.get("target_video_path") or "").strip()
                    if dl_p:
                        t["target_video_path"] = dl_p
                        t["download_path"] = dl_p
                    t["is_talking_head"] = True
                    t["platform"] = "gemini"
                    t["video_format"] = "video"
                    t["aspect_ratio"] = default_aspect
                b["images"] = new_images
                b["upload_state"] = "成功"
                b["points"] = 0
            elif b.get("engine") == "vids":
                for t in b.get("tasks") or []:
                    t["platform"] = "vids"
                b["images"] = new_images
                b["upload_state"] = "成功"
                b["points"] = 0
            else:
                if any(ip not in prev_images for ip in new_images) and b.get("upload_state") == "成功":
                    b["upload_state"] = "未上传"
                b["images"] = new_images
                b["points"] = sum(self._points_of(t) for t in (b.get("tasks") or []))

        if updated_prompts_count > 0:
            self._log(f"🔄 已自动同步「项目管理」中最新修改的预设提示词（共更新 {updated_prompts_count} 条任务）")
        return updated_prompts_count

    def _confirm_step3_dialog(self, ready, active_entries, g_size, wait_sec, *, dialog_title=None, extra_info_rows=None):
        """弹出步骤 3 启动前确认框：展示尺寸（16:9 爆红提醒）、模型、模式、账号数、总消耗积分及分批策略。"""
        from PyQt6.QtWidgets import QDialog, QFrame
        from models.config_manager import ConfigManager

        cm = getattr(self.mw, "config_manager", None)
        if cm:
            cm.load()

        from models.config_manager import ConfigManager
        default_aspect = getattr(cm, "default_aspect_ratio", "9:16") if cm else "9:16"
        default_model = getattr(cm, "default_video_model", ConfigManager.DEFAULT_VIDEO_MODEL) if cm else ConfigManager.DEFAULT_VIDEO_MODEL
        default_mode = getattr(cm, "default_generation_mode", "VIDEO_FRAMES") if cm else "VIDEO_FRAMES"
        task_interval = getattr(cm, "task_interval", 5) if cm else 5
        use_fixed_wait = bool(getattr(cm, "use_fixed_wait_interval", False)) if cm else False
        fixed_wait_interval = max(1, min(600, int(getattr(cm, "fixed_wait_interval", 20) or 20))) if cm else 20

        # 实时同步各项目最新预设提示词、生成模式及全局规则到即将发送的批次任务中
        self._sync_latest_project_presets(ready)

        modes_used = set()
        for b in ready:
            for t in b.get("tasks") or []:
                modes_used.add(t.get("mode", default_mode))

        aspect_map = dict(getattr(ConfigManager, "SUPPORTED_ASPECT_RATIOS", [("9:16", "9:16 (竖屏)"), ("16:9", "16:9 (横屏)")]))
        model_map = dict(getattr(ConfigManager, "SUPPORTED_VIDEO_MODELS", []))
        mode_map = dict(getattr(ConfigManager, "SUPPORTED_GENERATION_MODES", []))

        aspect_label = aspect_map.get(default_aspect, default_aspect)
        model_label = model_map.get(default_model, default_model)
        if len(modes_used) > 1:
            mode_label = " + ".join(mode_map.get(m, m) for m in sorted(modes_used))
        else:
            single_mode = next(iter(modes_used), default_mode)
            mode_label = mode_map.get(single_mode, single_mode)

        is_16_9 = (default_aspect == "16:9")
        account_count = len(active_entries)
        batch_count = len(ready)
        task_count = sum(len(b.get("tasks") or []) for b in ready)
        total_points = sum(b.get("points", 0) for b in ready)
        num_groups = (account_count + g_size - 1) // g_size if account_count > 0 else 1

        dlg = QDialog(self)
        dlg.setWindowTitle(dialog_title or "🚀 确认执行 步骤3：发送任务并开始生成")
        dlg.setMinimumWidth(520)
        dlg.setStyleSheet("""
            QDialog {
                background-color: #FAF6F0;
                color: #3E2723;
                font-family: "Microsoft YaHei", "Segoe UI", sans-serif;
            }
            QLabel {
                font-size: 13px;
                color: #3E2723;
            }
        """)

        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)

        title_lbl = QLabel("请核对本次全局托管生成的参数配置与消耗信息：")
        title_lbl.setStyleSheet("font-size: 14px; font-weight: bold; color: #5D4037;")
        layout.addWidget(title_lbl)

        # 如果尺寸是 16:9，顶部显示爆红警告横幅（仅提醒，不阻止运行）
        if is_16_9:
            warn_box = QLabel(
                "🚨 【爆红提醒】当前画幅尺寸为 16:9（横屏）！\n"
                "请仔细确认本次任务是否确实需要生成 16:9 横屏视频！\n"
                "（若确认需要 16:9 可直接点击下方「确认开始」；如需改为 9:16 请点击「取消」前往系统规则设置修改）"
            )
            warn_box.setWordWrap(True)
            warn_box.setStyleSheet("""
                QLabel {
                    background-color: #FEE2E2;
                    color: #DC2626;
                    border: 2px solid #DC2626;
                    border-radius: 6px;
                    padding: 10px 12px;
                    font-size: 13px;
                    font-weight: bold;
                }
            """)
            layout.addWidget(warn_box)

        # 参数详情卡片
        card = QFrame(dlg)
        card.setStyleSheet("""
            QFrame {
                background-color: #FFFFFF;
                border: 1px solid #D7CCC8;
                border-radius: 6px;
            }
        """)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        card_layout.setSpacing(8)

        def add_info_row(label_text, value_text, highlight_red=False, highlight_color=None):
            row = QHBoxLayout()
            k_lbl = QLabel(label_text)
            k_lbl.setFixedWidth(135)
            k_lbl.setStyleSheet("font-weight: bold; color: #5D4037; border: none;")
            v_lbl = QLabel(value_text)
            v_lbl.setWordWrap(True)
            if highlight_red:
                v_lbl.setStyleSheet(
                    "background-color: #FEE2E2; color: #DC2626; font-weight: 900; "
                    "font-size: 15px; padding: 4px 8px; border: 1.5px solid #DC2626; border-radius: 4px;"
                )
            elif highlight_color:
                v_lbl.setStyleSheet(f"color: {highlight_color}; font-weight: bold; font-size: 14px; border: none;")
            else:
                v_lbl.setStyleSheet("color: #1E293B; font-weight: bold; font-size: 13px; border: none;")
            row.addWidget(k_lbl)
            row.addWidget(v_lbl, stretch=1)
            card_layout.addLayout(row)

        is_muse_dialog = (
            (hasattr(self, "_is_muse_engine") and self._is_muse_engine())
            or (bool(ready) and all(b.get("engine") == "muse" for b in ready))
        )
        is_gemini_dialog = (
            (hasattr(self, "_is_gemini_engine") and self._is_gemini_engine())
            or (bool(ready) and all(b.get("engine") == "gemini" for b in ready))
        )
        is_vids_dialog = (
            (hasattr(self, "_active_hosted_engine") and self._active_hosted_engine() == "vids")
            or (bool(ready) and all(b.get("engine") == "vids" for b in ready))
        )
        add_info_row(
            "📐 当前画幅尺寸：",
            f"🚨 {aspect_label} 【当前为16:9横屏，请重点核对！】" if is_16_9 else f"✅ {aspect_label}",
            highlight_red=is_16_9,
            highlight_color="#15803D" if not is_16_9 else None
        )
        if is_vids_dialog:
            add_info_row("🎥 当前生成引擎：", "Google Vids 托管（不检测实时额度 · 不限单条时长）", highlight_color="#EA580C")
            add_info_row("📅 月度额度规则：", "普通账号 25 次/月 · Pro 账号 150 次/月（开始执行即标记本月已满，月末自动解锁）", highlight_color="#D97706")
            add_info_row("👤 执行浏览器账号：", f"{account_count} 个 Vids 账号（共 {task_count} 条任务）", highlight_color="#0F766E")
            add_info_row("🪟 页面激活策略：", "发送任务 / 上传图片 / 循环巡航期间自动激活对应 Vids 窗口", highlight_color="#2563EB")
        elif is_muse_dialog:
            add_info_row("🎨 当前生成引擎：", "Muse 智能体插件托管（随任务直传参考图 · 直存项目视频目录免归位）", highlight_color="#4F46E5")
            add_info_row("🎬 单号执行策略：", "单浏览器严格串行连刷（每条自动切 /thread/new，耗尽额度自动标记冷却并故障转移）", highlight_color="#7C3AED")
            add_info_row("👤 执行浏览器账号：", f"{account_count} 个 Muse 账号（共 {task_count} 条口播视频任务）", highlight_color="#0F766E")
            add_info_row("⚡ 积分与归位说明：", "无需消耗 Flow 积分 · 视频生成后直接落盘至 downloads/videos/，无需手动归位", highlight_color="#15803D")
        elif is_gemini_dialog:
            add_info_row("💎 当前生成引擎：", "Google Gemini 创作视频托管（自动点 + → 创作视频 → 画幅/视频模式 · 直存免归位）", highlight_color="#0891B2")
            add_info_row("⏱️ 时长与分段提示：", "Gemini 创作视频默认约 8~10 秒（建议先用项目管理「✂️ 重新分段」按 8~10s 重分）", highlight_color="#0284C7")
            add_info_row("👤 执行浏览器账号：", f"{account_count} 个 Gemini 账号（共 {task_count} 条口播视频任务）", highlight_color="#0F766E")
            add_info_row("⚡ 积分与归位说明：", "无需消耗 Flow 积分 · 耗尽额度自动冷却换号 · 审核拦截跳过不冷却 · 视频直存免归位", highlight_color="#15803D")
        else:
            add_info_row("🤖 当前生成模型：", model_label, highlight_color="#1D4ED8")
            add_info_row("🎬 当前生成模式：", mode_label, highlight_color="#7C3AED")
            all_ready_tasks = [t for b in ready for t in (b.get("tasks") or [])]
            res_summary_label = ConfigManager.format_resolution_summary(all_ready_tasks)
            add_info_row("📺 当前视频分辨率：", res_summary_label, highlight_color="#0284C7")
            add_info_row("👤 执行浏览器账号：", f"{account_count} 个账号（共 {batch_count} 批 / {task_count} 条视频任务）", highlight_color="#0F766E")
            add_info_row("⚡ 预计总消耗积分：", f"共 {total_points} 积分", highlight_color="#D97706")

        if num_groups > 1:
            batch_policy_str = f"每批运行 {g_size} 个浏览器（共 {num_groups} 批），间隔等待 {wait_sec} 秒后自动启动下一批"
        else:
            batch_policy_str = f"每批运行 {g_size} 个浏览器（共 1 批，立即全部启动）"
        add_info_row("⏱️ 分批执行策略：", batch_policy_str)

        for extra_k, extra_v in (extra_info_rows or []):
            add_info_row(extra_k, extra_v, highlight_color="#4F46E5")

        layout.addWidget(card)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = self._btn("❌ 取消", "#6B7280", "#4B5563")
        btn_cancel.clicked.connect(dlg.reject)
        btn_ok = self._btn("✅ 确认开始", "#16A34A", "#15803D")
        btn_ok.clicked.connect(dlg.accept)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_ok)
        layout.addLayout(btn_row)

        return dlg.exec() == QDialog.DialogCode.Accepted

    def start_run(self, *, skip_confirm=False, auto_skip_not_ready=False):
        self._flush_pending_settings()
        if self.running:
            if not skip_confirm:
                QMessageBox.information(self, "提示", "步骤 3 正在运行中，如需重新开始请先点击「⏹ 停止」。")
            return
        if self.upload_group_active or self.upload_queue:
            if not skip_confirm:
                QMessageBox.warning(self, "提示", "图片还在上传中，请等待上传结束。")
            return
        if not self.plan:
            if not skip_confirm:
                QMessageBox.information(self, "提示", "请先完成步骤 1 的任务分配。")
            return
        ready = [b for b in self.batches if b["cid"] and b["upload_state"] == "成功" and b["run_state"] in ("未开始", "发送失败", "连接断开")]
        not_ready = [b for b in self.batches if b["cid"] and b["upload_state"] != "成功" and b["run_state"] == "未开始"]
        if not ready:
            if not skip_confirm:
                QMessageBox.information(self, "提示", "没有可以发送的批次。\n\n只有图片全部上传成功的批次才会发送（请先完成步骤 2）。")
            return
        if not_ready:
            names = "、".join(b["short"] for b in not_ready[:6])
            if auto_skip_not_ready:
                self._log(f"⚠️ 有 {len(not_ready)} 批图片未全部上传成功，本次自动跳过：{names}；继续发送其余 {len(ready)} 批")
            elif QMessageBox.question(self, "部分批次图片未上传成功",
                                    f"有 {len(not_ready)} 批图片未全部上传成功，将暂不发送：\n{names}\n\n是否先发送其余 {len(ready)} 批？",
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.Yes) != QMessageBox.StandardButton.Yes:
                return

        ready_cids = {b["cid"] for b in ready}
        active_entries = [entry for entry in self.plan.values() if entry["cid"] in ready_cids]
        g_size = self.spin_run_group.value()
        wait_sec = self.spin_run_wait.value()

        # 弹窗确认尺寸（16:9 爆红提醒）、模型、模式、账号数与总消耗积分
        if skip_confirm:
            self._sync_latest_project_presets(ready)
        elif not self._confirm_step3_dialog(ready, active_entries, g_size, wait_sec):
            self._log("⏹ 用户取消了步骤 3 启动")
            return

        for b in ready:
            if b["run_state"] != "未开始":
                b["run_state"] = "未开始"

        self.running = True
        self.run_browser_queue = [active_entries[i:i + g_size] for i in range(0, len(active_entries), g_size)]
        self.run_total_groups = len(self.run_browser_queue)
        self.run_current_group_idx = 0
        self.run_released_cids = set()
        self.run_next_group_deadline = 0

        total_pts = sum(b.get("points", 0) for b in ready)
        self._log(
            f"🚀 步骤3 开始：{len(ready)} 批任务（共 {total_pts} 积分）将发送到 {len(active_entries)} 个浏览器，"
            f"分 {self.run_total_groups} 批启动（每批 {g_size} 个，间隔等待 {wait_sec} 秒）"
        )
        self._start_next_run_group()
        self._schedule_refresh()

    def _start_next_run_group(self):
        if not self.running or not self.run_browser_queue:
            self.run_group_timer.stop()
            if self.running and self.run_total_groups > 1:
                self.lbl_run_group_status.setText(f"✅ 全部 {self.run_total_groups} 批浏览器已启动")
            else:
                self.lbl_run_group_status.setText("")
            return

        group = self.run_browser_queue.pop(0)
        self.run_current_group_idx += 1
        for entry in group:
            self.run_released_cids.add(entry["cid"])

        self._log(
            f"🚀 步骤3 第 {self.run_current_group_idx}/{self.run_total_groups} 批启动："
            f"正在向本批 {len(group)} 个浏览器发送任务..."
        )
        for entry in group:
            self._dispatch_next(entry)

        if self.run_browser_queue:
            wait_sec = self.spin_run_wait.value()
            self.run_next_group_deadline = time.time() + wait_sec
            next_count = len(self.run_browser_queue[0])
            self._log(
                f"⏳ 将等待 {wait_sec} 秒后（无论本批是否完成）自动启动第 "
                f"{self.run_current_group_idx + 1}/{self.run_total_groups} 批（{next_count} 个浏览器）..."
            )
            self.lbl_run_group_status.setText(
                f"⏳ 已启动第 {self.run_current_group_idx}/{self.run_total_groups} 批 · 距下一批启动还有 {wait_sec} 秒"
            )
            if not self.run_group_timer.isActive():
                self.run_group_timer.start()
        else:
            self.run_group_timer.stop()
            if self.run_total_groups > 1:
                self.lbl_run_group_status.setText(f"✅ 全部 {self.run_total_groups} 批浏览器已启动")
            else:
                self.lbl_run_group_status.setText("")
        self._schedule_refresh()

    def _run_group_tick(self):
        if not self.running or not self.run_browser_queue:
            self.run_group_timer.stop()
            return
        rem = int(round(self.run_next_group_deadline - time.time()))
        if rem <= 0:
            self._log(f"⏰ 等待时间已到，开始启动下一批浏览器（无论上一批是否完成）...")
            self._start_next_run_group()
        else:
            self.lbl_run_group_status.setText(
                f"⏳ 已启动第 {self.run_current_group_idx}/{self.run_total_groups} 批 · 距下一批启动还有 {rem} 秒"
            )

    def _dispatch_next(self, entry):
        if not self.running:
            return
        if self.run_released_cids and entry["cid"] not in self.run_released_cids:
            return   # 该浏览器所属批次尚未到达启动时间
        mine = [b for b in self.batches if b["id"] in entry["batch_ids"]]
        if any(b["run_state"] in ("已发送", "生成中") for b in mine):
            return   # 该浏览器还在跑上一批
        nxt = next((b for b in mine if b["run_state"] == "未开始" and b["upload_state"] == "成功"), None)
        if not nxt:
            if getattr(self, "_flow_rolling_mode", False) and getattr(self, "flow_wave_active", False):
                if hasattr(self, "_maybe_complete_rolling_flow_client"):
                    self._maybe_complete_rolling_flow_client(entry["cid"], reason="单窗任务完成")
                return
            self._check_all_done()
            return
        c = self._resolve_client(entry)
        is_muse_batch = (nxt.get("engine") == "muse")
        is_gemini_batch = (nxt.get("engine") == "gemini")
        is_vids_batch = (nxt.get("engine") == "vids")
        if is_muse_batch and hasattr(self, "_is_muse_profile_busy") and self._is_muse_profile_busy(entry["cid"], exclude_batch=nxt):
            return
        if is_gemini_batch and hasattr(self, "_is_gemini_profile_busy") and self._is_gemini_profile_busy(entry["cid"], exclude_batch=nxt):
            return
        if not c:
            if is_muse_batch and hasattr(self, "_is_muse_in_nav_grace") and self._is_muse_in_nav_grace(entry["cid"]):
                QTimer.singleShot(1200, lambda e=entry: self._dispatch_next(e))
                return
            if is_gemini_batch and hasattr(self, "_is_gemini_in_nav_grace") and self._is_gemini_in_nav_grace(entry["cid"]):
                QTimer.singleShot(1200, lambda e=entry: self._dispatch_next(e))
                return
            nxt["run_state"] = "连接断开"
            self._log(f"❌ {self._label(entry)} 未连接，{nxt['short']} 无法发送")
            self._schedule_refresh()
            if getattr(self, "_flow_rolling_mode", False) and getattr(self, "flow_wave_active", False):
                if hasattr(self, "_mark_rolling_client_error"):
                    self._mark_rolling_client_error(entry["cid"])
                if hasattr(self, "_record_rolling_failures_for_batches"):
                    self._record_rolling_failures_for_batches([nxt], default_reason="发送前浏览器未连接")
                if hasattr(self, "_retire_flow_rolling_client"):
                    self._retire_flow_rolling_client(entry["cid"], reason="浏览器未连接", close_browser=True, allow_requeue=False)
            return
        if is_muse_batch and hasattr(self, "_clear_muse_nav_grace"):
            self._clear_muse_nav_grace(entry["cid"])
            if c.get("client_id"):
                self._clear_muse_nav_grace(c["client_id"])
        if is_gemini_batch and hasattr(self, "_clear_gemini_nav_grace"):
            self._clear_gemini_nav_grace(entry["cid"])
            if c.get("client_id"):
                self._clear_gemini_nav_grace(c["client_id"])
        nxt["run_state"] = "已发送"
        nxt.pop("muse_live_msg", None)
        nxt.pop("gemini_live_msg", None)
        self._sync_latest_project_presets([nxt])
        from models.config_manager import ConfigManager
        from services.extension_sync import _ver_tuple as _vt
        ext_ver = str((c or {}).get("ext_version") or "").strip()
        warned_cids = getattr(self, "_warned_old_flow_ext_cids", None)
        if warned_cids is None:
            warned_cids = set()
            self._warned_old_flow_ext_cids = warned_cids
        real_cid = str(c.get("client_id") or "")
        if not is_muse_batch and not is_gemini_batch and not is_vids_batch and ext_ver and real_cid and real_cid not in warned_cids:
            try:
                if _vt(ext_ver) < (2, 0, 0):
                    warned_cids.add(real_cid)
                    self._log(
                        f"⚠️ [{self._label(entry)}] 浏览器插件版本过旧 (v{ext_ver} < v2.0.1)，无法调整 Omni 1.2 时长滑块，会导致默认按 10 秒(30积分)生成或误报积分不足！请先在浏览器扩展页刷新/更新 FlowCue 插件。"
                    )
            except Exception:
                pass
        clean_tasks = []
        for t in nxt["tasks"]:
            ct = {k: v for k, v in t.items() if not k.startswith("_")}
            if is_muse_batch:
                dl_p = str(ct.get("target_video_path") or ct.get("download_path") or "").strip()
                if dl_p:
                    ct["target_video_path"] = dl_p
                    ct["download_path"] = dl_p
                ct["is_talking_head"] = True
                ct["platform"] = "muse"
                if not ct.get("segment_name"):
                    ct["segment_name"] = Path(dl_p).stem if dl_p else f"seg_{ct.get('segment_index', 1)}"
            elif is_gemini_batch:
                dl_p = str(ct.get("target_video_path") or ct.get("download_path") or "").strip()
                if dl_p:
                    ct["target_video_path"] = dl_p
                    ct["download_path"] = dl_p
                ct["is_talking_head"] = True
                ct["platform"] = "gemini"
                ct["video_format"] = "video"
                if not ct.get("segment_name"):
                    ct["segment_name"] = Path(dl_p).stem if dl_p else f"seg_{ct.get('segment_index', 1)}"
            elif is_vids_batch:
                ct["platform"] = "vids"
            elif ConfigManager.is_omni_1_1_model(ct.get("model")):
                ct["model"] = "omni_1_2_flash"
            clean_tasks.append(ct)
        run_params = {"batch_id": nxt["id"], "tasks": clean_tasks, "clear_existing": True}
        if getattr(self, "_flow_rolling_mode", False) and not is_muse_batch and not is_gemini_batch and not is_vids_batch:
            # 单窗并发模式下：检测到 Flow 任何失败提示仅等 5 秒即跳过下一条；未报错正常生成最长等 90 秒
            run_params["fail_fast_sec"] = int(getattr(self, "ROLLING_FAIL_FAST_SEC", 5) or 5)
            run_params["max_wait_sec"] = int(getattr(self, "ROLLING_GEN_MAX_WAIT_SEC", 90) or 90)
            if entry.pop("_rolling_clear_before_run", False):
                run_params["clear_before_run"] = True
                run_params["wait_for_render_ms"] = 1800
                run_params["page_ready_timeout_sec"] = int(getattr(self, "ROLLING_CLEAR_MEDIA_TIMEOUT_SEC", 30) or 30)
                cleaned_cids = getattr(self, "_flow_rolling_cleaned_cids", None)
                if isinstance(cleaned_cids, set):
                    cleaned_cids.add(entry["cid"])
                    if c.get("client_id"):
                        cleaned_cids.add(c["client_id"])
        if (is_vids_batch or is_muse_batch or is_gemini_batch) and self.plugin_server and c.get("client_id"):
            try:
                self.plugin_server.cruise_activate_client(c["client_id"])
            except Exception:
                pass
        req = self.plugin_server.send_rpc_action(c["client_id"], "run_tasks", run_params)
        if not req:
            nxt["run_state"] = "发送失败"
            if getattr(self, "_flow_rolling_mode", False) and getattr(self, "flow_wave_active", False):
                if hasattr(self, "_mark_rolling_client_error"):
                    self._mark_rolling_client_error(entry["cid"])
                if hasattr(self, "_record_rolling_failures_for_batches"):
                    self._record_rolling_failures_for_batches([nxt], default_reason="发送 run_tasks 失败")
                if hasattr(self, "_recheck_rolling_slots_soon"):
                    self._recheck_rolling_slots_soon()
                QTimer.singleShot(200, lambda e=entry: self._dispatch_next(e))
        else:
            if is_vids_batch:
                # 核心规则：只有分配满当月上限（普通25 / Pro 150）的 Vids 账号才打上「本月次数已满」标记，锁定至本月末；
                # 未满额的账号（例如总共40个任务中的第2个账号只分到15个）绝不标记冷却，下次可继续使用！
                bm_model = self._get_bm_model() if hasattr(self, "_get_bm_model") else None
                v_rec = self._build_vids_bm_record(c.get("client_id") or entry["cid"]) if hasattr(self, "_build_vids_bm_record") else dict(c)
                entry_batches = [x for x in self.batches if x["id"] in (entry.get("batch_ids") or [])]
                total_assigned = sum(len(x.get("tasks") or []) for x in entry_batches) or len(clean_tasks)
                v_limit = int(entry.get("vids_limit") or (bm_model.get_vids_monthly_limit(v_rec) if (bm_model and callable(getattr(bm_model, "get_vids_monthly_limit", None))) else 25))
                if total_assigned >= max(1, v_limit):
                    if not entry.get("_vids_marked_exhausted") and bm_model and callable(getattr(bm_model, "mark_vids_monthly_exhausted", None)):
                        entry["_vids_marked_exhausted"] = True
                        bm_model.mark_vids_monthly_exhausted(
                            v_rec,
                            reason=f"已分配满 {total_assigned}/{v_limit} 个 Vids 任务（本月额度已用满，月末解锁）",
                        )
                        bm_tab = self._get_bm_tab() if hasattr(self, "_get_bm_tab") else None
                        if bm_tab:
                            try:
                                if callable(getattr(bm_tab, "schedule_refresh", None)):
                                    bm_tab.schedule_refresh()
                                elif callable(getattr(bm_tab, "refresh_table", None)):
                                    bm_tab.refresh_table()
                            except Exception:
                                pass
                        self._log(
                            f"📅 [Vids 月度标记] {self._label(entry)} 已分配满 {total_assigned}/{v_limit} 个任务 → 已标记「本月次数已满」（本月末自动解锁）"
                        )
                elif not entry.get("_vids_partial_logged"):
                    entry["_vids_partial_logged"] = True
                    self._log(
                        f"ℹ️ [Vids 额度保护] {self._label(entry)} 本次仅分配 {total_assigned}/{v_limit} 个任务（未满额度），不标记本月冷却，下次可继续使用！"
                    )
            if getattr(self, "_flow_rolling_mode", False) and hasattr(self, "_arm_rolling_run_watchdog"):
                self._arm_rolling_run_watchdog(entry["cid"], nxt["id"], len(clean_tasks), phase="dispatching")
            self._log(f"📨 已发送 {nxt['short']}（{len(clean_tasks)} 个任务）→ {self._label(entry)}")
        self._schedule_refresh()

    def _on_hosted_event(self, payload):
        msg = payload.get("message") or {}
        b = self._batch(msg.get("batch_id"))
        if not b:
            return
        is_muse_batch = (b.get("engine") == "muse") or (str(msg.get("platform") or "").lower() == "muse")
        is_gemini_batch = (b.get("engine") == "gemini") or (str(msg.get("platform") or "").lower() in ("gemini", "gemini_music"))
        is_vids_batch = (b.get("engine") == "vids") or (str(msg.get("platform") or "").lower() == "vids")
        if payload.get("type") == "hosted_task_status":
            if getattr(self, "_flow_rolling_mode", False) and hasattr(self, "_touch_rolling_run_watchdog"):
                self._touch_rolling_run_watchdog(b.get("cid"), b["id"], phase="generating")
            st = str(msg.get("status") or "").strip().lower()
            phase_l = str(msg.get("phase") or "").strip().lower()
            if (
                ((st == "uploading" and is_vids_batch) or (st == "running" and (is_muse_batch or is_gemini_batch) and phase_l in ("uploading", "sending", "downloading")))
                and self.plugin_server
                and b.get("cid")
            ):
                # Vids / Muse / Gemini 关键交互阶段自动激活对应窗口，确保前端事件与视频抓取稳定执行
                ts_map = getattr(self, "_vids_last_activate_ts", None)
                if not isinstance(ts_map, dict):
                    ts_map = {}
                    self._vids_last_activate_ts = ts_map
                cid_k = str(b.get("cid") or "")
                now_ts = time.time()
                min_gap = 5.0 if (is_muse_batch or is_gemini_batch) else 3.0
                if now_ts - float(ts_map.get(cid_k) or 0.0) >= min_gap:
                    ts_map[cid_k] = now_ts
                    try:
                        self.plugin_server.cruise_activate_client(cid_k)
                    except Exception:
                        pass
            if st == "running":
                live_m = str(msg.get("message") or "").strip()
                if live_m:
                    if is_gemini_batch:
                        b["gemini_live_msg"] = live_m
                    else:
                        b["muse_live_msg"] = live_m
            elif st == "success":
                dp = str(msg.get("download_path") or msg.get("target_video_path") or msg.get("saved_path") or "").strip()
                self._record_success(b, dp, direct_saved=bool(msg.get("direct_saved") or is_muse_batch or is_gemini_batch))
            elif st == "failed" and is_vids_batch and (
                bool(msg.get("quota_exhausted"))
                or str(msg.get("error_code") or "").strip().upper() == "VIDS_QUOTA_EXHAUSTED"
            ):
                q_msg = str(msg.get("message") or "").replace("[VIDS_QUOTA_EXHAUSTED]", "").strip()
                if not b.get("_vids_quota_warned"):
                    b["_vids_quota_warned"] = True
                    self._log(
                        f"⛔ [Vids 实时检测] {b.get('short') or b.get('cid')} 已触发限额提示"
                        + (f"（{q_msg}）" if q_msg else "")
                        + "，正在停止本窗剩余任务并准备换号..."
                    )
            self._schedule_refresh()
            return

        if is_vids_batch and hasattr(self, "_handle_vids_hosted_batch_finished"):
            self._handle_vids_hosted_batch_finished(b, msg)
            return

        if is_muse_batch and hasattr(self, "_handle_muse_hosted_batch_finished"):
            self._handle_muse_hosted_batch_finished(b, msg)
            return

        if is_gemini_batch and hasattr(self, "_handle_gemini_hosted_batch_finished"):
            self._handle_gemini_hosted_batch_finished(b, msg)
            return

        # hosted_batch_finished —— 以插件最终报告为准
        for r in msg.get("results") or []:
            dp = r.get("download_path", "")
            if r.get("status") == "success":
                self._record_success(b, dp)
            elif dp not in b["done_paths"]:
                b["fail_msgs"][dp] = r.get("message") or "失败"
        b["ok"] = len(b["done_paths"])
        b["fail"] = len([k for k in b["fail_msgs"] if k not in b["done_paths"]])
        b["run_state"] = "完成"
        self._log(f"🏁 {b['short']} 完成：✅ 成功 {b['ok']}，❌ 失败 {b['fail']}"
                  + (("：" + "、".join(Path(k).name for k in b["fail_msgs"] if k not in b["done_paths"])) if b["fail"] else "")
                  + ("（插件被手动停止）" if msg.get("stopped") else ""))
        # 无论全成功还是部分失败，一旦结单回调携带了最新积分，立即持久化写入「浏览器管理」；若为非波次模式且未附带积分，则主动强刷一次
        fin_cid = str(b.get("cid") or msg.get("client_id") or "").strip()
        if fin_cid:
            if msg.get("remaining_points") is not None:
                try:
                    fin_pts = int(msg["remaining_points"])
                    if hasattr(self, "_record_wave_flow_points_now"):
                        self._record_wave_flow_points_now([fin_cid], explicit_points={fin_cid: fin_pts})
                except (TypeError, ValueError):
                    pass
            elif not getattr(self, "flow_wave_active", False) and self.plugin_server and callable(getattr(self.plugin_server, "send_rpc_action", None)):
                try:
                    pre_pts = (self.plan.get(fin_cid) or {}).get("points")
                    self.plugin_server.send_rpc_action(
                        fin_cid,
                        "get_points",
                        {"force": True, "expect_change_from": pre_pts, "settle_wait_ms": 1000},
                    )
                except Exception:
                    pass
        if getattr(self, "_flow_rolling_mode", False):
            if hasattr(self, "_clear_rolling_run_watchdog"):
                self._clear_rolling_run_watchdog(b.get("cid"))
            if hasattr(self, "_record_rolling_failures_for_batches"):
                self._record_rolling_failures_for_batches([b], default_reason="Flow 生成失败")
            has_risk_fail = any(
                any(kw in str(m or "").lower() for kw in ("异常活动", "unusual activity", "致命错误", "fatal error", "风控"))
                for m in (b.get("fail_msgs") or {}).values()
            )
            if ((b["ok"] == 0 and b["fail"] > 0) or has_risk_fail) and hasattr(self, "_mark_rolling_client_error"):
                self._mark_rolling_client_error(b.get("cid"))
            if hasattr(self, "_update_rolling_task_status_ui"):
                self._update_rolling_task_status_ui()
            if b["fail"] > 0 and hasattr(self, "_recheck_rolling_slots_soon"):
                self._recheck_rolling_slots_soon()
        self._after_project_change(b["project_path"], reload_list=True)
        entry = self.plan.get(b["cid"])
        self._schedule_refresh()
        if entry:
            QTimer.singleShot(1500, lambda e=entry: self._dispatch_next(e))

    def _record_success(self, b, dl_path, *, direct_saved: bool = False):
        if not dl_path or dl_path in b["done_paths"]:
            return
        b["done_paths"].add(dl_path)
        b["fail_msgs"].pop(dl_path, None)
        b["ok"] = len(b["done_paths"])
        if getattr(self, "_flow_rolling_mode", False) and hasattr(self, "_mark_rolling_segment_done_for_path"):
            self._mark_rolling_segment_done_for_path(b, dl_path)
        name = Path(dl_path).name
        if direct_saved or b.get("engine") == "muse":
            self._log(f"   🎬 Muse 视频已直存目标路径（免归位）: {name}")
        elif b.get("engine") == "gemini":
            self._log(f"   💎 Gemini 视频已直存目标路径（免归位）: {name}")
        else:
            self._log(f"   🎬 视频已下载: {name}（保留在 Flow 目录，待后续批量检查归位）")

    def _after_project_change(self, project_path, reload_list=False):
        try:
            ws = self.mw.find_workspace_for_project_path(project_path) if hasattr(self.mw, "find_workspace_for_project_path") else None
            d = ws.detail_widget if ws is not None else self.mw.detail_widget
            if d and d.project_path and str(d.project_path) == str(project_path):
                d.populate_segments_table()
            if reload_list:
                if ws is not None:
                    QTimer.singleShot(300, ws.reload_projects_list)
                else:
                    QTimer.singleShot(300, self.mw.reload_projects_list)
        except Exception as e:
            logger.warning(f"刷新项目界面失败: {e}")

    def _check_all_done(self):
        if getattr(self, "_flow_rolling_mode", False) and getattr(self, "flow_wave_active", False):
            # 单窗动态并发模式：逐窗检查是否完成并立刻单独关闭补位，整体运行态交由单窗调度器收口
            if hasattr(self, "_maybe_complete_rolling_flow_client"):
                for cid in list((self.plan or {}).keys()):
                    self._maybe_complete_rolling_flow_client(cid, reason="单窗任务完成")
            return
        if not self.running:
            return
        if self.run_browser_queue:
            return
        active = [b for b in self.batches if b["run_state"] in ("已发送", "生成中")]
        waiting = [b for b in self.batches if b["cid"] and b["run_state"] == "未开始" and b["upload_state"] == "成功"]
        if active or waiting:
            return
        self.running = False
        self.run_group_timer.stop()
        self.lbl_run_group_status.setText("")
        ok = sum(b["ok"] for b in self.batches)
        fail = sum(b["fail"] for b in self.batches)
        self._log(f"🎉 全部批次执行结束：✅ 成功 {ok} 个视频，❌ 失败 {fail} 个。"
                  + ("失败的分句可再次点击「分配」重新生成（已成功的会自动排除）" if fail else ""))
        self._schedule_refresh()
        if (
            not getattr(self, "flow_wave_active", False)
            and hasattr(self, "_is_dual_flow_vids_engine")
            and self._is_dual_flow_vids_engine()
            and getattr(self, "_dual_phase", "flow") == "flow"
            and not getattr(self, "_dual_stop_requested", False)
            and hasattr(self, "_maybe_transition_manual_flow_to_vids")
        ):
            if self._maybe_transition_manual_flow_to_vids():
                return
        if getattr(self, "flow_wave_active", False) and getattr(self, "_flow_wave_scheduler", None):
            sched = self._flow_wave_scheduler
            if sched.is_active():
                has_more = self._has_pending_flow_projects() if hasattr(self, "_has_pending_flow_projects") else True
                if hasattr(self, "_refresh_flow_wave_points_then_close"):
                    QTimer.singleShot(1500, lambda more=has_more: self._refresh_flow_wave_points_then_close(stop_after_close=not more))
                else:
                    QTimer.singleShot(1500, lambda s=sched, more=has_more: s.notify_wave_tasks_done(stop_after_close=not more))

    def stop_run(self):
        if getattr(self, "flow_wave_active", False) and hasattr(self, "stop_flow_wave"):
            self.stop_flow_wave()
        was_auto = bool(getattr(self, "auto_pipeline_active", False))
        if hasattr(self, "_cancel_auto_pipeline"):
            self._cancel_auto_pipeline()
        stopped_upload = bool(self.upload_queue or self.upload_group_active)
        self.upload_queue = []
        if stopped_upload:
            for job in self.upload_pending.values():
                self._mark_upload_result(
                    job["entry"],
                    [],
                    job["paths"],
                    {p: "已手动停止" for p in job["paths"]},
                    batch_ids=job.get("batch_ids"),
                )
            for b in self.batches:
                if b.get("upload_state") in ("等待上传", "上传中"):
                    b.pop("upload_pending_count", None)
                    b["upload_state"] = "失败" if b.get("upload_failed") else "未上传"
            self.upload_pending = {}
            self.upload_group_active = False
            self.upload_timer.stop()
            self._log("⏹ 已停止上传" + ("（已取消后续自动重试/发送任务）" if was_auto else ""))
        elif was_auto:
            self._log("⏹ 已取消「一键上传并开始」流程")
        if self.running or self.run_browser_queue:
            self.running = False
            self.run_browser_queue = []
            self.run_group_timer.stop()
            self.lbl_run_group_status.setText("")
            for b in self.batches:
                if b["run_state"] in ("已发送", "生成中"):
                    c = self._resolve_client(self.plan.get(b["cid"], {"cid": b["cid"], "email": b["email"]}))
                    if c:
                        self.plugin_server.send_rpc_action(c["client_id"], "stop_tasks", {})
            self._log("⏹ 已停止派发，并通知正在生成的插件停止（已提交到 Flow 的不会取消）")
        self._schedule_refresh()

    def _on_client_disconnected(self, client_id):
        if hasattr(self, "_is_muse_in_nav_grace") and self._is_muse_in_nav_grace(client_id):
            self._log(f"🔄 Muse 正在自动切换 /thread/new 空白旁聊，等待短瞬重连（{client_id}）...")
            return
        if hasattr(self, "_is_gemini_in_nav_grace") and self._is_gemini_in_nav_grace(client_id):
            self._log(f"🔄 Gemini 正在自动切换新对话，等待短瞬重连（{client_id}）...")
            return
        if getattr(self, "_flow_rolling_mode", False) and getattr(self, "flow_wave_active", False):
            if hasattr(self, "_on_flow_rolling_client_disconnected"):
                self._on_flow_rolling_client_disconnected(client_id)
                return
        for b in self.batches:
            if b.get("cid") == client_id and b["run_state"] in ("已发送", "生成中"):
                b["run_state"] = "连接断开"
                self._log(f"⚠️ {self._label(b)} 断开连接，{b['short']} 中断（重新连接后可再次点击步骤3继续）")
        self._schedule_refresh()
        QTimer.singleShot(200, self._check_all_done)
