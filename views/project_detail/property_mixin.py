# -*- coding: utf-8 -*-
"""右侧「片段属性配置」面板与分句图片解析相关方法。

由 ProjectDetailWidget 通过多重继承组合使用，方法内的 self 即 ProjectDetailWidget 实例。"""
from views.project_detail.common import *  # noqa: F401,F403
from views.project_detail.common import logger  # noqa: F401
from PyQt6.QtCore import QThread, pyqtSignal, QSize
from PyQt6.QtWidgets import QListWidget, QListWidgetItem, QDialog, QFileDialog, QAbstractItemView
import shutil


class _ReferenceImagesPickerDialog(QDialog):
    """素材模式 (VIDEO_REFERENCES) 多参考图勾选弹窗（支持缩略图预览、多选及直接导入本地图片到 downloads/）。"""

    def __init__(self, project_path, current_selected: list[str], icon_fn, parent=None):
        super().__init__(parent)
        self.project_path = Path(project_path) if project_path else None
        self._icon_fn = icon_fn
        self._initial_selected = list(current_selected or [])
        self._selected_order: list[str] = list(self._initial_selected)
        self.setWindowTitle("🧩 选择素材模式多参考图")
        self.resize(520, 480)
        self._init_ui()
        self._populate_items()

    def _init_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(8)

        lbl = QLabel("勾选本项目 downloads/ 下的图片作为当前分句的参考图（支持多选，按勾选先后顺序排列）：")
        lbl.setWordWrap(True)
        lbl.setStyleSheet("color: #5D4037; font-size: 12px; font-weight: bold;")
        lay.addWidget(lbl)

        top_bar = QHBoxLayout()
        top_bar.setSpacing(6)
        btn_all = QPushButton("☑️ 全选")
        btn_all.clicked.connect(self._select_all)
        btn_none = QPushButton("☐ 全不选")
        btn_none.clicked.connect(self._select_none)
        btn_import = QPushButton("📂 从电脑导入图片")
        btn_import.setStyleSheet("background-color: #0EA5E9; color: white; font-weight: bold;")
        btn_import.clicked.connect(self._import_local_images)
        top_bar.addWidget(btn_all)
        top_bar.addWidget(btn_none)
        top_bar.addWidget(btn_import)
        top_bar.addStretch()
        self.lbl_count = QLabel("已选: 0 张")
        self.lbl_count.setStyleSheet("color: #0369A1; font-size: 12px; font-weight: bold;")
        top_bar.addWidget(self.lbl_count)
        lay.addLayout(top_bar)

        self.list_widget = QListWidget()
        self.list_widget.setIconSize(QSize(48, 48))
        self.list_widget.setSpacing(2)
        self.list_widget.setStyleSheet("""
            QListWidget {
                background-color: white;
                border: 1px solid #D7CCC8;
                border-radius: 4px;
                font-size: 12px;
                color: #3E2723;
            }
            QListWidget::item { padding: 4px; }
            QListWidget::item:selected { background-color: #FFE0B2; color: #3E2723; }
        """)
        self.list_widget.itemChanged.connect(self._on_item_changed)
        lay.addWidget(self.list_widget, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("✅ 确定应用")
        btn_ok.setStyleSheet("background-color: #10B981; color: white; font-weight: bold; padding: 6px 16px;")
        btn_ok.clicked.connect(self.accept)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_ok)
        lay.addLayout(btn_row)

    def _populate_items(self):
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        sel_low = {s.lower() for s in self._selected_order}
        if self.project_path:
            dl = self.project_path / "downloads"
            exts = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
            if dl.exists():
                for p in sorted(dl.iterdir(), key=lambda x: x.name):
                    if p.is_file() and p.suffix.lower() in exts:
                        it = QListWidgetItem(p.name)
                        it.setData(Qt.ItemDataRole.UserRole, p.name)
                        it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                        it.setCheckState(Qt.CheckState.Checked if p.name.lower() in sel_low else Qt.CheckState.Unchecked)
                        if callable(self._icon_fn):
                            try:
                                it.setIcon(self._icon_fn(p, sync=True))
                            except Exception:
                                pass
                        self.list_widget.addItem(it)
        self.list_widget.blockSignals(False)
        self._update_count_label()

    def _on_item_changed(self, item: QListWidgetItem):
        name = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
        if not name:
            return
        if item.checkState() == Qt.CheckState.Checked:
            if all(x.lower() != name.lower() for x in self._selected_order):
                self._selected_order.append(name)
        else:
            self._selected_order = [x for x in self._selected_order if x.lower() != name.lower()]
        self._update_count_label()

    def _update_count_label(self):
        n = len(self._selected_order)
        self.lbl_count.setText(f"已选: {n} 张")

    def _select_all(self):
        self.list_widget.blockSignals(True)
        self._selected_order = []
        for i in range(self.list_widget.count()):
            it = self.list_widget.item(i)
            it.setCheckState(Qt.CheckState.Checked)
            self._selected_order.append(str(it.data(Qt.ItemDataRole.UserRole) or ""))
        self.list_widget.blockSignals(False)
        self._update_count_label()

    def _select_none(self):
        self.list_widget.blockSignals(True)
        self._selected_order = []
        for i in range(self.list_widget.count()):
            self.list_widget.item(i).setCheckState(Qt.CheckState.Unchecked)
        self.list_widget.blockSignals(False)
        self._update_count_label()

    def _import_local_images(self):
        if not self.project_path:
            return
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "选择要导入并作为参考图的图片",
            "",
            "图片文件 (*.png *.jpg *.jpeg *.webp *.gif *.bmp)",
        )
        if not files:
            return
        dl = self.project_path / "downloads"
        dl.mkdir(parents=True, exist_ok=True)
        for fp in files:
            src = Path(fp)
            if not src.is_file():
                continue
            dst = dl / src.name
            try:
                if src.resolve() != dst.resolve():
                    shutil.copy2(src, dst)
                if all(x.lower() != dst.name.lower() for x in self._selected_order):
                    self._selected_order.append(dst.name)
            except Exception as e:
                logger.warning(f"导入参考图失败 [{src.name}]: {e}")
        self._populate_items()

    def selected_names(self) -> list[str]:
        # 只保留磁盘上真实存在且被勾选的条目，严格维持勾选先后顺序
        present = {
            str(self.list_widget.item(i).data(Qt.ItemDataRole.UserRole) or "").lower(): str(self.list_widget.item(i).data(Qt.ItemDataRole.UserRole) or "")
            for i in range(self.list_widget.count())
            if self.list_widget.item(i).checkState() == Qt.CheckState.Checked
        }
        ordered = []
        seen = set()
        for nm in self._selected_order:
            low = nm.lower()
            if low in present and low not in seen:
                ordered.append(present[low])
                seen.add(low)
        for low, nm in present.items():
            if low not in seen:
                ordered.append(nm)
                seen.add(low)
        return ordered


def _decode_small_qimage(file_path, size=24):
    """线程安全：用 PIL 解码并缩放成小图，返回 QImage（QImage 可跨线程传递，QPixmap/QIcon 不行）。"""
    from PyQt6.QtGui import QImage
    try:
        from PIL import Image
        with Image.open(file_path) as pil_img:
            pil_img.draft("RGB", (size * 2, size * 2))
            pil_img.thumbnail((size, size))
            rgba = pil_img.convert("RGBA")
            w, h = rgba.size
            return QImage(rgba.tobytes("raw", "RGBA"), w, h, QImage.Format.Format_RGBA8888).copy()
    except Exception:
        return None


class _IconDecodeThread(QThread):
    decoded = pyqtSignal(object, object)  # cache_key(tuple), QImage|None

    def __init__(self, keys, parent=None):
        super().__init__(parent)
        self.keys = list(keys)

    def run(self):
        for key in self.keys:
            if self.isInterruptionRequested():
                return
            self.decoded.emit(key, _decode_small_qimage(key[0]))


