# FlowCue 全 UI 视觉重构设计规范（DESIGN.md）

> **核心定位**：AI 代理接管 × MCP 服务挂载 × CLI 命令行协同的高频视频/图像生产力工作台  
> **视觉方向**：Linear / Cursor / Warp 级精致工程美学 —— 暗黑深曜石玻璃态（Dark Obsidian Glass）与亮色柔和中性卡片态（Soft Alabaster Card）双模原生兼容。  
> **重构红线**：**功能与逻辑 100% 零破坏（Function & Logic Lock）**，绝不删除/合并既有按钮、事件监听、快捷键、MCP 接口或后台调度逻辑。

---

## 1. 当前项目技术栈与 UI 现状审计

### 1.1 技术栈真相
- **桌面端主框架**：**Python 3.13 + PyQt6 + Qt `Fusion` 样式引擎 + QSS**（非 React/Electron）。
- **主题管理核心**：[services/theme_manager.py](file:///d:/Antigravity/Flow口播工具/services/theme_manager.py)（1,024 行），内置 `ThemeManager`、`QPalette` 及基于正则映射的 `adapt_qss` / `_ThemeEventFilter`。
- **全局缩放底座**：[main.py](file:///d:/Antigravity/Flow口播工具/main.py) 通过 `QT_SCALE_FACTOR` 支持 `0.65x ~ 1.75x` 无级缩放（通过「⚙️ 统一设置」配置）。
- **核心设计变量模块**：新增 [services/theme_tokens.py](file:///d:/Antigravity/Flow口播工具/services/theme_tokens.py)（本阶段已建立 Dark / Light 完整双模 Token 及语义化 QSS 生成器）。

### 1.2 代码库痛点排查（实测扫描数据）
全工程 UI/Views 层共扫描到 **837 处局部 `setStyleSheet(...)` 调用**，主要问题集中在以下四点：
1. **高饱和局部内联硬编码过多**：顶部栏、各 Tab 页大量直接使用 `#2563EB`（高纯蓝）、`#E0A96D`（暖金棕）、`#EC4899`（洋红粉）、`#10B981`（翠绿）并排堆叠，造成**高密度按钮视觉噪音与色彩碰撞**，缺乏主/次/幽灵/危险层级。
2. **暗黑模式靠“事后正则替换”兜底**：目前 `ThemeManager` 亮色基底是偏暖咖色系（`#F5EBE6` + `#5D4037`），切暗色靠 `_BG_MAP_DARK` 逐控件替换文本，难以统一实现参考图 1~4 的 `#0A0C12` 深曜石、1px 低透明细边框（`rgba(255,255,255,0.08)`）和参考图 5~6 的 `#F6F7F9` 低刺眼现代中性白卡片。
3. **10 个主功能模块按钮密度极高**：
   - 主窗口导航包含：`项目管理`（支持多工作区）、`🚀 批量生成`、`🌐 浏览器管理`、`🤖 全局托管`、`🎬 故事视频`（8,626 行）、`🎨 GPT 生图`（6,484 行）、`☁️ Colab 算力`、`👁️ 快速审核`、`🎞️ 批量Reels`、`📚 创作图鉴`。
   - 高频大弹窗包含：`统一设置`、`AI 引擎与任务监控`、`MCP 连接配置`、`分镜多选`、`视频/图片对比审片`。
4. **PyQt6 / QSS 渲染边界声明（架构共识）**：
   - PyQt6 原生 QSS **不支持 CSS `backdrop-filter: blur()` 与 CSS `box-shadow` 语法**。
   - **最优工程解**：卡片层级通过 **多阶明度差（Surface Elevation Hierarchy） + 1px 半透明细边框 + 按需 `QGraphicsDropShadowEffect`**（对核心浮层/KPI 卡片使用，避免对大列表数百行逐一挂阴影引发滚动掉帧）来实现一致的通透玻璃感与立体卡片感。

---

## 2. 双主题核心色盘规范（Dual-Mode Color System）

所有颜色严格托管于 [services/theme_tokens.py](file:///d:/Antigravity/Flow口播工具/services/theme_tokens.py) 的 `DARK_TOKENS` 与 `LIGHT_TOKENS`，键名 **100% 对等**：

### 2.1 背景与层级表面（Surfaces & Elevation）

| Token | 暗黑模式 Dark（深曜石 · 参考图 1/3/4） | 亮色模式 Light（柔光卡片 · 参考图 5/6） | 用途 |
| :--- | :--- | :--- | :--- |
| `bg_canvas` | `#0A0C12` | `#F6F7F9` | 主窗口底层画布 |
| `bg_sidebar` | `#0D1018` | `#F1F3F6` | 左侧边栏 / 一级导航基底 |
| `bg_surface` | `#10131E` | `#F8F9FB` | 次级面板 / Action Hub 动作条底座 |
| `bg_card` | `#151926` | `#FFFFFF` | 标准内容卡片 / 表格与分组容器 |
| `bg_card_elevated` | `#1B2032` | `#FFFFFF` | 悬浮卡片 / KPI 指标卡 / 弹出抽屉 |
| `bg_input` | `#0E111B` | `#FFFFFF` | 输入框 / 下拉框 / 搜索框底色 |
| `bg_hover` | `rgba(255, 255, 255, 0.06)` | `rgba(15, 23, 42, 0.045)` | 悬停微亮/微灰高亮态 |
| `bg_terminal` | `#090B10` | `#11141D` | **CLI 终端与 AI 日志卡片**（双模均保持高对比深色极客风） |
| `nav_active_bg` | `rgba(79, 109, 245, 0.20)` | `#181C25` | 当前激活导航胶囊底色（对齐图 5/6 黑曜石选中胶囊） |
| `nav_active_fg` | `#F3F5FA` | `#FFFFFF` | 当前激活导航文字色 |

### 2.2 细边框、文字与 AI / MCP 语义色

| Token | 暗黑模式 Dark | 亮色模式 Light | 视觉语义 |
| :--- | :--- | :--- | :--- |
| `border_subtle` | `rgba(255, 255, 255, 0.07)` | `#EAECEF` | 模块分割线、1px 微弱边缘 |
| `border_default` | `rgba(255, 255, 255, 0.11)` | `#DDE1E8` | 卡片标准 1px 描边 |
| `border_focus` | `#38BDF8` | `#4F46E5` | 输入框聚焦高亮边 |
| `text_primary` | `#F3F5FA` | `#111827` | 主标题、核心数值、正文 |
| `text_secondary` | `#9BA4B8` | `#4B5563` | 副标题、说明文案、表格次级列 |
| `text_muted` | `#667085` | `#8C95A6` | 占位符、快捷键角标、时间戳 |
| `accent_primary` | `#4F6DF5` | `#4F46E5` | 全站核心 CTA（开始生成 / 确认保存） |
| `accent_ai` / `border_ai` | `#6366F1` / `rgba(99,102,241,0.45)` | `#4F46E5` / `#C7D2FE` | **AI 代理状态、Antigravity 队列与智能操作** |
| `accent_mcp` / `border_mcp` | `#06B6D4` / `rgba(34,211,238,0.40)` | `#0D9488` / `#99F6E4` | **MCP 通道在线、Tool-Call 与本地桥接** |
| `status_success` | `#10B981` | `#059669` | 已完成 / 在线 / 就绪 |
| `status_warning` | `#F59E0B` | `#D97706` | 排队中 / 积分预警 / 待确认 |
| `status_danger` | `#EF4444` | `#DC2626` | 停止全部 / 删除 / 失败阻断 |

---

## 3. 排版系统与 8px 栅格间距

### 3.1 字体栈与层级（`TYPOGRAPHY`）
- **UI 正文字体**：`"Segoe UI Variable", "Segoe UI", "Microsoft YaHei UI", "PingFang SC", sans-serif`
- **CLI / Token / ID 等宽字体**：`"Cascadia Code", "JetBrains Mono", "Consolas", monospace`
- **字号梯度**：`11px` (badge/shortcut) · `12px` (sm 表格/辅助) · `13px` (base 正文/按钮) · `14px` (md 卡片标题) · `16px` (lg 区块标题) · `20px` (xl 页面大标题) · `26px` (kpi 关键指标大数字)。

### 3.2 8px 栅格与圆角（`SPACING` / `RADII`）
- **间距基准**：`4px` (xs 图标-文字) · `8px` (sm 同组按钮间距) · `12px` (md 表单行距/卡片内边距紧致态) · `16px` (lg 标准卡片内边距/区块间距) · `24px` (xl 页面分栏) · `32px` (xxl 顶层留白)。
- **圆角体系**：`4px` (快捷键角标) · `6px` (小按钮/状态徽章) · `8px` (标准按钮/输入框) · `12px` (内容卡片/终端卡片) · `16px` (主框架容器/模态大窗) · `999px` (胶囊导航与开关)。
- **缩放兼容准则**：不在重构中使用固定死像素锁死容器最小高度导致在 `1.25x ~ 1.75x` 缩放下文字被裁切，改用 `setMinimumHeight` + 自适应 `QSizePolicy` 留足余量。

---

## 4. 按钮层级与高密度降噪方案（Action Hub Architecture）

为解决当前 837 处散落样式造成的“全屏彩虹按钮疲劳”，全系统收敛为 **6+1 语义层级**，统一通过 `apply_widget_role(btn, variant=..., size=...)` 动态属性绑定，不再逐个写死十六进制颜色：

1. **Primary（主行动）`variant="primary"`**：每个视口/弹窗最多 1~2 个核心驱动按钮（如「▶ 开始批量生成」、「保存配置」）。高对比电光蓝/靛蓝实心填充。
2. **Secondary（常规动作）`variant="secondary"`**：70% 的常规功能按钮退为此层（如「导入」、「刷新」、「选择路径」、「导出」），使用卡片底色 + 1px 细边框，悬停轻微提亮，**极大降低视觉噪点**。
3. **Ghost（幽灵/图标切换）`variant="ghost"`**：折叠开关、次级辅助、表格行内小动作、侧边栏菜单项，无边框仅悬停显底。
4. **AI / MCP 专属高亮 `variant="ai"` / `variant="mcp"`**：低透明柔光底色 + 语义细描边（AI 紫靛 / MCP 青碧），仅用于 AI 队列、AI 技能、MCP 配置与一键联调入口。
5. **Success / Danger `variant="success"` / `variant="danger"`**：默认柔光浅底 + 语义细边框；Danger 仅悬停变实心红（如「🛑 全部停止」、「清空任务」、「停机销毁运行时」），防止视觉刺眼。

### 高密度“分类动作矩阵（Action Hub）”重构规则
- 将单行拥挤的 8~12 个彩色按钮按 **语义分组卡片 (`QFrame[surface="action_hub"]`)** 归类，例如顶部项目管理工具条拆分为清晰的三组微容器：
  - **【AI 加工流】**：核对文案 · 批量拼接 · 快速审核（组间 4px，带分组小标题/分隔竖线）
  - **【数据与资产】**：选择路径 · 导入 · 表格导入 · 批量预设 · 打开文件夹
  - **【核查归位】**：视频归位
- 所有原有按钮对象名（如 `btn_rules_config`、`btn_batch_verify_all`）、槽函数 `clicked.connect(...)` 与快捷键 **100% 保持原位不变**。

---

## 5. AI & MCP & CLI 未来互联视觉语言

1. **顶栏常驻「AI + MCP 互联指挥条」**：
   - 保留现有 `global_ai_queue_bar` 的所有控件句柄与交互，将其重塑为现代微光命令胶囊：
   - **脉冲运行状态徽章**（`badge="running" | "idle" | "ai"`）：左侧呼吸感状态点 + 当前并发槽位/排队数。
   - **MCP 服务存活与权限标记**（`badge="mcp"`）：实时显示 `🔌 MCP · 在线/待命`、`本地只读写安全锁` 与一键配置弹窗入口。
   - **快捷操作收口**：AI 技能、AI 全局配置、全部停止统一归组右侧。
2. **CLI 与实时日志卡片（`QFrame[surface="terminal"]` + `QPlainTextEdit[role="terminal"]`）**：
   - 无论暗黑或亮色模式，CLI 日志窗口（如 `AgyConfigDialog` 任务日志、`ColabComputeTab` 算力调度日志、`CollapsibleLogDrawer`）统一采用 `#090B10`/`#11141D` 深石板等宽终端卡片风格。
   - 对关键日志行做语义着色提示（AI 响应、MCP Tool-Call 调用、`[SUCCESS]`、`[ERROR]`），底部附带终端状态微栏（命令行入口 / 复制 / 清空）。

---

## 6. 功能零破坏迁移路线图（分阶段执行）

| 阶段 | 目标范围 | 重点内容 | 交付验收 |
| :--- | :--- | :--- | :--- |
| **Phase 1（本阶段）** | 架构与规范准备 | 完成技术栈审计、产出 `DESIGN.md` 与 `services/theme_tokens.py` | 零旧代码改动，Token 键 100% 对齐，文档与规划确认 |
| **Phase 2** | **主题引擎 + 主窗口外壳（顶栏 / 导航 / AI-MCP 状态条）** | 升级 `ThemeManager` 接入 `theme_tokens.py`；重构 `MainWindow` 导航结构、顶部 Global Action Bar 与常驻 AI/MCP 状态胶囊条 | 启动无报错、Dark/Light 秒切、所有顶栏按钮与 `main_tab_widget` API 100% 兼容 |
| **Phase 3** | **AI / MCP / CLI 仪表盘与弹窗** | 重构 `MCPConfigDialog`、`AgyConfigDialog`（CLI 终端流卡片化）、`AgySkillsWidget`、`UnifiedSettingsDialog`、`SettingsDialog` | 全部现有 AI/MCP 测试与 CLI 监控逻辑通过 |
| **Phase 4** | **核心创作主战场** | 重构 `StoryVideoTabWidget`（顶部参数/策略归类、表格质感、抽屉日志）、`GptImageTabWidget`、`ProjectWorkspacePage` & `ProjectDetailWidget` | 故事视频 6 步流、GPT 队列、分镜表格交互零异常 |
| **Phase 5** | **算力池、托管与创作图鉴工作台** | 重构 `ColabComputeTabWidget`（GPU KPI 卡）、`CreativeAtlasTabWidget`（图鉴瀑布卡片）、`HostedModeWidget`、`BrowserManagerTabWidget`、`BatchGenerateTabWidget` | Colab/Flow 调度测试与图鉴 CRUD 测试通过 |
| **Phase 6** | **审片工作台与全量回归验收** | 重构 `VisualReviewTabWidget`、`BatchReelsTabWidget`、`VideoCompareWidget`、`StoryReviewWidget`、`GptImageReviewDialog` 等全部弹窗并清理冗余内联 QSS | 全套自动化测试通过 + 双主题人工巡检 + 打包验证 |
