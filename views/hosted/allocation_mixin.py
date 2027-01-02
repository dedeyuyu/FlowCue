# -*- coding: utf-8 -*-
"""步骤 1：后台拆批 + 低积分账号优先的任务分配。

由 HostedModeWidget 通过多重继承组合使用，方法内的 self 即 HostedModeWidget 实例。"""
from views.hosted.common import *  # noqa: F401,F403
from views.hosted.common import logger  # noqa: F401


def _collect_task_image_paths(task: dict) -> list[str]:
    paths: list[str] = []
    if not isinstance(task, dict):
        return paths
    for key in ("local_image_path", "end_local_image_path"):
        p = str(task.get(key) or "").strip()
        if p and p not in paths:
            paths.append(p)
    for rf in (task.get("reference_images") or []):
        rp = str((rf.get("local_image_path") or rf.get("path") or "") if isinstance(rf, dict) else rf or "").strip()
        if rp and rp not in paths:
            paths.append(rp)
    return paths


class AllocationMixin:
    def _points_of(self, task):
        from models.config_manager import ConfigManager
        cm = getattr(self.mw, "config_manager", None)
        d = task.get("duration", 6)
        m = task.get("model")
        res = task.get("resolution") or task.get("_resolution_label")
        if cm:
            return cm.get_points_for_duration(d, model=m, resolution=res)
        if ConfigManager.is_free_video_model(m):
            return 0
        if ConfigManager.is_veo_3_1_lite_ultra_model(m):
            return 5
        if ConfigManager.is_veo_3_1_lite_model(m):
            return 10
        return ConfigManager.omni_1_2_points_for_duration(d, resolution=res)

    def _collect_project_items(self, all_projects):
        """返回 ([(项目路径, 显示名), ...], 错误列表)。"""
        ws = self._target_workspace() if hasattr(self, "_target_workspace") else None
        detail = ws.detail_widget if ws is not None else self.mw.detail_widget
        lst = ws.list_projects if ws is not None else self.mw.list_projects
        ws_label = f"【{ws.workspace_name}】" if ws is not None else "「项目管理」"
        prev = detail.project_path if detail else None
        if all_projects:
            items = []
            if lst is not None:
                for i in range(lst.count()):
                    it = lst.item(i)
                    if it.checkState() == Qt.CheckState.Checked:
                        items.append((it.data(Qt.ItemDataRole.UserRole), it.text().replace("●", "").strip()))
        else:
            if not prev:
                return [], [f"请先在{ws_label}中打开一个项目"]
            cur = lst.currentItem() if lst is not None else None
            items = [(str(prev), cur.text().replace("●", "").strip() if cur else Path(prev).name)]
        return [(p, l) for p, l in items if p], []

    def _results_to_batches(self, results):
        """把拆批结果 [(path, label, res), ...] 转成托管批次结构，返回 (批次列表, 错误列表)。"""
        result, errors = [], []
        for path, label, res in results:
            if res.get("error"):
                if res.get("level") != "info":
                    errors.append(f"{label}：{res['error']}")
                continue
            for n, batch in enumerate(res["batches"], start=1):
                tasks, images, segs = [], [], []
                for t in batch:
                    segs.append(t.get("_original_index", 0))
                    clean = {k: v for k, v in t.items() if not k.startswith("_")}
                    clean["_mode_overridden"] = bool(t.get("_mode_overridden"))
                    tasks.append(clean)
                    for p in _collect_task_image_paths(clean):
                        if p not in images:
                            images.append(p)
                pts = sum(self._points_of(t) for t in tasks)
                pid = Path(path).name
                result.append({
                    "id": self._make_batch_id(f"{pid}#B{n}"), "short": f"{label.split()[0] if label else pid}-第{n}批",
                    "project_path": str(path), "project_label": label, "batch_no": n,
                    "tasks": tasks, "seg_indices": segs, "images": images, "points": pts,
                    "cid": None, "email": "", "to_low": False,
                    "upload_state": "未上传", "upload_failed": {},
                    "run_state": "未开始", "ok": 0, "fail": 0, "done_paths": set(), "fail_msgs": {},
                })
        return result, errors

    def _planner_open_project(self):
        """当前所选工作区中打开的项目：先落盘，并带上界面上的实时选择。"""
        ws = self._target_workspace() if hasattr(self, "_target_workspace") else None
        detail = ws.detail_widget if ws is not None else self.mw.detail_widget
        if not detail or not detail.project_path or not detail.project_model:
            return None
        try:
            detail.project_model.save()
        except Exception:
            pass
        overrides = detail.get_live_batch_overrides() if hasattr(detail, "get_live_batch_overrides") else {}
        return (str(detail.project_path), overrides)

    def _collect_project_batches(self, all_projects):
        """同步版本（保留兼容）：调用与项目管理完全相同的拆批逻辑，返回 (批次列表, 错误列表)。"""
        from services.batch_planner import compute_project_batches
        from models.project_model import ProjectModel
        items, errors = self._collect_project_items(all_projects)
        if errors:
            return [], errors
        open_proj = self._planner_open_project()
        tm = getattr(self.mw, "template_manager", None)
        cm = getattr(self.mw, "config_manager", None)
        results = []
        for path, label in items:
            kwargs = dict(open_proj[1]) if open_proj and open_proj[0] == str(path) else {}
            try:
                res = compute_project_batches(ProjectModel(Path(path)), path, tm, cm, **kwargs)
            except Exception as e:
                res = {"batches": [], "skipped": 0, "error": f"拆批异常：{e}"}
            results.append((str(path), label, res))
        return self._results_to_batches(results)

    def on_allocate(self, all_projects, *, silent: bool = False, restrict_cids: set | None = None, on_allocated_cb=None):
        self._flush_pending_settings()
        self._last_alloc_all_projects = bool(all_projects)
        if self._busy():
            if not silent:
                QMessageBox.warning(self, "提示", "正在上传或生成中，请先停止后再重新分配。")
            if on_allocated_cb:
                on_allocated_cb(False, "busy")
            return
        clients = self._clients()
        other_busy = self._other_channel_busy_cids() if hasattr(self, "_other_channel_busy_cids") else set()
        if other_busy:
            clients = [c for c in clients if c.get("client_id") not in other_busy]
        if restrict_cids:
            clients = [c for c in clients if c.get("client_id") in restrict_cids]
        is_muse = hasattr(self, "_is_muse_engine") and self._is_muse_engine()
        is_gemini = hasattr(self, "_is_gemini_engine") and self._is_gemini_engine()
        is_vids = hasattr(self, "_active_hosted_engine") and self._active_hosted_engine() == "vids"
        is_dual = hasattr(self, "_is_dual_flow_vids_engine") and self._is_dual_flow_vids_engine()
        if is_vids:
            if not clients:
                if not silent:
                    QMessageBox.information(
                        self, "提示",
                        "当前没有已连接的 Google Vids 浏览器。\n请打开 Google Vids 文档页（https://docs.google.com/videos/）或使用「单窗并发」自动拉起 Vids分组 浏览器。"
                    )
                if on_allocated_cb:
                    on_allocated_cb(False, "no_clients")
                return
            known = [c for c in clients if not c.get("secondary_tab") and self._is_vids_client_available(c)[0]]
            if not known:
                if not silent:
                    QMessageBox.information(
                        self, "提示",
                        "当前没有本月可用的 Vids 浏览器（已连接的账号均已标记本月次数已满，月末自动解锁）。\n"
                        "可在「🌐 浏览器管理」右键清除 Vids 本月已满标记。"
                    )
                if on_allocated_cb:
                    on_allocated_cb(False, "no_available_vids")
                return
        elif not clients:
            if is_dual and hasattr(self, "_get_vids_clients_from_server"):
                v_avail = [c for c in self._get_vids_clients_from_server() if self._is_vids_client_available(c)[0]]
                if v_avail:
                    self._dual_phase = "vids"
                    self._log("🌊→🎥 当前无在线 Flow 浏览器，检测到可用 Vids 浏览器，自动切入 Vids 阶段分配！")
                    is_vids = True
                    clients = v_avail
                    known = v_avail
                else:
                    if not silent:
                        QMessageBox.information(self, "提示", "当前没有已连接的 Flow 或可用 Vids 浏览器。")
                    if on_allocated_cb:
                        on_allocated_cb(False, "no_clients")
                    return
            else:
                if not silent:
                    if is_muse:
                        QMessageBox.information(self, "提示", "当前没有已连接的 Muse 浏览器。\n请打开 https://muse.ai/thread/new 或使用「🎨 单窗并发」自动拉起 Muse分组 浏览器。")
                    elif is_gemini:
                        QMessageBox.information(self, "提示", "当前没有已连接的 Gemini 浏览器。\n请打开 https://gemini.google.com/app 或使用「💎 单窗并发」自动拉起 Gemini分组 浏览器。")
                    else:
                        QMessageBox.information(self, "提示", "当前没有已连接的浏览器。")
                if on_allocated_cb:
                    on_allocated_cb(False, "no_clients")
                return
        if is_gemini:
            known = [
                c for c in clients
                if not c.get("secondary_tab") and self._is_gemini_client_available(c)[0]
            ]
            if not known:
                if not silent:
                    QMessageBox.information(
                        self, "提示",
                        "当前没有可用的 Gemini 浏览器（已连接的账号均处于冷却期、正在生成音乐或未登录 Gemini）。\n"
                        "可在「🌐 浏览器管理」右键清除冷却标记，或更换未冷却账号。"
                    )
                if on_allocated_cb:
                    on_allocated_cb(False, "no_available_gemini")
                return
        elif is_muse:
            known = [
                c for c in clients
                if not c.get("secondary_tab") and self._is_muse_client_available(c)[0]
            ]
            if not known:
                if not silent:
                    QMessageBox.information(
                        self, "提示",
                        "当前没有可用的 Muse 浏览器（已连接的账号均处于冷却期或未登录 Muse）。\n"
                        "可在「🌐 浏览器管理」右键清除冷却标记，或更换未冷却账号。"
                    )
                if on_allocated_cb:
                    on_allocated_cb(False, "no_available_muse")
                return
        elif not is_vids:
            known = [c for c in clients if c.get("points_known") and not c.get("secondary_tab")]
            if not known:
                if is_dual and hasattr(self, "_get_vids_clients_from_server"):
                    v_avail = [c for c in self._get_vids_clients_from_server() if self._is_vids_client_available(c)[0]]
                    if v_avail:
                        self._dual_phase = "vids"
                        self._log("🌊→🎥 当前没有已读取积分的 Flow 浏览器，自动切入 Vids 阶段分配！")
                    else:
                        if not silent:
                            QMessageBox.information(self, "提示", "还没有读取到任何 Flow 浏览器的积分，且没有可用的 Vids 浏览器。")
                        if on_allocated_cb:
                            on_allocated_cb(False, "no_known_points")
                        return
                else:
                    if not silent:
                        QMessageBox.information(self, "提示", "还没有读取到任何浏览器的积分，请先点击「刷新积分」。")
                    if on_allocated_cb:
                        on_allocated_cb(False, "no_known_points")
                    return

        items, errors = self._collect_project_items(all_projects)
        if errors or not items:
            if not silent:
                QMessageBox.information(self, "提示", "\n".join(errors) if errors else "没有勾选任何项目。")
            if on_allocated_cb:
                on_allocated_cb(False, "\n".join(errors) if errors else "no_items")
            return
        old_th = getattr(self, "_planner_thread", None)
        if old_th is not None:
            try:
                if old_th.isRunning():
                    return
            except RuntimeError:
                pass
            self._planner_thread = None

        self._alloc_opts = {
            "silent": bool(silent),
            "restrict_cids": set(restrict_cids) if restrict_cids else None,
            "on_allocated_cb": on_allocated_cb,
        }

        # 拆批放到后台线程执行，界面不卡；完成后回到主线程继续分配
        from services.batch_planner import ProjectBatchPlannerThread
        self._set_allocate_buttons_enabled(False)
        self._log(f"⏳ 正在后台拆批（{len(items)} 个项目），界面可继续操作…")
        th = ProjectBatchPlannerThread(items, getattr(self.mw, "template_manager", None),
                                       getattr(self.mw, "config_manager", None),
                                       open_project=self._planner_open_project(), parent=self)
        th.progress_signal.connect(lambda n, total, label: self.lbl_summary.setText(f"⏳ 拆批中 {n}/{total}：{label}"))
        th.finished_signal.connect(self._on_planner_finished)

        def _on_planner_thread_done(t=th):
            if getattr(self, "_planner_thread", None) is t:
                self._planner_thread = None
            try:
                t.deleteLater()
            except RuntimeError:
                pass

        th.finished.connect(_on_planner_thread_done)
        self._planner_thread = th
        th.start()

    def _set_allocate_buttons_enabled(self, on):
        for b in (getattr(self, "btn_alloc_current", None), getattr(self, "btn_alloc_all", None)):
            if b is not None:
                b.setEnabled(on)

    def _on_planner_finished(self, results):
        self._set_allocate_buttons_enabled(True)
        self._planner_thread = None
        opts = getattr(self, "_alloc_opts", None) or {}
        self._alloc_opts = None
        silent = bool(opts.get("silent"))
        restrict_cids = opts.get("restrict_cids")
        on_allocated_cb = opts.get("on_allocated_cb")

        batches, errors = self._results_to_batches(results)
        if errors:
            self._log("⚠️ 以下项目未能拆批：\n  " + "\n  ".join(errors))
        if not batches:
            self._schedule_refresh()
            if not silent:
                QMessageBox.information(self, "提示", "没有需要生成的批次。\n\n" + ("\n".join(errors[:8]) if errors else "所有分句都已生成。"))
            if on_allocated_cb:
                on_allocated_cb(False, "no_batches")
            return
        if self._busy():
            if not silent:
                QMessageBox.warning(self, "提示", "拆批期间已开始上传或生成，本次分配已取消。")
            if on_allocated_cb:
                on_allocated_cb(False, "busy")
            return
        is_muse = hasattr(self, "_is_muse_engine") and self._is_muse_engine()
        is_gemini = hasattr(self, "_is_gemini_engine") and self._is_gemini_engine()
        is_vids = hasattr(self, "_active_hosted_engine") and self._active_hosted_engine() == "vids"
        other_busy = self._other_channel_busy_cids() if hasattr(self, "_other_channel_busy_cids") else set()
        if is_vids:
            avail_vids = [
                c for c in self._clients()
                if not c.get("secondary_tab") and c.get("client_id") not in other_busy and self._is_vids_client_available(c)[0]
            ]
            if restrict_cids:
                avail_vids = [c for c in avail_vids if c.get("client_id") in restrict_cids]
            if not avail_vids:
                if not silent:
                    QMessageBox.information(self, "提示", "当前没有本月可用的 Vids 浏览器（可能已标记本月已满或已断开连接）。")
                if on_allocated_cb:
                    on_allocated_cb(False, "no_available_vids")
                return
            self._allocate_vids_batches(batches, avail_vids)
            if on_allocated_cb:
                on_allocated_cb(bool(self.batches), self.batches)
            return
        if is_gemini:
            avail_gemini = [
                c for c in self._clients()
                if not c.get("secondary_tab") and c.get("client_id") not in other_busy and self._is_gemini_client_available(c)[0]
            ]
            if restrict_cids:
                avail_gemini = [c for c in avail_gemini if c.get("client_id") in restrict_cids]
            if not avail_gemini:
                if not silent:
                    QMessageBox.information(self, "提示", "当前没有可用的未冷却 Gemini 浏览器，请确认登录状态后重新分配。")
                if on_allocated_cb:
                    on_allocated_cb(False, "no_available_gemini")
                return
            self._allocate_gemini_batches(batches, avail_gemini)
            if on_allocated_cb:
                on_allocated_cb(bool(self.batches), self.batches)
            return
        if is_muse:
            avail_muse = [
                c for c in self._clients()
                if not c.get("secondary_tab") and c.get("client_id") not in other_busy and self._is_muse_client_available(c)[0]
            ]
            if restrict_cids:
                avail_muse = [c for c in avail_muse if c.get("client_id") in restrict_cids]
            if not avail_muse:
                if not silent:
                    QMessageBox.information(self, "提示", "当前没有可用的未冷却 Muse 浏览器，请确认登录状态后重新分配。")
                if on_allocated_cb:
                    on_allocated_cb(False, "no_available_muse")
                return
            self._allocate_muse_batches(batches, avail_muse)
            if on_allocated_cb:
                on_allocated_cb(bool(self.batches), self.batches)
            return
        known = [c for c in self._clients() if c.get("points_known") and not c.get("secondary_tab") and c.get("client_id") not in other_busy]
        if restrict_cids:
            known = [c for c in known if c.get("client_id") in restrict_cids]
        if not known:
            if not silent:
                QMessageBox.information(self, "提示", "浏览器已断开或未读取到积分，请刷新积分后重新分配。")
            if on_allocated_cb:
                on_allocated_cb(False, "no_known_points")
            return
        self._allocate_batches(batches, known)
        if on_allocated_cb:
            on_allocated_cb(bool(self.batches), self.batches)

    def _allocate_vids_batches(self, batches, avail_clients):
        """Google Vids 分配算法（不检测实时额度、不计任务时长）：
        - 按「每项目独立一批」拆包，严禁把多个项目的任务混进同一个批次（防止同步预设/图片/归位路径串台及重复分配）；
        - 对 (project_path, seg_idx) 严格去重，确保同一任务绝不重复分配；
        - 每个本月可用普通账号最多分配 25 个任务（Pro 账号 150 个），可跨多个单项目批次凑满；
        - 只有分配满额（25/150 个）的账号才会在开始执行时标记「本月已满」，未满额不冷却！
        """
        ordered_clients = sorted(
            avail_clients,
            key=lambda c: ((self._alias(c) or "").lower(), self._iid(c) or c.get("client_id", "")),
        )
        norm_fn = getattr(self, "_norm_proj_key", lambda p: str(p or "").strip().lower())
        flat_items = []
        seen_keys = set()
        for b in batches:
            pp = str(b.get("project_path") or "")
            norm_pp = norm_fn(pp)
            label = str(b.get("project_label") or Path(pp).name or "项目")
            for t, s in zip(b.get("tasks") or [], b.get("seg_indices") or []):
                key = (norm_pp, int(s))
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                tc = dict(t)
                tc["platform"] = "vids"
                tc["_project_path"] = pp
                tc["_project_label"] = label
                tc["_seg_idx"] = int(s)
                flat_items.append({"project_path": pp, "project_label": label, "task": tc, "seg": int(s)})

        self.plan = {}
        if hasattr(self, "_vids_dispatched_seg_keys"):
            self._vids_dispatched_seg_keys = set()
        new_batches = []
        cursor = 0
        total_items = len(flat_items)
        batch_seq = 0

        for c in ordered_clients:
            if cursor >= total_items:
                break
            limit = self._get_vids_monthly_limit_for_client(c) if hasattr(self, "_get_vids_monthly_limit_for_client") else 25
            limit = max(1, int(limit))
            picked = flat_items[cursor:cursor + limit]
            cursor += len(picked)
            cid = str(c.get("client_id") or "")
            pro_tag = "Pro" if limit >= 100 else "普通"

            # 按项目分组，保证每个批次 b 严格只属于 1 个项目！
            groups_order = []
            groups_map: dict[str, list[dict]] = {}
            for it in picked:
                pp_k = it["project_path"]
                if pp_k not in groups_map:
                    groups_order.append(pp_k)
                    groups_map[pp_k] = []
                groups_map[pp_k].append(it)

            assigned_batch_ids = []
            for pp_k in groups_order:
                items_p = groups_map[pp_k]
                tasks_p = [x["task"] for x in items_p]
                segs_p = [x["seg"] for x in items_p]
                lbl_p = items_p[0]["project_label"]
                pid_short = Path(pp_k).name if pp_k else "vids"
                imgs_p = []
                for t in tasks_p:
                    for p in _collect_task_image_paths(t):
                        if p not in imgs_p:
                            imgs_p.append(p)
                batch_seq += 1
                b_obj = {
                    "id": self._make_batch_id(f"{pid_short}#VB{batch_seq}"),
                    "short": f"Vids-{lbl_p.split()[0] if lbl_p else pid_short}({len(tasks_p)}个)",
                    "project_path": pp_k,
                    "project_label": lbl_p,
                    "batch_no": batch_seq,
                    "tasks": tasks_p,
                    "seg_indices": segs_p,
                    "images": imgs_p,
                    "points": 0,
                    "engine": "vids",
                    "vids_limit": limit,
                    "cid": cid,
                    "email": self._email(c),
                    "iid": self._iid(c),
                    "who": self._who(c),
                    "to_low": False,
                    "upload_state": "成功",
                    "upload_failed": {},
                    "run_state": "未开始",
                    "ok": 0,
                    "fail": 0,
                    "done_paths": set(),
                    "fail_msgs": {},
                }
                new_batches.append(b_obj)
                assigned_batch_ids.append(b_obj["id"])
                if hasattr(self, "_vids_dispatched_seg_keys"):
                    for s_i in segs_p:
                        self._vids_dispatched_seg_keys.add((norm_fn(pp_k), int(s_i)))

            self.plan[cid] = {
                "cid": cid,
                "email": self._email(c),
                "iid": self._iid(c),
                "who": self._who(c),
                "points": 0,
                "vids_limit": limit,
                "low": False,
                "engine": "vids",
                "batch_ids": assigned_batch_ids,
            }
            full_note = "满额将标本月已满" if len(picked) >= limit else f"未满({len(picked)}/{limit})不标冷却"
            self._log(
                f"🎥 [Vids 分配] {self._label(c)}（{pro_tag} · 上限{limit}/月）← 已分配 {len(picked)} 个任务"
                f"（按 {len(assigned_batch_ids)} 个独立项目批次拆分 · {full_note}）"
            )

        unassigned = total_items - cursor
        if unassigned > 0:
            self._log(f"⚠️ [Vids 分配] 本批可用 Vids 账号已满额分配，尚余 {unassigned} 个任务未分配（可开启更多可用 Vids 账号后再刷）")

        self.batches = new_batches
        self._schedule_refresh()
        self._log(
            f"🎥 Vids 分配完成：共分配 {cursor}/{total_items} 个任务（{len(new_batches)} 个单项目批次）至 {len(self.plan)} 个 Vids 浏览器"
            "（严禁跨项目混批、严禁重复；仅满额账号标本月已满）"
        )

    def _allocate_muse_batches(self, batches, avail_clients):
        """Muse 口播引擎分配算法：单号严格串行每次 1 条分镜，免 Flow 预传图，直写目标路径（免归位），轮询均分到可用 Muse 浏览器。"""
        ordered_clients = sorted(
            avail_clients,
            key=lambda c: ((self._alias(c) or "").lower(), self._iid(c) or c.get("client_id", "")),
        )
        self.plan = {}
        new_batches = []
        batch_counter: dict[str, int] = {}
        rr_idx = 0

        for b in batches:
            pp = str(b.get("project_path") or "")
            label = str(b.get("project_label") or Path(pp).name or "项目")
            pid = Path(pp).name if pp else (label or "muse")
            is_ext = bool(b.get("_external_batch"))
            for t, seg in zip(b.get("tasks") or [], b.get("seg_indices") or []):
                c = ordered_clients[rr_idx % len(ordered_clients)]
                rr_idx += 1
                cid = str(c.get("client_id") or "")
                batch_counter[pp] = batch_counter.get(pp, 0) + 1
                seq = batch_counter[pp]

                task_copy = dict(t)
                dl_path = str(task_copy.get("download_path") or task_copy.get("target_video_path") or "").strip()
                if dl_path:
                    task_copy["target_video_path"] = dl_path
                    task_copy["download_path"] = dl_path
                task_copy["is_talking_head"] = True
                task_copy["platform"] = "muse"
                task_copy["segment_name"] = Path(dl_path).stem if dl_path else f"seg_{int(seg) + 1:02d}"

                imgs = _collect_task_image_paths(task_copy)
                mb = {
                    "id": self._make_batch_id(f"{pid}#M{seq}"),
                    "short": f"{label.split()[0] if label else pid}-#{int(seg) + 1}",
                    "project_path": pp,
                    "project_label": label,
                    "batch_no": seq,
                    "tasks": [task_copy],
                    "seg_indices": [int(seg)],
                    "images": imgs,
                    "points": 0,
                    "engine": "muse",
                    "cid": cid,
                    "email": self._email(c),
                    "iid": self._iid(c),
                    "who": self._who(c),
                    "to_low": False,
                    "upload_state": "成功",
                    "upload_failed": {},
                    "run_state": "未开始",
                    "ok": 0,
                    "fail": 0,
                    "done_paths": set(),
                    "fail_msgs": {},
                    "_external_batch": is_ext,
                }
                e = self.plan.setdefault(
                    cid,
                    {
                        "cid": cid,
                        "email": self._email(c),
                        "iid": self._iid(c),
                        "who": self._who(c),
                        "points": 0,
                        "low": False,
                        "engine": "muse",
                        "batch_ids": [],
                    },
                )
                e["batch_ids"].append(mb["id"])
                new_batches.append(mb)

        self.batches = new_batches
        self._log(
            f"🎨 Muse 口播分配完成：共 {len(new_batches)} 条分镜任务（免预上传 · 直存目标路径免归位），"
            f"轮询分配给 {len(self.plan)} 个可用 Muse 浏览器（单号串行连刷至冷却，遇额度耗尽自动故障转移）"
        )
        self._schedule_refresh()

    def _allocate_gemini_batches(self, batches, avail_clients):
        """Gemini 创作视频分配算法：单号严格串行每次 1 条分镜，免预上传，直存目标路径（免归位），轮询均分到可用 Gemini 浏览器。"""
        ordered_clients = sorted(
            avail_clients,
            key=lambda c: ((self._alias(c) or "").lower(), self._iid(c) or c.get("client_id", "")),
        )
        self.plan = {}
        new_batches = []
        batch_counter: dict[str, int] = {}
        rr_idx = 0

        for b in batches:
            pp = str(b.get("project_path") or "")
            label = str(b.get("project_label") or Path(pp).name or "项目")
            pid = Path(pp).name if pp else (label or "gemini")
            is_ext = bool(b.get("_external_batch"))
            for t, seg in zip(b.get("tasks") or [], b.get("seg_indices") or []):
                c = ordered_clients[rr_idx % len(ordered_clients)]
                rr_idx += 1
                cid = str(c.get("client_id") or "")
                batch_counter[pp] = batch_counter.get(pp, 0) + 1
                seq = batch_counter[pp]

                task_copy = dict(t)
                dl_path = str(task_copy.get("download_path") or task_copy.get("target_video_path") or "").strip()
                if dl_path:
                    task_copy["target_video_path"] = dl_path
                    task_copy["download_path"] = dl_path
                task_copy["is_talking_head"] = True
                task_copy["platform"] = "gemini"
                task_copy["video_format"] = "video"
                task_copy["segment_name"] = Path(dl_path).stem if dl_path else f"seg_{int(seg) + 1:02d}"

                imgs = _collect_task_image_paths(task_copy)
                gb = {
                    "id": self._make_batch_id(f"{pid}#G{seq}"),
                    "short": f"{label.split()[0] if label else pid}-#{int(seg) + 1}",
                    "project_path": pp,
                    "project_label": label,
                    "batch_no": seq,
                    "tasks": [task_copy],
                    "seg_indices": [int(seg)],
                    "images": imgs,
                    "points": 0,
                    "engine": "gemini",
                    "cid": cid,
                    "email": self._email(c),
                    "iid": self._iid(c),
                    "who": self._who(c),
                    "to_low": False,
                    "upload_state": "成功",
                    "upload_failed": {},
                    "run_state": "未开始",
                    "ok": 0,
                    "fail": 0,
                    "done_paths": set(),
                    "fail_msgs": {},
                    "_external_batch": is_ext,
                }
                e = self.plan.setdefault(
                    cid,
                    {
                        "cid": cid,
                        "email": self._email(c),
                        "iid": self._iid(c),
                        "who": self._who(c),
                        "points": 0,
                        "low": False,
                        "engine": "gemini",
                        "batch_ids": [],
                    },
                )
                e["batch_ids"].append(gb["id"])
                new_batches.append(gb)

        self.batches = new_batches
        self._log(
            f"💎 Gemini 创作视频分配完成：共 {len(new_batches)} 条分镜任务（免预上传 · 直存目标路径免归位），"
            f"轮询分配给 {len(self.plan)} 个可用 Gemini 浏览器（单号串行连刷至冷却，遇额度耗尽自动故障转移）"
        )
        self._schedule_refresh()

    def load_external_batches(self, raw_batches, *, browser_group_name: str = "", source_label: str = "合拍人物生成"):
        """从外部工作台（如「制作合成 · 合拍人物反应」）注入独立批次到全局托管，复用完整的 Flow 分组调度。"""
        if self._busy():
            QMessageBox.warning(self, "提示", "全局托管当前正在运行上传或生成，请先等待结束或停止后再导入新批次。")
            return False

        # 如果指定了浏览器分组，先同步下拉框选中该分组
        if browser_group_name and hasattr(self, "combo_browser_group"):
            idx = self.combo_browser_group.findData(browser_group_name)
            if idx < 0:
                idx = self.combo_browser_group.findText(browser_group_name)
            if idx >= 0:
                self.combo_browser_group.setCurrentIndex(idx)

        formatted = []
        for idx, rb in enumerate(raw_batches or [], start=1):
            tasks = list(rb.get("tasks") or [])
            if not tasks:
                continue
            images = []
            for t in tasks:
                for p in _collect_task_image_paths(t):
                    if p not in images:
                        images.append(p)
            pts = sum(self._points_of(t) for t in tasks)
            formatted.append({
                "id": self._make_batch_id(f"duet#B{idx}"),
                "short": f"{source_label}-第{idx}批",
                "project_path": "",
                "project_label": source_label,
                "batch_no": idx,
                "tasks": tasks,
                "seg_indices": [int(t.get("segment_index", i + 1)) - 1 for i, t in enumerate(tasks)],
                "images": images,
                "points": pts,
                "cid": None,
                "email": "",
                "to_low": False,
                "upload_state": "未上传",
                "upload_failed": {},
                "run_state": "未开始",
                "ok": 0,
                "fail": 0,
                "done_paths": set(),
                "fail_msgs": {},
                "_external_batch": True,
            })

        if not formatted:
            QMessageBox.information(self, "提示", "没有可发送给全局托管的待生成人物任务。")
            return False

        other_busy = self._other_channel_busy_cids() if hasattr(self, "_other_channel_busy_cids") else set()
        known = [c for c in self._clients() if c.get("points_known") and not c.get("secondary_tab") and c.get("client_id") not in other_busy]
        if known:
            self._allocate_batches(formatted, known)
            self._log(f"🎭 已接收来自「{source_label}」的 {len(formatted)} 个批次并自动分配到当前已连接浏览器。")
        else:
            self.batches = formatted
            self._schedule_refresh()
            self._log(
                f"🎭 已载入来自「{source_label}」的 {len(formatted)} 个批次（共 {sum(len(b['tasks']) for b in formatted)} 条任务）。"
                f"请先点击「🔌 开始识别浏览器」或「🚀 按所选分组一键开浏览器并刷分」，随后点步骤 2/3 开始生成！"
            )
        return True

    def _allocate_batches(self, batches, known):

        # —— 分配算法（低积分账号优先）——
        # 不再使用固定大小的批次：先把所有待生成分镜打散，再按「剩余积分从低到高」依次为每个浏览器
        # 量身打包一批（不超过该浏览器的剩余积分，也不超过规则设置中的单批积分上限）。
        # 每轮每个浏览器最多分 1 批，多轮循环直到任务分完或没有浏览器还能接得下，
        # 这样 12 / 15 / 30 积分这类低积分号会被优先用满，同时仍保持多浏览器并行。
        cm = getattr(self.mw, "config_manager", None)
        max_batch = int(getattr(cm, "max_batch_points", 50) or 50) if cm else 50
        default_subtasks = int(getattr(cm, "max_subtasks_per_batch", 10)) if cm is not None else 10
        max_subtasks = int(getattr(self, "max_subtasks_per_batch", default_subtasks) or 0)
        if hasattr(self, "spin_max_subtasks"):
            max_subtasks = int(self.spin_max_subtasks.value() or 0)
        acct_cap = (
            self._current_max_points_per_account()
            if hasattr(self, "_current_max_points_per_account")
            else max(0, int(getattr(self, "max_points_per_account", 50) or 0))
        )
        allow_pro_fallback = (
            self._current_allow_pro_fallback()
            if hasattr(self, "_current_allow_pro_fallback")
            else bool(getattr(self, "allow_pro_fallback", True))
        )
        raw_cap = {c["client_id"]: max(0, int(c.get("remaining_points", 0))) for c in known}
        cap = {
            cid: (min(pts, acct_cap) if acct_cap > 0 else pts)
            for cid, pts in raw_cap.items()
        }
        count = {cid: 0 for cid in cap}
        subtask_count = {cid: 0 for cid in cap}
        by_id = {c["client_id"]: c for c in known}
        # 严格按真实剩余积分从小到大排（18~50 分普通免费号永远排在 1000 分 Pro 大号前面！）
        order = sorted(raw_cap.keys(), key=lambda cid: (raw_cap[cid], cid))
        self.plan = {}

        # 打散为分镜池（按项目分组、保持原有顺序）
        proj_order, pools, proj_meta = [], {}, {}
        for b in batches:
            pp = b["project_path"]
            if pp not in pools:
                proj_order.append(pp)
                pools[pp] = []
                proj_meta[pp] = (b["project_label"], b.get("short", ""), bool(b.get("_external_batch")))
            for t, s in zip(b["tasks"], b["seg_indices"]):
                pools[pp].append({"task": t, "seg": s, "pts": self._points_of(t)})
        batch_counter = {pp: 0 for pp in proj_order}

        def make_batch(pp, items):
            batch_counter[pp] += 1
            n = batch_counter[pp]
            items = sorted(items, key=lambda x: x["seg"])
            tasks = [x["task"] for x in items]
            images = []
            for t in tasks:
                for p in _collect_task_image_paths(t):
                    if p not in images:
                        images.append(p)
            label = proj_meta[pp][0]
            is_ext = bool(proj_meta[pp][2]) if len(proj_meta[pp]) > 2 else False
            pid = Path(pp).name if pp else (label or "duet")
            return {
                "id": self._make_batch_id(f"{pid}#B{n}"), "short": f"{label.split()[0] if label else pid}-第{n}批",
                "project_path": pp, "project_label": label, "batch_no": n,
                "tasks": tasks, "seg_indices": [x["seg"] for x in items], "images": images,
                "points": sum(x["pts"] for x in items),
                "cid": None, "email": "", "to_low": False,
                "upload_state": "未上传", "upload_failed": {},
                "run_state": "未开始", "ok": 0, "fail": 0, "done_paths": set(), "fail_msgs": {},
                "_external_batch": is_ext,
            }

        from services.batch_planner import pack_optimal_subset

        def _distinct_imgs_count(items_list):
            imgs = set()
            for x in items_list:
                for p in _collect_task_image_paths(x["task"]):
                    imgs.add(p)
            return len(imgs)

        def _has_free_tasks():
            return any(x["pts"] <= 0 for pool in pools.values() for x in pool)

        def pack(limit, item_limit=0):
            """从分镜池中取出一个项目内、总积分不超过 limit 且子任务数不超过 item_limit 的 0/1 背包最优组合（兼容 0 积分免费模型）。"""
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
                        order_key_fn=lambda x: x["seg"],
                    )
                    # 若启用了首尾帧导致去重图片数超过单批上限，回退到带去重图片上限校验的贪心装包
                    if picked and item_limit > 0 and _distinct_imgs_count(picked) > item_limit:
                        picked, used = [], 0
                        picked_imgs = set()
                        for x in sorted(paid_pool, key=lambda x: (-x["pts"], x["seg"])):
                            if len(picked) >= item_limit:
                                break
                            if used + x["pts"] <= limit:
                                t_imgs = set(_collect_task_image_paths(x["task"]))
                                if len(picked_imgs | t_imgs) > item_limit and picked:
                                    continue
                                picked_imgs |= t_imgs
                                picked.append(x)
                                used += x["pts"]
                elif free_pool:
                    free_cap = item_limit if item_limit > 0 else (max_subtasks if max_subtasks > 0 else 10)
                    picked_imgs = set()
                    for x in sorted(free_pool, key=lambda x: x["seg"]):
                        if len(picked) >= free_cap:
                            break
                        t_imgs = set(_collect_task_image_paths(x["task"]))
                        if item_limit > 0 and len(picked_imgs | t_imgs) > item_limit and picked:
                            continue
                        picked_imgs |= t_imgs
                        picked.append(x)
                if picked:
                    ids = {id(x) for x in picked}
                    pools[pp] = [x for x in pool if id(x) not in ids]
                    return pp, picked
            return None, []

        def assign(b, cid, *, is_pro_fallback: bool = False):
            to_low = self._is_low(by_id[cid])
            cap[cid] = max(0, cap[cid] - b["points"])
            raw_cap[cid] = max(0, raw_cap[cid] - b["points"])
            count[cid] += 1
            subtask_count[cid] += len(b["tasks"])
            c = by_id[cid]
            b["cid"], b["email"], b["to_low"] = cid, self._email(c), to_low
            b["iid"], b["who"] = self._iid(c), self._who(c)
            if is_pro_fallback:
                b["pro_fallback"] = True
            e = self.plan.setdefault(cid, {"cid": cid, "email": self._email(c), "iid": self._iid(c), "who": self._who(c),
                                           "points": int(c.get("remaining_points", 0)),
                                           "low": to_low, "batch_ids": []})
            e["batch_ids"].append(b["id"])

        new_batches = []
        # Pass 1：先按单号上限（默认 ≤50 分）耗尽全部免费普通号，Pro 高积分号首轮也只用 ≤50 分
        progress = True
        while progress and any(pools.values()):
            progress = False
            for cid in order:
                if not any(pools.values()):
                    break
                if max_subtasks > 0 and subtask_count[cid] >= max_subtasks:
                    continue
                rem_items = (max_subtasks - subtask_count[cid]) if max_subtasks > 0 else 0
                limit = min(cap[cid], max_batch)
                if limit <= 0 and not _has_free_tasks():
                    continue
                pp, picked = pack(limit, rem_items)
                if not picked:
                    continue
                b = make_batch(pp, picked)
                assign(b, cid, is_pro_fallback=False)
                new_batches.append(b)
                progress = True

        # Pass 2：仅当所有普通号首轮都已耗尽、仍有未分配任务且允许高积分(Pro)补刀兜底时，按单轮上限轮流补刀
        if allow_pro_fallback and acct_cap > 0 and any(pools.values()):
            progress = True
            while progress and any(pools.values()):
                progress = False
                pro_order = sorted((cid for cid in order if raw_cap[cid] > 0), key=lambda cid: (raw_cap[cid], cid))
                for cid in pro_order:
                    if not any(pools.values()):
                        break
                    if max_subtasks > 0 and subtask_count[cid] >= max_subtasks:
                        continue
                    rem_items = (max_subtasks - subtask_count[cid]) if max_subtasks > 0 else 0
                    limit = min(raw_cap[cid], acct_cap, max_batch)
                    if limit <= 0:
                        continue
                    pp, picked = pack(limit, rem_items)
                    if not picked:
                        continue
                    b = make_batch(pp, picked)
                    assign(b, cid, is_pro_fallback=True)
                    new_batches.append(b)
                    progress = True

        # 剩余没有浏览器接得下的分镜：按单批上限（及子任务上限）打包，标记为未分配
        for pp in proj_order:
            while pools[pp]:
                _, picked = pack(max_batch, max_subtasks)
                if not picked:
                    # 单个分镜就超过单批上限，单独成批
                    picked = [pools[pp].pop(0)]
                new_batches.append(make_batch(pp, picked))

        # 保持项目/批次顺序展示
        new_batches.sort(key=lambda b: (proj_order.index(b["project_path"]), b["batch_no"]))
        batches = new_batches
        self.batches = batches
        un = [b for b in batches if not b["cid"]]
        cap_parts = []
        if acct_cap > 0:
            cap_parts.append(f"单号每轮≤{acct_cap}分" + ("·Pro兜底开" if allow_pro_fallback else "·严格封顶"))
        if max_subtasks > 0:
            cap_parts.append(f"子任务≤{max_subtasks}个")
        cap_hint = f"（{' / '.join(cap_parts)}）" if cap_parts else ""
        self._log(f"✅ 分配完成{cap_hint}：{len(batches)} 批，已分配 {len(batches) - len(un)} 批，"
                  f"涉及 {len(self.plan)} 个浏览器" + (f"；⚠️ {len(un)} 批因积分或上限未分配" if un else ""))
        for b in batches:
            if b["cid"]:
                tags = []
                if b["to_low"]:
                    tags.append("[低积分号]")
                if b.get("pro_fallback"):
                    tags.append("[高积分兜底]")
                tag_s = (" " + " ".join(tags)) if tags else ""
                self._log(f"   {b['short']}（{b['points']} 积分）→ {self._label(b)}{tag_s}")
        self._schedule_refresh()
