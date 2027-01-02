# -*- coding: utf-8 -*-
"""步骤 2：分组上传图片、失败重传 / 翻转，以及插件 RPC 响应处理。

由 HostedModeWidget 通过多重继承组合使用，方法内的 self 即 HostedModeWidget 实例。"""
from views.hosted.common import *  # noqa: F401,F403
from views.hosted.common import logger  # noqa: F401


class UploadMixin:
    # ──────────────────────────────── 步骤 2：分组上传
    def start_upload(self, retry_only, *, silent_empty=False, from_pipeline=False):
        self._flush_pending_settings()
        if hasattr(self, "_active_hosted_engine") and self._active_hosted_engine() == "vids":
            if not silent_empty:
                QMessageBox.information(
                    self, "提示",
                    "🎥 Google Vids 引擎无需先预上传图片到页面，图片会在执行任务时自动上传（并自动激活对应 Vids 窗口）。\n\n"
                    "请直接点击「🎥 一键开始」或「🎥 单窗并发」启动生成！"
                )
            return False
        if hasattr(self, "_is_muse_engine") and self._is_muse_engine():
            if not silent_empty:
                QMessageBox.information(
                    self, "提示",
                    "🎨 Muse 引擎无需先上传图片到页面，图片会在派发每条任务时自动按序上传，且视频直接落盘目标路径（免归位）。\n\n"
                    "请直接点击「🎨 一键开始」启动生成！"
                )
            return False
        if hasattr(self, "_is_gemini_engine") and self._is_gemini_engine():
            if not silent_empty:
                QMessageBox.information(
                    self, "提示",
                    "💎 Gemini 引擎无需先上传图片到页面，图片会在派发每条任务时自动随提示词附上，且视频直接落盘目标路径（免归位）。\n\n"
                    "请直接点击「💎 一键开始」启动生成！"
                )
            return False
        if from_pipeline:
            if self.running or self.upload_group_active or bool(self.upload_queue):
                return False
        elif self._busy():
            QMessageBox.warning(self, "提示", "正在上传或生成中，请稍候。")
            return False
        if not self.plan:
            if not silent_empty:
                QMessageBox.information(self, "提示", "请先完成步骤 1 的任务分配。")
            return False
        if hasattr(self, "_sync_latest_project_presets"):
            self._sync_latest_project_presets(self.batches)
        jobs = []   # [(entry, paths, target_batch_ids)]
        missing_local = 0
        for cid, entry in self.plan.items():
            paths = []
            target_batch_ids = []
            for b in self.batches:
                if b["id"] not in entry["batch_ids"] or b["run_state"] in ("完成", "生成中", "已发送"):
                    continue
                if retry_only:
                    if b["upload_state"] != "失败":
                        continue
                    targets = list(b["upload_failed"].keys())
                else:
                    if b["upload_state"] in ("成功", "上传中", "等待上传"):
                        continue
                    targets = b["images"]
                    if not targets:
                        b["upload_state"] = "成功"
                        continue
                # 本地文件不存在的直接判失败
                ok_targets = []
                for p in targets:
                    if Path(p).exists():
                        ok_targets.append(p)
                    else:
                        b["upload_failed"][p] = "本地文件不存在"
                        b["upload_state"] = "失败"
                        missing_local += 1
                for p in ok_targets:
                    if p not in paths:
                        paths.append(p)
                if ok_targets:
                    b["upload_state"] = "等待上传"
                    b["upload_pending_count"] = len(ok_targets)
                    target_batch_ids.append(b["id"])
            if paths:
                jobs.append((entry, paths, target_batch_ids))
        if missing_local:
            self._log(f"❌ {missing_local} 张图片在本地不存在，已标记为失败")
        if not jobs:
            self._schedule_refresh()
            if not silent_empty:
                QMessageBox.information(self, "提示", "没有需要上传的图片。" if not retry_only else "没有上传失败的图片。")
            return False

        g = self.spin_group.value()
        self.upload_queue = [jobs[i:i + g] for i in range(0, len(jobs), g)]
        self._log(f"📤 开始上传：{len(jobs)} 个浏览器，分 {len(self.upload_queue)} 组（每组 {g} 个）")
        self._schedule_refresh()
        self._start_next_group()
        self.upload_timer.start()
        return True

    def _activate_uploading_browser(self, cid):
        """自动展开并置顶当前正在上传图片的浏览器窗口（与巡航模式一致）。"""
        if not cid:
            return
        cids = getattr(self, "_browser_row_cids", [])
        if cid in cids and hasattr(self, "tbl_browsers"):
            row_idx = cids.index(cid)
            self.tbl_browsers.selectRow(row_idx)
        if self.plugin_server:
            self.plugin_server.cruise_activate_client(cid)

    def _activate_if_still_uploading(self, cid):
        if not self.upload_group_active:
            return
        if any(job.get("cid") == cid for job in self.upload_pending.values()):
            self._activate_uploading_browser(cid)

    def _start_next_group(self):
        self.upload_pending = {}
        if not self.upload_queue:
            self.upload_group_active = False
            self.upload_timer.stop()
            self._finish_upload_summary()
            return
        group = self.upload_queue.pop(0)
        timeout = self.spin_timeout.value()
        max_imgs = 0
        activated_cids = []
        for item in group:
            if len(item) == 3:
                entry, paths, target_batch_ids = item
            else:
                entry, paths = item
                target_batch_ids = entry.get("batch_ids") or []
            target_id_set = set(target_batch_ids)
            c = self._resolve_client(entry)
            if not c:
                self._mark_upload_result(entry, [], paths, {p: "浏览器未连接" for p in paths}, batch_ids=target_id_set)
                continue
            cid = c["client_id"]
            for b in self.batches:
                if b["id"] in target_id_set and b.get("upload_state") == "等待上传":
                    b["upload_state"] = "上传中"
            if len(activated_cids) == 0:
                self._activate_uploading_browser(cid)
            activated_cids.append(cid)
            req = self.plugin_server.send_rpc_action(cid, "upload_images",
                                                     {"paths": paths, "timeout_seconds": timeout})
            if req:
                self.upload_pending[req] = {
                    "entry": entry,
                    "paths": paths,
                    "cid": cid,
                    "batch_ids": target_id_set,
                }
                max_imgs = max(max_imgs, len(paths))
                self._log(f"   → {self._label(entry)}：已激活窗口，开始上传 {len(paths)} 张")
            else:
                self._mark_upload_result(entry, [], paths, {p: "发送上传指令失败" for p in paths}, batch_ids=target_id_set)
        self.upload_group_active = True
        if len(activated_cids) > 1:
            for idx, cid in enumerate(activated_cids[1:], start=1):
                QTimer.singleShot(idx * 700, lambda target_cid=cid: self._activate_if_still_uploading(target_cid))
        # 插件端确认超时 = timeout；这里额外留出拖放与菜单校验耗时 + 充足余量，避免插件还在确认时桌面端提前判超时
        self.upload_group_deadline = time.time() + timeout + 4 * ((max_imgs + 9) // 10) + 18
        if not self.upload_pending:
            QTimer.singleShot(0, self._start_next_group)
        self._schedule_refresh()

    def _upload_tick(self):
        if not self.upload_group_active:
            return
        if not self.upload_pending:
            self._start_next_group()
            return
        if time.time() > self.upload_group_deadline:
            for req, job in list(self.upload_pending.items()):
                self._log(f"⏱️ {self._label(job['entry'])} 上传超时，强制进入下一组")
                self._mark_upload_result(
                    job["entry"],
                    [],
                    job["paths"],
                    {p: "上传超时（浏览器无响应）" for p in job["paths"]},
                    batch_ids=job.get("batch_ids"),
                )
            self.upload_pending = {}
            self._start_next_group()

    def _mark_upload_result(self, entry, ok_paths, failed_paths, errors, batch_ids=None):
        ok_set = set(ok_paths)
        allowed_ids = set(batch_ids) if batch_ids is not None else set(entry["batch_ids"])
        for b in self.batches:
            if b["id"] not in allowed_ids:
                continue
            touched = False
            for p in b["images"]:
                if p in ok_set:
                    b["upload_failed"].pop(p, None)
                    touched = True
                elif p in failed_paths:
                    b["upload_failed"][p] = errors.get(p) or errors.get("_all") or "上传失败"
                    touched = True
            if touched or b["upload_state"] in ("上传中", "等待上传"):
                b.pop("upload_pending_count", None)
                b["upload_state"] = "失败" if b["upload_failed"] else "成功"
        self._schedule_refresh()

    def _finish_upload_summary(self):
        ok = sum(1 for b in self.batches if b["upload_state"] == "成功")
        bad = [b for b in self.batches if b["upload_state"] == "失败"]
        self._log(f"📤 上传结束：{ok} 批成功，{len(bad)} 批有失败图片" + ("（可点击「↔️ 一键翻转失败图片」或「🔁 重新上传失败图片」）" if bad else ""))
        for b in bad:
            self._log(f"   ❌ {b['short']}：" + "；".join(f"{Path(p).name}({r})" for p, r in b["upload_failed"].items()))
        self._schedule_refresh()
        if getattr(self, "auto_pipeline_active", False):
            self._on_auto_pipeline_upload_finished()

    @staticmethod
    def _norm_img_path(path_str: str) -> str:
        import os
        try:
            return os.path.normcase(str(Path(path_str).resolve()))
        except Exception:
            return os.path.normcase(str(path_str or "").strip())

    def _collect_all_detail_widgets(self):
        detail_widgets = []
        workspaces = self.mw.get_all_workspaces() if hasattr(self.mw, "get_all_workspaces") else []
        for ws in workspaces:
            d = getattr(ws, "detail_widget", None)
            if d is not None and d not in detail_widgets:
                detail_widgets.append(d)
        fallback_detail = getattr(self.mw, "detail_widget", None)
        if fallback_detail is not None and fallback_detail not in detail_widgets:
            detail_widgets.append(fallback_detail)
        return detail_widgets

    def _flip_failed_upload_images_core(self, target_batches=None):
        """
        核心静默翻转逻辑（供手动「一键翻转失败图片」、自动「一键上传并开始」与单窗并发重试共用）：
        按规范化真实路径去重，确保同一张物理图片不会被重复翻转两次；
        翻转完成后同步更新批次中的 Base64 数据与所有打开的项目管理工作区预览。
        返回 (flipped_ok: list[str], flipped_err: dict[str, str])。
        """
        unique_targets = []  # [(norm_key, representative_path)]
        seen_norms = set()
        scan_batches = self.batches if target_batches is None else list(target_batches)
        for b in scan_batches:
            for p in (b.get("upload_failed") or {}).keys():
                if not p:
                    continue
                nk = self._norm_img_path(p)
                if nk not in seen_norms:
                    seen_norms.add(nk)
                    unique_targets.append((nk, p))

        if not unique_targets:
            return [], {}

        from views.project_detail_widget import flip_image_horizontally_replace, encode_image_to_data_url

        detail_widgets = self._collect_all_detail_widgets()
        # 若当前各工作区正显示预览图，先清空引用以免占用文件句柄
        for d in detail_widgets:
            if hasattr(d, "lbl_preview"):
                try:
                    d.lbl_preview.clear()
                except Exception:
                    pass

        flipped_ok = []
        flipped_err = {}
        ok_norms = set()
        new_data_urls_by_norm = {}
        flipped_names = set()

        for nk, p in unique_targets:
            try:
                flip_image_horizontally_replace(p)
                flipped_ok.append(p)
                ok_norms.add(nk)
                flipped_names.add(Path(p).name)
                new_data_urls_by_norm[nk] = encode_image_to_data_url(p)
            except Exception as e:
                flipped_err[p] = str(e)

        # 同步更新批次任务中的 Base64 数据与失败提示说明（兼容大小写与正反斜杠差异）
        for b in self.batches:
            for p in list((b.get("upload_failed") or {}).keys()):
                if self._norm_img_path(p) in ok_norms:
                    b["upload_failed"][p] = "已左右翻转（待重新上传）"
            for t in b.get("tasks") or []:
                lp = t.get("local_image_path")
                if lp:
                    du = new_data_urls_by_norm.get(self._norm_img_path(lp))
                    if du:
                        t["image_data_url"] = du
                        t["imageDataUrl"] = du
                elp = t.get("end_local_image_path")
                if elp:
                    edu = new_data_urls_by_norm.get(self._norm_img_path(elp))
                    if edu:
                        t["end_image_data_url"] = edu
                        t["endImageDataUrl"] = edu
                for rf in (t.get("reference_images") or []):
                    if isinstance(rf, dict):
                        rlp = rf.get("local_image_path") or rf.get("path")
                        if rlp:
                            rdu = new_data_urls_by_norm.get(self._norm_img_path(rlp))
                            if rdu:
                                rf["image_data_url"] = rdu
                                rf["src"] = rdu

        # 同步刷新所有已打开的项目管理资源面板（避免单工作区 detail 未定义错误）
        for d in detail_widgets:
            if getattr(d, "project_path", None):
                try:
                    if hasattr(d, "refresh_media_list"):
                        d.refresh_media_list()
                    if hasattr(d, "on_media_selection_changed") and hasattr(d, "list_media"):
                        d.on_media_selection_changed(d.list_media.currentItem(), None)
                    if hasattr(d, "combo_prop_image") and hasattr(d, "update_prop_image_preview"):
                        cur_img = d.combo_prop_image.currentData()
                        if cur_img in flipped_names:
                            d.update_prop_image_preview(cur_img)
                    if hasattr(d, "combo_prop_end_image") and hasattr(d, "update_prop_end_image_preview"):
                        cur_end = d.combo_prop_end_image.currentData()
                        if cur_end in flipped_names:
                            d.update_prop_end_image_preview(cur_end)
                except Exception:
                    pass

        self._schedule_refresh()

        if flipped_ok:
            names_str = "、".join(Path(p).name for p in flipped_ok)
            self._log(f"↔️ 已左右翻转并替换 {len(flipped_ok)} 张失败图片：{names_str}")
        if flipped_err:
            err_str = "；".join(f"{Path(p).name}({r})" for p, r in flipped_err.items())
            self._log(f"❌ 有 {len(flipped_err)} 张图片翻转失败：{err_str}")

        return flipped_ok, flipped_err

    def flip_failed_upload_images(self):
        """
        一键将所有上传失败的图片进行左右翻转：
        生成翻转后的新图片替换原来的老图片，继承原图片名称，并删除原图片文件。
        """
        if self._busy():
            QMessageBox.warning(self, "提示", "正在上传或生成中，请先停止后再翻转图片。")
            return

        has_failed = any(bool(b.get("upload_failed")) for b in self.batches)
        if not has_failed:
            QMessageBox.information(self, "提示", "当前没有上传失败的图片。")
            return

        flipped_ok, flipped_err = self._flip_failed_upload_images_core()

        if flipped_ok:
            err_note = f"\n\n⚠️ 另有 {len(flipped_err)} 张翻转失败：\n" + "\n".join(
                f"{Path(p).name}: {r}" for p, r in list(flipped_err.items())[:8]
            ) if flipped_err else ""
            reply = QMessageBox.question(
                self, "翻转完成",
                f"已成功将 {len(flipped_ok)} 张上传失败的图片左右翻转！\n"
                f"（新图片已替换并删除原图，保留原文件名）{err_note}\n\n"
                f"是否立即重新上传这些失败图片？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes
            )
            if reply == QMessageBox.StandardButton.Yes:
                self.start_upload(retry_only=True)
        else:
            QMessageBox.critical(
                self, "翻转失败",
                "所有失败图片翻转均未成功：\n\n" + "\n".join(f"{Path(p).name}: {r}" for p, r in list(flipped_err.items())[:10])
            )

    # ──────────────────────────────── 一键上传并开始（自动重试 + 自动发送任务）
    def _cancel_auto_pipeline(self):
        self._auto_pipeline_gen = getattr(self, "_auto_pipeline_gen", 0) + 1
        self.auto_pipeline_active = False
        self.auto_pipeline_retries_done = 0
        if hasattr(self, "lbl_auto_pipeline_status"):
            self.lbl_auto_pipeline_status.setText("")

    def start_upload_and_run(self):
        """一键连贯执行：上传图片 → 按设定次数与方式自动重试失败图片 → 自动发送任务并开始生成。"""
        self._flush_pending_settings()
        if hasattr(self, "_active_hosted_engine") and self._active_hosted_engine() == "vids":
            self.start_run()
            return
        if hasattr(self, "_is_muse_engine") and self._is_muse_engine():
            self.start_run()
            return
        if hasattr(self, "_is_gemini_engine") and self._is_gemini_engine():
            self.start_run()
            return
        if self._busy():
            QMessageBox.warning(self, "提示", "正在上传或生成中，请稍候。")
            return
        if not self.plan:
            QMessageBox.information(self, "提示", "请先完成步骤 1 的任务分配。")
            return

        if hasattr(self, "_sync_latest_project_presets"):
            self._sync_latest_project_presets(self.batches)

        candidates = [
            b for b in self.batches
            if b.get("cid") and b.get("run_state") in ("未开始", "发送失败", "连接断开")
        ]
        if not candidates:
            QMessageBox.information(self, "提示", "当前没有可上传或发送的已分配批次。")
            return

        max_retries = self.spin_auto_retry.value() if hasattr(self, "spin_auto_retry") else int(getattr(self, "auto_upload_retries", 1))
        retry_mode = (
            self.combo_auto_retry_mode.currentData()
            if hasattr(self, "combo_auto_retry_mode")
            else getattr(self, "auto_upload_retry_mode", "reupload")
        ) or "reupload"

        if max_retries <= 0:
            retry_desc = "0 次（不重试，上传完成后直接发送已成功的批次）"
        elif retry_mode == "flip_reupload":
            retry_desc = f"最多 {max_retries} 次（先一键翻转失败图片再重新上传）"
        else:
            retry_desc = f"最多 {max_retries} 次（直接重新上传失败图片）"

        cand_cids = {b["cid"] for b in candidates}
        active_entries = [entry for entry in self.plan.values() if entry["cid"] in cand_cids]
        g_size = self.spin_run_group.value()
        wait_sec = self.spin_run_wait.value()

        if not self._confirm_step3_dialog(
            candidates,
            active_entries,
            g_size,
            wait_sec,
            dialog_title="⚡ 确认执行 一键上传并开始",
            extra_info_rows=[("🔁 上传失败重试：", retry_desc)],
        ):
            self._log("⏹ 用户取消了「一键上传并开始」")
            return

        self._auto_pipeline_gen = getattr(self, "_auto_pipeline_gen", 0) + 1
        self.auto_pipeline_active = True
        self.auto_pipeline_max_retries = max(0, int(max_retries))
        self.auto_pipeline_retry_mode = retry_mode
        self.auto_pipeline_retries_done = 0

        if hasattr(self, "lbl_auto_pipeline_status"):
            self.lbl_auto_pipeline_status.setText(f"⚡ 一键上传并开始：正在上传图片（失败重试 0/{self.auto_pipeline_max_retries}）...")
        self._log(f"⚡ 启动「一键上传并开始」：失败重试 {retry_desc}；上传完成后将自动发送任务并开始生成")

        started = self.start_upload(retry_only=False, silent_empty=True, from_pipeline=True)
        if not started:
            self._on_auto_pipeline_upload_finished()

    def _on_auto_pipeline_upload_finished(self):
        if not getattr(self, "auto_pipeline_active", False):
            return
        gen = getattr(self, "_auto_pipeline_gen", 0)
        bad = [
            b for b in self.batches
            if b.get("cid") and b.get("upload_state") == "失败" and b.get("run_state") not in ("完成", "生成中", "已发送")
        ]
        has_retryable = any(
            Path(p).exists()
            for b in bad
            for p in (b.get("upload_failed") or {}).keys()
        )
        if bad and has_retryable and self.auto_pipeline_retries_done < self.auto_pipeline_max_retries:
            self.auto_pipeline_retries_done += 1
            mode_txt = "一键翻转失败图片再上传" if self.auto_pipeline_retry_mode == "flip_reupload" else "直接重新上传失败图片"
            self._log(
                f"🔁 一键上传并开始：检测到 {len(bad)} 批存在失败图片，"
                f"开始第 {self.auto_pipeline_retries_done}/{self.auto_pipeline_max_retries} 次自动重试（{mode_txt}）..."
            )
            if hasattr(self, "lbl_auto_pipeline_status"):
                self.lbl_auto_pipeline_status.setText(
                    f"🔁 自动重试第 {self.auto_pipeline_retries_done}/{self.auto_pipeline_max_retries} 次（{mode_txt}）..."
                )
            QTimer.singleShot(400, lambda g=gen: self._continue_auto_pipeline_retry(g))
            return

        QTimer.singleShot(300, lambda g=gen: self._finish_auto_pipeline_and_start_run(g))

    def _continue_auto_pipeline_retry(self, gen):
        if not getattr(self, "auto_pipeline_active", False) or gen != getattr(self, "_auto_pipeline_gen", 0):
            return
        if self.auto_pipeline_retry_mode == "flip_reupload":
            self._log(
                f"↔️ 一键上传并开始：第 {self.auto_pipeline_retries_done}/{self.auto_pipeline_max_retries} 次重试前，自动左右翻转失败图片..."
            )
            self._flip_failed_upload_images_core()
        started = self.start_upload(retry_only=True, silent_empty=True, from_pipeline=True)
        if not started:
            self._finish_auto_pipeline_and_start_run(gen)

    def _finish_auto_pipeline_and_start_run(self, gen):
        if not getattr(self, "auto_pipeline_active", False) or gen != getattr(self, "_auto_pipeline_gen", 0):
            return
        self.auto_pipeline_active = False
        self.auto_pipeline_retries_done = 0
        if hasattr(self, "lbl_auto_pipeline_status"):
            self.lbl_auto_pipeline_status.setText("")

        ready = [
            b for b in self.batches
            if b.get("cid") and b.get("upload_state") == "成功" and b.get("run_state") in ("未开始", "发送失败", "连接断开")
        ]
        if not ready:
            self._log("⚠️ 一键上传并开始：上传结束后没有图片全部成功的批次，已取消自动发送任务。")
            self._schedule_refresh()
            if getattr(self, "flow_wave_active", False) and getattr(self, "_flow_wave_scheduler", None):
                if hasattr(self, "_refresh_flow_wave_points_then_close"):
                    QTimer.singleShot(400, lambda: self._refresh_flow_wave_points_then_close(stop_after_close=False))
                else:
                    QTimer.singleShot(400, lambda: self._flow_wave_scheduler.notify_wave_tasks_done(stop_after_close=False))
            return

        self._log(f"⚡ 上传阶段完成，自动进入步骤 3：发送 {len(ready)} 批任务并开始生成...")
        self.start_run(skip_confirm=True, auto_skip_not_ready=True)

    # ──────────────────────────────── RPC 响应
    def _on_rpc_response(self, payload):
        msg = payload.get("message") or {}
        action = msg.get("action", "")
        req = msg.get("request_id")
        if action == "upload_images_response":
            data = msg.get("data") or {}
            ok_paths = list(data.get("uploaded") or []) + list(data.get("skipped") or [])
            failed = list(data.get("failed") or [])
            errors = data.get("errors") or {}
            rolling_pending = getattr(self, "_rolling_upload_pending", None)
            if isinstance(rolling_pending, dict) and req in rolling_pending:
                rjob = rolling_pending.pop(req)
                if hasattr(self, "_on_rolling_upload_response_for_job"):
                    self._on_rolling_upload_response_for_job(rjob, ok_paths, failed, errors, data)
                return
            job = self.upload_pending.pop(req, None)
            if job:
                entry = job["entry"]
            else:
                # 超时后迟到的响应：仅在当前通道自身处于上传且确实拥有该 client_id 时才接收（防止多通道串台）
                resp_cid = payload.get("client_id")
                if not getattr(self, "upload_group_active", False) or resp_cid not in (self.plan or {}):
                    return
                entry = self.plan.get(resp_cid)
                if not entry:
                    return
            self._mark_upload_result(
                entry,
                ok_paths,
                failed,
                errors,
                batch_ids=job.get("batch_ids") if job else None,
            )
            label = self._label(entry)
            agent_info = data.get("agent_info") or {}
            if agent_info.get("wasOn"):
                if agent_info.get("closed"):
                    self._log(f"   🤖 {label}：检测到「Flow 智能体」已开启，已自动关闭恢复常规模式")
                else:
                    self._log(f"   ⚠️ {label}：检测到「Flow 智能体」已开启但未能自动关闭，请检查页面")
            verify = data.get("verify") or {}
            vc = {"name": 0, "count": 0, "registry": 0}
            for p in ok_paths:
                k = verify.get(p)
                if k in vc:
                    vc[k] += 1
            how = []
            if vc["name"]:
                how.append(f"按文件名确认 {vc['name']}")
            if vc["count"]:
                how.append(f"按新增图块数确认 {vc['count']}")
            if vc["registry"]:
                how.append(f"之前已确认上传 {vc['registry']}")
            if "page_images_before" in data:
                how.append(f"Flow 图片数 {data.get('page_images_before')}→{data.get('page_images_after', data.get('page_images_before'))}")
            how_txt = f"（{'；'.join(how)}）" if how else ""
            if failed:
                self._log(f"   ❌ {label}：成功 {len(ok_paths)} 张，失败 {len(failed)} 张：" + "、".join(Path(p).name for p in failed) + how_txt)
            else:
                self._log(f"   ✅ {label}：{len(ok_paths)} 张全部上传成功{how_txt}")
        elif action == "run_tasks_response":
            data = msg.get("data") or {}
            b = self._batch(data.get("batch_id"))
            if not b:
                return
            if msg.get("success"):
                b["run_state"] = "生成中"
                if getattr(self, "_flow_rolling_mode", False) and hasattr(self, "_touch_rolling_run_watchdog"):
                    self._touch_rolling_run_watchdog(b.get("cid"), b["id"], phase="generating")
                self._log(f"🚀 {b['short']} 已被 {self._label(b)} 接收（{data.get('count')} 个任务），开始生成")
            else:
                err_txt = str(msg.get("error") or "插件拒绝接收任务")
                err_code = str(msg.get("error_code") or data.get("error_code") or "").strip().upper()
                is_muse_batch = (b.get("engine") == "muse") or (str(msg.get("platform") or "").lower() == "muse")
                is_gemini_batch = (b.get("engine") == "gemini") or (str(msg.get("platform") or "").lower() in ("gemini", "gemini_music"))
                if is_gemini_batch and (
                    err_code == "NOT_LOGGED_IN"
                    or msg.get("logged_in") is False
                    or data.get("logged_in") is False
                ):
                    b["run_state"] = "未登录跳过"
                    b["_rolling_fails_accounted"] = True
                    if hasattr(self, "_handle_gemini_account_unavailable"):
                        self._handle_gemini_account_unavailable(
                            b.get("cid"),
                            kind="NOT_LOGGED_IN",
                            reason=err_txt,
                            failed_batch=b,
                        )
                    self._schedule_refresh()
                    return
                if is_gemini_batch and ("正在执行" in err_txt) and b.get("run_state") == "已发送":
                    b["run_state"] = "未开始"
                    self._log(f"⏳ {b['short']}：Gemini 浏览器正在收尾上一条任务，2.5 秒后自动重试派发...")
                    QTimer.singleShot(2500, lambda e=self.plan.get(b["cid"]): e and self._dispatch_next(e))
                    self._schedule_refresh()
                    return
                if is_muse_batch and (
                    err_code == "NOT_LOGGED_IN"
                    or msg.get("logged_in") is False
                    or data.get("logged_in") is False
                ):
                    b["run_state"] = "未登录跳过"
                    b["_rolling_fails_accounted"] = True
                    if hasattr(self, "_handle_muse_account_unavailable"):
                        self._handle_muse_account_unavailable(
                            b.get("cid"),
                            kind="NOT_LOGGED_IN",
                            reason=err_txt,
                            failed_batch=b,
                        )
                    self._schedule_refresh()
                    return
                if is_muse_batch and "正在执行上一条任务" in err_txt and b.get("run_state") == "已发送":
                    b["run_state"] = "未开始"
                    self._log(f"⏳ {b['short']}：Muse 浏览器正在收尾上一条任务，2.5 秒后自动重试派发...")
                    QTimer.singleShot(2500, lambda e=self.plan.get(b["cid"]): e and self._dispatch_next(e))
                    self._schedule_refresh()
                    return
                b["run_state"] = "发送失败"
                self._log(f"❌ {b['short']} 发送失败：{err_txt}")
                if getattr(self, "_flow_rolling_mode", False):
                    if hasattr(self, "_clear_rolling_run_watchdog"):
                        self._clear_rolling_run_watchdog(b.get("cid"))
                    if hasattr(self, "_mark_rolling_client_error"):
                        self._mark_rolling_client_error(b.get("cid"))
                    if hasattr(self, "_record_rolling_failures_for_batches"):
                        self._record_rolling_failures_for_batches([b], default_reason=f"发送任务失败: {err_txt}")
                    if hasattr(self, "_recheck_rolling_slots_soon"):
                        self._recheck_rolling_slots_soon()
                    if is_muse_batch and hasattr(self, "_retire_flow_rolling_client"):
                        self._retire_flow_rolling_client(b.get("cid"), reason=f"Muse 发送任务失败({err_txt})", close_browser=True, allow_requeue=False)
                        self._schedule_refresh()
                        return
                    if is_gemini_batch and hasattr(self, "_retire_flow_rolling_client"):
                        self._retire_flow_rolling_client(b.get("cid"), reason=f"Gemini 发送任务失败({err_txt})", close_browser=True, allow_requeue=False)
                        self._schedule_refresh()
                        return
                QTimer.singleShot(500, lambda e=self.plan.get(b["cid"]): e and self._dispatch_next(e))
            self._schedule_refresh()
        elif action == "clear_tasks_response":
            label = self._label_for_client_id(payload.get("client_id", ""))
            data = msg.get("data", {}) or {}
            if msg.get("success"):
                self._log(f"✅ 已清空插件任务（{data.get('cleared', 0)} 个）: {label}")
            else:
                self._log(f"❌ 清空插件任务失败: {label} - {msg.get('error', '')}")
        elif action == "clear_media_response":
            label = self._label_for_client_id(payload.get("client_id", ""))
            data = msg.get("data", {}) or {}
            before, after = data.get("before", "?"), data.get("after", "?")
            note = data.get("note")
            if msg.get("success") and data.get("skipped"):
                self._log(f"🛡️ 已跳过清空: {label}（{note or 'Google Vids 页面，不清理 Vids 媒体'}）")
            elif msg.get("success"):
                self._log(f"✅ 已清空 Flow 媒体: {label}" + (f"（{note}）" if note else f"（{before} → {after}）"))
            else:
                self._log(f"❌ 清空 Flow 媒体失败: {label} - {msg.get('error', '')}（{before} → {after}）")

    def _batch(self, bid):
        return next((b for b in self.batches if b["id"] == bid), None)
