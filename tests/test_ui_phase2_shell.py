# -*- coding: utf-8 -*-
"""Phase 2 UI Refactoring Regression Tests:
- Monochrome linear SVG icon rendering (Dark & Light)
- Tokenized ThemeManager Dark/Light switching & palette verification
- MainWindow Left Collapsible Sidebar + Bottom Quick Settings/Status Card
- Top AI/MCP Command Strip + Workspace Action Hub zero-breakage compatibility
"""

import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication, QMessageBox


def test_1_svg_icons_and_theme_manager(app):
    from services.svg_icons import ICON_PATHS, brand_pixmap, strip_leading_emoji, svg_icon, svg_pixmap
    from services.theme_manager import ThemeManager

    assert strip_leading_emoji("🚀 批量生成") == "批量生成"
    assert strip_leading_emoji("☁️ Colab 算力") == "Colab 算力"
    assert strip_leading_emoji("＋ 导入") == "导入"

    for mode in ("dark", "light"):
        ThemeManager.apply_theme(mode, app)
        assert ThemeManager.get_mode() == mode
        bm = brand_pixmap(24, mode)
        assert not bm.isNull() and bm.width() == 48  # 2x HiDPI
        for name in ICON_PATHS:
            pm = svg_pixmap(name, size=16, mode=mode)
            assert not pm.isNull(), f"SVG icon {name} rendered null pixmap in {mode}"
            ic = svg_icon(name, size=16, mode=mode)
            assert not ic.isNull()

    ThemeManager.apply_theme("dark", app)
    assert ThemeManager.build_palette("dark").window().color().name().lower() == "#0a0c12"
    ThemeManager.apply_theme("light", app)
    assert ThemeManager.build_palette("light").window().color().name().lower() == "#f6f7f9"
    print("PASS - Test 1: Linear SVG icons & Tokenized ThemeManager verified (Dark/Light)")


def test_2_mainwindow_sidebar_and_theme_roundtrip(app):
    from models.config_manager import ConfigManager
    from services.theme_manager import ThemeManager
    from views.main_window import MainWindow

    with tempfile.TemporaryDirectory() as tmp:
        ws_dir = Path(tmp) / "ws"
        proj_base = Path(tmp) / "projects"
        ws_dir.mkdir(parents=True, exist_ok=True)
        proj_base.mkdir(parents=True, exist_ok=True)

        cm = ConfigManager(ws_dir)
        cm.base_path = str(proj_base)
        cm.project_workspaces = [{"id": "ws_1", "name": "项目管理", "base_path": str(proj_base)}]
        cm.active_workspace_id = "ws_1"
        cm.save()

        with patch.object(QMessageBox, "information"), patch.object(QMessageBox, "warning"):
            win = MainWindow(str(ws_dir))
            try:
                win.resize(1360, 860)
                win.show()
                app.processEvents()

                # 1) Left sidebar + hidden native tabBar + non-clipped footer buttons/badges
                assert win.sidebar_frame.width() == 212
                assert win.main_tab_widget.tabBar().isHidden() is True
                assert len(win._sidebar_nav_buttons) >= 10
                assert win.btn_sidebar_add_ws is not None
                card_rect = win.sidebar_footer_card.contentsRect()
                for fw in (
                    win.lbl_sidebar_mcp_status,
                    win.lbl_sidebar_ai_status,
                    win.btn_rules_config,
                    win.btn_template_config,
                    win.btn_mcp_config,
                    win.btn_check_update,
                    win.btn_theme_toggle,
                ):
                    g = fw.geometry()
                    assert g.right() <= card_rect.right() + 1, f"{fw.objectName()} clipped right: {g.right()} > {card_rect.right()}"
                    assert fw.minimumSizeHint().width() <= g.width() + 2, (
                        f"{fw.objectName()} minWidth {fw.minimumSizeHint().width()} > allocated {g.width()}"
                    )

                # 2) Clicking a sidebar button lazy-loads & switches active view + header title
                story_btn = next(b for b in win._sidebar_nav_buttons if b.property("tab_key") == "story_video")
                story_btn.click()
                assert win.is_tab_loaded("story_video") is True
                assert win.main_tab_widget.currentWidget() is win.story_video_tab
                assert "故事视频" in win.lbl_active_page_title.text()
                assert story_btn.isChecked() is True
                assert win.workspace_action_bar.isHidden() is True

                # 3) Programmatic tab switch updates sidebar selection
                gpt_btn = next(b for b in win._sidebar_nav_buttons if b.property("tab_key") == "gpt_image")
                win.main_tab_widget.setCurrentWidget(win.gpt_image_tab)
                assert gpt_btn.isChecked() is True
                assert story_btn.isChecked() is False
                assert "全自动生图" in win.lbl_active_page_title.text()

                # Switch back to workspace
                win.main_tab_widget.setCurrentWidget(win.workspace_pages[0])
                assert win.workspace_action_bar.isHidden() is False
                assert win.minimumSizeHint().width() <= 1100

                # 4) Collapse / Expand sidebar
                win.toggle_sidebar()
                assert win.sidebar_frame.width() == 56
                assert win.lbl_brand_name.isHidden() is True
                win.toggle_sidebar()
                assert win.sidebar_frame.width() == 212
                assert win.lbl_brand_name.isHidden() is False

                # 5) Workspace add / rename / remove updates sidebar cleanly
                ws2_dir = Path(tmp) / "proj2"
                ws2_dir.mkdir(parents=True, exist_ok=True)
                cnt_before = len(win._sidebar_nav_buttons)
                ws2 = win.add_new_workspace_page(name="西语二号", base_path=str(ws2_dir), prompt_if_none=False)
                assert ws2 is not None
                assert len(win._sidebar_nav_buttons) == cnt_before + 1
                assert win.rename_workspace_page(ws2, "西语主频道") is True
                assert any(b.text() == "西语主频道" for b in win._sidebar_nav_buttons)
                assert win.remove_workspace_page(ws2, confirm=False) is True
                assert len(win._sidebar_nav_buttons) == cnt_before

                # 6) Dual-mode Dark <-> Light live switch keeps dimensions & badges valid
                win.apply_theme_mode("dark", save_config=False)
                assert ThemeManager.is_dark() is True
                assert win.btn_theme_toggle.text() == "亮色"
                assert win.minimumSizeHint().width() <= 1100

                win.apply_theme_mode("light", save_config=False)
                assert ThemeManager.is_dark() is False
                assert win.btn_theme_toggle.text() == "暗色"
                assert win.minimumSizeHint().width() <= 1100
            finally:
                win.close()
                win.deleteLater()
                app.processEvents()

    print("PASS - Test 2: MainWindow collapsible sidebar, bottom quick card, workspace sync & dual-mode switching")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_svg_icons_and_theme_manager(app)
    test_2_mainwindow_sidebar_and_theme_roundtrip(app)
    print("\nALL PHASE 2 SHELL TESTS PASSED.")


if __name__ == "__main__":
    main()
