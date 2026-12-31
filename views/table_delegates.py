# -*- coding: utf-8 -*-
"""
轻量表格委托（Delegate）。

以前表格的每一行都要 setCellWidget 放一个真正的 QPushButton / QWidget，
行数一多（几十上百行）创建、布局、重绘都非常慢，切换项目、刷新表格时明显卡顿。
这里改为「画出来的按钮」：只在可见行绘制，点击时发出信号，几百行也几乎零开销。
"""
from contextlib import contextmanager

from PyQt6.QtCore import Qt, QRect, QRectF, QEvent, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QHeaderView,
    QStyle,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QToolTip,
)


@contextmanager
def bulk_table_update(table):
    """
    批量写入表格时使用：
    「按内容自适应列宽 (ResizeToContents)」的列在每次 setItem 时都会重新扫描整列计算宽度，
    行数多时整体变成 O(n²)，是表格刷新卡顿的主要原因。这里在批量写入期间临时改成固定宽度，
    并暂停重绘，写完后再恢复，只计算一次。
    """
    hdr = table.horizontalHeader()
    saved = []
    for c in range(table.columnCount()):
        mode = hdr.sectionResizeMode(c)
        if mode == QHeaderView.ResizeMode.ResizeToContents:
            saved.append(c)
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.Interactive)
    was_sorting = table.isSortingEnabled()
    if was_sorting:
        table.setSortingEnabled(False)
    table.setUpdatesEnabled(False)
    try:
        yield
    finally:
        for c in saved:
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        if was_sorting:
            table.setSortingEnabled(True)
        table.setUpdatesEnabled(True)


class TableButtonDelegate(QStyledItemDelegate):
    """在单元格中绘制一个（或多个）按钮，点击时发出 clicked(row, button_index)。"""
    clicked = pyqtSignal(int, int)

    def __init__(self, labels, parent=None, colors=None, hover_colors=None, text_color="#FFFFFF",
                 font_px=11, padding=4, bold=True):
        super().__init__(parent)
        self.labels = list(labels) if isinstance(labels, (list, tuple)) else [labels]
        n = len(self.labels)
        self.colors = list(colors or ["#E0A96D"] * n)
        self.hover_colors = list(hover_colors or self.colors)
        self.text_color = QColor(text_color)
        self.font_px = font_px
        self.padding = padding
        self.bold = bold
        self._hover = (-1, -1)
        self._pressed = (-1, -1)

    # ── 几何
    def _button_rects(self, rect):
        n = len(self.labels)
        r = rect.adjusted(self.padding, self.padding, -self.padding, -self.padding)
        gap = 4
        w = max(10, (r.width() - gap * (n - 1)) // n)
        h = min(r.height(), 26)
        top = r.top() + (r.height() - h) // 2
        return [QRect(r.left() + i * (w + gap), top, w, h) for i in range(n)]

    def _hit(self, rect, pos):
        for i, br in enumerate(self._button_rects(rect)):
            if br.contains(pos):
                return i
        return -1

    # ── 绘制
    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget else None
        if style:
            style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        f = QFont(option.font)
        f.setPixelSize(self.font_px)
        f.setBold(self.bold)
        painter.setFont(f)
        for i, br in enumerate(self._button_rects(option.rect)):
            hot = self._hover == (index.row(), i)
            down = self._pressed == (index.row(), i)
            col = QColor(self.hover_colors[i] if hot else self.colors[i])
            if down:
                col = col.darker(115)
            path = QPainterPath()
            path.addRoundedRect(QRectF(br), 4, 4)
            painter.fillPath(path, col)
            painter.setPen(self.text_color)
            painter.drawText(br, Qt.AlignmentFlag.AlignCenter, self.labels[i])
        painter.restore()

    # ── 交互
    def editorEvent(self, event, model, option, index):
        et = event.type()
        if et in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
                  QEvent.Type.MouseButtonDblClick):
            pos = event.position().toPoint()
            hit = self._hit(option.rect, pos)
            view = option.widget
            if et == QEvent.Type.MouseMove:
                new_hover = (index.row(), hit) if hit >= 0 else (-1, -1)
                if new_hover != self._hover:
                    old_row = self._hover[0]
                    self._hover = new_hover
                    if view is not None:
                        vp = view.viewport()
                        vp.update(option.rect)
                        if old_row >= 0 and old_row != index.row():
                            try:
                                vp.update(view.visualRect(model.index(old_row, index.column())))
                            except Exception:
                                vp.update()
                return False
            if hit < 0:
                return False
            if et == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._pressed = (index.row(), hit)
                if view is not None:
                    view.viewport().update(option.rect)
                return True
            if et == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                was = self._pressed
                self._pressed = (-1, -1)
                if view is not None:
                    view.viewport().update(option.rect)
                if was == (index.row(), hit):
                    self.clicked.emit(index.row(), hit)
                return True
            if et == QEvent.Type.MouseButtonDblClick:
                return True  # 吞掉双击，避免触发单元格编辑
        return super().editorEvent(event, model, option, index)

    def createEditor(self, parent, option, index):
        return None


