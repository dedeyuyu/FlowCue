# -*- coding: utf-8 -*-
"""分句表格（填充 / 编辑 / 增删 / 复制 / 切分 / 保存）及统一模板选择相关方法。

由 ProjectDetailWidget 通过多重继承组合使用，方法内的 self 即 ProjectDetailWidget 实例。"""
from views.project_detail.common import *  # noqa: F401,F403
from views.project_detail.common import logger  # noqa: F401


class SegmentsTableMixin:
    def populate_segments_table(self):
        """Fills QTableWidget with stored Spanish segments and generated prompts."""
        self.table_segments.blockSignals(True)
        self.table_segments.clearContents()
        
        if not self.project_model:
            self.table_segments.setRowCount(0)
            self.table_segments.blockSignals(False)
            return
            
        from services.batch_planner import compose_segment_final_prompt
        segments = self.project_model.spanish_segments
        self.table_segments.setUpdatesEnabled(False)
        self.table_segments.setRowCount(len(segments))
        self._img_list_cache = None
        dirty = False
        
        for idx, seg in enumerate(segments):
            # 智能解析关联首帧图片素材（仅解析文件名，不读取/编码图片，避免界面卡顿）
            img_name, _, _ = self.resolve_segment_image_and_data(idx, seg, with_data=False, use_cache=True)
            if img_name and seg.get("image_name") != img_name:
                seg["image_name"] = img_name
                dirty = True

            # 智能解析关联尾帧图片素材（若启用）
            if getattr(self, "enable_end_frame", False):
                end_img_name, _, _ = self.resolve_segment_end_image_and_data(idx, seg, with_data=False)
                if end_img_name and seg.get("end_image_name") != end_img_name:
                    seg["end_image_name"] = end_img_name
                    dirty = True

            # 0. Index & Icons (📷: 首帧图片, 🧩N: 素材模式多参考图, 🎬: 尾帧图片, ⚙️: 自定义模板/运镜/分辨率)
            has_image = bool(seg.get("image_name"))
            has_end_image = bool(seg.get("end_image_name")) if getattr(self, "enable_end_frame", False) else False
            refs = ProjectModel.get_segment_reference_images(seg)
            eff_mode = self._effective_segment_mode(seg) if hasattr(self, "_effective_segment_mode") else "VIDEO_FRAMES"
            rep_cnt = ProjectModel.get_segment_repeat_count(seg)
            has_custom = bool(seg.get("template_id")) or bool(seg.get("motion_id")) or bool(seg.get("resolution"))
            idx_text = ProjectModel.get_segment_display_label(seg, idx, compact_digits=True)
            if rep_cnt > 1:
                idx_text += f" ×{rep_cnt}"
            if eff_mode == "VIDEO_REFERENCES" and refs:
                idx_text += f" 🧩{len(refs)}"
            elif has_image:
                idx_text += " 📷"
            if has_end_image:
                idx_text += " 🎬"
            if has_custom:
                idx_text += " ⚙️"
            idx_item = QTableWidgetItem(idx_text)
            if refs:
                idx_item.setToolTip("参考图: " + ", ".join(f"#{i} {n}" for i, n in enumerate(refs, 1)))
            idx_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.table_segments.setItem(idx, 0, idx_item)
            
            # 1. Spanish segment text (editable)
            raw_text = seg.get("text", "")
            text = TextProcessor.remove_punctuation(raw_text)
            if text != raw_text:
                seg["text"] = text
                dirty = True
            self.table_segments.setItem(idx, 1, QTableWidgetItem(text))
            
            # Calculate length and duration dynamically
            length = len(text)
            is_edge = (idx == 0 or idx == len(segments) - 1)
            
            # Determine duration label
            if self.config_manager:
                duration_label = self.config_manager.get_duration_label(length, is_edge=is_edge)
                duration_val = self.config_manager.get_duration_for_length(length, is_edge=is_edge)
            else:
                duration_val = 10
                for lim, sec in ((30, 3), (45, 4), (65, 5), (90, 6), (110, 7), (130, 8), (150, 9), (170, 10)):
                    if length <= lim:
                        duration_val = sec
                        break
                duration_label = f"{duration_val}s" if length <= 170 else "超时 (>10s)"
                    
            if seg.get("duration") != duration_val:
                seg["duration"] = duration_val
                dirty = True
                
            # 2. Length (read-only)
            self.table_segments.setItem(idx, 2, QTableWidgetItem(str(length)))
            self.table_segments.item(idx, 2).setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            
            # 3. Duration, Effective Resolution & Estimated Points (read-only)
            eff_res, seg_pts = self._calc_segment_res_and_points(seg, idx, duration_val)
            total_seg_pts = seg_pts * rep_cnt
            if rep_cnt > 1:
                dur_display = (
                    f"{duration_label} · 360p · {total_seg_pts}分(×{rep_cnt})"
                    if eff_res == "360p"
                    else f"{duration_label} · {total_seg_pts}分(×{rep_cnt})"
                )
            else:
                dur_display = f"{duration_label} · 360p · {seg_pts}分" if eff_res == "360p" else f"{duration_label} · {seg_pts}分"
            duration_item = QTableWidgetItem(dur_display)
            duration_item.setData(Qt.ItemDataRole.UserRole, duration_val)
            res_src = "单句指定" if seg.get("resolution") else ("项目规则" if getattr(self.project_model, "selected_resolution", "") else "全局规则")
            rep_tip = f"\n重复生成: {rep_cnt} 次（{', '.join(ProjectModel.get_segment_video_filenames(seg, idx))}）" if rep_cnt > 1 else ""
            duration_item.setToolTip(
                f"时长: {duration_label}\n视频分辨率: {eff_res}（来源: {res_src}）\n"
                f"单次积分: {seg_pts} 积分 · 小计: {total_seg_pts} 积分{rep_tip}"
            )
            duration_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            if "超时" in duration_label:
                duration_item.setForeground(Qt.GlobalColor.red)
            elif eff_res == "360p":
                duration_item.setForeground(QColor("#0284C7"))
            self.table_segments.setItem(idx, 3, duration_item)
            
            # 4. Generated final prompt (read-only, taking segment override or global fallback + optional rework_constraints)
            tpl, motion = self.get_effective_template_and_motion(idx)
            template_content = tpl["content"] if tpl else "{spanish_text}"
            motion_content = motion["content"] if motion else ""
            final_prompt = compose_segment_final_prompt(seg, template_content, motion_content, text)
            prompt_item = QTableWidgetItem(final_prompt)
            prompt_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.table_segments.setItem(idx, 4, prompt_item)
            
            # 5. Single action button (Copy Prompt)
            # 「复制提示词」按钮由 TableButtonDelegate 绘制，这里只放一个占位单元格
            op_item = QTableWidgetItem("")
            op_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.table_segments.setItem(idx, 5, op_item)
            
        # Apply colors for rows based on whether local video exists on disk
        if not hasattr(self, 'copied_rows'):
            self.copied_rows = set()
        self.copied_rows.clear()
            
        videos_dir = self.project_path / "downloads" / "videos" if self.project_path else Path("downloads/videos")
        existing_videos = set()
        try:
            if videos_dir.is_dir():
                with os.scandir(videos_dir) as it:
                    for entry in it:
                        try:
                            if entry.is_file() and entry.stat().st_size > 0:
                                existing_videos.add(entry.name.lower())
                        except OSError:
                            pass
        except OSError:
            pass
        for idx, seg in enumerate(segments):
            if ProjectModel.is_segment_completed_on_disk(seg, idx, existing_videos):
                if not seg.get("copied") or not seg.get("completed"):
                    dirty = True
                seg["copied"] = True
                seg["completed"] = True
                self.copied_rows.add(idx)
                self.change_row_color(idx, copied=True, persist=False)
            else:
                if seg.get("copied") or seg.get("completed"):
                    dirty = True
                seg["copied"] = False
                seg["completed"] = False
                self.change_row_color(idx, copied=False, persist=False)
        self._img_list_cache = None
        # 仅在数据实际变化时才落盘一次（仅查看项目时跳过无意义磁盘写入）
        if dirty:
            try:
                self.project_model.save()
            except Exception:
                pass
            
        self.table_segments.setUpdatesEnabled(True)
        self.table_segments.blockSignals(False)
        self.refresh_project_points_summary()
        self.filter_segments_table()

    def filter_segments_table(self, query=None):
        """Filters the segments table based on search query in segment text or final prompt."""
        if query is None:
            query = self.txt_search.text() if hasattr(self, 'txt_search') else ""
            
        query = str(query).strip().lower()
        
        for row in range(self.table_segments.rowCount()):
            if not query:
                self.table_segments.setRowHidden(row, False)
                continue
                
            # Column 1: Segment text
            text_item = self.table_segments.item(row, 1)
            text_content = text_item.text().lower() if text_item else ""
            
            # Column 4: Final prompt
            prompt_item = self.table_segments.item(row, 4)
            prompt_content = prompt_item.text().lower() if prompt_item else ""
            
            # Match if query appears in segment text or final prompt
            match = (query in text_content) or (query in prompt_content)
            self.table_segments.setRowHidden(row, not match)

    def on_cell_changed(self, row, column):
        """Saves edited segment text, updates character count, duration and prompt columns in the UI."""
        if column != 1:
            return
            
        text_item = self.table_segments.item(row, 1)
        raw_text = text_item.text().strip() if text_item else ""
        new_text = TextProcessor.remove_punctuation(raw_text)
        
        # Calculate length and duration
        length = len(new_text)
        total_rows = self.table_segments.rowCount()
        is_edge = (row == 0 or row == total_rows - 1)
        
        if self.config_manager:
            duration_label = self.config_manager.get_duration_label(length, is_edge=is_edge)
            duration_val = self.config_manager.get_duration_for_length(length, is_edge=is_edge)
        else:
            duration_val = 10
            for lim, sec in ((30, 3), (45, 4), (65, 5), (90, 6), (110, 7), (130, 8), (150, 9), (170, 10)):
                if length <= lim:
                    duration_val = sec
                    break
            duration_label = f"{duration_val}s" if length <= 170 else "超时 (>10s)"
            
        self.table_segments.blockSignals(True)
        
        if new_text != raw_text:
            self.table_segments.setItem(row, 1, QTableWidgetItem(new_text))
            
        # 1. Update length cell
        self.table_segments.setItem(row, 2, QTableWidgetItem(str(length)))
        self.table_segments.item(row, 2).setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        
        # 2. Update duration cell (preserving effective resolution tag & credit cost)
        seg_cur_for_res = (
            self.project_model.spanish_segments[row]
            if (self.project_model and row < len(self.project_model.spanish_segments))
            else {}
        )
        eff_res_cell, seg_pts_cell = self._calc_segment_res_and_points(seg_cur_for_res, row, duration_val)
        dur_display_cell = (
            f"{duration_label} · 360p · {seg_pts_cell}分"
            if eff_res_cell == "360p"
            else f"{duration_label} · {seg_pts_cell}分"
        )
        dur_item = QTableWidgetItem(dur_display_cell)
        dur_item.setData(Qt.ItemDataRole.UserRole, duration_val)
        res_src_cell = "单句指定" if seg_cur_for_res.get("resolution") else ("项目规则" if getattr(self.project_model, "selected_resolution", "") else "全局规则")
        dur_item.setToolTip(
            f"时长: {duration_label}\n视频分辨率: {eff_res_cell}（来源: {res_src_cell}）\n预计消耗: {seg_pts_cell} 积分"
        )
        dur_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        max_limit = self.config_manager.get_max_chars() if self.config_manager else 170
        if length > max_limit:
            dur_item.setForeground(Qt.GlobalColor.red)
        elif eff_res_cell == "360p":
            dur_item.setForeground(QColor("#0284C7"))
        self.table_segments.setItem(row, 3, dur_item)
        
        # 3. Update generated final prompt cell
        tpl, motion = self.get_effective_template_and_motion(row)
        template_content = tpl["content"] if tpl else "{spanish_text}"
        motion_content = motion["content"] if motion else ""
        seg_cur = (
            self.project_model.spanish_segments[row]
            if (self.project_model and row < len(self.project_model.spanish_segments))
            else {}
        )
        from services.batch_planner import compose_segment_final_prompt
        final_prompt = compose_segment_final_prompt(seg_cur, template_content, motion_content, new_text)
        
        prompt_item = QTableWidgetItem(final_prompt)
        prompt_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        self.table_segments.setItem(row, 4, prompt_item)
        
        self.table_segments.blockSignals(False)
        
        # 4. Update in-memory model and persist immediately
        if self.project_model and row < len(self.project_model.spanish_segments):
            self.project_model.spanish_segments[row]["text"] = new_text
            self.project_model.spanish_segments[row]["length"] = length
            self.project_model.spanish_segments[row]["duration"] = duration_val
            self.project_model.save()
        self.refresh_project_points_summary()

    def add_segment_row(self):
        """Adds a blank row to the segments table."""
        self.table_segments.blockSignals(True)
        row_idx = self.table_segments.rowCount()
        self.table_segments.insertRow(row_idx)
        
        self.table_segments.setItem(row_idx, 0, QTableWidgetItem(str(row_idx + 1)))
        self.table_segments.item(row_idx, 0).setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        self.table_segments.setItem(row_idx, 1, QTableWidgetItem(""))
        self.table_segments.setItem(row_idx, 2, QTableWidgetItem("0"))
        self.table_segments.item(row_idx, 2).setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        self.table_segments.setItem(row_idx, 3, QTableWidgetItem("6s"))
        
        self.table_segments.setItem(row_idx, 4, QTableWidgetItem(""))
        self.table_segments.item(row_idx, 4).setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        
        # Add copy button in Col 5
        # 「复制提示词」按钮由 TableButtonDelegate 绘制，这里只放一个占位单元格
        op_item = QTableWidgetItem("")
        op_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        self.table_segments.setItem(row_idx, 5, op_item)
        
        self.table_segments.blockSignals(False)
        
        if self.project_model:
            single_img = self.get_project_single_image()
            self.project_model.spanish_segments.append({
                "text": "",
                "length": 0,
                "duration": 6,
                "image_name": single_img if single_img else "",
                "end_image_name": "",
                "mode": "VIDEO_FRAMES"
            })
        self._refresh_all_row_durations()

    def _refresh_all_row_durations(self):
        """Recalculates durations, resolutions & credits for all rows so first & last segment extra duration stays accurate after add/delete."""
        total_rows = self.table_segments.rowCount()
        if total_rows <= 0:
            self.refresh_project_points_summary()
            return
        self.table_segments.blockSignals(True)
        for idx in range(total_rows):
            text_item = self.table_segments.item(idx, 1)
            text = text_item.text().strip() if text_item else ""
            length = len(text)
            is_edge = (idx == 0 or idx == total_rows - 1)
            if self.config_manager:
                duration_label = self.config_manager.get_duration_label(length, is_edge=is_edge)
                duration_val = self.config_manager.get_duration_for_length(length, is_edge=is_edge)
            else:
                duration_val = 10
                for lim, sec in ((30, 3), (45, 4), (65, 5), (90, 6), (110, 7), (130, 8), (150, 9), (170, 10)):
                    if length <= lim:
                        duration_val = sec
                        break
                duration_label = f"{duration_val}s" if length <= 170 else "超时 (>10s)"
            seg_obj = (
                self.project_model.spanish_segments[idx]
                if (self.project_model and idx < len(self.project_model.spanish_segments))
                else {}
            )
            eff_res, seg_pts = self._calc_segment_res_and_points(seg_obj, idx, duration_val)
            dur_display = f"{duration_label} · 360p · {seg_pts}分" if eff_res == "360p" else f"{duration_label} · {seg_pts}分"
            res_src = "单句指定" if seg_obj.get("resolution") else ("项目规则" if getattr(self.project_model, "selected_resolution", "") else "全局规则")
            dur_item = QTableWidgetItem(dur_display)
            dur_item.setData(Qt.ItemDataRole.UserRole, duration_val)
            dur_item.setToolTip(
                f"时长: {duration_label}\n视频分辨率: {eff_res}（来源: {res_src}）\n预计消耗: {seg_pts} 积分"
            )
            dur_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            if "超时" in duration_label:
                dur_item.setForeground(Qt.GlobalColor.red)
            elif eff_res == "360p":
                dur_item.setForeground(QColor("#0284C7"))
            self.table_segments.setItem(idx, 3, dur_item)
            if self.project_model and idx < len(self.project_model.spanish_segments):
                self.project_model.spanish_segments[idx]["duration"] = duration_val
        self.table_segments.blockSignals(False)
        self.refresh_project_points_summary()



    def copy_segment_prompt(self, target_row=None):
        """Copies generated prompt from corresponding row to clipboard."""
        if target_row is None or isinstance(target_row, bool):
            target_row = self.table_segments.currentRow()
        if target_row is None or target_row < 0 or target_row >= self.table_segments.rowCount():
            return
        # Highlight this row programmatically and update property panel
        self.table_segments.selectRow(target_row)
        item = self.table_segments.item(target_row, 0)
        if item:
            self.table_segments.setCurrentItem(item)
        prompt_item = self.table_segments.item(target_row, 4)
        if prompt_item:
            prompt_text = prompt_item.text().strip()
            if prompt_text:
                QGuiApplication.clipboard().setText(prompt_text)
                QToolTip.showText(QCursor.pos(), "已复制完整提示词！", self)
                self.change_row_color(target_row, copied=True)

    def on_cell_double_clicked(self, row, column):
        """Handle double-clicks on the table segments."""
        if column == 3: # Double clicked on "秒数" (Duration) column
            self.change_row_color(row, copied=False)
            return
            
        if column == 4: # Double clicked on "生成的提示词" column
            prompt_item = self.table_segments.item(row, 4)
            if not prompt_item:
                return
                
            prompt_text = prompt_item.text().strip()
            if not prompt_text:
                return
                
            from PyQt6.QtWidgets import QDialog, QVBoxLayout, QTextEdit, QPushButton, QHBoxLayout
            seg_for_title = (
                self.project_model.spanish_segments[row]
                if (self.project_model and 0 <= row < len(self.project_model.spanish_segments))
                else {}
            )
            seg_title_label = ProjectModel.get_segment_display_label(seg_for_title, row, compact_digits=True)
            dialog = QDialog(self)
            dialog.setWindowTitle(f"完整提示词 (第 {seg_title_label} 句)")
            dialog.resize(600, 400)
            
            layout = QVBoxLayout(dialog)
            
            text_edit = QTextEdit()
            text_edit.setPlainText(prompt_text)
            text_edit.setReadOnly(True)
            layout.addWidget(text_edit)
            
            btn_layout = QHBoxLayout()
            btn_layout.addStretch()
            
            btn_copy = QPushButton("📋 复制全部提示词")
            btn_copy.clicked.connect(lambda: self.copy_text_to_clipboard(prompt_text, dialog, row))
            btn_layout.addWidget(btn_copy)
            
            btn_close = QPushButton("关闭")
            btn_close.clicked.connect(dialog.accept)
            btn_layout.addWidget(btn_close)
            
            layout.addLayout(btn_layout)
            
            dialog.setStyleSheet(self.styleSheet())
            dialog.exec()

    def copy_text_to_clipboard(self, text, dialog, row):
        """Utility method to copy text and show tooltip inside dialog context."""
        clipboard = QGuiApplication.clipboard()
        clipboard.setText(text)
        QToolTip.showText(QCursor.pos(), "已复制完整提示词！", dialog)
        self.change_row_color(row, copied=True)

    def change_row_color(self, row, copied=True, persist=True):
        """Change the background color of a specific row to indicate status."""
        from PyQt6.QtGui import QColor
        from services.theme_manager import ThemeManager
        if not hasattr(self, 'copied_rows'):
            self.copied_rows = set()
            
        if copied:
            bg_color, text_color = ThemeManager.get_copied_row_colors()
            self.copied_rows.add(row)
        else:
            bg_color = QColor()
            text_color = QColor()
            self.copied_rows.discard(row)

        if self.project_model and row < len(self.project_model.spanish_segments):
            self.project_model.spanish_segments[row]["copied"] = copied
            if persist:
                self.project_model.save()

        for col in range(self.table_segments.columnCount()):
            item = self.table_segments.item(row, col)
            if item:
                if copied:
                    item.setBackground(bg_color)
                    item.setForeground(text_color)
                else:
                    item.setData(Qt.ItemDataRole.BackgroundRole, None)
                    item.setData(Qt.ItemDataRole.ForegroundRole, None)
                    if col == 3:
                        txt3 = item.text()
                        if "超时" in txt3:
                            item.setForeground(Qt.GlobalColor.red)
                        elif "360p" in txt3:
                            item.setForeground(QColor("#0284C7"))
        if persist:
            self.refresh_project_points_summary()

    def reset_all_segments_completed_state(self):
        """Resets all segments in the current project from completed/green back to uncompleted."""
        if hasattr(self, 'copied_rows'):
            self.copied_rows.clear()
        if hasattr(self, 'dispatched_indices'):
            self.dispatched_indices.clear()

        if self.project_model and self.project_model.spanish_segments:
            for seg in self.project_model.spanish_segments:
                seg["copied"] = False
                seg["completed"] = False
            self.project_model.save()

        self.populate_segments_table()
        QMessageBox.information(self, "重置完成", "✅ 已成功重置所有分句为【未完成状态】！\n\n再次点击分发时，所有浏览器将全量并发重新开刷。")

    def delete_selected_segment(self):
        """Deletes selected row in segments table."""
        selected_rows = self.table_segments.selectedRanges()
        if not selected_rows:
            return
            
        # Delete from bottom to top to avoid offset errors
        rows_to_delete = []
        for r in selected_rows:
            for i in range(r.topRow(), r.bottomRow() + 1):
                rows_to_delete.append(i)
        
        rows_to_delete = sorted(list(set(rows_to_delete)), reverse=True)
        for r in rows_to_delete:
            self.table_segments.removeRow(r)
            if self.project_model and r < len(self.project_model.spanish_segments):
                self.project_model.spanish_segments.pop(r)
            if hasattr(self, 'copied_rows'):
                # Remove this index, and shift all indices greater than r down by 1
                new_copied = set()
                for idx in self.copied_rows:
                    if idx < r:
                        new_copied.add(idx)
                    elif idx > r:
                        new_copied.add(idx - 1)
                self.copied_rows = new_copied
            
        # Recalculate IDs
        self.table_segments.blockSignals(True)
        for idx in range(self.table_segments.rowCount()):
            self.refresh_table_row_index_label(idx)
        self.table_segments.blockSignals(False)
        self._refresh_all_row_durations()

    def run_segmentation(self):
        """Cleans and segments the Spanish text."""
        if not self.project_model:
            return
            
        text = self.txt_spanish.toPlainText()
        if not text.strip():
            QMessageBox.warning(self, "提示", "西班牙语文案为空，请先输入。")
            return
            
        # Ensure latest config rules (especially min_segment_chars) are loaded
        if not self.config_manager:
            main_win = self.window()
            if hasattr(main_win, "config_manager"):
                self.config_manager = main_win.config_manager
        if self.config_manager:
            self.config_manager.load()

        # Perform segmentation while preserving existing image/mode/template bindings by row index
        old_segments = self.project_model.spanish_segments or []
        segments = TextProcessor.segment_spanish_text(text, self.config_manager)
        preserve_keys = ("image_name", "end_image_name", "mode", "mode_overridden", "template_id", "motion_id", "resolution")
        for idx, new_seg in enumerate(segments):
            if idx < len(old_segments):
                old_seg = old_segments[idx]
                for k in preserve_keys:
                    if k in old_seg:
                        new_seg[k] = old_seg[k]
        self.project_model.spanish_segments = segments
        self.populate_segments_table()
        self.project_model.save()
        QMessageBox.information(self, "成功", "已完成西文的表情清理与智能切分！")

    def sync_resegment_spinboxes(self, min_sec: int | None = None, max_sec: int | None = None):
        """Synchronizes inline re-segment min/max spinboxes with ConfigManager without triggering recursive saves."""
        cm = self._ensure_config_manager()
        rmin = int(min_sec if min_sec is not None else (getattr(cm, "resegment_min_sec", 8) if cm else 8))
        rmax = int(max_sec if max_sec is not None else (getattr(cm, "resegment_max_sec", 10) if cm else 10))
        rmin = max(3, min(15, rmin))
        rmax = max(3, min(15, rmax))
        if rmin > rmax:
            rmin, rmax = rmax, rmin
        if hasattr(self, "spin_reseg_min"):
            self.spin_reseg_min.blockSignals(True)
            self.spin_reseg_min.setValue(rmin)
            self.spin_reseg_min.blockSignals(False)
        if hasattr(self, "spin_reseg_max"):
            self.spin_reseg_max.blockSignals(True)
            self.spin_reseg_max.setValue(rmax)
            self.spin_reseg_max.blockSignals(False)

    def _on_reseg_range_changed(self):
        if not hasattr(self, "spin_reseg_min") or not hasattr(self, "spin_reseg_max"):
            return
        sender = self.sender()
        rmin = int(self.spin_reseg_min.value())
        rmax = int(self.spin_reseg_max.value())
        if rmin > rmax:
            if sender is self.spin_reseg_min:
                rmax = rmin
            else:
                rmin = rmax
        self.sync_resegment_spinboxes(rmin, rmax)
        cm = self._ensure_config_manager()
        if cm:
            cm.resegment_min_sec = rmin
            cm.resegment_max_sec = rmax
            try:
                cm.save()
            except Exception:
                pass
        main_win = self.window()
        if hasattr(main_win, "sync_all_workspace_resegment_ranges"):
            try:
                main_win.sync_all_workspace_resegment_ranges(rmin, rmax, exclude_detail=self)
            except Exception:
                pass

    @staticmethod
    def resegment_project_model(
        project_path,
        min_sec: int,
        max_sec: int,
        config_manager=None,
    ) -> tuple[bool, int, str]:
        """Re-segments a single project on disk without requiring it to be open in the UI."""
        try:
            pm = ProjectModel(Path(project_path))
        except Exception as e:
            return False, 0, f"读取项目失败: {e}"
        raw_text = str(pm.spanish_text or "").strip()
        if not raw_text:
            joined = " ".join(str(s.get("text") or "").strip() for s in (pm.spanish_segments or []) if isinstance(s, dict))
            raw_text = joined.strip()
        if not raw_text:
            return False, 0, "西班牙语文案为空，无法重新分段"
        old_segments = pm.spanish_segments or []
        new_segments = TextProcessor.segment_text_by_duration_range(
            raw_text, min_sec=min_sec, max_sec=max_sec, config_manager=config_manager
        )
        if not new_segments:
            return False, 0, "未生成有效分段"
        preserve_keys = (
            "image_name", "end_image_name", "mode", "mode_overridden",
            "template_id", "motion_id", "resolution", "repeat_count",
        )
        # Fallback single image if project uses one image for all rows
        single_img = ""
        try:
            dl_dir = Path(project_path) / "downloads"
            if dl_dir.is_dir():
                imgs = [f.name for f in dl_dir.iterdir() if f.is_file() and f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")]
                if len(imgs) == 1:
                    single_img = imgs[0]
        except Exception:
            single_img = ""
        for idx, new_seg in enumerate(new_segments):
            if idx < len(old_segments) and isinstance(old_segments[idx], dict):
                old_seg = old_segments[idx]
                for k in preserve_keys:
                    if k in old_seg:
                        new_seg[k] = old_seg[k]
            elif single_img and not new_seg.get("image_name"):
                new_seg["image_name"] = single_img
        pm.spanish_segments = new_segments
        if not pm.save():
            return False, 0, "保存 metadata.json 失败"
        return True, len(new_segments), ""

    def resegment_current_project(self, min_sec: int | None = None, max_sec: int | None = None, *, silent: bool = False) -> tuple[bool, str]:
        """Re-segments the currently open project using custom [min_sec, max_sec] duration bounds."""
        if not self.project_model:
            return False, "未选中项目"
        cm = self._ensure_config_manager()
        if min_sec is None:
            min_sec = int(self.spin_reseg_min.value()) if hasattr(self, "spin_reseg_min") else int(getattr(cm, "resegment_min_sec", 8) or 8)
        if max_sec is None:
            max_sec = int(self.spin_reseg_max.value()) if hasattr(self, "spin_reseg_max") else int(getattr(cm, "resegment_max_sec", 10) or 10)
        min_sec = max(3, min(15, int(min_sec)))
        max_sec = max(3, min(15, int(max_sec)))
        if min_sec > max_sec:
            min_sec, max_sec = max_sec, min_sec

        if cm:
            cm.resegment_min_sec = min_sec
            cm.resegment_max_sec = max_sec
            try:
                cm.save()
            except Exception:
                pass
        self.sync_resegment_spinboxes(min_sec, max_sec)

        text = self.txt_spanish.toPlainText().strip() if hasattr(self, "txt_spanish") else ""
        if not text:
            text = str(getattr(self.project_model, "spanish_text", "") or "").strip()
        if not text:
            text = " ".join(
                str(s.get("text") or "").strip()
                for s in (self.project_model.spanish_segments or [])
                if isinstance(s, dict)
            ).strip()
        if not text:
            if not silent:
                QMessageBox.warning(self, "提示", "西班牙语文案为空，请先输入或导入文案。")
            return False, "西班牙语文案为空"

        old_segments = self.project_model.spanish_segments or []
        segments = TextProcessor.segment_text_by_duration_range(
            text, min_sec=min_sec, max_sec=max_sec, config_manager=cm
        )
        if not segments:
            if not silent:
                QMessageBox.warning(self, "提示", "未能生成有效分段。")
            return False, "未能生成有效分段"

        preserve_keys = (
            "image_name", "end_image_name", "mode", "mode_overridden",
            "template_id", "motion_id", "resolution", "repeat_count",
        )
        single_img = self.get_project_single_image() if hasattr(self, "get_project_single_image") else ""
        for idx, new_seg in enumerate(segments):
            if idx < len(old_segments) and isinstance(old_segments[idx], dict):
                old_seg = old_segments[idx]
                for k in preserve_keys:
                    if k in old_seg:
                        new_seg[k] = old_seg[k]
            elif single_img and not new_seg.get("image_name"):
                new_seg["image_name"] = single_img
        self.project_model.spanish_segments = segments
        self.populate_segments_table()
        self.project_model.save()
        ws = getattr(self, "_workspace_page", None)
        if ws is not None and hasattr(ws, "rescan_project_statuses"):
            try:
                ws.rescan_project_statuses()
            except Exception:
                pass
        msg = f"已按 {min_sec}~{max_sec} 秒重新分段，共生成 {len(segments)} 段（已保留 /// 强制分段，末段不足未强凑）。"
        if not silent:
            QMessageBox.information(self, "重新分段完成", msg)
        return True, msg

    def save_project_data(self):
        """Saves text changes and segments back to metadata.json."""
        if not self.project_model:
            return
            
        # 1. Update basic texts
        self.project_model.chinese_text = self.txt_chinese.toPlainText()
        self.project_model.spanish_text = self.txt_spanish.toPlainText()
        self.project_model.google_drive_url = self.txt_gdrive_url.toPlainText().strip()
        
        # 2. Update segments from table in-place to preserve other properties (image_name, mode)
        for row in range(self.table_segments.rowCount()):
            text_item = self.table_segments.item(row, 1)
            duration_item = self.table_segments.item(row, 3)
            
            raw_text = text_item.text().strip() if text_item else ""
            text = TextProcessor.remove_punctuation(raw_text)
            dur_str = duration_item.text().strip().replace("s", "") if duration_item else "6"
            try:
                duration = int(dur_str)
            except ValueError:
                duration = 6
                
            if row < len(self.project_model.spanish_segments):
                self.project_model.spanish_segments[row]["text"] = text
                self.project_model.spanish_segments[row]["length"] = len(text)
                self.project_model.spanish_segments[row]["duration"] = duration
            else:
                self.project_model.spanish_segments.append({
                    "text": text,
                    "length": len(text),
                    "duration": duration,
                    "image_name": "",
                    "end_image_name": "",
                    "mode": "VIDEO_FRAMES"
                })
                
        # Truncate model segments to match table row count if needed
        if len(self.project_model.spanish_segments) > self.table_segments.rowCount():
            self.project_model.spanish_segments = self.project_model.spanish_segments[:self.table_segments.rowCount()]
        
        if self.project_model:
            if hasattr(self, "combo_voice"):
                self.project_model.selected_voice = str(self.combo_voice.currentData() or "").strip()
            if hasattr(self, "txt_voice_style"):
                self.project_model.selected_voice_style = self.txt_voice_style.text().strip()

        # 3. Save to disk
        if self.project_model.save():
            QMessageBox.information(self, "成功", "工程文案与配置保存成功！")
        else:
            QMessageBox.critical(self, "错误", "工程保存失败，请检查写入权限。")

    def refresh_template_comboboxes(self):
        """Loads prompt templates and motions lists into dropdown selectors."""
        if not self.template_manager:
            return
            
        self.combo_templates.blockSignals(True)
        self.combo_motions.blockSignals(True)
        
        self.combo_templates.clear()
        self.combo_motions.clear()
        
        self.combo_templates.addItem("-- 请选择提示词模板 --", "")
        self.combo_motions.addItem("-- 请选择运镜预设 --", "")
        
        for t in self.template_manager.templates:
            self.combo_templates.addItem(t["name"], t["id"])
        for m in self.template_manager.motions:
            self.combo_motions.addItem(m["name"], m["id"])
            
        if self.project_model:
            tpl_idx = self.combo_templates.findData(self.project_model.selected_template_id)
            if tpl_idx >= 0:
                self.combo_templates.setCurrentIndex(tpl_idx)
            else:
                self.combo_templates.setCurrentIndex(0)
                
            motion_idx = self.combo_motions.findData(self.project_model.selected_motion_id)
            if motion_idx >= 0:
                self.combo_motions.setCurrentIndex(motion_idx)
            else:
                self.combo_motions.setCurrentIndex(0)
                
        self.combo_templates.blockSignals(False)
        self.combo_motions.blockSignals(False)
        
        self.populate_segments_table()

    def on_template_changed(self):
        if not self.project_model:
            return
        tpl_id = self.combo_templates.currentData()
        self.project_model.selected_template_id = tpl_id if tpl_id else ""
        self.project_model.save()
        self.refresh_prop_template_motion_combos()
        self.populate_segments_table()

    def on_motion_changed(self):
        if not self.project_model:
            return
        motion_id = self.combo_motions.currentData()
        self.project_model.selected_motion_id = motion_id if motion_id else ""
        self.project_model.save()
        self.refresh_prop_template_motion_combos()
        self.populate_segments_table()

    def _ensure_config_manager(self):
        if not self.config_manager:
            main_win = self.window()
            if hasattr(main_win, "config_manager") and main_win.config_manager:
                self.config_manager = main_win.config_manager
        return self.config_manager

    def refresh_voice_combobox(self):
        """Populates per-project Flow Ingredients voice dropdown from ConfigManager (custom + built-in voices)."""
        if not hasattr(self, "combo_voice"):
            return
        cm = self._ensure_config_manager()
        if cm and hasattr(cm, "get_flow_voices"):
            voices = cm.get_flow_voices()
        else:
            from models.config_manager import ConfigManager
            voices = [{"name": n, "desc": d, "style": "", "custom": False} for n, d in ConfigManager.DEFAULT_FLOW_VOICES]

        cur_voice = str(getattr(self.project_model, "selected_voice", "") or "").strip() if self.project_model else ""
        cur_style = str(getattr(self.project_model, "selected_voice_style", "") or "").strip() if self.project_model else ""

        self.combo_voice.blockSignals(True)
        self.combo_voice.clear()
        self.combo_voice.addItem("-- 不指定语音 --", "")
        seen_lower = set()
        for v in voices:
            v_name = v["name"]
            seen_lower.add(v_name.lower())
            if v.get("custom"):
                label = f"⭐ {v_name} (自定义)"
            elif v.get("desc"):
                label = f"{v_name} ({v['desc']})"
            else:
                label = v_name
            self.combo_voice.addItem(label, v_name)
        if cur_voice and cur_voice.lower() not in seen_lower:
            self.combo_voice.addItem(f"⭐ {cur_voice} (项目指定)", cur_voice)

        if cur_voice:
            hit_idx = self.combo_voice.findData(cur_voice)
            if hit_idx < 0:
                for i in range(self.combo_voice.count()):
                    if str(self.combo_voice.itemData(i) or "").lower() == cur_voice.lower():
                        hit_idx = i
                        break
            self.combo_voice.setCurrentIndex(hit_idx if hit_idx >= 0 else 0)
        else:
            self.combo_voice.setCurrentIndex(0)
        self.combo_voice.blockSignals(False)

        if hasattr(self, "txt_voice_style"):
            self.txt_voice_style.blockSignals(True)
            self.txt_voice_style.setText(cur_style)
            self.txt_voice_style.blockSignals(False)

    def on_voice_changed(self):
        if not self.project_model or not hasattr(self, "combo_voice"):
            return
        voice_name = str(self.combo_voice.currentData() or "").strip()
        self.project_model.selected_voice = voice_name
        # If user chose a custom voice that carries a default style and project style is empty, prefill it gently
        if voice_name and hasattr(self, "txt_voice_style") and not self.txt_voice_style.text().strip():
            cm = self._ensure_config_manager()
            if cm and hasattr(cm, "get_flow_voices"):
                for v in cm.get_flow_voices():
                    if v["name"].lower() == voice_name.lower() and v.get("style"):
                        self.txt_voice_style.setText(v["style"])
                        self.project_model.selected_voice_style = v["style"]
                        break
        self.project_model.save()
        if hasattr(self, "_sync_ref_images_panel_visibility"):
            self._sync_ref_images_panel_visibility()
        self.table_segments.blockSignals(True)
        self.table_segments.setUpdatesEnabled(False)
        try:
            for r in range(self.table_segments.rowCount()):
                if hasattr(self, "refresh_table_row_index_label"):
                    self.refresh_table_row_index_label(r)
        finally:
            self.table_segments.setUpdatesEnabled(True)
            self.table_segments.blockSignals(False)

    def on_voice_style_changed(self):
        if not self.project_model or not hasattr(self, "txt_voice_style"):
            return
        self.project_model.selected_voice_style = self.txt_voice_style.text().strip()
        self.project_model.save()

    def open_voice_manager_dialog(self):
        from views.flow_voice_manager_dialog import FlowVoiceManagerDialog
        cm = self._ensure_config_manager()
        cur_voice = str(self.combo_voice.currentData() or "").strip() if hasattr(self, "combo_voice") else ""
        dlg = FlowVoiceManagerDialog(cm, current_voice=cur_voice, parent=self)
        accepted = dlg.exec() == QDialog.DialogCode.Accepted
        if accepted and self.project_model and dlg.selected_voice_name:
            self.project_model.selected_voice = dlg.selected_voice_name
            if dlg.selected_voice_style:
                self.project_model.selected_voice_style = dlg.selected_voice_style
            self.project_model.save()
        self.refresh_voice_combobox()

    def refresh_resolution_combobox(self):
        """Syncs project-level video resolution dropdown & head-720p spinbox with ProjectModel and ConfigManager."""
        if not hasattr(self, "combo_project_resolution"):
            return
        from models.config_manager import ConfigManager
        cm = self._ensure_config_manager()
        g_policy = getattr(cm, "default_video_resolution", ConfigManager.DEFAULT_VIDEO_RESOLUTION) if cm else ConfigManager.DEFAULT_VIDEO_RESOLUTION
        g_head_n = getattr(cm, "default_head_720p_count", ConfigManager.DEFAULT_HEAD_720P_COUNT) if cm else ConfigManager.DEFAULT_HEAD_720P_COUNT
        g_desc = ConfigManager.describe_resolution_policy(g_policy, g_head_n)

        proj_res = ConfigManager.normalize_video_resolution(
            getattr(self.project_model, "selected_resolution", "") if self.project_model else "",
            allow_empty=True,
            allow_head_rule=True,
            default="",
        )
        proj_head_n = ConfigManager._clamp_int(
            getattr(self.project_model, "head_720p_count", g_head_n) if self.project_model else g_head_n,
            0,
            100,
            ConfigManager.DEFAULT_HEAD_720P_COUNT,
        )

        self.combo_project_resolution.blockSignals(True)
        self.combo_project_resolution.setItemText(0, f"跟随全局 ({g_desc})")
        hit = self.combo_project_resolution.findData(proj_res)
        self.combo_project_resolution.setCurrentIndex(hit if hit >= 0 else 0)
        self.combo_project_resolution.blockSignals(False)

        if hasattr(self, "spin_project_head_720p"):
            self.spin_project_head_720p.blockSignals(True)
            self.spin_project_head_720p.setValue(proj_head_n)
            self.spin_project_head_720p.setVisible(proj_res == "head_720p")
            self.spin_project_head_720p.blockSignals(False)

    def _calc_segment_res_and_points(self, seg, idx: int, duration_val=None) -> tuple[str, int]:
        """Resolves effective resolution ('720p' / '360p') and credit cost for a segment row."""
        from models.config_manager import ConfigManager
        eff_res = ConfigManager.resolve_segment_resolution(
            seg, idx, project_model=self.project_model, config_manager=self.config_manager
        )
        dur = duration_val if duration_val is not None else (seg.get("duration", 6) if isinstance(seg, dict) else 6)
        if self.config_manager and hasattr(self.config_manager, "get_points_for_duration"):
            pts = int(self.config_manager.get_points_for_duration(dur, resolution=eff_res))
        else:
            pts = int(ConfigManager.omni_1_2_points_for_duration(dur, resolution=eff_res))
        return eff_res, pts

    def refresh_project_points_summary(self):
        """Updates the live credit/resolution summary badge above the segment table."""
        lbl = getattr(self, "lbl_project_points_summary", None)
        if lbl is None:
            return
        if not self.project_model or not self.project_model.spanish_segments:
            lbl.setText("")
            lbl.setVisible(False)
            return
        segs = self.project_model.spanish_segments
        copied = getattr(self, "copied_rows", set()) or set()
        total_cnt = len(segs)
        total_pts = 0
        pending_cnt = 0
        pending_pts = 0
        c720_pend = 0
        c360_pend = 0
        for idx, seg in enumerate(segs):
            dur_val = seg.get("duration", 6)
            eff_res, seg_pts = self._calc_segment_res_and_points(seg, idx, dur_val)
            rep_cnt = ProjectModel.get_segment_repeat_count(seg)
            total_pts += seg_pts * rep_cnt
            if idx not in copied:
                pending_cnt += 1
                pending_pts += seg_pts * rep_cnt
                if eff_res == "360p":
                    c360_pend += 1
                else:
                    c720_pend += 1
        res_part = ""
        if c360_pend and c720_pend:
            res_part = f"（720p×{c720_pend} + 360p×{c360_pend}）"
        elif c360_pend:
            res_part = f"（全 360p）"
        if pending_cnt == total_cnt:
            lbl.setText(f"⚡ 共 {total_cnt} 句 · 预计 {pending_pts} 积分{res_part}")
        else:
            lbl.setText(f"⚡ 待生成 {pending_cnt}/{total_cnt} 句 · 预计 {pending_pts} 积分{res_part}")
        lbl.setToolTip(
            f"全部 {total_cnt} 句总计: {total_pts} 积分\n"
            f"待生成 {pending_cnt} 句预计: {pending_pts} 积分（720p: {c720_pend} 句 / 360p: {c360_pend} 句）"
        )
        lbl.setVisible(True)

    def refresh_table_row_resolution(self, row: int, *, update_summary: bool = True):
        """Lightweight single-row refresh of Column 3 duration+resolution+points text & Column 0 custom icon."""
        if not self.project_model or row < 0 or row >= len(self.project_model.spanish_segments):
            return
        seg = self.project_model.spanish_segments[row]
        dur_item = self.table_segments.item(row, 3)
        raw_dur = dur_item.data(Qt.ItemDataRole.UserRole) if dur_item is not None else seg.get("duration", 6)
        dur_val = raw_dur if raw_dur is not None else seg.get("duration", 6)
        eff_res, seg_pts = self._calc_segment_res_and_points(seg, row, dur_val)
        if dur_item is not None:
            base_txt = dur_item.text().split(" · ")[0].strip()
            if not base_txt and dur_val:
                base_txt = f"{int(dur_val)}s"
            rep_cnt = ProjectModel.get_segment_repeat_count(seg)
            total_seg_pts = seg_pts * rep_cnt
            if rep_cnt > 1:
                new_txt = (
                    f"{base_txt} · 360p · {total_seg_pts}分(×{rep_cnt})"
                    if eff_res == "360p"
                    else f"{base_txt} · {total_seg_pts}分(×{rep_cnt})"
                )
            else:
                new_txt = f"{base_txt} · 360p · {seg_pts}分" if eff_res == "360p" else f"{base_txt} · {seg_pts}分"
            res_src = "单句指定" if seg.get("resolution") else ("项目规则" if getattr(self.project_model, "selected_resolution", "") else "全局规则")
            rep_tip = f"\n重复生成: {rep_cnt} 次（{', '.join(ProjectModel.get_segment_video_filenames(seg, row))}）" if rep_cnt > 1 else ""
            self.table_segments.blockSignals(True)
            dur_item.setText(new_txt)
            dur_item.setToolTip(
                f"时长: {base_txt}\n视频分辨率: {eff_res}（来源: {res_src}）\n"
                f"单次积分: {seg_pts} 积分 · 小计: {total_seg_pts} 积分{rep_tip}"
            )
            if "超时" in base_txt:
                dur_item.setForeground(Qt.GlobalColor.red)
            elif eff_res == "360p":
                dur_item.setForeground(QColor("#0284C7"))
            elif row not in getattr(self, "copied_rows", set()):
                dur_item.setData(Qt.ItemDataRole.ForegroundRole, None)
            self.table_segments.blockSignals(False)
        if hasattr(self, "refresh_table_row_index_label"):
            self.refresh_table_row_index_label(row)
        if update_summary:
            self.refresh_project_points_summary()

    def on_apply_project_repeat_all(self):
        """将项目级重复生成次数一次性应用到当前项目的全部片段。"""
        if not self.project_model or not hasattr(self, "spin_project_repeat"):
            return
        rep_val = max(1, min(10, int(self.spin_project_repeat.value() or 1)))
        self.project_model.default_repeat_count = rep_val
        for seg in self.project_model.spanish_segments:
            if isinstance(seg, dict):
                if rep_val <= 1:
                    seg.pop("repeat_count", None)
                else:
                    seg["repeat_count"] = rep_val
        self.project_model.save()
        self.populate_segments_table()
        cur_row = getattr(self, "current_prop_row", -1)
        if hasattr(self, "spin_prop_repeat") and 0 <= cur_row < len(self.project_model.spanish_segments):
            self.spin_prop_repeat.blockSignals(True)
            self.spin_prop_repeat.setValue(rep_val)
            self.spin_prop_repeat.blockSignals(False)
        try:
            QMessageBox.information(
                self,
                "已应用全部片段",
                (
                    f"已将本项目全部 {len(self.project_model.spanish_segments)} 个片段设为默认生成 1 次（不加后缀）。"
                    if rep_val <= 1
                    else f"已将本项目全部 {len(self.project_model.spanish_segments)} 个片段设为重复生成 {rep_val} 次（按 -a/-b/-c... 命名）。"
                ),
            )
        except Exception:
            pass

    def on_project_resolution_changed(self):
        if not self.project_model or not hasattr(self, "combo_project_resolution"):
            return
        from models.config_manager import ConfigManager
        policy = ConfigManager.normalize_video_resolution(
            self.combo_project_resolution.currentData(),
            allow_empty=True,
            allow_head_rule=True,
            default="",
        )
        self.project_model.selected_resolution = policy
        if hasattr(self, "spin_project_head_720p"):
            self.spin_project_head_720p.setVisible(policy == "head_720p")
            if policy == "head_720p":
                self.project_model.head_720p_count = int(self.spin_project_head_720p.value())
        self.project_model.save()
        self.table_segments.blockSignals(True)
        self.table_segments.setUpdatesEnabled(False)
        try:
            for r in range(len(self.project_model.spanish_segments)):
                self.refresh_table_row_resolution(r, update_summary=False)
        finally:
            self.table_segments.setUpdatesEnabled(True)
            self.table_segments.blockSignals(False)
        self.refresh_project_points_summary()
        if hasattr(self, "refresh_prop_template_motion_combos"):
            self.refresh_prop_template_motion_combos()

    def on_project_head_720p_changed(self, val: int):
        if not self.project_model:
            return
        self.project_model.head_720p_count = max(0, min(100, int(val)))
        self.project_model.save()
        self.table_segments.blockSignals(True)
        self.table_segments.setUpdatesEnabled(False)
        try:
            for r in range(len(self.project_model.spanish_segments)):
                self.refresh_table_row_resolution(r, update_summary=False)
        finally:
            self.table_segments.setUpdatesEnabled(True)
            self.table_segments.blockSignals(False)
        self.refresh_project_points_summary()
        if hasattr(self, "refresh_prop_template_motion_combos"):
            self.refresh_prop_template_motion_combos()

    def open_ai_fix_segment_text_dialog(
        self,
        row_indices: list[int] | None = None,
        *,
        user_note: str | None = None,
        silent_prompts: bool = False,
    ):
        """手动一键将选中的常报错/违规分句加入全局 Antigravity AI 队列改写，并同步更新字数、时长、提示词与分段字幕。"""
        from services.agy_stage_prompts import STAGE_PROJECT_FIX_SEGMENT_TEXT

        if not self.project_model or not self.project_path:
            if not silent_prompts:
                QMessageBox.warning(self, "提示", "请先选择一个工程项目。")
            return None

        segs = self.project_model.spanish_segments or []
        if not segs:
            if not silent_prompts:
                QMessageBox.warning(self, "提示", "当前项目暂无分句文案。")
            return None

        if row_indices is None or isinstance(row_indices, bool):
            sel_rows = sorted({it.row() for it in self.table_segments.selectedItems()})
            if not sel_rows:
                cur_row = self.table_segments.currentRow()
                if cur_row >= 0:
                    sel_rows = [cur_row]
        elif isinstance(row_indices, int):
            sel_rows = [row_indices]
        else:
            sel_rows = sorted({int(r) for r in row_indices if 0 <= int(r) < len(segs)})

        sel_rows = [r for r in sel_rows if 0 <= r < len(segs)]
        if not sel_rows:
            if not silent_prompts:
                QMessageBox.information(self, "提示", "请先在分句表格中选中至少一条需要 AI 修改的文本（支持按住 Ctrl/Shift 多选）。")
            return None

        main_win = self.window()
        runner = getattr(main_win, "agy_runner", None)
        if runner is None and getattr(self, "workspace_page", None) is not None:
            runner = getattr(getattr(self.workspace_page, "main_window", None), "agy_runner", None)
        if runner is None:
            if not silent_prompts:
                QMessageBox.warning(self, "未就绪", "全局 Antigravity AI 调度器尚未初始化，请先在顶部「🤖 AI配置」检查设置。")
            return None

        target_segments = []
        preview_lines = []
        for r in sel_rows:
            seg = segs[r]
            lbl = ProjectModel.get_segment_display_label(seg, r)
            txt = str(seg.get("text") or "").strip()
            dur = seg.get("duration", "")
            target_segments.append({
                "index": r,
                "label": lbl,
                "text": txt,
                "length": len(txt),
                "duration": dur,
            })
            preview_lines.append(f"• 第 {lbl} 句 ({dur}s, {len(txt)}字): {txt[:90]}")

        note_val = "" if user_note is None else str(user_note).strip()
        if not silent_prompts and user_note is None:
            dlg = QDialog(self)
            dlg.setWindowTitle(f"✨ AI 修改分句文本（已选 {len(target_segments)} 句）")
            dlg.resize(540, 320)
            v = QVBoxLayout(dlg)
            v.setSpacing(8)
            lbl_desc = QLabel(
                "将以下分句提交给 Antigravity AI 队列（使用「🧩 AI 技能 -> 口播 · AI 修改分句文本」绑定的技能），\n"
                "修改后将自动同步更新：文本、字符数、时长、提示词，以及后期字幕分段文本 (custom_srt_text)："
            )
            lbl_desc.setWordWrap(True)
            v.addWidget(lbl_desc)

            txt_preview = QTextEdit()
            txt_preview.setReadOnly(True)
            txt_preview.setMaximumHeight(110)
            txt_preview.setPlainText("\n".join(preview_lines))
            v.addWidget(txt_preview)

            v.addWidget(QLabel("可选修改备注 / 报错原因（留空直接按技能规则改写）："))
            edt_note = QLineEdit()
            edt_note.setPlaceholderText("例如：Flow 反复提示违规，请替换为温和合规表达且保持字数相近...")
            v.addWidget(edt_note)

            btn_bar = QHBoxLayout()
            btn_bar.addStretch()
            btn_cancel = QPushButton("取消")
            btn_cancel.clicked.connect(dlg.reject)
            btn_ok = QPushButton("🚀 加入 AI 队列修改")
            btn_ok.setStyleSheet("background-color: #EA580C; color: white; font-weight: bold;")
            btn_ok.clicked.connect(dlg.accept)
            btn_bar.addWidget(btn_cancel)
            btn_bar.addWidget(btn_ok)
            v.addLayout(btn_bar)

            if dlg.exec() != QDialog.DialogCode.Accepted:
                return None
            note_val = edt_note.text().strip()

        ws_id = str(getattr(getattr(self, "workspace_page", None), "workspace_id", "") or "")
        proj_id = self.project_model.project_id
        try:
            snap = runner.submit_stage(
                STAGE_PROJECT_FIX_SEGMENT_TEXT,
                proj_id,
                project_dir=str(Path(self.project_path).resolve()),
                context={
                    "workspace_id": ws_id,
                    "project_id": proj_id,
                    "project_dir": str(Path(self.project_path).resolve()),
                    "target_segments": target_segments,
                    "user_note": note_val,
                },
                deduplicate=False,
            )
        except Exception as exc:
            if not silent_prompts:
                QMessageBox.warning(self, "入队失败", f"加入 AI 修改文本队列失败：\n{exc}")
            return None

        if hasattr(main_win, "_refresh_global_ai_queue_bar"):
            try:
                main_win._refresh_global_ai_queue_bar()
            except Exception:
                pass
        if not silent_prompts:
            QMessageBox.information(
                self,
                "已加入 AI 修改文本队列",
                f"✅ 已将项目「{proj_id}」的 {len(target_segments)} 条分句提交到全局 AI 队列！\n\n"
                "AI 修改完成后会自动刷新分句文本、字数、时长、提示词与分段字幕文本。",
            )
        return snap