class PropertyPanelMixin:
    def init_property_panel(self):
        panel_layout = QVBoxLayout(self.property_panel)
        panel_layout.setContentsMargins(10, 0, 10, 0)
        panel_layout.setSpacing(10)
        
        # Title and End Frame Toggle Row
        title_row = QHBoxLayout()
        lbl_title = QLabel("⚙️ 片段属性配置")
        lbl_title.setStyleSheet("font-size: 14px; font-weight: bold; color: #5D4037;")
        title_row.addWidget(lbl_title)
        title_row.addStretch()
        
        self.chk_enable_end_frame = QCheckBox("启用尾帧")
        self.chk_enable_end_frame.setToolTip("开启后，支持为每句配置尾帧，并将尾帧自动联动为下一句的首帧。")
        self.chk_enable_end_frame.setStyleSheet("font-size: 12px; color: #5D4037; font-weight: bold;")
        self.chk_enable_end_frame.toggled.connect(self.on_enable_end_frame_toggled)
        title_row.addWidget(self.chk_enable_end_frame)
        panel_layout.addLayout(title_row)
        
        # Separator line
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        line.setStyleSheet("color: #D7CCC8;")
        panel_layout.addWidget(line)
        
        # Selected Segment Info
        self.lbl_prop_index = QLabel("当前句：无选择")
        self.lbl_prop_index.setStyleSheet("color: #8D6E63; font-weight: bold;")
        panel_layout.addWidget(self.lbl_prop_index)
        
        self.txt_prop_text = QTextEdit()
        self.txt_prop_text.setReadOnly(True)
        self.txt_prop_text.setMaximumHeight(80)
        self.txt_prop_text.setStyleSheet("""
            QTextEdit {
                background-color: #F5F5F5;
                color: #5D4037;
                border: 1px solid #E0D7D3;
                font-size: 12px;
            }
        """)
        panel_layout.addWidget(self.txt_prop_text)
        
        # 1. First Image selector
        self.lbl_prop_first_image = QLabel("📸 首帧图片素材:")
        panel_layout.addWidget(self.lbl_prop_first_image)
        self.combo_prop_image = QComboBox()
        self.combo_prop_image.setMaxVisibleItems(12)
        self.combo_prop_image.view().setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.combo_prop_image.setStyleSheet("""
            QComboBox {
                combobox-popup: 0;
                background-color: white;
                border: 1px solid #D7CCC8;
                border-radius: 4px;
                padding: 4px 8px;
            }
            QComboBox QAbstractItemView {
                border: 1px solid #D7CCC8;
                background-color: white;
                selection-background-color: #FFE0B2;
                selection-color: #5D4037;
                outline: none;
            }
        """)
        self.combo_prop_image.currentIndexChanged.connect(self.on_prop_image_changed)
        panel_layout.addWidget(self.combo_prop_image)
        
        # First Image preview
        self.lbl_prop_preview = QLabel("无首帧预览")
        self.lbl_prop_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_prop_preview.setMinimumHeight(120)
        self.lbl_prop_preview.setMaximumHeight(160)
        self.lbl_prop_preview.setStyleSheet("""
            QLabel {
                background-color: #EFEBE9;
                border: 1px solid #D7CCC8;
                border-radius: 4px;
                color: #8D6E63;
                font-size: 11px;
                font-weight: normal;
            }
        """)
        panel_layout.addWidget(self.lbl_prop_preview)
        
        # 2. End Image selector & preview (in togglable container)
        self.container_end_image = QWidget()
        end_img_layout = QVBoxLayout(self.container_end_image)
        end_img_layout.setContentsMargins(0, 0, 0, 0)
        end_img_layout.setSpacing(6)
        
        self.lbl_prop_end_image = QLabel("🎬 尾帧图片素材 (下一句首帧自动跟随):")
        end_img_layout.addWidget(self.lbl_prop_end_image)
        
        self.combo_prop_end_image = QComboBox()
        self.combo_prop_end_image.setMaxVisibleItems(12)
        self.combo_prop_end_image.view().setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.combo_prop_end_image.setStyleSheet("""
            QComboBox {
                combobox-popup: 0;
                background-color: white;
                border: 1px solid #D7CCC8;
                border-radius: 4px;
                padding: 4px 8px;
            }
            QComboBox QAbstractItemView {
                border: 1px solid #D7CCC8;
                background-color: white;
                selection-background-color: #FFE0B2;
                selection-color: #5D4037;
                outline: none;
            }
        """)
        self.combo_prop_end_image.currentIndexChanged.connect(self.on_prop_end_image_changed)
        end_img_layout.addWidget(self.combo_prop_end_image)
        
        self.lbl_prop_end_preview = QLabel("无尾帧预览")
        self.lbl_prop_end_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_prop_end_preview.setMinimumHeight(120)
        self.lbl_prop_end_preview.setMaximumHeight(160)
        self.lbl_prop_end_preview.setStyleSheet("""
            QLabel {
                background-color: #EFEBE9;
                border: 1px solid #D7CCC8;
                border-radius: 4px;
                color: #8D6E63;
                font-size: 11px;
                font-weight: normal;
            }
        """)
        end_img_layout.addWidget(self.lbl_prop_end_preview)
        
        panel_layout.addWidget(self.container_end_image)
        self.container_end_image.setVisible(self.enable_end_frame)
        
        # Segment-specific template selector
        panel_layout.addWidget(QLabel("📐 片段专属模板:"))
        self.combo_prop_template = NoWheelComboBox()
        self.combo_prop_template.setMaxVisibleItems(12)
        self.combo_prop_template.view().setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.combo_prop_template.setStyleSheet("""
            QComboBox {
                combobox-popup: 0;
                background-color: white;
                border: 1px solid #D7CCC8;
                border-radius: 4px;
                padding: 4px 8px;
            }
            QComboBox QAbstractItemView {
                border: 1px solid #D7CCC8;
                background-color: white;
                selection-background-color: #FFE0B2;
                selection-color: #5D4037;
                outline: none;
            }
        """)
        self.combo_prop_template.currentIndexChanged.connect(self.on_prop_template_changed)
        panel_layout.addWidget(self.combo_prop_template)
        
        # Segment-specific motion selector
        panel_layout.addWidget(QLabel("🎥 片段专属运镜:"))
        self.combo_prop_motion = NoWheelComboBox()
        self.combo_prop_motion.setMaxVisibleItems(12)
        self.combo_prop_motion.view().setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.combo_prop_motion.setStyleSheet("""
            QComboBox {
                combobox-popup: 0;
                background-color: white;
                border: 1px solid #D7CCC8;
                border-radius: 4px;
                padding: 4px 8px;
            }
            QComboBox QAbstractItemView {
                border: 1px solid #D7CCC8;
                background-color: white;
                selection-background-color: #FFE0B2;
                selection-color: #5D4037;
                outline: none;
            }
        """)
        self.combo_prop_motion.currentIndexChanged.connect(self.on_prop_motion_changed)
        panel_layout.addWidget(self.combo_prop_motion)

        # Mode selector
        panel_layout.addWidget(QLabel("⚙️ 生成模式:"))
        self.combo_prop_mode = NoWheelComboBox()
        self.combo_prop_mode.addItem("-- 遵循规则设置 --", "")
        self.combo_prop_mode.addItem("帧模式 (First Frame)", "VIDEO_FRAMES")
        self.combo_prop_mode.addItem("素材模式 (Reference)", "VIDEO_REFERENCES")
        self.combo_prop_mode.currentIndexChanged.connect(self.on_prop_mode_changed)
        panel_layout.addWidget(self.combo_prop_mode)

        # Multi-reference images panel (visible in VIDEO_REFERENCES / 素材模式 or when segment already holds refs)
        self.container_ref_images = QWidget()
        ref_layout = QVBoxLayout(self.container_ref_images)
        ref_layout.setContentsMargins(0, 2, 0, 2)
        ref_layout.setSpacing(5)

        self.lbl_prop_ref_images = QLabel("🧩 素材模式多参考图 (0 张):")
        self.lbl_prop_ref_images.setStyleSheet("color: #0369A1; font-size: 12px; font-weight: bold;")
        ref_layout.addWidget(self.lbl_prop_ref_images)

        self.lbl_prop_ref_hint = QLabel("未单独添加时自动沿用上方首帧图")
        self.lbl_prop_ref_hint.setWordWrap(True)
        self.lbl_prop_ref_hint.setStyleSheet("color: #64748B; font-size: 11px; font-weight: normal;")
        ref_layout.addWidget(self.lbl_prop_ref_hint)

        self.list_prop_ref_images = QListWidget()
        self.list_prop_ref_images.setIconSize(QSize(34, 34))
        self.list_prop_ref_images.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list_prop_ref_images.setMinimumHeight(92)
        self.list_prop_ref_images.setMaximumHeight(165)
        self.list_prop_ref_images.setStyleSheet("""
            QListWidget {
                background-color: white;
                border: 1px solid #BAE6FD;
                border-radius: 4px;
                color: #3E2723;
                font-size: 11px;
            }
            QListWidget::item { padding: 3px 4px; }
            QListWidget::item:selected { background-color: #E0F2FE; color: #0C4A6E; }
        """)
        self.list_prop_ref_images.setToolTip("素材模式 (VIDEO_REFERENCES) 下将按此处从上到下的顺序把所有图片一起挂载到 Flow")
        ref_layout.addWidget(self.list_prop_ref_images)

        ref_btn_row = QHBoxLayout()
        ref_btn_row.setSpacing(4)
        self.btn_add_ref_images = QPushButton("➕ 添加/选择")
        self.btn_add_ref_images.setToolTip("从本项目 downloads/ 中勾选多张参考图（也支持直接从电脑导入图片）")
        self.btn_add_ref_images.setStyleSheet("background-color: #0284C7; color: white; padding: 4px 8px; font-size: 11px;")
        self.btn_add_ref_images.clicked.connect(self.on_add_ref_images_clicked)
        ref_btn_row.addWidget(self.btn_add_ref_images)

        self.btn_ref_up = QPushButton("⬆")
        self.btn_ref_up.setToolTip("上移选中参考图")
        self.btn_ref_up.setFixedWidth(28)
        self.btn_ref_up.setStyleSheet("padding: 4px 2px; font-size: 11px;")
        self.btn_ref_up.clicked.connect(lambda: self._move_selected_ref_image(-1))
        ref_btn_row.addWidget(self.btn_ref_up)

        self.btn_ref_down = QPushButton("⬇")
        self.btn_ref_down.setToolTip("下移选中参考图")
        self.btn_ref_down.setFixedWidth(28)
        self.btn_ref_down.setStyleSheet("padding: 4px 2px; font-size: 11px;")
        self.btn_ref_down.clicked.connect(lambda: self._move_selected_ref_image(1))
        ref_btn_row.addWidget(self.btn_ref_down)

        self.btn_ref_remove = QPushButton("✖")
        self.btn_ref_remove.setToolTip("移除选中的参考图")
        self.btn_ref_remove.setFixedWidth(28)
        self.btn_ref_remove.setStyleSheet("background-color: #EF4444; color: white; padding: 4px 2px; font-size: 11px;")
        self.btn_ref_remove.clicked.connect(self._remove_selected_ref_images)
        ref_btn_row.addWidget(self.btn_ref_remove)

        self.btn_ref_clear = QPushButton("清空")
        self.btn_ref_clear.setToolTip("清空当前句的多参考图列表（回退为仅用上方首帧图）")
        self.btn_ref_clear.setStyleSheet("background-color: #94A3B8; color: white; padding: 4px 6px; font-size: 11px;")
        self.btn_ref_clear.clicked.connect(self._clear_ref_images)
        ref_btn_row.addWidget(self.btn_ref_clear)
        ref_layout.addLayout(ref_btn_row)

        self.btn_apply_refs_to_selected = QPushButton("📋 将此参考图组应用到选中句")
        self.btn_apply_refs_to_selected.setToolTip("把当前句的多参考图列表与「素材模式」一键同步应用到左侧表格中多选的全部句子")
        self.btn_apply_refs_to_selected.setStyleSheet("background-color: #0D9488; color: white; padding: 4px 8px; font-size: 11px;")
        self.btn_apply_refs_to_selected.clicked.connect(self.on_apply_refs_to_selected_rows)
        ref_layout.addWidget(self.btn_apply_refs_to_selected)

        panel_layout.addWidget(self.container_ref_images)
        self.container_ref_images.setVisible(False)

        # Resolution selector (per-segment override: follow rule / 720p / 360p)
        panel_layout.addWidget(QLabel("📺 视频分辨率:"))
        self.combo_prop_resolution = NoWheelComboBox()
        self.combo_prop_resolution.addItem("-- 遵循项目/全局规则 --", "")
        self.combo_prop_resolution.addItem("720p (高清)", "720p")
        self.combo_prop_resolution.addItem("360p (极速省流)", "360p")
        self.combo_prop_resolution.setToolTip(
            "单独覆盖当前这一句的视频分辨率：\n"
            "• 遵循项目/全局规则：按项目顶部或统一设置中的规则（如前 N 句 720p、其余 360p）自动决定\n"
            "• 720p / 360p：强制固定当前这一句的分辨率"
        )
        self.combo_prop_resolution.currentIndexChanged.connect(self.on_prop_resolution_changed)
        panel_layout.addWidget(self.combo_prop_resolution)

        # Per-segment repeat count selector (-a/-b/-c)
        panel_layout.addWidget(QLabel("🔁 本句重复生成次数:"))
        self.spin_prop_repeat = NoWheelSpinBox()
        self.spin_prop_repeat.setRange(1, 10)
        self.spin_prop_repeat.setValue(1)
        self.spin_prop_repeat.setSuffix(" 次")
        self.spin_prop_repeat.setToolTip(
            "单独设置当前选中句（支持 Ctrl/Shift 多选）的重复生成次数：\n"
            "• 1 次（默认）：正常命名 01.mp4\n"
            "• 2 次及以上：自动命名 01-a.mp4、01-b.mp4、01-c.mp4...，方便在「快速审核」中挑选保留"
        )
        self.spin_prop_repeat.valueChanged.connect(self.on_prop_repeat_changed)
        panel_layout.addWidget(self.spin_prop_repeat)
        
        panel_layout.addStretch()
        
        # Disable properties by default until a row is selected
        self.property_panel.setEnabled(False)

    def on_enable_end_frame_toggled(self, checked):
        """Toggles end frame capability for current project."""
        self.enable_end_frame = checked
        if self.project_model:
            self.project_model.enable_end_frame = checked
            self.project_model.save()
        if hasattr(self, "container_end_image"):
            self.container_end_image.setVisible(checked)
        row = getattr(self, "current_prop_row", -1)
        if self.project_model and 0 <= row < len(self.project_model.spanish_segments):
            self._sync_ref_images_panel_visibility(self.project_model.spanish_segments[row])
        # Refresh all row index labels in table to update 🎬 emojis
        for r in range(self.table_segments.rowCount()):
            self.refresh_table_row_index_label(r)

    def _list_project_images(self, use_cache=False):
        """Returns sorted image Path list in downloads/ (cached during a single table populate pass)."""
        if use_cache and getattr(self, "_img_list_cache", None) is not None:
            return self._img_list_cache
        if not self.project_path:
            return []
        downloads_dir = self.project_path / "downloads"
        if not downloads_dir.exists():
            return []
        img_extensions = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
        try:
            all_imgs = [item for item in downloads_dir.iterdir() if item.is_file() and item.suffix.lower() in img_extensions]
            all_imgs.sort(key=lambda x: x.name)
        except Exception:
            return []
        if use_cache:
            self._img_list_cache = all_imgs
        return all_imgs

    def resolve_segment_image_and_data(self, idx, seg, with_data=True, use_cache=False):
        """
        智能解析分句关联的图片文件名、绝对路径以及 Base64 Data URL：
        1. 优先检查 seg 中显式绑定的 image_name 是否真实存在于 downloads/；
        2. 按分句序号智能精准匹配 downloads/ 下的文件（如 01.png, 01.jpg, 1.png, 1.jpg, 01_*.png 等）；
        3. 若工程内仅有 1 张图片，所有分句自动共用该图片；
        4. 若工程内有多张图片，按文件名升序排序后，自动关联第 idx 张；
        5. 若图片数量少于分句数，循环取模取用或使用首张；
        6. 自动将图片文件读取并编码为 base64 data url (如 data:image/png;base64,xxxx)，确保浏览器能 100% 自动上传！
           （with_data=False 时跳过读取与编码，仅用于界面刷新 / 拆批，避免卡顿）
        """
        if not self.project_path:
            return "", "", ""

        downloads_dir = self.project_path / "downloads"
        all_imgs = self._list_project_images(use_cache=use_cache)

        if not all_imgs:
            return "", "", ""

        chosen_img_obj = None

        # 1. 优先检查 seg 中的显式绑定（支持精确文件名、忽略大小写、无后缀 stem 及图片序号匹配）
        explicit_name = seg.get("image_name", "").strip() if isinstance(seg, dict) else ""
        if explicit_name:
            if not use_cache:
                cand = downloads_dir / explicit_name
                if cand.exists() and cand.is_file():
                    chosen_img_obj = cand
            if not chosen_img_obj:
                from services.batch_planner import match_explicit_image
                chosen_img_obj = match_explicit_image(explicit_name, all_imgs)

        # 2. 按序号匹配 (1.jpg, 01.jpg, 1_*.jpg 等；优先使用稳定 segment_key 基础序号如 '11-后' -> 11)
        eff_num = idx + 1
        if isinstance(seg, dict):
            seg_key = str(seg.get("segment_key") or "").strip()
            km = re.match(r'^0*(\d+)', seg_key)
            if km:
                eff_num = int(km.group(1))
        if not chosen_img_obj:
            idx_str1 = f"{eff_num}"
            idx_str2 = f"{eff_num:02d}"
            for img in all_imgs:
                stem = img.stem
                if stem == idx_str1 or stem == idx_str2 or stem.startswith(f"{idx_str1}_") or stem.startswith(f"{idx_str2}_") or stem.startswith(f"{idx_str1}-") or stem.startswith(f"{idx_str2}-"):
                    chosen_img_obj = img
                    break

        # 3. 若只有 1 张图片，全工程共用
        if not chosen_img_obj and len(all_imgs) == 1:
            chosen_img_obj = all_imgs[0]

        # 4. 若有多张图片，按顺序对齐第 eff_num 张（若超出则取模或首张）
        if not chosen_img_obj:
            eff_zero = max(0, eff_num - 1)
            chosen_img_obj = all_imgs[eff_zero % len(all_imgs)]

        if not chosen_img_obj or (not use_cache and not chosen_img_obj.exists()):
            return "", "", ""

        chosen_name = chosen_img_obj.name
        chosen_path = str(chosen_img_obj.resolve())

        # 同步回写进 seg 中
        if isinstance(seg, dict):
            seg["image_name"] = chosen_name

        if not with_data:
            return chosen_name, chosen_path, ""

        # 5. 编码为 Base64 Data URL
        import base64
        import mimetypes
        mime_type, _ = mimetypes.guess_type(chosen_path)
        if not mime_type:
            mime_type = "image/png"

        data_url = ""
        try:
            with open(chosen_img_obj, "rb") as f:
                b64_str = base64.b64encode(f.read()).decode("utf-8")
                data_url = f"data:{mime_type};base64,{b64_str}"
        except Exception as e:
            logger.warning(f"读取图片 Base64 失败 [{chosen_name}]: {e}")

        return chosen_name, chosen_path, data_url

    def resolve_segment_end_image_and_data(self, idx, seg, with_data=True):
        """
        解析分句关联的尾帧图片文件名、绝对路径以及 Base64 Data URL：
        1. 仅当启用尾帧功能时生效；
        2. 检查 seg 中显式绑定的 end_image_name 是否真实存在于 downloads/；
        3. 若存在，自动读取并编码为 base64 data url；
        4. 若未开启或未指定，返回 ("", "", "")。
        """
        if not getattr(self, "enable_end_frame", False) or not self.project_path:
            return "", "", ""

        downloads_dir = self.project_path / "downloads"
        if not downloads_dir.exists():
            return "", "", ""

        end_name = seg.get("end_image_name", "").strip() if isinstance(seg, dict) else ""
        if not end_name:
            return "", "", ""

        cand = downloads_dir / end_name
        if not cand.exists() or not cand.is_file():
            return "", "", ""

        end_path = str(cand.resolve())
        if not with_data:
            return end_name, end_path, ""

        import base64
        import mimetypes
        mime_type, _ = mimetypes.guess_type(end_path)
        if not mime_type:
            mime_type = "image/png"

        data_url = ""
        try:
            with open(cand, "rb") as f:
                b64_str = base64.b64encode(f.read()).decode("utf-8")
                data_url = f"data:{mime_type};base64,{b64_str}"
        except Exception as e:
            logger.warning(f"读取尾帧图片 Base64 失败 [{end_name}]: {e}")

        return end_name, end_path, data_url

    def _effective_segment_mode(self, seg) -> str:
        """返回分句当前实际生效的生成模式（VIDEO_FRAMES / VIDEO_REFERENCES）。"""
        if isinstance(seg, dict):
            if getattr(self, "enable_end_frame", False) and str(seg.get("end_image_name") or "").strip():
                return "VIDEO_FRAMES"
            if seg.get("mode_overridden") and seg.get("mode") in ("VIDEO_FRAMES", "VIDEO_REFERENCES"):
                return seg["mode"]
        proj_voice = (
            str(self.combo_voice.currentData() or "").strip()
            if hasattr(self, "combo_voice")
            else str(getattr(self.project_model, "selected_voice", "") or "").strip()
        )
        if proj_voice:
            return "VIDEO_REFERENCES"
        return getattr(self.config_manager, "default_generation_mode", "VIDEO_FRAMES") if self.config_manager else "VIDEO_FRAMES"

    def resolve_segment_reference_images_and_data(self, idx, seg, with_data=True, use_cache=False):
        """解析素材模式 (VIDEO_REFERENCES) 的多参考图列表及可选 Base64 Data URL。"""
        if not self.project_path:
            return [], []
        from services.batch_planner import resolve_reference_images
        all_imgs = self._list_project_images(use_cache=use_cache)
        downloads_dir = self.project_path / "downloads"
        ref_names, ref_objs = resolve_reference_images(seg, all_imgs, downloads_dir)
        if not with_data or not ref_objs:
            return ref_names, ref_objs
        import base64
        import mimetypes
        enriched = []
        for obj in ref_objs:
            item = dict(obj)
            lp = item.get("local_image_path", "")
            if lp and Path(lp).is_file():
                mime_type, _ = mimetypes.guess_type(lp)
                if not mime_type:
                    mime_type = "image/png"
                try:
                    with open(lp, "rb") as f:
                        b64_str = base64.b64encode(f.read()).decode("utf-8")
                        du = f"data:{mime_type};base64,{b64_str}"
                        item["image_data_url"] = du
                        item["src"] = du
                except Exception as e:
                    logger.warning(f"读取参考图 Base64 失败 [{item.get('name')}]: {e}")
            enriched.append(item)
        return ref_names, enriched

    def _sync_ref_images_panel_visibility(self, seg=None):
        if not hasattr(self, "container_ref_images"):
            return
        if seg is None:
            row = getattr(self, "current_prop_row", -1)
            if self.project_model and 0 <= row < len(self.project_model.spanish_segments):
                seg = self.project_model.spanish_segments[row]
        if not isinstance(seg, dict):
            self.container_ref_images.setVisible(False)
            return
        refs = ProjectModel.get_segment_reference_images(seg)
        eff_mode = self._effective_segment_mode(seg)
        has_end_override = bool(getattr(self, "enable_end_frame", False) and str(seg.get("end_image_name") or "").strip())
        show = (eff_mode == "VIDEO_REFERENCES") or bool(refs)
        self.container_ref_images.setVisible(show)
        if not show:
            return
        if hasattr(self, "lbl_prop_ref_images"):
            self.lbl_prop_ref_images.setText(f"🧩 素材模式多参考图 ({len(refs)} 张):")
        if hasattr(self, "lbl_prop_ref_hint"):
            if has_end_override:
                self.lbl_prop_ref_hint.setText("⚠️ 已配置尾帧，启用尾帧时本句将强制按帧模式提交。")
                self.lbl_prop_ref_hint.setStyleSheet("color: #B45309; font-size: 11px; font-weight: bold;")
            elif eff_mode != "VIDEO_REFERENCES" and refs:
                self.lbl_prop_ref_hint.setText("当前为帧模式，切换至「素材模式」后将启用下方多参考图。")
                self.lbl_prop_ref_hint.setStyleSheet("color: #B45309; font-size: 11px; font-weight: normal;")
            elif refs:
                self.lbl_prop_ref_hint.setText("按从上到下顺序挂载到 Flow 素材模式（建议 ≤ 10 张）。")
                self.lbl_prop_ref_hint.setStyleSheet("color: #0369A1; font-size: 11px; font-weight: normal;")
            else:
                self.lbl_prop_ref_hint.setText("未单独添加时自动沿用上方首帧图；点「添加/选择」可配多张图。")
                self.lbl_prop_ref_hint.setStyleSheet("color: #64748B; font-size: 11px; font-weight: normal;")

    def _populate_ref_images_list(self, seg):
        if not hasattr(self, "list_prop_ref_images"):
            return
        self.list_prop_ref_images.blockSignals(True)
        self.list_prop_ref_images.clear()
        refs = ProjectModel.get_segment_reference_images(seg) if isinstance(seg, dict) else []
        dl = (self.project_path / "downloads") if self.project_path else None
        for idx, name in enumerate(refs, start=1):
            exists = bool(dl and (dl / name).is_file())
            label = f"#{idx}  {name}" if exists else f"#{idx}  {name} (缺文件)"
            it = QListWidgetItem(label)
            it.setData(Qt.ItemDataRole.UserRole, name)
            if exists:
                it.setIcon(self.get_small_image_icon(dl / name))
            else:
                it.setForeground(QColor("#DC2626"))
            self.list_prop_ref_images.addItem(it)
        self.list_prop_ref_images.blockSignals(False)
        self._sync_ref_images_panel_visibility(seg)

    def _save_ref_images_for_row(self, row: int, names: list[str], *, sync_first_image: bool = True):
        if not self.project_model or not (0 <= row < len(self.project_model.spanish_segments)):
            return
        seg = self.project_model.spanish_segments[row]
        clean = ProjectModel.get_segment_reference_images({"reference_images": names})
        if clean:
            seg["reference_images"] = clean
            if sync_first_image and not str(seg.get("image_name") or "").strip():
                seg["image_name"] = clean[0]
        else:
            seg.pop("reference_images", None)
        if row == getattr(self, "current_prop_row", -1):
            self._populate_ref_images_list(seg)
            if sync_first_image and hasattr(self, "combo_prop_image") and seg.get("image_name"):
                self.combo_prop_image.blockSignals(True)
                idx = self.combo_prop_image.findData(seg["image_name"])
                if idx >= 0:
                    self.combo_prop_image.setCurrentIndex(idx)
                self.combo_prop_image.blockSignals(False)
                self.update_prop_image_preview(seg["image_name"])
        self.refresh_table_row_index_label(row)
        self.project_model.save()

    def on_add_ref_images_clicked(self):
        row = getattr(self, "current_prop_row", -1)
        if row < 0 or not self.project_model or row >= len(self.project_model.spanish_segments):
            return
        seg = self.project_model.spanish_segments[row]
        cur_refs = ProjectModel.get_segment_reference_images(seg)
        dlg = _ReferenceImagesPickerDialog(
            self.project_path, cur_refs, self.get_small_image_icon, parent=self
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        picked = dlg.selected_names()
        self.refresh_prop_image_combo_items(only_if_changed=False)
        if hasattr(self, "refresh_media_list"):
            try:
                self.refresh_media_list()
            except Exception:
                pass
        self._save_ref_images_for_row(row, picked)

    def _move_selected_ref_image(self, delta: int):
        row = getattr(self, "current_prop_row", -1)
        if row < 0 or not self.project_model or row >= len(self.project_model.spanish_segments):
            return
        cur_idx = self.list_prop_ref_images.currentRow()
        if cur_idx < 0:
            return
        seg = self.project_model.spanish_segments[row]
        refs = ProjectModel.get_segment_reference_images(seg)
        new_idx = cur_idx + delta
        if not (0 <= new_idx < len(refs)):
            return
        refs[cur_idx], refs[new_idx] = refs[new_idx], refs[cur_idx]
        self._save_ref_images_for_row(row, refs, sync_first_image=False)
        self.list_prop_ref_images.setCurrentRow(new_idx)

    def _remove_selected_ref_images(self):
        row = getattr(self, "current_prop_row", -1)
        if row < 0 or not self.project_model or row >= len(self.project_model.spanish_segments):
            return
        sel_names = {
            str(it.data(Qt.ItemDataRole.UserRole) or "").lower()
            for it in self.list_prop_ref_images.selectedItems()
        }
        if not sel_names:
            return
        seg = self.project_model.spanish_segments[row]
        remaining = [r for r in ProjectModel.get_segment_reference_images(seg) if r.lower() not in sel_names]
        self._save_ref_images_for_row(row, remaining, sync_first_image=False)

    def _clear_ref_images(self):
        row = getattr(self, "current_prop_row", -1)
        if row < 0 or not self.project_model or row >= len(self.project_model.spanish_segments):
            return
        self._save_ref_images_for_row(row, [], sync_first_image=False)

    def on_apply_refs_to_selected_rows(self):
        row = getattr(self, "current_prop_row", -1)
        if row < 0 or not self.project_model or row >= len(self.project_model.spanish_segments):
            return
        seg = self.project_model.spanish_segments[row]
        refs = ProjectModel.get_segment_reference_images(seg)
        rows = self._selected_segment_rows() if hasattr(self, "_selected_segment_rows") else [row]
        if not rows:
            rows = [row]
        for r in rows:
            if not (0 <= r < len(self.project_model.spanish_segments)):
                continue
            target = self.project_model.spanish_segments[r]
            if refs:
                target["reference_images"] = list(refs)
                if not str(target.get("image_name") or "").strip():
                    target["image_name"] = refs[0]
                target["mode"] = "VIDEO_REFERENCES"
                target["mode_overridden"] = True
            else:
                target.pop("reference_images", None)
            self.refresh_table_row_index_label(r)
        self.project_model.save()
        if hasattr(self, "combo_prop_mode") and refs:
            self.combo_prop_mode.blockSignals(True)
            mi = self.combo_prop_mode.findData("VIDEO_REFERENCES")
            if mi >= 0:
                self.combo_prop_mode.setCurrentIndex(mi)
            self.combo_prop_mode.blockSignals(False)
        self._sync_ref_images_panel_visibility(seg)
        if refs:
            QMessageBox.information(
                self, "已批量应用参考图",
                f"✅ 已将 {len(refs)} 张参考图及「素材模式」应用到选中的 {len(rows)} 个分句。"
            )

    def get_project_single_image(self):
        """Returns the filename of the single image in downloads directory, or None if 0 or >1 images."""
        if not self.project_path:
            return None
        downloads_dir = self.project_path / "downloads"
        if not downloads_dir.exists():
            return None
        img_extensions = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
        try:
            images = [item.name for item in downloads_dir.iterdir() if item.is_file() and item.suffix.lower() in img_extensions]
            if len(images) == 1:
                return images[0]
        except Exception:
            pass
        return None

    def on_table_selection_changed(self, current, previous):
        if not self.project_model or current is None:
            self.current_prop_row = -1
            self.lbl_prop_index.setText("当前句：无选择")
            self.txt_prop_text.clear()
            self.combo_prop_image.blockSignals(True)
            self.combo_prop_image.setCurrentIndex(0)
            self.combo_prop_image.blockSignals(False)
            if hasattr(self, "combo_prop_end_image"):
                self.combo_prop_end_image.blockSignals(True)
                self.combo_prop_end_image.setCurrentIndex(0)
                self.combo_prop_end_image.blockSignals(False)
            if hasattr(self, "lbl_prop_end_preview"):
                self.lbl_prop_end_preview.clear()
                self.lbl_prop_end_preview.setText("无尾帧预览")
            self.combo_prop_template.blockSignals(True)
            self.combo_prop_template.setCurrentIndex(0)
            self.combo_prop_template.blockSignals(False)
            self.combo_prop_motion.blockSignals(True)
            self.combo_prop_motion.setCurrentIndex(0)
            self.combo_prop_motion.blockSignals(False)
            self.lbl_prop_preview.clear()
            self.lbl_prop_preview.setText("无首帧预览")
            self.combo_prop_mode.blockSignals(True)
            self.combo_prop_mode.setCurrentIndex(0)
            self.combo_prop_mode.blockSignals(False)
            if hasattr(self, "combo_prop_resolution"):
                self.combo_prop_resolution.blockSignals(True)
                self.combo_prop_resolution.setCurrentIndex(0)
                self.combo_prop_resolution.blockSignals(False)
            if hasattr(self, "spin_prop_repeat"):
                self.spin_prop_repeat.blockSignals(True)
                self.spin_prop_repeat.setValue(1)
                self.spin_prop_repeat.blockSignals(False)
            if hasattr(self, "list_prop_ref_images"):
                self.list_prop_ref_images.clear()
            if hasattr(self, "container_ref_images"):
                self.container_ref_images.setVisible(False)
            self.property_panel.setEnabled(False)
            return
            
        row = current.row()
        if row < 0 or row >= len(self.project_model.spanish_segments):
            self.current_prop_row = -1
            self.property_panel.setEnabled(False)
            return
            
        self.current_prop_row = row
        self.property_panel.setEnabled(True)
        
        # Block signals to prevent infinite update loop
        self.combo_prop_image.blockSignals(True)
        if hasattr(self, "combo_prop_end_image"):
            self.combo_prop_end_image.blockSignals(True)
        self.combo_prop_template.blockSignals(True)
        self.combo_prop_motion.blockSignals(True)
        self.combo_prop_mode.blockSignals(True)
        if hasattr(self, "combo_prop_resolution"):
            self.combo_prop_resolution.blockSignals(True)
        if hasattr(self, "spin_prop_repeat"):
            self.spin_prop_repeat.blockSignals(True)
        
        # Populate selected segment data
        seg = self.project_model.spanish_segments[row]
        seg_disp_lbl = ProjectModel.get_segment_display_label(seg, row, compact_digits=True)
        self.lbl_prop_index.setText(f"当前句：第 {seg_disp_lbl} 句")
        self.txt_prop_text.setPlainText(seg.get("text", ""))
        
        # Refresh combo lists & placeholders（目录未变化时跳过图片下拉框重建）
        self.refresh_prop_image_combo_items(only_if_changed=True)
        self.refresh_prop_template_motion_combos()
        
        # Select current image (首帧)
        image_name = seg.get("image_name", "")
        img_idx = self.combo_prop_image.findData(image_name)
        if img_idx >= 0:
            self.combo_prop_image.setCurrentIndex(img_idx)
        else:
            self.combo_prop_image.setCurrentIndex(0)

        # Select current end image (尾帧)
        end_image_name = seg.get("end_image_name", "")
        if hasattr(self, "combo_prop_end_image"):
            end_img_idx = self.combo_prop_end_image.findData(end_image_name)
            if end_img_idx >= 0:
                self.combo_prop_end_image.setCurrentIndex(end_img_idx)
            else:
                self.combo_prop_end_image.setCurrentIndex(0)

        # Select current segment template
        seg_tpl_id = seg.get("template_id", "")
        tpl_idx = self.combo_prop_template.findData(seg_tpl_id)
        if tpl_idx >= 0:
            self.combo_prop_template.setCurrentIndex(tpl_idx)
        else:
            self.combo_prop_template.setCurrentIndex(0)
            
        # Select current segment motion
        seg_motion_id = seg.get("motion_id", "")
        motion_idx = self.combo_prop_motion.findData(seg_motion_id)
        if motion_idx >= 0:
            self.combo_prop_motion.setCurrentIndex(motion_idx)
        else:
            self.combo_prop_motion.setCurrentIndex(0)
            
        # Select current mode (only if explicitly overridden via mode_overridden)
        if seg.get("mode_overridden") and seg.get("mode"):
            mode = seg.get("mode", "")
        else:
            mode = ""
        mode_idx = self.combo_prop_mode.findData(mode)
        if mode_idx >= 0:
            self.combo_prop_mode.setCurrentIndex(mode_idx)
        else:
            self.combo_prop_mode.setCurrentIndex(0)

        # Select current segment resolution override
        if hasattr(self, "combo_prop_resolution"):
            from models.config_manager import ConfigManager as _CMPropRes
            seg_res = _CMPropRes.normalize_video_resolution(
                seg.get("resolution", ""), allow_empty=True, allow_head_rule=False, default=""
            )
            inherited_res = _CMPropRes.resolve_segment_resolution(
                {}, row, project_model=self.project_model, config_manager=self.config_manager
            )
            self.combo_prop_resolution.setItemText(0, f"-- 遵循规则 (当前: {inherited_res}) --")
            res_idx = self.combo_prop_resolution.findData(seg_res)
            self.combo_prop_resolution.setCurrentIndex(res_idx if res_idx >= 0 else 0)
        if hasattr(self, "spin_prop_repeat"):
            self.spin_prop_repeat.setValue(ProjectModel.get_segment_repeat_count(seg))
            
        # Update preview
        self.update_prop_image_preview(image_name)
        if hasattr(self, "update_prop_end_image_preview"):
            self.update_prop_end_image_preview(end_image_name)
        self._populate_ref_images_list(seg)
        
        self.combo_prop_image.blockSignals(False)
        if hasattr(self, "combo_prop_end_image"):
            self.combo_prop_end_image.blockSignals(False)
        self.combo_prop_template.blockSignals(False)
        self.combo_prop_motion.blockSignals(False)
        self.combo_prop_mode.blockSignals(False)
        if hasattr(self, "combo_prop_resolution"):
            self.combo_prop_resolution.blockSignals(False)
        if hasattr(self, "spin_prop_repeat"):
            self.spin_prop_repeat.blockSignals(False)

    def refresh_prop_image_combo_items(self, only_if_changed=False):
        """重建首帧/尾帧图片下拉框。

        only_if_changed=True（点击分句时使用）：若 downloads 目录未变化则跳过重建，避免每次点击都遍历目录。
        注意：此处使用「恢复调用前的 blockSignals 状态」而非直接解除屏蔽，
        防止外层 on_table_selection_changed 的信号屏蔽被提前解除，导致点击一行触发多次保存与重复解码。
        """
        sig = None
        if self.project_path:
            try:
                downloads_dir_sig = self.project_path / "downloads"
                sig = (str(self.project_path), downloads_dir_sig.stat().st_mtime_ns if downloads_dir_sig.exists() else 0)
            except Exception:
                sig = None
        if only_if_changed and sig is not None and sig == getattr(self, "_prop_img_sig", None) and self.combo_prop_image.count() > 0:
            return

        prev_block_img = self.combo_prop_image.blockSignals(True)
        prev_block_end = None
        if hasattr(self, "combo_prop_end_image"):
            prev_block_end = self.combo_prop_end_image.blockSignals(True)
            
        current_data = self.combo_prop_image.currentData()
        current_end_data = self.combo_prop_end_image.currentData() if hasattr(self, "combo_prop_end_image") else None
        
        self.combo_prop_image.clear()
        self.combo_prop_image.addItem("-- 无首帧 --", "")
        
        if hasattr(self, "combo_prop_end_image"):
            self.combo_prop_end_image.clear()
            self.combo_prop_end_image.addItem("-- 无尾帧 --", "")
        
        if self.project_path:
            downloads_dir = self.project_path / "downloads"
            if downloads_dir.exists():
                # Supported image extensions
                img_extensions = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
                for item in sorted(downloads_dir.iterdir()):
                    if item.is_file() and item.suffix.lower() in img_extensions:
                        # Add item with a small icon preview!
                        icon = self.get_small_image_icon(item)
                        self.combo_prop_image.addItem(icon, item.name, item.name)
                        if hasattr(self, "combo_prop_end_image"):
                            self.combo_prop_end_image.addItem(icon, item.name, item.name)
                        
        # Restore index if it was previously set
        if current_data:
            idx = self.combo_prop_image.findData(current_data)
            if idx >= 0:
                self.combo_prop_image.setCurrentIndex(idx)
        if current_end_data and hasattr(self, "combo_prop_end_image"):
            idx_end = self.combo_prop_end_image.findData(current_end_data)
            if idx_end >= 0:
                self.combo_prop_end_image.setCurrentIndex(idx_end)
                
        self._prop_img_sig = sig
        self.combo_prop_image.blockSignals(prev_block_img)
        if hasattr(self, "combo_prop_end_image") and prev_block_end is not None:
            self.combo_prop_end_image.blockSignals(prev_block_end)

    def get_small_image_icon(self, file_path, sync=False):
        """
        下拉框用的小缩略图。已缓存直接返回；未缓存时默认交给后台线程解码（先返回空图标，
        解码完成后自动回填到下拉框），避免首次打开图片很多的项目时界面卡住。
        sync=True 时在当前线程直接解码（用于弹窗等一次性场景）。
        """
        from PyQt6.QtGui import QIcon, QPixmap
        # 缩略图缓存：避免每次点击分句都重新解码全部图片
        if not hasattr(self, "_icon_cache"):
            self._icon_cache = {}
        try:
            st = os.stat(file_path)
            cache_key = (str(file_path), st.st_mtime_ns, st.st_size)
        except Exception:
            return QIcon()
        if cache_key in self._icon_cache:
            return self._icon_cache[cache_key]
        if not sync:
            self._queue_icon_decode(cache_key)
            return QIcon()
        qimg = _decode_small_qimage(file_path)
        if qimg is None:
            return QIcon()
        icon = QIcon(QPixmap.fromImage(qimg))
        if len(self._icon_cache) > 2000:
            self._icon_cache.clear()
        self._icon_cache[cache_key] = icon
        return icon

    def _queue_icon_decode(self, cache_key):
        if not hasattr(self, "_icon_pending"):
            self._icon_pending = set()
            self._icon_queue = []
        if cache_key in self._icon_pending:
            return
        self._icon_pending.add(cache_key)
        self._icon_queue.append(cache_key)
        # 合并同一轮事件循环内的请求，一次性交给后台线程
        QTimer.singleShot(0, self._start_icon_decode_thread)

    def _start_icon_decode_thread(self):
        th = getattr(self, "_icon_thread", None)
        if th is not None:
            try:
                if th.isRunning():
                    return  # 当前线程结束后会再次检查队列
            except RuntimeError:
                pass
            self._icon_thread = None
        if not getattr(self, "_icon_queue", None):
            return
        keys, self._icon_queue = self._icon_queue, []
        th = _IconDecodeThread(keys, self)
        th.decoded.connect(self._on_icon_decoded)

        def _on_icon_done(t=th):
            if getattr(self, "_icon_thread", None) is t:
                self._icon_thread = None
            try:
                t.deleteLater()
            except RuntimeError:
                pass
            self._start_icon_decode_thread()

        th.finished.connect(_on_icon_done)
        self._icon_thread = th
        th.start()

    def _on_icon_decoded(self, cache_key, qimg):
        from PyQt6.QtGui import QIcon, QPixmap
        cache_key = tuple(cache_key)
        self._icon_pending.discard(cache_key)
        if qimg is None or qimg.isNull():
            return
        icon = QIcon(QPixmap.fromImage(qimg))
        self._icon_cache[cache_key] = icon
        name = os.path.basename(cache_key[0])
        for combo_name in ("combo_prop_image", "combo_prop_end_image"):
            combo = getattr(self, combo_name, None)
            if combo is None:
                continue
            idx = combo.findData(name)
            if idx >= 0:
                combo.setItemIcon(idx, icon)
        ref_list = getattr(self, "list_prop_ref_images", None)
        if ref_list is not None:
            for i in range(ref_list.count()):
                it = ref_list.item(i)
                if str(it.data(Qt.ItemDataRole.UserRole) or "") == name:
                    it.setIcon(icon)

    def _load_preview_pixmap_cached(self, file_path, max_w=220, max_h=150):
        """解码属性面板预览图（带 LRU 缓存 + JPEG draft 快速缩小解码），避免每次点击分句都全尺寸解码图片。"""
        from PIL import Image
        from PyQt6.QtGui import QImage, QPixmap
        if not hasattr(self, "_preview_pix_cache"):
            from collections import OrderedDict
            self._preview_pix_cache = OrderedDict()
        try:
            st = os.stat(file_path)
            key = (str(file_path), st.st_mtime_ns, st.st_size, max_w, max_h)
        except Exception:
            key = None
        if key is not None and key in self._preview_pix_cache:
            self._preview_pix_cache.move_to_end(key)
            return self._preview_pix_cache[key]
        with Image.open(file_path) as pil_img:
            try:
                pil_img.draft("RGB", (max_w * 2, max_h * 2))
            except Exception:
                pass
            pil_img.thumbnail((max_w, max_h))
            pil_img_rgba = pil_img.convert("RGBA")
            width, height = pil_img_rgba.size
            raw_data = pil_img_rgba.tobytes("raw", "RGBA")
            qimg = QImage(raw_data, width, height, QImage.Format.Format_RGBA8888).copy()
            pixmap = QPixmap.fromImage(qimg)
        if key is not None:
            self._preview_pix_cache[key] = pixmap
            while len(self._preview_pix_cache) > 120:
                self._preview_pix_cache.popitem(last=False)
        return pixmap

    def update_prop_image_preview(self, image_name):
        if not image_name:
            self.lbl_prop_preview.clear()
            self.lbl_prop_preview.setText("无首帧")
            return
            
        file_path = self.project_path / "downloads" / image_name
        if not file_path.exists():
            self.lbl_prop_preview.clear()
            self.lbl_prop_preview.setText("图片不存在")
            return
            
        try:
            pixmap = self._load_preview_pixmap_cached(file_path, 220, 150)
            self.lbl_prop_preview.setPixmap(pixmap)
        except Exception as e:
            print(f"Error loading preview: {e}")
            self.lbl_prop_preview.clear()
            self.lbl_prop_preview.setText("预览失败")

    def update_prop_end_image_preview(self, image_name):
        if not hasattr(self, "lbl_prop_end_preview"):
            return
        if not image_name:
            self.lbl_prop_end_preview.clear()
            self.lbl_prop_end_preview.setText("无尾帧")
            return
            
        file_path = self.project_path / "downloads" / image_name
        if not file_path.exists():
            self.lbl_prop_end_preview.clear()
            self.lbl_prop_end_preview.setText("图片不存在")
            return
            
        try:
            pixmap = self._load_preview_pixmap_cached(file_path, 220, 150)
            self.lbl_prop_end_preview.setPixmap(pixmap)
        except Exception as e:
            print(f"Error loading end preview: {e}")
            self.lbl_prop_end_preview.clear()
            self.lbl_prop_end_preview.setText("预览失败")

    def on_prop_image_changed(self):
        row = getattr(self, "current_prop_row", -1)
        if row < 0 or not self.project_model or row >= len(self.project_model.spanish_segments):
            return
            
        image_name = self.combo_prop_image.currentData()
        self.project_model.spanish_segments[row]["image_name"] = image_name if image_name else ""
        
        # Update large preview
        self.update_prop_image_preview(image_name)
        
        # Refresh the index cell text to display the camera emoji if selected
        self.refresh_table_row_index_label(row)

    def on_prop_end_image_changed(self):
        row = getattr(self, "current_prop_row", -1)
        if row < 0 or not self.project_model or row >= len(self.project_model.spanish_segments):
            return
            
        end_image_name = self.combo_prop_end_image.currentData() if hasattr(self, "combo_prop_end_image") else ""
        self.project_model.spanish_segments[row]["end_image_name"] = end_image_name if end_image_name else ""
        
        # Update large preview
        self.update_prop_end_image_preview(end_image_name)
        
        # 联动逻辑：若当前启用了尾帧，且当前句设置了有效的尾帧图片，
        # 则自动将下一句（第 row + 2 句）的首帧设置为该尾帧图片！
        if getattr(self, "enable_end_frame", False) and end_image_name:
            next_row = row + 1
            if next_row < len(self.project_model.spanish_segments):
                self.project_model.spanish_segments[next_row]["image_name"] = end_image_name
                self.refresh_table_row_index_label(next_row)
                
        # 刷新当前行图标与保存
        self._sync_ref_images_panel_visibility(self.project_model.spanish_segments[row])
        self.refresh_table_row_index_label(row)
        self.project_model.save()

    def on_prop_mode_changed(self):
        row = getattr(self, "current_prop_row", -1)
        if row < 0 or not self.project_model or row >= len(self.project_model.spanish_segments):
            return
            
        mode = self.combo_prop_mode.currentData()
        seg = self.project_model.spanish_segments[row]
        if mode:
            seg["mode"] = mode
            seg["mode_overridden"] = True
        else:
            default_mode = getattr(self.config_manager, "default_generation_mode", "VIDEO_FRAMES") if self.config_manager else "VIDEO_FRAMES"
            seg["mode"] = default_mode
            seg["mode_overridden"] = False
        self._sync_ref_images_panel_visibility(seg)
        self.refresh_table_row_index_label(row)
        self.project_model.save()

    def on_prop_resolution_changed(self):
        row = getattr(self, "current_prop_row", -1)
        if row < 0 or not self.project_model or row >= len(self.project_model.spanish_segments):
            return
        if not hasattr(self, "combo_prop_resolution"):
            return
        from models.config_manager import ConfigManager
        res_val = ConfigManager.normalize_video_resolution(
            self.combo_prop_resolution.currentData(),
            allow_empty=True,
            allow_head_rule=False,
            default="",
        )
        if res_val:
            self.project_model.spanish_segments[row]["resolution"] = res_val
        else:
            self.project_model.spanish_segments[row].pop("resolution", None)
        self.project_model.save()
        if hasattr(self, "refresh_table_row_resolution"):
            self.refresh_table_row_resolution(row)
        else:
            self.refresh_table_row_index_label(row)

    def on_prop_repeat_changed(self, value):
        row = getattr(self, "current_prop_row", -1)
        if row < 0 or not self.project_model or row >= len(self.project_model.spanish_segments):
            return
        rep_val = max(1, min(10, int(value or 1)))
        sel_rows = []
        try:
            sel_rows = sorted({idx.row() for idx in self.table_segments.selectionModel().selectedRows()})
        except Exception:
            sel_rows = []
        target_rows = sel_rows if (sel_rows and row in sel_rows) else [row]
        for r in target_rows:
            if 0 <= r < len(self.project_model.spanish_segments):
                if rep_val <= 1:
                    self.project_model.spanish_segments[r].pop("repeat_count", None)
                else:
                    self.project_model.spanish_segments[r]["repeat_count"] = rep_val
        self.project_model.save()
        for r in target_rows:
            if hasattr(self, "refresh_table_row_resolution"):
                self.refresh_table_row_resolution(r, update_summary=False)
            else:
                self.refresh_table_row_index_label(r)
        if hasattr(self, "refresh_project_points_summary"):
            self.refresh_project_points_summary()

    def refresh_table_row_index_label(self, row):
        if not self.project_model or row < 0 or row >= len(self.project_model.spanish_segments):
            return
        seg = self.project_model.spanish_segments[row]
        has_image = bool(seg.get("image_name"))
        has_end_image = bool(seg.get("end_image_name")) if getattr(self, "enable_end_frame", False) else False
        refs = ProjectModel.get_segment_reference_images(seg)
        eff_mode = self._effective_segment_mode(seg)
        rep_cnt = ProjectModel.get_segment_repeat_count(seg)
        has_custom = bool(seg.get("template_id")) or bool(seg.get("motion_id")) or bool(seg.get("resolution"))
        index_label = ProjectModel.get_segment_display_label(seg, row, compact_digits=True)
        if rep_cnt > 1:
            index_label += f" ×{rep_cnt}"
        if eff_mode == "VIDEO_REFERENCES" and refs:
            index_label += f" 🧩{len(refs)}"
        elif has_image:
            index_label += " 📷"
        if has_end_image:
            index_label += " 🎬"
        if has_custom:
            index_label += " ⚙️"
        
        self.table_segments.blockSignals(True)
        item = self.table_segments.item(row, 0)
        if item:
            item.setText(index_label)
            if refs:
                item.setToolTip("参考图: " + ", ".join(f"#{i} {n}" for i, n in enumerate(refs, 1)))
            else:
                item.setToolTip("")
        self.table_segments.blockSignals(False)

    def get_effective_template_and_motion(self, row):
        """Returns (tpl, motion) dicts for specified row, resolving segment overrides or global fallbacks."""
        if not self.project_model or not self.template_manager:
            return None, None
        if row < 0 or row >= len(self.project_model.spanish_segments):
            return None, None
            
        seg = self.project_model.spanish_segments[row]
        
        # 1. Template resolution
        tpl_id = seg.get("template_id", "")
        if not tpl_id:
            tpl_id = self.combo_templates.currentData()
        tpl = self.template_manager.get_template(tpl_id)
        
        # 2. Motion resolution
        motion_id = seg.get("motion_id", "")
        if not motion_id:
            motion_id = self.combo_motions.currentData()
        motion = self.template_manager.get_motion(motion_id)
        
        return tpl, motion

    def refresh_prop_template_motion_combos(self):
        """Populates the property panel template and motion dropdowns with dynamic fallback label."""
        if not hasattr(self, "combo_prop_template") or not self.template_manager:
            return
            
        prev_block_tpl = self.combo_prop_template.blockSignals(True)
        prev_block_mot = self.combo_prop_motion.blockSignals(True)
        
        current_tpl = self.combo_prop_template.currentData()
        current_motion = self.combo_prop_motion.currentData()
        
        self.combo_prop_template.clear()
        self.combo_prop_motion.clear()
        
        # Get current global names for default item text
        global_tpl_id = self.combo_templates.currentData()
        global_tpl = self.template_manager.get_template(global_tpl_id)
        global_tpl_name = global_tpl["name"] if global_tpl else "未选择"
        
        global_motion_id = self.combo_motions.currentData()
        global_motion = self.template_manager.get_motion(global_motion_id)
        global_motion_name = global_motion["name"] if global_motion else "未选择"
        
        self.combo_prop_template.addItem(f"-- 遵循统一设置 ({global_tpl_name}) --", "")
        self.combo_prop_motion.addItem(f"-- 遵循统一设置 ({global_motion_name}) --", "")
        
        for t in self.template_manager.templates:
            self.combo_prop_template.addItem(t["name"], t["id"])
        for m in self.template_manager.motions:
            self.combo_prop_motion.addItem(m["name"], m["id"])
            
        if current_tpl:
            idx = self.combo_prop_template.findData(current_tpl)
            if idx >= 0:
                self.combo_prop_template.setCurrentIndex(idx)
        if current_motion:
            idx = self.combo_prop_motion.findData(current_motion)
            if idx >= 0:
                self.combo_prop_motion.setCurrentIndex(idx)
                
        # 恢复调用前的信号屏蔽状态（不要直接解除，否则外层 on_table_selection_changed 的屏蔽失效）
        self.combo_prop_template.blockSignals(prev_block_tpl)
        self.combo_prop_motion.blockSignals(prev_block_mot)
        
        if hasattr(self, "combo_prop_mode") and self.combo_prop_mode.count() > 0:
            default_mode_code = getattr(self.config_manager, "default_generation_mode", "VIDEO_FRAMES") if self.config_manager else "VIDEO_FRAMES"
            default_mode_name = "素材模式" if default_mode_code == "VIDEO_REFERENCES" else "帧模式"
            self.combo_prop_mode.setItemText(0, f"-- 遵循规则设置 ({default_mode_name}) --")
        if hasattr(self, "combo_prop_resolution") and self.combo_prop_resolution.count() > 0:
            from models.config_manager import ConfigManager as _CMResLbl
            cur_r = getattr(self, "current_prop_row", 0)
            if cur_r < 0:
                cur_r = 0
            inherited = _CMResLbl.resolve_segment_resolution(
                {}, cur_r, project_model=self.project_model, config_manager=self.config_manager
            )
            self.combo_prop_resolution.setItemText(0, f"-- 遵循规则 (当前: {inherited}) --")

    def on_prop_template_changed(self):
        row = getattr(self, "current_prop_row", -1)
        if row < 0 or not self.project_model or row >= len(self.project_model.spanish_segments):
            return
            
        tpl_id = self.combo_prop_template.currentData()
        self.project_model.spanish_segments[row]["template_id"] = tpl_id if tpl_id else ""
        self.update_segment_row_prompt(row)
        self.project_model.save()

    def on_prop_motion_changed(self):
        row = getattr(self, "current_prop_row", -1)
        if row < 0 or not self.project_model or row >= len(self.project_model.spanish_segments):
            return
            
        motion_id = self.combo_prop_motion.currentData()
        self.project_model.spanish_segments[row]["motion_id"] = motion_id if motion_id else ""
        self.update_segment_row_prompt(row)
        self.project_model.save()

    def update_segment_row_prompt(self, row):
        """Re-computes prompt and updates cell items for a specific segment row."""
        if not self.project_model or row < 0 or row >= self.table_segments.rowCount():
            return
            
        if row >= len(self.project_model.spanish_segments):
            return
            
        seg = self.project_model.spanish_segments[row]
        text_item = self.table_segments.item(row, 1)
        raw_text = text_item.text().strip() if text_item else seg.get("text", "")
        text = TextProcessor.remove_punctuation(raw_text)
        
        tpl, motion = self.get_effective_template_and_motion(row)
        template_content = tpl["content"] if tpl else "{spanish_text}"
        motion_content = motion["content"] if motion else ""
        from services.batch_planner import compose_segment_final_prompt
        final_prompt = compose_segment_final_prompt(seg, template_content, motion_content, text)
        
        self.table_segments.blockSignals(True)
        
        # Update index & icons
        self.refresh_table_row_index_label(row)
        
        # Update prompt cell
        prompt_item = QTableWidgetItem(final_prompt)
        prompt_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        self.table_segments.setItem(row, 4, prompt_item)
        
        # Re-apply row color if copied
        if hasattr(self, 'copied_rows') and row in self.copied_rows:
            self.change_row_color(row, copied=True, persist=False)
            
        self.table_segments.blockSignals(False)