class ThumbnailDelegate(QStyledItemDelegate):
    """
    按需绘制缩略图：只有滚动到可见区域的行才会去加载 / 解码图片（通过 loader(path) 获取并由调用方缓存），
    不再在刷新表格时为每一行创建 QLabel 并一次性解码全部图片。
    图片路径存放在单元格的 Qt.ItemDataRole.UserRole 中。
    """

    def __init__(self, loader, parent=None, box_w=106, box_h=68):
        super().__init__(parent)
        self.loader = loader
        self.box_w, self.box_h = box_w, box_h

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget else None
        if style:
            style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        path = index.data(Qt.ItemDataRole.UserRole) or ""
        r = option.rect
        box = QRect(r.left() + (r.width() - self.box_w) // 2, r.top() + (r.height() - self.box_h) // 2,
                    self.box_w, self.box_h)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pix = self.loader(path) if path else None
        bg = QPainterPath()
        bg.addRoundedRect(QRectF(box), 4, 4)
        if pix is not None and not pix.isNull():
            painter.fillPath(bg, QColor("#FFFDF9"))
            px = box.left() + (box.width() - pix.width()) // 2
            py = box.top() + (box.height() - pix.height()) // 2
            painter.drawPixmap(px, py, pix)
            painter.setPen(QColor("#D7CCC8"))
            painter.drawPath(bg)
        else:
            painter.fillPath(bg, QColor("#EFEBE9"))
            painter.setPen(QColor("#8D6E63"))
            f = QFont(option.font)
            f.setPixelSize(11)
            painter.setFont(f)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, "文件缺失" if path else "无预览")
        painter.restore()

    def createEditor(self, parent, option, index):
        return None


class ComboDelegate(QStyledItemDelegate):
    """
    单元格平时只显示文字；点击时才临时创建下拉框（编辑结束即销毁）。
    items_provider() -> [(显示文字, 数据), ...]；on_commit(row, data) 在选择变化后回调。
    当前选中的数据存放在 Qt.ItemDataRole.UserRole 中。
    """

    def __init__(self, items_provider, on_commit, parent=None, combo_factory=None):
        super().__init__(parent)
        self.items_provider = items_provider
        self.on_commit = on_commit
        self.combo_factory = combo_factory

    def createEditor(self, parent, option, index):
        from PyQt6.QtWidgets import QComboBox
        from PyQt6.QtCore import QTimer
        cb = self.combo_factory(parent) if self.combo_factory else QComboBox(parent)
        cb.setMaxVisibleItems(14)
        for label, data in self.items_provider():
            cb.addItem(label, data)
        # 选择后立即提交并关闭编辑器
        cb.activated.connect(lambda _i, c=cb: (self.commitData.emit(c), self.closeEditor.emit(c)))
        QTimer.singleShot(0, cb.showPopup)
        return cb

    def setEditorData(self, editor, index):
        val = index.data(Qt.ItemDataRole.UserRole) or ""
        i = editor.findData(val)
        editor.setCurrentIndex(i if i >= 0 else 0)

    def setModelData(self, editor, model, index):
        new_val = editor.currentData() or ""
        old_val = index.data(Qt.ItemDataRole.UserRole) or ""
        if new_val != old_val:
            self.on_commit(index.row(), new_val)

    def updateEditorGeometry(self, editor, option, index):
        editor.setGeometry(option.rect.adjusted(3, 3, -3, -3))


