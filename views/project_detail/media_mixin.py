# -*- coding: utf-8 -*-
"""素材管理页（图片下载 / 预览 / 重命名 / 翻转 / 删除）相关方法。

由 ProjectDetailWidget 通过多重继承组合使用，方法内的 self 即 ProjectDetailWidget 实例。"""
from views.project_detail.common import *  # noqa: F401,F403
from views.project_detail.common import logger  # noqa: F401


class MediaTabMixin:
    def init_media_tab(self):
        """Initializes the media management tab."""
        tab_widget = QWidget()
        layout = QVBoxLayout(tab_widget)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        
        # 1. Resource Downloader / Local Path Importer block
        dl_layout = QHBoxLayout()
        dl_layout.addWidget(QLabel("素材来源 (云端链接 / 本地路径):"))
        
        self.txt_gdrive_url = QTextEdit()
        self.txt_gdrive_url.setMaximumHeight(76)
        self.txt_gdrive_url.setPlaceholderText("支持谷歌云盘链接或本地文件夹/图片路径，每行一个（可混合填写）...")
        dl_layout.addWidget(self.txt_gdrive_url)

        dl_btn_col = QVBoxLayout()
        dl_btn_col.setSpacing(4)
        self.btn_download = QPushButton("📥 下载/导入资源")
        self.btn_download.setToolTip("自动识别谷歌云盘链接（联网下载）或本地文件夹/图片路径（直接复制并统一重命名）")
        self.btn_download.clicked.connect(self.start_download)
        dl_btn_col.addWidget(self.btn_download)

        dl_sub_row = QHBoxLayout()
        dl_sub_row.setSpacing(4)
        self.btn_pick_local_media_dir = QPushButton("📂 选本地文件夹")
        self.btn_pick_local_media_dir.setToolTip("选择本地存放人物图片的文件夹并填入左侧输入框")
        self.btn_pick_local_media_dir.setStyleSheet("background-color: #0D9488; color: white; font-weight: bold;")
        self.btn_pick_local_media_dir.clicked.connect(self.pick_local_media_folder)
        dl_sub_row.addWidget(self.btn_pick_local_media_dir)

        self.btn_gdrive_cookie = QPushButton("🍪 网盘Cookie")
        self.btn_gdrive_cookie.setToolTip(
            "当 Google Drive 链接需要团队登录权限（报 401）时，导入从已登录浏览器导出的 cookies.txt（支持 #HttpOnly_，全局生效）"
        )
        self.btn_gdrive_cookie.setStyleSheet("background-color: #4F46E5; color: white; font-weight: bold;")
        self.btn_gdrive_cookie.clicked.connect(self.configure_gdrive_cookies)
        dl_sub_row.addWidget(self.btn_gdrive_cookie)
        dl_btn_col.addLayout(dl_sub_row)
        dl_layout.addLayout(dl_btn_col)
        self.refresh_gdrive_cookie_btn()
        
        layout.addLayout(dl_layout)
        
        # 2. Download status
        self.lbl_download_status = QLabel("下载状态: 未开始")
        self.lbl_download_status.setStyleSheet("color: #795548; font-style: italic;")
        layout.addWidget(self.lbl_download_status)
        
        # 3. Split-screen List and Image Preview
        splitter = QSplitter(Qt.Orientation.Horizontal)
        
        # Left side: List
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addWidget(QLabel("下载的本地素材列表 (双击打开 / 可按住 Ctrl 或 Shift 多选):"))
        
        self.list_media = QListWidget()
        self.list_media.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list_media.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_media.customContextMenuRequested.connect(self.show_media_context_menu)
        self.list_media.doubleClicked.connect(self.open_media_file)
        self.list_media.currentItemChanged.connect(self.on_media_selection_changed)
        from PyQt6.QtGui import QKeySequence, QShortcut
        self._shortcut_delete_media = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.list_media)
        self._shortcut_delete_media.setContext(Qt.ShortcutContext.WidgetShortcut)
        self._shortcut_delete_media.activated.connect(self.delete_media_file)
        left_layout.addWidget(self.list_media)
        
        # Rename, Flip & Delete buttons
        media_btn_layout = QHBoxLayout()
        media_btn_layout.setSpacing(6)
        
        self.btn_flip_media = QPushButton("↔️ 左右翻转")
        self.btn_flip_media.setToolTip("将选中的图片进行左右水平翻转，生成新图替换并删除原图（保留原文件名，支持多选）")
        self.btn_flip_media.setStyleSheet("padding: 4px 10px; font-size: 12px; background-color: #0D9488; color: white; font-weight: bold;")
        self.btn_flip_media.clicked.connect(self.flip_selected_media_files)
        media_btn_layout.addWidget(self.btn_flip_media)
        
        self.btn_rename_media = QPushButton("✏️ 单个命名")
        self.btn_rename_media.setToolTip("手动重命名选中的图片文件")
        self.btn_rename_media.setStyleSheet("padding: 4px 10px; font-size: 12px;")
        self.btn_rename_media.clicked.connect(self.rename_media_file)
        media_btn_layout.addWidget(self.btn_rename_media)
        
        self.btn_auto_rename_media = QPushButton("🔄 一键命名")
        self.btn_auto_rename_media.setToolTip("为本项目里的图片自动编号（紧接全局最大序号）")
        self.btn_auto_rename_media.setStyleSheet("padding: 4px 10px; font-size: 12px; background-color: #6366F1; color: white; font-weight: bold;")
        self.btn_auto_rename_media.clicked.connect(self.auto_rename_project_images)
        media_btn_layout.addWidget(self.btn_auto_rename_media)
        
        self.btn_global_rename_media = QPushButton("🌐 全局命名")
        self.btn_global_rename_media.setToolTip("将所有项目视为一个整体，从 1.jpg 开始全部重新编号")
        self.btn_global_rename_media.setStyleSheet("padding: 4px 10px; font-size: 12px; background-color: #8B5CF6; color: white; font-weight: bold;")
        self.btn_global_rename_media.clicked.connect(self.global_rename_all_images)
        media_btn_layout.addWidget(self.btn_global_rename_media)
        
        self.btn_delete_media = QPushButton("🗑️ 删除")
        self.btn_delete_media.setToolTip("删除选中的图片文件（支持按住 Ctrl 或 Shift 多选批量删除，会同步清除分句关联引用）")
        self.btn_delete_media.setStyleSheet("padding: 4px 10px; font-size: 12px; color: #D32F2F;")
        self.btn_delete_media.clicked.connect(self.delete_media_file)
        media_btn_layout.addWidget(self.btn_delete_media)
        
        media_btn_layout.addStretch()
        left_layout.addLayout(media_btn_layout)
        
        left_widget.setLayout(left_layout)
        splitter.addWidget(left_widget)
        
        # Right side: Preview
        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(0, 0, 0, 0)
        preview_header_layout = QHBoxLayout()
        preview_header_layout.addWidget(QLabel("图片素材预览 (Preview):"))
        preview_header_layout.addStretch()
        self.btn_flip_preview = QPushButton("↔️ 左右翻转当前图片")
        self.btn_flip_preview.setToolTip("将当前预览的图片左右翻转，生成新图替换并删除原图（保留原文件名）")
        self.btn_flip_preview.setStyleSheet("padding: 3px 10px; font-size: 12px; background-color: #0D9488; color: white; font-weight: bold;")
        self.btn_flip_preview.clicked.connect(self.flip_selected_media_files)
        preview_header_layout.addWidget(self.btn_flip_preview)
        right_layout.addLayout(preview_header_layout)
        
        self.lbl_preview = QLabel("选择左侧素材以预览...")
        self.lbl_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_preview.setStyleSheet("""
            QLabel {
                background-color: #EFEBE9;
                border: 1px solid #D7CCC8;
                border-radius: 4px;
                color: #8D6E63;
                font-weight: normal;
            }
        """)
        self.lbl_preview.setMinimumWidth(200)
        right_layout.addWidget(self.lbl_preview, stretch=1)
        
        right_widget.setLayout(right_layout)
        splitter.addWidget(right_widget)
        
        splitter.setSizes([350, 450])
        layout.addWidget(splitter, stretch=1)
        
        tab_widget.setLayout(layout)
        self.tabs.addTab(tab_widget, "📁 资源管理")

    def open_project_folder(self):
        """Opens project folder in system file explorer."""
        if self.project_path and self.project_path.exists():
            QDesktopServices.openUrl(QUrl(self.project_path.as_uri()))

    def refresh_gdrive_cookie_btn(self):
        """Updates the Google Drive Cookie button label and badge based on current config."""
        btn = getattr(self, "btn_gdrive_cookie", None)
        if btn is None:
            return
        cm = getattr(self, "config_manager", None)
        if cm is None:
            mw = self.window()
            cm = getattr(mw, "config_manager", None) if mw is not None else None
        ck_path = str(getattr(cm, "gdrive_cookies_file", "") or "").strip() if cm is not None else ""
        if not ck_path:
            btn.setText("🍪 网盘Cookie")
            btn.setStyleSheet("background-color: #4F46E5; color: white; font-weight: bold;")
            btn.setToolTip(
                "当前未配置 Google Drive 网盘 Cookie。\n"
                "当云盘链接未设为「知道链接的任何人均可查看」（下载报 401）时，点击导入浏览器导出的 drive.google.com cookies.txt 即可全局直接下载。"
            )
            return

        from services.downloader import summarize_gdrive_cookies_file
        info = summarize_gdrive_cookies_file(ck_path)
        fname = os.path.basename(ck_path)
        if not info.get("exists"):
            btn.setText("🍪 Cookie缺失")
            btn.setStyleSheet("background-color: #D97706; color: white; font-weight: bold;")
            btn.setToolTip(f"已配置的网盘 Cookie 文件不存在：\n{ck_path}\n请点击重新选择或清除。")
        elif info.get("has_auth_cookies"):
            btn.setText("🍪 网盘Cookie✓")
            btn.setStyleSheet("background-color: #059669; color: white; font-weight: bold;")
            btn.setToolTip(
                f"已启用 Google Drive 登录 Cookie：{fname}\n"
                f"有效 Google Cookie：{info.get('google_count', 0)} 条（已含登录态）\n"
                f"点击可替换或清除。"
            )
        else:
            btn.setText("🍪 Cookie无效")
            btn.setStyleSheet("background-color: #D97706; color: white; font-weight: bold;")
            btn.setToolTip(
                f"文件 {fname} 中未检测到有效 Google 登录 Cookie（可能选成了其他网站的 cookies.txt 或已过期）。\n"
                f"请点击重新导入从 drive.google.com 导出的 Netscape 格式 cookies.txt。"
            )

    def configure_gdrive_cookies(self):
        """Lets the user import, inspect, or clear a Netscape cookies.txt for authenticated Google Drive downloads."""
        from PyQt6.QtWidgets import QFileDialog
        from services.downloader import summarize_gdrive_cookies_file

        cm = getattr(self, "config_manager", None)
        mw = self.window()
        if cm is None and mw is not None:
            cm = getattr(mw, "config_manager", None)

        cur_path = str(getattr(cm, "gdrive_cookies_file", "") or "").strip() if cm is not None else ""
        if cur_path:
            info = summarize_gdrive_cookies_file(cur_path)
            if not info.get("exists"):
                status_line = f"⚠️ 当前文件不存在：{cur_path}"
            elif info.get("has_auth_cookies"):
                status_line = f"✅ 已生效：{cur_path}\n   （检测到 {info.get('google_count', 0)} 条有效 Google Cookie，含登录态）"
            else:
                status_line = (
                    f"⚠️ 当前文件不含有效 Google 登录 Cookie：{cur_path}\n"
                    f"   （有效 Google Cookie：{info.get('google_count', 0)} 条，过期：{info.get('expired_google_count', 0)} 条）"
                )
        else:
            status_line = "未配置（仅能下载「知道链接的任何人均可查看」的公开链接）"

        box = QMessageBox(self)
        box.setWindowTitle("🍪 Google Drive 网盘登录 Cookie 配置")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(
            f"当前状态：\n{status_line}\n\n"
            "如果同事分享的 Google Drive 文件夹/图片在浏览器里能打开、但在软件里下载报 401，"
            "说明该链接需要登录团队 Google 账号才能访问。\n\n"
            "10 秒配置方法：\n"
            "1. 在已登录该 Google 账号的浏览器（Brave/Chrome）打开任意一个可访问的 drive.google.com 页面；\n"
            "2. 使用「Get cookies.txt LOCALLY」等扩展导出 Netscape 格式 cookies.txt（与 IG.txt 导出方式相同）；\n"
            "3. 点下方「📁 选择 cookies.txt」导入，全软件所有项目与合拍模块立刻生效。"
        )
        btn_pick = box.addButton("📁 选择 cookies.txt", QMessageBox.ButtonRole.AcceptRole)
        btn_clear = None
        if cur_path:
            btn_clear = box.addButton("🗑️ 清除 Cookie", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("关闭", QMessageBox.ButtonRole.RejectRole)
        box.exec()

        clicked = box.clickedButton()
        new_path = None
        if clicked is btn_pick:
            start_dir = os.path.dirname(cur_path) if (cur_path and os.path.isdir(os.path.dirname(cur_path))) else ""
            chosen, _ = QFileDialog.getOpenFileName(
                self,
                "选择 Google Drive Netscape 格式 cookies.txt",
                start_dir,
                "Cookies 文本文件 (*.txt);;所有文件 (*)",
            )
            if not chosen:
                return
            new_path = os.path.normpath(chosen)
        elif btn_clear is not None and clicked is btn_clear:
            new_path = ""
        else:
            return

        if cm is not None:
            cm.gdrive_cookies_file = new_path
            cm.save()

        # Sync button badge across all open workspace detail widgets
        if mw is not None and hasattr(mw, "workspace_pages"):
            for ws_page in (getattr(mw, "workspace_pages", None) or []):
                dw = getattr(ws_page, "detail_widget", None)
                if dw is not None and hasattr(dw, "refresh_gdrive_cookie_btn"):
                    try:
                        dw.refresh_gdrive_cookie_btn()
                    except Exception:
                        pass
        else:
            self.refresh_gdrive_cookie_btn()

        if new_path:
            check = summarize_gdrive_cookies_file(new_path)
            if check.get("has_auth_cookies"):
                QMessageBox.information(
                    self,
                    "网盘 Cookie 已生效",
                    f"✅ 已保存 Google Drive Cookie（检测到 {check.get('google_count', 0)} 条有效 Google Cookie，支持 #HttpOnly_）。\n"
                    "现在可以直接点击「📥 下载/导入资源」或批量下载全部项目！",
                )
            else:
                QMessageBox.warning(
                    self,
                    "未检测到 Google 登录态",
                    f"⚠️ 已保存文件路径，但该文件中未检测到有效的 Google 登录 Cookie（有效 {check.get('google_count', 0)} 条，过期 {check.get('expired_google_count', 0)} 条）。\n"
                    "请确认您是在已登录的 drive.google.com 标签页下导出的 Netscape 格式 cookies.txt（而非 IG/FB 的 cookies.txt）。",
                )

    def pick_local_media_folder(self):
        """Lets the user pick a local folder containing character images and appends/fills txt_gdrive_url."""
        from PyQt6.QtWidgets import QFileDialog
        from services.downloader import parse_resource_entries, normalize_local_path

        cur_text = self.txt_gdrive_url.toPlainText().strip()
        start_dir = ""
        if cur_text:
            for ent in reversed(parse_resource_entries(cur_text)):
                lp = normalize_local_path(ent)
                if lp and lp.exists():
                    start_dir = str(lp if lp.is_dir() else lp.parent)
                    break
        chosen = QFileDialog.getExistingDirectory(self, "选择本地人物图片文件夹", start_dir)
        if not chosen:
            return
        chosen = os.path.normpath(chosen)
        lines = [ln.strip() for ln in cur_text.splitlines() if ln.strip()]
        if chosen not in lines:
            lines.append(chosen)
        new_text = "\n".join(lines)
        self.txt_gdrive_url.setPlainText(new_text)
        if self.project_model:
            self.project_model.google_drive_url = new_text
            self.project_model.save()

    def start_download(self):
        """Starts background cloud download or local folder/image import by delegating to MainWindow."""
        url = self.txt_gdrive_url.toPlainText().strip()
        if not url:
            QMessageBox.warning(self, "错误", "素材来源为空，请填写谷歌云盘链接或本地文件夹/图片路径。")
            return

        if self.project_model and self.project_model.google_drive_url != url:
            self.project_model.google_drive_url = url
            self.project_model.save()
            
        main_win = self.window()
        is_dl = False
        if hasattr(main_win, "is_project_downloading"):
            is_dl = main_win.is_project_downloading(self.project_path)
        elif hasattr(main_win, "active_downloads") and self.project_model.project_id in main_win.active_downloads:
            is_dl = True
        if is_dl:
            QMessageBox.warning(self, "提示", "该项目的素材获取任务已在后台运行中，请等待完成。")
            return
            
        if hasattr(main_win, "start_background_download"):
            self.btn_download.setEnabled(False)
            self.lbl_download_status.setText("下载状态: 初始化中...")
            try:
                main_win.start_background_download(
                    self.project_model.project_id, url, self.project_path, workspace_page=getattr(self, "workspace_page", None)
                )
            except TypeError:
                main_win.start_background_download(self.project_model.project_id, url, self.project_path)
        else:
            # Fallback if window is not initialized
            downloads_dir = self.project_path / "downloads"
            self.btn_download.setEnabled(False)
            self.lbl_download_status.setText("下载状态: 初始化中...")
            if not hasattr(self, "_fallback_dl_threads"):
                self._fallback_dl_threads = set()
            if hasattr(self, "download_thread") and self.download_thread:
                try:
                    if self.download_thread.isRunning():
                        self.download_thread.stop()
                except Exception:
                    pass
                self.download_thread = None
            cm = getattr(self, "config_manager", None)
            ck_file = str(getattr(cm, "gdrive_cookies_file", "") or "").strip() if cm is not None else None
            th = DownloadThread(url, downloads_dir, parent=self, cookies_file=ck_file)
            self.download_thread = th
            self._fallback_dl_threads.add(th)
            th.status_signal.connect(self.on_download_status_updated)

            def _on_local_fallback_done(ok, msg):
                if self.project_model:
                    try:
                        self.project_model.rename_images()
                    except Exception:
                        pass
                self.on_download_finished(ok, msg)

            def _on_local_fallback_exit(thread_ref=th):
                self._fallback_dl_threads.discard(thread_ref)
                if getattr(self, "download_thread", None) is thread_ref:
                    self.download_thread = None
                try:
                    thread_ref.deleteLater()
                except RuntimeError:
                    pass

            th.finished_signal.connect(_on_local_fallback_done)
            th.finished.connect(_on_local_fallback_exit)
            th.start()

    def on_download_status_updated(self, msg):
        self.lbl_download_status.setText(f"下载状态: {msg}")

    def on_download_finished(self, success, msg):
        self.btn_download.setEnabled(True)
        if success:
            self.lbl_download_status.setText("下载状态: 下载完成！")
            QMessageBox.information(self, "下载完成", msg)
        else:
            self.lbl_download_status.setText(f"下载状态: 下载失败 - {msg}")
            if ("网盘Cookie" in msg or "HTTP 401" in msg) and hasattr(self, "configure_gdrive_cookies"):
                box = QMessageBox(self)
                box.setWindowTitle("下载失败（需要 Google Drive 登录权限）")
                box.setIcon(QMessageBox.Icon.Warning)
                box.setText(msg)
                btn_cfg = box.addButton("🍪 立即配置网盘Cookie", QMessageBox.ButtonRole.AcceptRole)
                box.addButton("关闭", QMessageBox.ButtonRole.RejectRole)
                box.exec()
                if box.clickedButton() is btn_cfg:
                    self.configure_gdrive_cookies()
            else:
                QMessageBox.critical(self, "下载失败", msg)
            
        # Refresh local files list
        self.refresh_media_list()
        
        # Update metadata.json list
        if self.project_model:
            self.project_model.update_media_files()
            if success:
                self.populate_segments_table()

    def refresh_media_list(self):
        """Populates list_media with files inside project_dir/downloads."""
        self.list_media.clear()
        if not self.project_path:
            return
            
        downloads_dir = self.project_path / "downloads"
        if downloads_dir.exists():
            for item in downloads_dir.iterdir():
                if item.is_file():
                    # Display filename and file size in KB
                    size_kb = item.stat().st_size / 1024
                    list_item = QListWidgetItem(f"{item.name} ({size_kb:.1f} KB)")
                    list_item.setData(Qt.ItemDataRole.UserRole, item.name)
                    self.list_media.addItem(list_item)
                    
        # Refresh combo_prop_image dropdown in property panel
        if hasattr(self, "combo_prop_image"):
            self.refresh_prop_image_combo_items()

    def open_media_file(self, qmodelindex):
        """Double click handler to open the media file with default system player/viewer."""
        current_item = self.list_media.currentItem()
        if not current_item:
            return
        filename = current_item.data(Qt.ItemDataRole.UserRole)
        if not filename:
            return
        file_path = self.project_path / "downloads" / filename
        
        if file_path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(file_path.resolve())))

    def on_media_selection_changed(self, current, previous):
        """Displays a preview of the selected image on the right side."""
        if not current:
            self.lbl_preview.clear()
            self.lbl_preview.setText("选择左侧素材以预览...")
            return
            
        filename = current.data(Qt.ItemDataRole.UserRole)
        if not filename:
            self.lbl_preview.clear()
            self.lbl_preview.setText("无有效文件名")
            return
            
        file_path = self.project_path / "downloads" / filename
        
        if file_path.exists():
            from services.thumb_cache import load_scaled_pixmap_cached

            w = max(100, self.lbl_preview.width() - 12)
            h = max(100, self.lbl_preview.height() - 12)
            scaled_pixmap = load_scaled_pixmap_cached(file_path, max_w=w, max_h=h)
            if not scaled_pixmap.isNull():
                self.lbl_preview.setPixmap(scaled_pixmap)
            else:
                self.lbl_preview.clear()
                self.lbl_preview.setText("无法预览此文件格式")
        else:
            self.lbl_preview.clear()
            self.lbl_preview.setText("文件不存在")

    def show_media_context_menu(self, pos):
        """Right-click context menu on list_media."""
        item = self.list_media.itemAt(pos)
        if not item:
            return
        if not item.isSelected():
            self.list_media.clearSelection()
            item.setSelected(True)
            self.list_media.setCurrentItem(item)
        sel_cnt = len(self.list_media.selectedItems())
        menu = QMenu(self)
        flip_lbl = f"↔️ 左右翻转选中的 {sel_cnt} 张图片（替换并删除原图）" if sel_cnt > 1 else "↔️ 左右翻转选中图片（替换并删除原图）"
        del_lbl = f"🗑️ 批量删除选中的 {sel_cnt} 张图片" if sel_cnt > 1 else "🗑️ 删除"
        act_flip = menu.addAction(flip_lbl)
        act_rename = menu.addAction("✏️ 单个命名") if sel_cnt <= 1 else None
        act_delete = menu.addAction(del_lbl)
        chosen = menu.exec(self.list_media.viewport().mapToGlobal(pos))
        if chosen == act_flip:
            self.flip_selected_media_files()
        elif act_rename is not None and chosen == act_rename:
            self.rename_media_file()
        elif chosen == act_delete:
            self.delete_media_file()

    def flip_selected_media_files(self):
        """
        将资源管理中选中的图片进行左右水平翻转：
        生成翻转后的新图片替换原来的老图片，继承原图片名称，并删除原图片文件。
        """
        if not self.project_path:
            return

        selected_items = self.list_media.selectedItems()
        if not selected_items:
            cur = self.list_media.currentItem()
            if cur:
                selected_items = [cur]

        if not selected_items:
            QMessageBox.warning(self, "提示", "请先在左侧列表中选择要翻转的图片文件（可按住 Ctrl 或 Shift 多选）。")
            return

        selected_names = []
        for it in selected_items:
            fn = it.data(Qt.ItemDataRole.UserRole)
            if fn and fn not in selected_names:
                selected_names.append(fn)

        if not selected_names:
            return

        current_item = self.list_media.currentItem()
        current_name = current_item.data(Qt.ItemDataRole.UserRole) if current_item else selected_names[0]

        # 先释放预览可能占用的引用
        self.lbl_preview.clear()

        flipped_ok = []
        flipped_err = []
        downloads_dir = self.project_path / "downloads"

        for fn in selected_names:
            fp = downloads_dir / fn
            try:
                flip_image_horizontally_replace(fp)
                flipped_ok.append(fn)
            except Exception as e:
                flipped_err.append(f"{fn}: {e}")

        # 更新列表项显示的大小并保持选中状态
        for i in range(self.list_media.count()):
            it = self.list_media.item(i)
            fn = it.data(Qt.ItemDataRole.UserRole)
            if fn in flipped_ok:
                fp = downloads_dir / fn
                if fp.exists():
                    size_kb = fp.stat().st_size / 1024
                    it.setText(f"{fp.name} ({size_kb:.1f} KB)")

        # 刷新右侧大图预览
        self.on_media_selection_changed(self.list_media.currentItem(), None)

        # 刷新工作台属性面板中的下拉框缩略图与当前首/尾帧预览
        if hasattr(self, "combo_prop_image"):
            self.refresh_prop_image_combo_items()
            cur_prop_img = self.combo_prop_image.currentData()
            if cur_prop_img in flipped_ok:
                self.update_prop_image_preview(cur_prop_img)
        if hasattr(self, "combo_prop_end_image"):
            cur_prop_end_img = self.combo_prop_end_image.currentData()
            if cur_prop_end_img in flipped_ok:
                self.update_prop_end_image_preview(cur_prop_end_img)

        if flipped_ok:
            names_preview = "、".join(flipped_ok[:5]) + ("..." if len(flipped_ok) > 5 else "")
            self.lbl_download_status.setText(f"状态: ✅ 已左右翻转并替换原图 ({len(flipped_ok)} 张): {names_preview}")

        if flipped_err:
            QMessageBox.warning(
                self, "部分翻转失败",
                f"成功翻转 {len(flipped_ok)} 张，失败 {len(flipped_err)} 张：\n\n" + "\n".join(flipped_err[:10])
            )
        elif len(flipped_ok) > 1:
            QMessageBox.information(
                self, "批量翻转完成",
                f"已成功将选中的 {len(flipped_ok)} 张图片左右翻转！\n\n新图片已替换并删除原图（保留原文件名）。"
            )

    def rename_media_file(self):
        """Renames the selected media file and updates all segment references."""
        current_item = self.list_media.currentItem()
        if not current_item:
            QMessageBox.warning(self, "提示", "请先在左侧列表中选择要重命名的文件。")
            return
        
        old_name = current_item.data(Qt.ItemDataRole.UserRole)
        if not old_name:
            return
        
        old_path = self.project_path / "downloads" / old_name
        if not old_path.exists():
            QMessageBox.warning(self, "提示", f"文件不存在: {old_name}")
            return
        
        # Get the file extension
        old_suffix = old_path.suffix
        old_stem = old_path.stem
        
        # Ask user for new name (without extension)
        new_stem, ok = QInputDialog.getText(
            self, "重命名文件", 
            f"当前文件名: {old_name}\n\n请输入新文件名（不含扩展名）:",
            QLineEdit.EchoMode.Normal, old_stem
        )
        
        if not ok or not new_stem.strip():
            return
        
        new_stem = new_stem.strip()
        # Sanitize: remove invalid filename characters
        invalid_chars = '<>:"/\\|?*'
        for ch in invalid_chars:
            new_stem = new_stem.replace(ch, '_')
        
        new_name = new_stem + old_suffix
        new_path = self.project_path / "downloads" / new_name
        
        if new_name == old_name:
            return  # No change
        
        if new_path.exists():
            QMessageBox.warning(self, "重命名失败", f"目标文件名已存在: {new_name}\n请使用其他名称。")
            return
        
        try:
            old_path.rename(new_path)
        except Exception as e:
            QMessageBox.critical(self, "重命名失败", f"无法重命名文件:\n{e}")
            return
        
        # Update all segment references (image_name, end_image_name)
        updated_count = 0
        if self.project_model and self.project_model.spanish_segments:
            for seg in self.project_model.spanish_segments:
                if seg.get("image_name") == old_name:
                    seg["image_name"] = new_name
                    updated_count += 1
                if seg.get("end_image_name") == old_name:
                    seg["end_image_name"] = new_name
                    updated_count += 1
            # Save updated metadata
            self.project_model.save()
        
        # Refresh UI
        self.refresh_media_list()
        self.populate_segments_table()
        
        msg = f"文件已重命名: {old_name} → {new_name}"
        if updated_count > 0:
            msg += f"\n\n同时更新了 {updated_count} 处分句素材关联引用。"
        QMessageBox.information(self, "重命名成功", msg)

    def auto_rename_project_images(self):
        """Automatically rename all images in the project based on the rule."""
        if not self.project_model:
            return
            
        reply = QMessageBox.question(
            self, "确认一键重命名",
            "是否要为本项目里的图片进行自动编号？\n\n(将紧接全局已有的最大序号往后命名)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            try:
                renamed_count = self.project_model.rename_images()
                self.project_model.update_media_files()
                self.refresh_media_list()
                self.populate_segments_table()
                QMessageBox.information(self, "完成", f"重命名完成，共重命名了 {renamed_count} 张图片！")
            except Exception as e:
                QMessageBox.critical(self, "错误", f"重命名失败: {e}")

    def global_rename_all_images(self):
        """Triggers the global batch rename for all projects in the owning workspace."""
        main_win = self.window()
        if hasattr(main_win, "batch_rename_all_images"):
            try:
                main_win.batch_rename_all_images(workspace_page=getattr(self, "workspace_page", None))
            except TypeError:
                main_win.batch_rename_all_images()
        else:
            QMessageBox.warning(self, "提示", "主窗口未提供该功能。")

    def delete_media_file(self):
        """Deletes one or multiple selected media files and clears all segment references to them."""
        if not self.project_path:
            return

        selected_items = self.list_media.selectedItems()
        if not selected_items:
            cur = self.list_media.currentItem()
            if cur:
                selected_items = [cur]

        if not selected_items:
            QMessageBox.warning(self, "提示", "请先在左侧列表中选择要删除的文件（可按住 Ctrl 或 Shift 多选）。")
            return

        selected_names: list[str] = []
        for it in selected_items:
            fn = it.data(Qt.ItemDataRole.UserRole)
            if fn and fn not in selected_names:
                selected_names.append(fn)

        if not selected_names:
            return

        downloads_dir = self.project_path / "downloads"
        existing_targets: list[tuple[str, Path]] = []
        missing_names: list[str] = []
        total_bytes = 0
        for fn in selected_names:
            fp = downloads_dir / fn
            if fp.exists():
                existing_targets.append((fn, fp))
                try:
                    total_bytes += fp.stat().st_size
                except OSError:
                    pass
            else:
                missing_names.append(fn)

        if not existing_targets:
            QMessageBox.warning(self, "提示", f"所选文件已不存在: {', '.join(missing_names[:5])}")
            self.refresh_media_list()
            return

        target_name_set = {fn for fn, _ in existing_targets}

        # Check how many segment slots reference any of the selected files
        ref_count = 0
        if self.project_model and self.project_model.spanish_segments:
            for seg in self.project_model.spanish_segments:
                if seg.get("image_name") in target_name_set:
                    ref_count += 1
                if seg.get("end_image_name") in target_name_set:
                    ref_count += 1

        ref_warning = ""
        if ref_count > 0:
            ref_warning = f"\n\n⚠️ 注意: 有 {ref_count} 处分句正在引用所选文件作为素材，删除后将自动清除这些关联。"

        size_kb = total_bytes / 1024
        size_txt = f"{size_kb / 1024:.2f} MB" if size_kb >= 1024 else f"{size_kb:.1f} KB"

        if len(existing_targets) == 1:
            only_name = existing_targets[0][0]
            confirm_text = (
                f"确定要删除以下文件吗？\n\n"
                f"文件名: {only_name}\n"
                f"文件大小: {size_txt}"
                f"{ref_warning}"
            )
        else:
            preview_lines = "\n".join(f"• {fn}" for fn, _ in existing_targets[:8])
            if len(existing_targets) > 8:
                preview_lines += f"\n• ... 等共 {len(existing_targets)} 个文件"
            confirm_text = (
                f"确定要批量删除选中的 {len(existing_targets)} 个文件吗？\n\n"
                f"{preview_lines}\n\n"
                f"总计大小: {size_txt}"
                f"{ref_warning}"
            )

        res = QMessageBox.question(
            self, "确认删除",
            confirm_text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if res != QMessageBox.StandardButton.Yes:
            return

        # 先释放预览可能占用的图片引用，避免 Windows 文件锁
        self.lbl_preview.clear()
        self.lbl_preview.setText("选择左侧素材以预览...")

        deleted_names: set[str] = set()
        failed_errors: list[str] = []
        for fn, fp in existing_targets:
            try:
                fp.unlink()
                deleted_names.add(fn)
            except Exception as e:
                failed_errors.append(f"{fn}: {e}")

        if not deleted_names:
            QMessageBox.critical(self, "删除失败", "无法删除所选文件:\n" + "\n".join(failed_errors[:10]))
            return

        # Clear all segment references to any deleted file
        cleared_count = 0
        if self.project_model:
            if self.project_model.spanish_segments:
                for seg in self.project_model.spanish_segments:
                    if seg.get("image_name") in deleted_names:
                        seg["image_name"] = ""
                        cleared_count += 1
                    if seg.get("end_image_name") in deleted_names:
                        seg["end_image_name"] = ""
                        cleared_count += 1
            self.project_model.update_media_files()
            self.project_model.save()

        # Refresh UI
        self.refresh_media_list()
        self.populate_segments_table()

        if len(deleted_names) == 1 and not failed_errors:
            only_deleted = next(iter(deleted_names))
            msg = f"文件已删除: {only_deleted}"
        else:
            msg = f"已批量删除 {len(deleted_names)} 个文件！"
        if cleared_count > 0:
            msg += f"\n已清除 {cleared_count} 处分句素材关联引用。"
        if failed_errors:
            msg += f"\n\n⚠️ 有 {len(failed_errors)} 个文件删除失败：\n" + "\n".join(failed_errors[:8])
            QMessageBox.warning(self, "部分删除完成", msg)
        else:
            QMessageBox.information(self, "删除成功", msg)
