# -*- coding: utf-8 -*-
"""
🔌 FlowCue MCP 配置与联调弹窗
为 Antigravity / Codex / Muse / Cursor / Claude Desktop 等 AI 客户端提供一键复制的 MCP 配置与自检入口。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import (
    QDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

from services.mcp_bridge_server import probe_running_gui
from services.mcp_core import FlowCueMCPCore
from services.mcp_server import get_mcp_tools_schema


def resolve_mcp_launch_spec(data_dir: Path | str) -> tuple[str, list[str]]:
    """Returns (command, args) for launching FlowCue MCP stdio server."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        mcp_exe = exe_dir / "FlowCue-MCP.exe"
        if mcp_exe.is_file():
            return str(mcp_exe), []
        return str(Path(sys.executable).resolve()), ["--mcp"]

    main_py = Path(__file__).resolve().parent.parent / "main.py"
    return sys.executable, [str(main_py), "--mcp"]


class MCPConfigDialog(QDialog):
    """MCP connection setup & self-check dialog for external AI assistants."""

    def __init__(self, data_dir: Path | str, mcp_bridge=None, parent=None):
        super().__init__(parent)
        self.data_dir = Path(data_dir)
        self.mcp_bridge = mcp_bridge
        self.setWindowTitle("🔌 FlowCue MCP 连接配置 (Antigravity / Codex / Muse)")
        self.resize(740, 620)
        self.setMinimumSize(560, 440)
        self._init_ui()

    def _build_json_snippet(self) -> str:
        cmd, args = resolve_mcp_launch_spec(self.data_dir)
        cfg = {
            "mcpServers": {
                "flowcue": {
                    "command": cmd,
                    "args": args,
                }
            }
        }
        return json.dumps(cfg, ensure_ascii=False, indent=2)

    def _build_codex_command(self) -> str:
        cmd, args = resolve_mcp_launch_spec(self.data_dir)
        quoted = [f'"{cmd}"'] + [f'"{a}"' for a in args]
        return f"codex mcp add flowcue -- {' '.join(quoted)}"

    def _init_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)

        # Live bridge status
        bridge_box = QGroupBox("本地实时联动状态")
        bv = QVBoxLayout(bridge_box)
        bv.setSpacing(4)
        probe = probe_running_gui(self.data_dir)
        if probe.get("online"):
            st_text = f"🟢 本地实时同步已启用 (http://127.0.0.1:{probe['port']}) — AI 修改预设/项目/故事目录将实时刷新 FlowCue 界面"
            st_col = "#047857"
        elif self.mcp_bridge and self.mcp_bridge.is_running():
            st_text = f"🟢 本地实时同步已启用 (127.0.0.1:{self.mcp_bridge.port})"
            st_col = "#047857"
        else:
            st_text = "🟡 本地界面联动待命（MCP 离线仍可读写本地配置与目录；打开 FlowCue 时自动实时同步）"
            st_col = "#B45309"
        lbl_status = QLabel(st_text)
        lbl_status.setWordWrap(True)
        lbl_status.setStyleSheet(f"font-weight: bold; color: {st_col};")
        bv.addWidget(lbl_status)

        cmd, args = resolve_mcp_launch_spec(self.data_dir)
        lbl_path = QLabel(f"配置数据目录：{self.data_dir}\nMCP 启动入口：{cmd} {' '.join(args)}".strip())
        lbl_path.setWordWrap(True)
        lbl_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lbl_path.setStyleSheet("color: #475569; font-size: 12px;")
        bv.addWidget(lbl_path)
        lay.addWidget(bridge_box)

        # JSON Config for Antigravity / Muse / Cursor / Claude
        json_box = QGroupBox("Antigravity / Muse / Cursor 通用 MCP 配置 JSON")
        jv = QVBoxLayout(json_box)
        self.txt_json = QTextEdit()
        self.txt_json.setReadOnly(True)
        self.txt_json.setMaximumHeight(130)
        self.txt_json.setPlainText(self._build_json_snippet())
        self.txt_json.setStyleSheet("font-family: Consolas, monospace; font-size: 12px;")
        jv.addWidget(self.txt_json)
        jrow = QHBoxLayout()
        jrow.addWidget(QLabel("提示：粘贴到客户端的 mcp_config.json / mcpServers 配置节点中即可。"))
        jrow.addStretch(1)
        btn_copy_json = QPushButton("📋 复制通用 MCP JSON")
        btn_copy_json.setStyleSheet("background-color: #2563EB; color: white; font-weight: bold; padding: 5px 12px; border-radius: 4px;")
        btn_copy_json.clicked.connect(lambda: self._copy_text(self.txt_json.toPlainText(), "通用 MCP JSON"))
        jrow.addWidget(btn_copy_json)
        jv.addLayout(jrow)
        lay.addWidget(json_box)

        # Codex CLI one-liner
        codex_box = QGroupBox("Codex CLI 一键接入命令")
        cv = QVBoxLayout(codex_box)
        self.txt_codex = QTextEdit()
        self.txt_codex.setReadOnly(True)
        self.txt_codex.setMaximumHeight(64)
        self.txt_codex.setPlainText(self._build_codex_command())
        self.txt_codex.setStyleSheet("font-family: Consolas, monospace; font-size: 12px;")
        cv.addWidget(self.txt_codex)
        crow = QHBoxLayout()
        crow.addStretch(1)
        btn_copy_codex = QPushButton("📋 复制 Codex 命令")
        btn_copy_codex.setStyleSheet("background-color: #7C3AED; color: white; font-weight: bold; padding: 5px 12px; border-radius: 4px;")
        btn_copy_codex.clicked.connect(lambda: self._copy_text(self.txt_codex.toPlainText(), "Codex CLI 命令"))
        crow.addWidget(btn_copy_codex)
        cv.addLayout(crow)
        lay.addWidget(codex_box)

        # Tools & Safety boundary summary
        tools_box = QGroupBox("已开放工具清单（安全边界：仅读写/选预设/导素材/读备注，绝不消耗积分或删视频）")
        tv = QVBoxLayout(tools_box)
        tools = get_mcp_tools_schema()
        lines = [f"• {t['name']}：{t['description']}" for t in tools]
        txt_tools = QTextEdit()
        txt_tools.setReadOnly(True)
        txt_tools.setPlainText("\n".join(lines))
        txt_tools.setStyleSheet("font-size: 12px;")
        tv.addWidget(txt_tools)
        lay.addWidget(tools_box, stretch=1)

        foot = QHBoxLayout()
        btn_test = QPushButton("🧪 自检 MCP 工具")
        btn_test.setStyleSheet("background-color: #0D9488; color: white; font-weight: bold; padding: 6px 14px; border-radius: 4px;")
        btn_test.clicked.connect(self._on_self_test)
        foot.addWidget(btn_test)
        foot.addStretch(1)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.accept)
        foot.addWidget(btn_close)
        lay.addLayout(foot)

    def _copy_text(self, text: str, label: str):
        cb = QGuiApplication.clipboard()
        if cb:
            cb.setText(text)
        QMessageBox.information(self, "已复制", f"已将「{label}」复制到剪贴板！")

    def _on_self_test(self):
        try:
            core = FlowCueMCPCore(self.data_dir, notify_ui=False)
            status = core.get_status()
            tools_cnt = len(get_mcp_tools_schema())
            ws_cnt = len(status.get("workspaces") or [])
            story_root = status.get("story_root_dir") or "未设置"
            QMessageBox.information(
                self,
                "MCP 自检通过",
                f"✅ FlowCue MCP 核心工作正常！\n\n"
                f"• 已注册工具数：{tools_cnt} 个\n"
                f"• 已识别工作区：{ws_cnt} 个\n"
                f"• 当前故事目录：{story_root}\n"
                f"• 本地界面联动：{'在线' if status['gui_bridge'].get('online') else '待命'}",
            )
        except Exception as exc:
            QMessageBox.warning(self, "MCP 自检失败", str(exc))