class TagPillsDelegate(QStyledItemDelegate):
    """
    轻量彩色胶囊标签委托：在一个单元格中横向绘制多个所属分组标签（支持自定义颜色与溢出 `+N` 徽标），
    点击单元格触发 clicked(row) 信号快速增删标签。
    UserRole 存储格式：list[tuple[str, str]] -> [(标签名, #hex颜色), ...]
    """

    clicked = pyqtSignal(int)

    def __init__(self, parent=None, pill_height: int = 20, font_px: int = 10):
        super().__init__(parent)
        self.pill_height = int(pill_height)
        self.font_px = int(font_px)
        self._press_pos = None

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget else None
        if style:
            style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)

        raw_tags = index.data(Qt.ItemDataRole.UserRole) or []
        if not raw_tags:
            return

        tags: list[tuple[str, str]] = []
        for item in raw_tags:
            if isinstance(item, (tuple, list)) and len(item) >= 2:
                tags.append((str(item[0]), str(item[1] or "#64748B")))
            elif item:
                tags.append((str(item), "#64748B"))
        if not tags:
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        f = QFont(option.font)
        f.setPixelSize(self.font_px)
        f.setBold(True)
        painter.setFont(f)
        fm = QFontMetrics(f)

        area = option.rect.adjusted(4, 2, -4, -2)
        h = min(self.pill_height, max(16, area.height()))
        y = area.top() + (area.height() - h) // 2
        x = area.left()
        gap = 4
        max_x = area.right()
        overflow_reserve = 30

        for idx_t, (name, col_hex) in enumerate(tags):
            rem = len(tags) - idx_t - 1
            tw = fm.horizontalAdvance(name) + 12
            need_reserve = overflow_reserve if rem > 0 else 0
            if x + tw + need_reserve > max_x and idx_t > 0:
                more_txt = f"+{len(tags) - idx_t}"
                mw = min(max(24, fm.horizontalAdvance(more_txt) + 10), max(24, max_x - x))
                mr = QRectF(x, y, mw, h)
                path = QPainterPath()
                path.addRoundedRect(mr, h / 2.0, h / 2.0)
                painter.fillPath(path, QColor("#E2E8F0"))
                painter.setPen(QColor("#334155"))
                painter.drawText(mr, Qt.AlignmentFlag.AlignCenter, more_txt)
                break

            w = min(tw, max(24, max_x - x))
            if w < 18:
                break
            pill_rect = QRectF(x, y, w, h)
            base_col = QColor(col_hex)
            if not base_col.isValid():
                base_col = QColor("#64748B")
            path = QPainterPath()
            path.addRoundedRect(pill_rect, h / 2.0, h / 2.0)
            painter.fillPath(path, base_col)
            painter.setPen(QColor("#FFFFFF"))
            elided = fm.elidedText(name, Qt.TextElideMode.ElideRight, max(10, int(w) - 10))
            painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, elided)
            x += int(w) + gap
        painter.restore()

    def editorEvent(self, event, model, option, index):
        et = event.type()
        if et == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.position().toPoint()
            return False
        if et == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            is_click = self._press_pos is None or (pos - self._press_pos).manhattanLength() <= 6
            self._press_pos = None
            mods = event.modifiers() if hasattr(event, "modifiers") else Qt.KeyboardModifier.NoModifier
            if is_click and not (mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)):
                self.clicked.emit(index.row())
                return True
        elif et == QEvent.Type.MouseButtonDblClick and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(index.row())
            return True
        return super().editorEvent(event, model, option, index)

    def createEditor(self, parent, option, index):
        return None


class MemoryDotsDelegate(QStyledItemDelegate):
    """
    四色记忆页圆球指示器：
    - 圆球 0 (蓝 #2563EB): Flow 记忆页
    - 圆球 1 (橙 #EA580C): Vids 记忆页
    - 圆球 2 (紫 #7C3AED): RunningHub 记忆页
    - 圆球 3 (绿 #10A37F): ChatGPT 记忆页
    已记住专属页时渲染亮色实心球（带高光点），默认入口时渲染浅灰空心圆环；
    鼠标悬停动态提示具体网址，点击某个圆球触发 dot_clicked(row, dot_idx) 直接修改对应链接。
    """

    dot_clicked = pyqtSignal(int, int)

    _SPECS = (
        ("flow", "Flow", "#2563EB", "flow_mem", "flow_url"),
        ("vids", "Vids", "#EA580C", "vids_mem", "vids_url"),
        ("rh", "RunningHub", "#7C3AED", "rh_mem", "rh_url"),
        ("gpt", "ChatGPT", "#10A37F", "gpt_mem", "gpt_url"),
    )

    def __init__(self, parent=None, dot_size: int = 12, gap: int = 7):
        super().__init__(parent)
        self.dot_size = int(dot_size)
        self.gap = int(gap)
        self._hover: tuple[int, int] = (-1, -1)

    def _dot_rects(self, rect: QRect) -> list[QRect]:
        n = len(self._SPECS)
        total_w = n * self.dot_size + (n - 1) * self.gap
        start_x = rect.left() + max(2, (rect.width() - total_w) // 2)
        cy = rect.top() + (rect.height() - self.dot_size) // 2
        return [
            QRect(start_x + i * (self.dot_size + self.gap), cy, self.dot_size, self.dot_size)
            for i in range(n)
        ]

    def _hit(self, rect: QRect, pos) -> int:
        for i, dr in enumerate(self._dot_rects(rect)):
            hit_r = dr.adjusted(-4, -5, 4, 5)
            if hit_r.contains(pos):
                return i
        return -1

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget else None
        if style:
            style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)

        info = index.data(Qt.ItemDataRole.UserRole) or {}
        rects = self._dot_rects(option.rect)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for i, (_key, _label, hex_col, mem_key, _url_key) in enumerate(self._SPECS):
            dr = QRectF(rects[i])
            is_mem = bool(info.get(mem_key))
            is_hot = self._hover == (index.row(), i)
            col = QColor(hex_col)

            if is_hot:
                halo = QColor(col)
                halo.setAlpha(60)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(halo)
                painter.drawEllipse(dr.adjusted(-3.5, -3.5, 3.5, 3.5))

            if is_mem:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(col)
                painter.drawEllipse(dr)
                # 微型球面高光点，更有质感
                hi = QColor("#FFFFFF")
                hi.setAlpha(155)
                painter.setBrush(hi)
                painter.drawEllipse(QRectF(dr.left() + dr.width() * 0.24, dr.top() + dr.height() * 0.20, dr.width() * 0.28, dr.height() * 0.28))
            else:
                ring_col = QColor(hex_col) if is_hot else QColor("#CBD5E1")
                painter.setPen(ring_col)
                painter.setBrush(QColor("#F8FAFC"))
                painter.drawEllipse(dr.adjusted(1.0, 1.0, -1.0, -1.0))
        painter.restore()

    def editorEvent(self, event, model, option, index):
        et = event.type()
        if et in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick):
            pos = event.position().toPoint()
            hit = self._hit(option.rect, pos)
            view = option.widget
            if et == QEvent.Type.MouseMove:
                new_hover = (index.row(), hit) if hit >= 0 else (-1, -1)
                if new_hover != self._hover:
                    old_row = self._hover[0]
                    self._hover = new_hover
                    if view is not None:
                        vp = view.viewport()
                        vp.update(option.rect)
                        if old_row >= 0 and old_row != index.row():
                            try:
                                vp.update(view.visualRect(model.index(old_row, index.column())))
                            except Exception:
                                vp.update()
                if hit >= 0 and view is not None:
                    info = index.data(Qt.ItemDataRole.UserRole) or {}
                    _k, label, _hx, mem_key, url_key = self._SPECS[hit]
                    is_mem = bool(info.get(mem_key))
                    url = str(info.get(url_key) or "")
                    st_txt = "已记忆专属页" if is_mem else "默认入口（未记忆专属页）"
                    gpos = event.globalPosition().toPoint() if hasattr(event, "globalPosition") else view.viewport().mapToGlobal(pos)
                    QToolTip.showText(gpos, f"● {label} · {st_txt}\n{url}\n（点击该圆球即可修改链接）", view)
                return False
            if hit >= 0 and et in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
                return True
            if hit >= 0 and et == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                self.dot_clicked.emit(index.row(), hit)
                return True
        return super().editorEvent(event, model, option, index)

    def createEditor(self, parent, option, index):
        return None


class QuotaPillsDelegate(QStyledItemDelegate):
    """
    三平台今日额度彩色胶囊委托（Flow 蓝 · RunningHub H3 紫 · GPT 绿）：
    - 平台颜色区分：Flow 蓝色系、H3 紫色系、GPT 翠绿/暖琥珀色系；
    - 可用状态区分：有额度=亮色平台胶囊，已用完/0=柔和红胶囊，冷却异常=暖橙胶囊，未检测=浅灰虚线胶囊+平台色点；
    - 纯 QPainter 绘制，无每行 QWidget，300+ 浏览器行零卡顿。
    UserRole 存储格式为 BrowserManagerModel.get_today_quota_summary() 返回的 dict。
    """

    def __init__(self, parent=None, pill_height: int = 22, font_px: int = 11):
        super().__init__(parent)
        self.pill_height = int(pill_height)
        self.font_px = int(font_px)

    @staticmethod
    def _build_pill_specs(data: dict) -> list[dict]:
        flow = (data or {}).get("flow") or {}
        rh = (data or {}).get("rh") or {}
        gpt = (data or {}).get("gpt") or {}

        # 1) Flow (蓝色系 · 高对比可读)
        f_st = str(flow.get("state") or "untested")
        f_pts = flow.get("points")
        if f_st == "untested" or f_pts is None:
            p_flow = {
                "text": "F 未检",
                "bg": "#EFF6FF",
                "border": "#93C5FD",
                "fg": "#1E3A8A",
                "dashed": True,
                "dot": "#2563EB",
            }
        elif int(f_pts) <= 0:
            p_flow = {
                "text": "F 0分",
                "bg": "#FEE2E2",
                "border": "#EF4444",
                "fg": "#991B1B",
                "dashed": False,
                "dot": None,
            }
        elif int(f_pts) >= 100:
            p_flow = {
                "text": f"F {int(f_pts)}分",
                "bg": "#2563EB",
                "border": "#1D4ED8",
                "fg": "#FFFFFF",
                "dashed": False,
                "dot": None,
            }
        else:
            p_flow = {
                "text": f"F {int(f_pts)}分",
                "bg": "#DBEAFE",
                "border": "#2563EB",
                "fg": "#1E3A8A",
                "dashed": False,
                "dot": None,
            }

        # 2) RunningHub H3 (紫色系 · 未登录醒目深红 · 高对比可读)
        rh_st = str(rh.get("state") or "untested")
        if rh_st == "not_logged_in":
            p_rh = {
                "text": "H3 未登录",
                "bg": "#DC2626",
                "border": "#B91C1C",
                "fg": "#FFFFFF",
                "dashed": False,
                "dot": None,
            }
        elif rh_st == "available":
            p_rh = {
                "text": "H3 可用",
                "bg": "#7C3AED",
                "border": "#6D28D9",
                "fg": "#FFFFFF",
                "dashed": False,
                "dot": None,
            }
        elif rh_st == "used":
            p_rh = {
                "text": "H3 已用",
                "bg": "#FFE4E6",
                "border": "#F43F5E",
                "fg": "#9F1239",
                "dashed": False,
                "dot": None,
            }
        else:
            p_rh = {
                "text": "H3 未检",
                "bg": "#F5F3FF",
                "border": "#C4B5FD",
                "fg": "#4C1D95",
                "dashed": True,
                "dot": "#7C3AED",
            }

        # 3) GPT (未登录猩红 / 付费 Pro 金琥珀 / 反馈模式绿 / 正常绿 / 部分剩余暖琥珀 / 冷却橙 / 0 红 · 高对比可读)
        g_st = str(gpt.get("state") or "untested")
        g_pro = bool(gpt.get("is_pro"))
        g_used = int(gpt.get("used") or 0)
        g_feedback = bool(gpt.get("feedback_mode")) or (gpt.get("limit") == 0 and not g_pro and g_st in ("available", "untested"))
        g_lim = 0 if g_feedback else max(1, int(gpt.get("limit") or 3))
        g_rem = None if g_feedback else max(0, int(gpt.get("remaining") if gpt.get("remaining") is not None else (g_lim - g_used)))
        if g_st == "not_logged_in":
            p_gpt = {
                "text": "G 未登录",
                "bg": "#DC2626",
                "border": "#B91C1C",
                "fg": "#FFFFFF",
                "dashed": False,
                "dot": None,
            }
        elif g_st == "cooldown":
            p_gpt = {
                "text": "G Pro冷" if g_pro else "G 冷却",
                "bg": "#FFEDD5",
                "border": "#EA580C",
                "fg": "#9A3412",
                "dashed": False,
                "dot": None,
            }
        elif g_st == "pro_unlimited" or g_pro:
            p_gpt = {
                "text": f"G Pro·{g_used}" if g_used > 0 else "G Pro",
                "bg": "#B45309",
                "border": "#92400E",
                "fg": "#FFFFFF",
                "dashed": False,
                "dot": None,
            }
        elif g_feedback and g_st == "available":
            p_gpt = {
                "text": f"G 已{g_used}" if g_used > 0 else "G 可用",
                "bg": "#059669",
                "border": "#047857",
                "fg": "#FFFFFF",
                "dashed": False,
                "dot": None,
            }
        elif (not g_feedback) and (g_st == "exhausted" or (g_st == "available" and g_rem is not None and g_rem <= 0)):
            p_gpt = {
                "text": f"G 0/{g_lim}",
                "bg": "#FEE2E2",
                "border": "#EF4444",
                "fg": "#991B1B",
                "dashed": False,
                "dot": None,
            }
        elif g_st == "available":
            if g_used > 0:
                p_gpt = {
                    "text": f"G 剩{g_rem}",
                    "bg": "#FEF3C7",
                    "border": "#D97706",
                    "fg": "#78350F",
                    "dashed": False,
                    "dot": None,
                }
            else:
                p_gpt = {
                    "text": f"G 剩{g_rem}",
                    "bg": "#059669",
                    "border": "#047857",
                    "fg": "#FFFFFF",
                    "dashed": False,
                    "dot": None,
                }
        else:
            p_gpt = {
                "text": "G 未检",
                "bg": "#ECFDF5",
                "border": "#6EE7B7",
                "fg": "#065F46",
                "dashed": True,
                "dot": "#059669",
            }

        pills = [p_flow, p_rh, p_gpt]

        # Optional 4th/5th pills for PixVerse (PX) & Dola (DL) when active/checked (keeps 3-pill legacy layout untouched when both untested)
        px = (data or {}).get("pixverse") or {}
        px_st = str(px.get("state") or "untested")
        if px_st == "not_logged_in":
            pills.append({"text": "PX 未登录", "bg": "#DC2626", "border": "#B91C1C", "fg": "#FFFFFF", "dashed": False, "dot": None})
        elif px_st == "used":
            pills.append({"text": "PX 已用", "bg": "#FCE7F3", "border": "#EC4899", "fg": "#9D174D", "dashed": False, "dot": None})
        elif px_st == "available":
            pts_s = f"{int(px['points'])}分" if px.get("points") is not None else "可用"
            pills.append({"text": f"PX {pts_s}", "bg": "#DB2777", "border": "#BE185D", "fg": "#FFFFFF", "dashed": False, "dot": None})

        dola = (data or {}).get("dola") or {}
        dl_st = str(dola.get("state") or "available")
        dl_rem = float(dola.get("remaining_sec") or 0.0)
        dl_last = str(dola.get("last_used_at") or "")
        if dl_st == "not_logged_in":
            pills.append({"text": "DL 未登录", "bg": "#DC2626", "border": "#B91C1C", "fg": "#FFFFFF", "dashed": False, "dot": None})
        elif dl_st == "cooldown" and dl_rem > 0:
            days = int(dl_rem // 86400)
            hrs = max(1, int((dl_rem % 86400) // 3600))
            cd_txt = f"DL 冷却{days}天" if days >= 1 else f"DL 冷却{hrs}h"
            pills.append({"text": cd_txt, "bg": "#FFEDD5", "border": "#EA580C", "fg": "#9A3412", "dashed": False, "dot": None})
        elif dl_last:
            pills.append({"text": "DL 可用", "bg": "#0284C7", "border": "#0369A1", "fg": "#FFFFFF", "dashed": False, "dot": None})

        muse = (data or {}).get("muse") or {}
        ms_st = str(muse.get("state") or "available")
        ms_rem = float(muse.get("remaining_sec") or 0.0)
        ms_last = str(muse.get("last_used_at") or "")
        if ms_st == "not_logged_in":
            pills.append({"text": "M 未登录", "bg": "#DC2626", "border": "#B91C1C", "fg": "#FFFFFF", "dashed": False, "dot": None})
        elif ms_st == "cooldown" and ms_rem > 0:
            days = int(ms_rem // 86400)
            hrs = max(1, int((ms_rem % 86400) // 3600))
            cd_txt = f"M 冷却{days}天" if days >= 1 else f"M 冷却{hrs}h"
            pills.append({"text": cd_txt, "bg": "#E0E7FF", "border": "#4F46E5", "fg": "#3730A3", "dashed": False, "dot": None})
        elif ms_last:
            pills.append({"text": "M 可用", "bg": "#4F46E5", "border": "#4338CA", "fg": "#FFFFFF", "dashed": False, "dot": None})

        return pills

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget else None
        if style:
            style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)

        data = index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(data, dict):
            return

        pills = self._build_pill_specs(data)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        f = QFont(option.font)
        f.setPixelSize(self.font_px)
        f.setBold(True)
        painter.setFont(f)
        fm = QFontMetrics(f)

        area = option.rect.adjusted(4, 2, -4, -2)
        h = min(self.pill_height, max(18, area.height()))
        y = area.top() + (area.height() - h) // 2.0
        gap = 4
        n_pills = len(pills)
        avail_w = max(90, area.width() - gap * max(1, n_pills - 1))
        if n_pills == 3:
            w_f = max(48, int(avail_w * 0.34))
            w_rh = max(56, int(avail_w * 0.35))
            w_g = max(46, avail_w - w_f - w_rh)
            widths = [w_f, w_rh, w_g]
        else:
            w_each = max(36, int(avail_w / max(1, n_pills)))
            widths = [w_each] * (n_pills - 1) + [max(36, avail_w - w_each * (n_pills - 1))]

        x = float(area.left())
        for spec, w in zip(pills, widths):
            rect = QRectF(x, y, float(w), float(h))
            path = QPainterPath()
            path.addRoundedRect(rect, 5.0, 5.0)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.fillPath(path, QColor(spec["bg"]))

            pen = QPen(QColor(spec["border"]))
            pen.setWidthF(1.0)
            if spec["dashed"]:
                pen.setStyle(Qt.PenStyle.DashLine)
            # 必须使用 strokePath（或确保 NoBrush），绝不可用带残留画刷的 drawPath 覆盖背景色
            painter.strokePath(path, pen)

            text_rect = QRectF(rect)
            if spec["dot"]:
                dot_r = 3.0
                dot_cx = rect.left() + 6.5
                dot_cy = rect.center().y()
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(spec["dot"]))
                painter.drawEllipse(QRectF(dot_cx - dot_r, dot_cy - dot_r, dot_r * 2, dot_r * 2))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                text_rect.setLeft(rect.left() + 10.5)

            painter.setPen(QColor(spec["fg"]))
            elided = fm.elidedText(spec["text"], Qt.TextElideMode.ElideRight, max(12, int(text_rect.width()) - 4))
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, elided)
            x += float(w) + gap

        painter.restore()

    def createEditor(self, parent, option, index):
        return None

