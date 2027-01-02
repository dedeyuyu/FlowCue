# -*- coding: utf-8 -*-
"""
Standardized Antigravity CLI (agy) prompt templates for FlowCue's 8-step automated workflow.
Step 1 is local 4-column import; Steps 2~8 map to the 7 AI stages defined below.
"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path


# Canonical AI stage identifiers (Steps 2 ~ 8)
STAGE_ANALYZE_AND_ASSETS = "analyze_and_assets"          # Step 2: 下载校验后分析视频 → 改名 YYYY-MM-DD → 写 Batch 1 绿幕资产任务
STAGE_REWORK_ASSETS = "rework_assets"                    # Step 3: 读资产审图返修备注 → 归档旧图 + 改词重置
STAGE_ANALYZE_AND_KEYFRAMES = "analyze_and_keyframes"    # Step 2B: 短片直出模式（跳过绿幕资产）：下载分析视频 → 改名 YYYY-MM-DD → 直接写 Batch 2 关键帧任务
STAGE_GENERATE_KEYFRAMES = "generate_keyframes"          # Step 4: 审资产 + 建服色档案卡 → 锚定原片基石写 Batch 2 关键帧任务
STAGE_REWORK_KEYFRAMES = "rework_keyframes"          # Step 5: 读关键帧审图返修/补插备注 → 改词重置/补插新镜头
STAGE_PLAN_STORY_VIDEOS = "plan_story_videos"        # Step 6: 选关键帧/定秒数/拆段（Omni 1.2 + H3 策略编排）→ 写故事视频
STAGE_REWORK_STORY_VIDEOS = "rework_story_videos"    # Step 7: 读故事视频返修建议 → 移坏片进返修/ + 快修关键帧/重写分镜提示词
STAGE_MUSE_COMPLIANCE_REWORK = "muse_compliance_rework"  # Step 7.2: 故事 · AI 合规改词（Muse/Dola 平台受限分镜按《Meta AI 服务条款》1.B 事件语义重构）
STAGE_PLAN_STORY_BGM = "plan_story_bgm"              # Step 7.5: 按剧本策划纯音乐无歌词 BGM 任务并写入音乐库排队
STAGE_EDIT_AND_MERGE_VIDEO = "edit_and_merge_video"  # Step 8: 一次读齐通用要求+单片备注+成品复审备注 → 提交 edit_plan 极速合拼
STAGE_DISTILL_ATLAS_CARD = "distill_atlas_card"      # Step 9: 图鉴提炼: 根据用户投喂素材提炼独立方法论卡牌写入创作图鉴
STAGE_PROJECT_SELECT_PRESETS = "project_select_presets"      # Step 10: 口播项目管理 · AI 批量选择模板/运镜/配图预设
STAGE_PROJECT_FIX_SEGMENT_TEXT = "project_fix_segment_text"  # Step 11: 口播项目管理 · AI 修改常报错/违规分句文本并同步字数/时长/字幕
STAGE_REELS_DESIGN_TITLE_CARD = "reels_design_title_card"    # Step 12: 批量Reels · AI 调用 Canva MCP 设计透明 PNG 标题卡片并回写
STAGE_QUICK_REVIEW_AI_AUDIT = "quick_review_ai_audit"        # Step 13: 快速审核 · AI 逐片质检视频并写入通过/待返修标签与原因备注
STAGE_QUICK_REVIEW_AI_REWORK = "quick_review_ai_rework"      # Step 14: 快速审核 · AI 视觉返修（废片移入返修/ + 追加英文防穿帮限定词）
STAGE_MUSE_SHEET_SUBMIT = "muse_sheet_submit"                # Step 15: 故事视频 · AI 上传 Muse 参考图至 Google Drive 并写入 Google 表格派单池
STAGE_MUSE_FAST_SKELETON = "muse_fast_skeleton"              # Step 15.1: 故事视频 · 写入 Muse 极速快派 10 列骨架表（0 图片上传）
STAGE_DUET_PERSON_PROMPTS = "duet_person_prompts"            # Step 16: 合拍 · AI 查图鉴为人物图片选/新增预设或定制静默真实反应词
STAGE_DUET_PLAN_AND_CARDS = "duet_plan_and_cards"            # Step 17: 合拍 · AI 按标题匹配原视频 + 均衡分配人物与模板 + 图鉴设计标题/电话卡


def _build_step6_strategy_prompt_block(video_strategy: dict | None, intake: dict | None) -> tuple[str, str]:
    """根据步骤 6 策略弹窗结果生成 (default_platform, 详细引擎分流执行指令)。"""
    raw = video_strategy if isinstance(video_strategy, dict) and video_strategy else (
        intake.get("video_strategy") if isinstance(intake, dict) and isinstance(intake.get("video_strategy"), dict) else {}
    )
    mode = str(raw.get("mode") or "muse_primary").strip()
    valid_modes = (
        "muse_only",
        "muse_primary",
        "flow_muse_primary",
        "pixverse_primary",
        "pixverse_only",
        "dola_primary",
        "multi_channel_smart",
        "flow_only",
        "flow_primary",
        "h3_primary",
        "h3_only",
        "smart_hybrid",
    )
    if mode not in valid_modes:
        mode = "muse_primary"
    h3_backend = str(raw.get("h3_backend") or "colab_h3").strip().lower()
    if h3_backend not in ("runninghub", "colab_h3"):
        h3_backend = "colab_h3"
    colab_h3_mode = str(raw.get("colab_h3_mode") or "R2VA_MULTI_REF").strip().upper()
    if colab_h3_mode not in ("R2VA_MULTI_REF", "FL2VA_FRAMES"):
        colab_h3_mode = "R2VA_MULTI_REF"
    try:
        colab_max_sec = max(6, min(15, int(round(float(raw.get("colab_max_duration") or 10)))))
    except (TypeError, ValueError):
        colab_max_sec = 10
    force_child_h3 = bool(raw.get("force_child_h3", True))
    free_guard = bool(raw.get("free_account_50pt_guard", True))
    dola_fb = str(raw.get("dola_fallback_engine") or "pixverse").strip().lower()
    if dola_fb not in ("pixverse", "colab_h3", "flow"):
        dola_fb = "pixverse"
    dola_pol = str(raw.get("dola_keyframe_policy") or "full_keyframes").strip().lower()
    if dola_pol not in ("full_keyframes", "selective_keyframes"):
        dola_pol = "full_keyframes"

    flow_max_sec = 13 if free_guard else 15
    flow_max_pts = 48 if free_guard else 60
    h3_model_name = "Colab MiniMax H3" if h3_backend == "colab_h3" else "Minimax H3-RH Enhanced"
    h3_dur_guide = (
        f"按剧情动态选 6~{colab_max_sec}s（推荐 8~10s，硬上限 ≤{colab_max_sec}s，2~4 张关键帧；防租用 Colab 显卡显存不足或长镜串行）"
        if h3_backend == "colab_h3"
        else "按剧情动态选 8~15s（4~6 张关键帧且 ≤9 张；历史兼容备用通道）"
    )
    h3_mode_note = (
        f"（`platform=\"colab_h3\"`, `mode=\"{colab_h3_mode}\"`, `duration=6..{colab_max_sec}`, model=`{h3_model_name}`）"
        if h3_backend == "colab_h3"
        else "（`platform=\"runninghub\"`, `duration=8..15`, `model=\"Minimax H3-RH Enhanced\"`）"
    )
    if mode in ("muse_only", "muse_primary"):
        default_platform = "muse"
    elif mode in ("dola_primary", "multi_channel_smart"):
        default_platform = "dola"
    elif mode in ("pixverse_only", "pixverse_primary"):
        default_platform = "pixverse"
    elif mode in ("flow_only", "flow_primary", "flow_muse_primary", "smart_hybrid"):
        default_platform = "flow"
    else:
        default_platform = h3_backend

    fb_desc_map = {
        "pixverse": "PixVerse V6 参考模式 (`platform=\"pixverse\"`, `mode=\"REFERENCE\"`, `duration=4`, `resolution=\"540p\"`, `@image1..@imageN`)",
        "colab_h3": f"Colab 算力 H3 {h3_mode_note}",
        "flow": f"Google Flow Omni 1.2 (`platform=\"flow\"`, `≤{flow_max_sec}s`)",
    }
    fb_desc = fb_desc_map.get(dola_fb, fb_desc_map["pixverse"])
    dola_pol_desc = (
        "方案 A（全量生成关键帧兜底）"
        if dola_pol == "full_keyframes"
        else "方案 B（省图模式：仅高敏/口播生成关键帧，温和 Dola 段跳过 Batch 2）"
    )

    mode_rules = {
        "flow_only": (
            f"- **主策略：🌊 全片仅用 Flow Omni 1.2**：正片剧情一律使用 Flow `omni_1_2_flash` 素材模式（`mode=\"VIDEO_REFERENCES\"`，每段最多 `10` 张关键帧，按剧情动态定时长 `3~{flow_max_sec}s`），"
            "结尾纯成人口播使用 Flow 首尾帧单首帧模式（`mode=\"VIDEO_FRAMES\"`，仅上传 `1` 张 `K1` 首帧）。"
        ),
        "flow_primary": (
            f"- **主策略：🌊 Omni 1.2 为主，H3 为辅**：正片常规剧情/对话/走动/情感表达优先分配 Flow `omni_1_2_flash` 素材模式（`mode=\"VIDEO_REFERENCES\"`，`≤10` 图，按剧情 `3~{flow_max_sec}s`），"
            f"仅在强动态高冲击力画面{('或含小孩镜头' if force_child_h3 else '')}时转派 H3 {h3_mode_note}（{h3_dur_guide}）；结尾纯成人口播走 Flow 首尾帧单首帧 `10s`。"
        ),
        "h3_primary": (
            f"- **主策略：⚡ H3 为主，Omni 1.2 为辅**：全片正片剧情默认分配给 H3 {h3_mode_note}（{h3_dur_guide}）；"
            f"结尾纯成人口播及少量适合 Flow 的纯成人稳态过场分配给 Flow `omni_1_2_flash`（首尾帧单首帧 `10s` 或素材模式 `≤{flow_max_sec}s`）。"
        ),
        "h3_only": (
            f"- **主策略：⚡ 全片仅用 H3**：全片所有正片剧情与结尾口播全部强制分配给 H3 {h3_mode_note}（{h3_dur_guide}），不分配 Flow。"
        ),
        "smart_hybrid": (
            f"- **主策略：🎯 按角色与画面冲击力智能混合分流（用户已手动启用）**——必须逐段严格按以下原则判定引擎：\n"
            f"     * **分配给 H3 {h3_mode_note} 的段落**（{h3_dur_guide}）：① 任何含小孩/儿童/未成年人的镜头；② **画面表现力/冲击力特别强**的高动态动作（跌倒、碰撞、追逐、泼洒、爆发争执、大幅度肢体救援、神迹特效等）。\n"
            f"     * **分配给 Flow Omni 1.2（`platform=\"flow\"`, `model=\"omni_1_2_flash\"`, `≤{flow_max_sec}s`）的段落**：① 纯成人**情感宣泄、神态微表情流露**；② 纯成人**对话、简单走动**及日常低穿帮稳态剧情（`mode=\"VIDEO_REFERENCES\"`, `≤10` 图）；③ 结尾纯成人站立/端坐口播（`mode=\"VIDEO_FRAMES\"`, 仅 `1` 张 `K1` 首帧, `10s`）。"
        ),
        "muse_only": (
            "- **主策略：🎨 全片仅用 Muse（`10~30s` 推荐 `≤20s` · 不限参考图数 · 绿幕资产直出 / 插件全自动托管）**：\n"
            "     * 全片正片剧情与结尾口播全部设定为 `platform=\"muse\"`、按剧情单元设 **`duration=10..30`**（**主力控在 `10~20s` 防穿帮**，仅少量连贯低穿帮段可至 `21~30s`）。\n"
            "     * **取消 5 张图上限**：按情节画面与时长需要自由上传本段所需的绿幕角色/空景/道具资产及少数说明性关键帧（支持 `input_source=\"assets\"` 绿幕直出，开头必写去绿幕与实景光影融合声明）；采用**双速分层节奏**（紧急/极速动作/位移转场快拍 `0.8~2.2s` 砍掉无意义站桩；对话/抒情/面部情绪梯度演变如悲伤→微怔→释然→喜悦允许慢拍 `2.5~5.5s` 演透神态过渡）；加厚**镜头构图路径、空间坐标、物件与动作微语法及跨段承接锚点**；严守《Meta AI 服务条款》1.B 与 Muse 安全规范（避开违法拿取侵占、利用老弱穷童剥削/情感伤害与高空坠落险情，禁用否定防审套话）；明确原生对白（约 ≤2.2 词/秒）+ 具空间透视的动作音效 + `无背景音乐，无字幕，画面干净无多余贴纸与角标`（严禁写 `无水印`）。"
        ),
        "muse_primary": (
            f"- **主策略：🎨 Muse 为主（`10~30s` 推荐 `≤20s` · 不限图数 · 插件托管直存），🌊 Flow Omni 1.2 为辅（含【方案 B 纯成人口播 100% 归 Flow 铁律】）**：\n"
            "     * **主力分配给 Muse（`platform=\"muse\"`, `duration=10..30` 推荐 `≤20s`, 不限参考图数，支持 `input_source=\"assets\"` 绿幕资产直出 + 少数说明性关键帧）**：非口播的正片剧情、**所有含小孩/儿童/未成年人的镜头（含硬性需要小孩出镜的口播）**、以及**所有血腥、暴力、强冲突/易触发 Flow 审核的镜头**，严禁再转派 H3（双速分层节奏：紧急动作快拍紧促，对话抒情与情绪渐变留足慢拍；加厚空间坐标、微语法与跨段承接锁）。\n"
            f"     * **【方案 B 强制铁律 · 纯成人口播 100% 归 Flow，严禁派给 Muse】**：所有**纯成人正面口播段落**（结尾口播、过渡口播、直面镜头祷告/祝福/CTA，且画面无小孩/儿童）**必须 100% 分配给 `platform=\"flow\"`, `mode=\"VIDEO_FRAMES\"`, `model=\"omni_1_2_flash\"`**（仅上传 `1` 张 `K1` 完整实景首帧，不传尾帧，套用 Flow 标准中文口播模板，时长 `≤{flow_max_sec}s`），**严禁分配给 Muse**；此外 Flow 亦可按需分担少量纯成人、无血腥/无敏感稳态剧情段（`mode=\"VIDEO_REFERENCES\"`, `≤10` 图, `≤{flow_max_sec}s`）。\n"
            "     * **唯一例外**：仅当某口播段画面**硬性需要小孩/儿童/未成年人出镜说话**（Flow 无法生成）时，才允许保留/改派给 `platform=\"muse\"`；因此 `K1` 首帧应优先纯成人单独出镜（前景与背景均无小孩）。"
        ),
        "flow_muse_primary": (
            f"- **主策略：🌊 Flow Omni 1.2 为主，🎨 Muse 为辅（`10~30s` · 不限图数 · 插件托管直存）**：\n"
            f"     * **主力分配给 Flow Omni 1.2（`platform=\"flow\"`, `model=\"omni_1_2_flash\"`, `≤{flow_max_sec}s`）**：**【方案 B 强制铁律】所有纯成人正面口播段（结尾/过渡/祷告/祝福/CTA，严禁派给 Muse）必须 100% 走 `mode=\"VIDEO_FRAMES\"` 单 `K1` 首帧 `10s`**；纯成人、无血腥/无敏感冲突的常规剧情、情感对话、简单走动走 `mode=\"VIDEO_REFERENCES\"`（`≤10` 图, `3~{flow_max_sec}s`）。\n"
            "     * **辅助兜底给 Muse（`platform=\"muse\"`, `duration=10..30` 推荐 `≤20s`, 不限参考图数，支持 `input_source=\"assets\"` 绿幕资产直出）**：**所有含小孩/儿童/未成年人的镜头（含硬性需要小孩亲自出镜的 `K1` 口播）**、**所有血腥、暴力、高敏易触发 Flow 审核的镜头**，以及复杂或 Flow 刷失败的片段（严禁改派 H3；双速分层节奏，加厚空间坐标、微语法与情绪渐变描写）。"
        ),
        "dola_primary": (
            f"- **主策略：🌱 Dola Seedance 2.0 为主（`4~10s` · 直吃 `02_资产库_Batch1/` 绿幕四宫格/空景/道具 `≤25` 图），高敏兜底 `{dola_fb}`（Batch 2 策略：{dola_pol_desc}）**：\n"
            "     * **温和剧情 / 神迹揭示 / 情绪对话**：优先分给 `platform=\"dola\"`, `mode=\"SEEDANCE_2_0\"`, `input_source=\"assets\"`, `duration=4..10`（主力推荐 `10s`，**官方上限 10 秒，严禁超 10s**），直接传入 `02_资产库_Batch1/` 的原绿幕四宫格人物表 + 干净空景 + 核心道具（≤25 张）！并在提示词开头明确指示去绿幕。\n"
            f"     * **⚠️ Dola 官方社区准则 7 大红线避让**：凡涉及①未成年人受伤/受虐/哭喊惩罚、②暴力殴打/霸凌/辱骂羞辱/恐吓威胁/性骚扰/拐卖、③自伤/车祸/坠落/危险工具/误食有害物、④色情裸露/血腥断肢/酷刑/虐待动物、⑤政治竞选/阴谋论/真实隐私证件电话地址、⑥烟酒/赌博/枪刀武器/毒品假货/诈骗偷盗、⑦医疗诊断/法律/金融建议，**严禁直接写入 Dola 提示词**！冲突硬镜头默认自动改派 `{fb_desc}`，温和段则改用安全替代词！\n"
            f"     * **结尾纯成人口播**：优先分配 Flow `VIDEO_FRAMES`（单 `K1` 首帧 `10s`）或 Dola/PixVerse。"
        ),
        "pixverse_primary": (
            f"- **主策略：🎞️ PixVerse V6 为主（`REFERENCE` 参考模式 · `540P` · `4s` · 30 积分/天），🌊 Flow Omni 1.2 为辅**：\n"
            "     * **正片剧情主力（PixVerse V6 参考模式）**：优先把正片拆成 `≤4s` 紧凑视觉节拍，设为 `platform=\"pixverse\"`, `mode=\"REFERENCE\"`, `model=\"PixVerse V6\"`, `duration=4`, `resolution=\"540p\"`（仅参考模式可用 540P+4s=30 积分/天），每段 `1~9` 张参考图（推荐 `1~4` 张）且正文中必须显式出现 `@image1..@imageN`，西语对白严控 `≤10` 词，**单段描述词总字符数严禁超过 `5000` 字符（安全上限 `≤4500` 字符，4s 极简推荐 `120~450` 字）**；含小孩与高敏动作冲突镜头直接留在 PixVerse V6 承接。\n"
            f"     * **Flow Omni 1.2 辅助段**：结尾纯成人口播强制使用 Flow 首尾帧单首帧（`platform=\"flow\"`, `mode=\"VIDEO_FRAMES\"`, `model=\"omni_1_2_flash\"`, 仅上传 `1` 张 `K1` 首帧, 推荐 `10s`，套用 Flow 标准中文口播模板）；少量纯成人稳态对话/慢情绪宣泄/需要 6~{flow_max_sec}s 连贯表演的段落可选用 Flow `VIDEO_REFERENCES`（`≤10` 张图、`≤{flow_max_sec}s`）辅助；后期合并引擎会自动将 540P 与 720P/1080P 统一对齐为 `720×1280`。"
        ),
        "pixverse_only": (
            "- **主策略：🎞️ 全片仅用 PixVerse V6（`REFERENCE` 参考模式 · `540P` · `4s` · 含音频 · 30 积分/天/号）**：\n"
            "     * 必须把全片拆成 `≤4s` 紧凑视觉节拍，所有段落一律设 `platform=\"pixverse\"`, `mode=\"REFERENCE\"`, `model=\"PixVerse V6\"`, `duration=4`, `resolution=\"540p\"`（仅参考模式可解锁 540P+4s=30 分免费门槛）。\n"
            "     * 每段传入 `1~9` 张参考图，且**正文中必须显式点名 `@image1..@imageN`**；西语口播/旁白严控 `≤10` 词，确保 4 秒内清晰说完；**单段描述词总字符数严禁超过 `5000` 字符**（PixVerse V6 输入框硬上限 5000 字符，安全上限 `≤4500` 字符，4s 极简推荐 `120~450` 字）。"
        ),
        "multi_channel_smart": (
            f"- **主策略：🤖 全引擎智能混配（Dola 10s + PixVerse 4s + Colab H3 + Flow · 当前关键帧策略：{dola_pol_desc}）**：\n"
            "     * **Dola Seedance 2.0 (`platform=\"dola\"`, `input_source=\"assets\"`, `6~10s`)**：负责温和日常叙事、多人同场建立、神迹氛围与情绪铺垫（直吃 `02_资产库_Batch1/` 绿幕四宫格+空景+道具 ≤25 张；严禁写入 Dola 社区准则 7 大红线高危词）。\n"
            f"     * **PixVerse V6 (`platform=\"pixverse\"`, `mode=\"REFERENCE\"`, `4s`)**：负责 `{dola_fb}` 下的**高敏冲击动作**（打人/偷钱/车祸等 4 秒爆点特写，每段 ≤9 图且含 `@image1..N`，**单段描述词总字符数严禁超过 `5000` 字符**，安全上限 `≤4500` 字符）。\n"
            f"     * **Colab 算力 H3 {h3_mode_note}（{h3_dur_guide}）**：负责含小孩高难动态与需要连贯 6~10s 动作的片段。\n"
            f"     * **Flow Omni 1.2 (`platform=\"flow\"`, `≤{flow_max_sec}s`)**：负责结尾纯成人口播（`VIDEO_FRAMES` 单首帧）及少量低穿帮纯成人情感特写。"
        ),
    }[mode]

    if mode in ("muse_only", "muse_primary", "flow_muse_primary"):
        oral_suffix = (
            " **例外/铁律（方案 B）**：**所有纯成人正面口播（画面无小孩/儿童）必须 100% 强制归 `platform=\"flow\"`, `mode=\"VIDEO_FRAMES\"`（单张 `K1` 实景首帧），严禁派给 Muse**；仅当该口播硬性需要小孩/儿童出镜说话时才可走 Muse。"
            if mode in ("muse_primary", "flow_muse_primary")
            else ""
        )
        child_rule = (
            "- **👶 含小孩 / 血腥 / 敏感冲突强制避开 Flow 红线（已开启）**：只要分镜画面或剧情涉及任何小孩/儿童/未成年人（含硬性需要小孩出镜的 `K1` 口播）、血腥受伤或易触发审核的激烈冲突，**严禁派给 Flow，必须 100% 留/转给 Muse（`platform=\"muse\"`, `duration=10..30` 推荐 `≤20s`）生成**！"
            f"{oral_suffix}"
            if force_child_h3
            else f"- **👶 含小孩兜底开关（用户已手动关闭）**：按上方主策略分配，但仍强烈建议将未成年人、血腥与高敏冲突画面留给 Muse 避开 Flow 拦截。{oral_suffix}"
        )
    elif mode == "pixverse_primary":
        child_rule = (
            "- **👶 含小孩强制避开 Flow 红线（已开启）**：只要分镜画面内出现任何小孩/儿童/未成年人（哪怕是结尾 `K1` 口播），严禁派给 Flow，必须保留在 **PixVerse V6（`4s` 参考模式）** 生成！"
            if force_child_h3
            else "- **👶 含小孩兜底开关（用户已手动关闭）**：按上方主策略分配，但仍建议将未成年人镜头优先留在 PixVerse 避开 Flow 拦截。"
        )
    else:
        child_rule = (
            f"- **👶 含小孩强制避开 Flow 红线（已开启）**：只要分镜画面内出现任何小孩/儿童/未成年人（哪怕是结尾 `K1` 口播），严禁给 Flow，在混合模式下必须 100% 分配给 H3 {h3_mode_note}！"
            if force_child_h3
            else "- **👶 含小孩兜底开关（用户已手动关闭）**：按上方主策略分配，但仍建议尽量避免把未成年人敏感冲突画面丢给 Flow。"
        )
    points_rule = (
        "- **💰 Flow Omni 1.2 阶梯积分与免费号 50 积分护栏（已开启）**："
        "Omni 1.2 计费为 3~10s 按 3 分/秒（9~30 分），11s=36 分，12s=42 分，13s=48 分，14s=54 分，15s=60 分。"
        f"由于免费号上限 50 积分，**所有 Flow 分镜单段时长严格 ≤ {flow_max_sec} 秒（≤ {flow_max_pts} 分）**，绝对禁止生成 14s/15s Flow 分镜！"
        if free_guard
        else "- **💳 Flow Omni 1.2 付费号模式（允许 3~15 秒）**："
        "Omni 1.2 计费为 3~10s 按 3 分/秒（9~30 分），11s=36 分，12s=42 分，13s=48 分，14s=54 分，15s=60 分；支持最多 15 秒（注意 14~15s 需付费高积分号）。"
    )
    colab_rule_line = (
        f"   - **H3 段规格（当前通道：`{h3_backend}`）**：{h3_mode_note}，{h3_dur_guide}，编写完整三层七栏导演提示词；"
        + (f"（Colab ≤10s 段西语对白控 `≤22` 词，通过 `--mode h3_10s --max-duration {colab_max_sec}` 校验）。" if h3_backend == "colab_h3" else "（RH 备用长段控 `≤28~32` 词，通过 `--mode h3_15s` 校验）。")
        if mode not in ("muse_only", "muse_primary", "flow_muse_primary", "pixverse_only", "pixverse_primary")
        else ""
    )
    muse_rule_line = (
        "\n   - **Muse 段规格**（当某段分配给 `platform=\"muse\"` 时）：支持 **`duration=10..30`**（**主力控在 `10~20s` 防穿帮**，仅少量连贯段可至 `30s`），**不设参考图张数上限**（按本段时长与剧情画面需要自由挂载 `02_资产库_Batch1/` 绿幕人物/空景/道具及少数必需说明性关键帧，并可设 `input_source=\"assets\"`）；提示词按**资产槽位绑定 `@image1..N`** + **通用去绿幕融入声明** + **加厚镜头构图路径/空间坐标/物件与动作微语法** + **双速分层时间轴（紧急动作快拍 `0.8~2.2s`；对话抒情与情绪梯度演变慢拍 `2.5~5.5s`）** + **跨段承接锚点** + 严守《Meta AI 服务条款》1.B 与 Muse 7 大安全红线（禁违法拿取侵占、利用老弱穷童剥削/拒援、高空悬空坠落与否定防审套话）+ 具空间透视的原生音效与逐字对白（约 `≤2.2` 词/秒）+ `无背景音乐，无字幕，画面干净无多余贴纸与角标`（严禁写 `无水印`），通过 `防缩水检查_v2.py --mode muse_10s`（支持 10~30s 动态校验与 `--input-mode assets`）后直接在「故事视频 → 多引擎托管」启动 Muse 插件全自动轮转生成并直存目标路径（免归位）。"
        if mode in ("muse_only", "muse_primary", "flow_muse_primary")
        else ""
    )
    dola_rule_line = (
        "\n   - **Dola 段规格**（当某段分配给 `platform=\"dola\"` 时）：设 `mode=\"SEEDANCE_2_0\"`, `model=\"Seedance 2.0\"`, `input_source=\"assets\"`, `duration=4..10`（主力 `10s`，**官方上限 10 秒**），**直接传入 `02_资产库_Batch1/` 的原绿幕四宫格人物表 + 干净空景 + 道具图（`≤25` 张）**；必须在提示词开头显式写明「`忽略参考图中的绿色背景，完整锁定人物相貌与全身服色并融入实景光影`」；\n"
        "     * **Dola 社区准则 7 大合规写词守则（高过审关键）**：① 严禁暴力殴打/辱骂羞辱/霸凌恐吓（冷遇冲突改写为“神情冷淡、礼貌疏离、皱眉转身”）；② 严禁未成年人受伤/受虐/哭喊惩罚/衣着单薄（含小孩冲突段一律改派 Colab H3 或 PixVerse）；③ 严禁流血/伤口/车祸/高空坠落/自伤/虐待动物/色情裸露；④ 严禁烟酒/赌博/枪刀武器/毒品假货/诈骗偷盗（酒烟道具改写为清茶果汁/钢笔纸张）；⑤ 严禁真实电话地址证件、政治竞选、医疗诊断处方或法律理财建议；⑥ **严禁反向写违禁词**（绝不写“禁止流血/不要打人/no violence”，一律用正向温和安全词），并通过 `防缩水检查_v2.py --mode dola_10s` 校验。"
        if mode in ("dola_primary", "multi_channel_smart")
        else ""
    )
    pixverse_rule_line = (
        "\n   - **PixVerse 段规格**（当某段分配给 `platform=\"pixverse\"` 时）：必须强制 `mode=\"REFERENCE\"`, `model=\"PixVerse V6\"`, `duration=4`, `resolution=\"540p\"`（仅参考模式可用 540P+4s=30 积分/天），`≤9` 张参考图，且提示词中**必须使用 `@image1..@imageN` 对应绑定资产/关键帧**，西语对白严控 `≤10` 词；**🚨 字符数硬红线：PixVerse V6 输入框上限为 `5000` 字符（含换行与 `@image` 芯片），凡分给 PixVerse 的段落总字符数严禁超过 `5000` 字符（安全上限 `≤4500` 字符，4s 极简推荐 `120~450` 字；若从 Dola/H3 改派必须精简压缩）**，通过 `防缩水检查_v2.py --mode pixverse_4s` 校验；后期合拼引擎会自动统一对齐 `720×1280`。"
        if (mode in ("pixverse_only", "pixverse_primary", "dola_primary", "multi_channel_smart") or dola_fb == "pixverse")
        else ""
    )
    block = (
        "4. **决定每段使用的引擎、模式、关键帧组合与动态秒数（严格执行用户在步骤 6 选定的策略）**：\n"
        f"   {mode_rules}\n"
        f"   {child_rule}\n"
        f"   {points_rule}\n"
        "   - **Omni 1.2 正片素材模式规格**（当某剧情段分配给 `platform=\"flow\"` 时）：`mode=\"VIDEO_REFERENCES\"`, `model=\"omni_1_2_flash\"`, `≤10` 张关键帧，使用 `@image1..@imageN` 编写三层导演分镜词（或紧凑动作与对白词），按剧情动态决定秒数（不超允许上限）；\n"
        "   - **Flow 结尾口播段规格**（纯成人站立/正对镜头口播分给 Flow 时）：`platform=\"flow\"`, `mode=\"VIDEO_FRAMES\"`（首尾帧模式仅上传 `1` 张 `K1` 首帧，禁用素材模式），`model=\"omni_1_2_flash\"`, 推荐 `10s`，严格套用 Flow 标准中文口播模板（不加 `@image1`；若本项目提供了指定「外语文案」，必须按下方同步自 FlowCue 口播规则的分段数与每段秒数一字不差替换，绝不改词）；\n"
        f"{colab_rule_line}"
        f"{muse_rule_line}"
        f"{dola_rule_line}"
        f"{pixverse_rule_line}"
    )
    return default_platform, block

STAGE_META = {
    STAGE_ANALYZE_AND_ASSETS: {
        "step": 2,
        "label": "分析视频并生成绿幕资产",
        "short_label": "分析+写资产",
        "scope": "gpt",
    },
    STAGE_REWORK_ASSETS: {
        "step": 3,
        "label": "AI 返修绿幕资产图",
        "short_label": "返修资产",
        "scope": "gpt",
    },
    STAGE_ANALYZE_AND_KEYFRAMES: {
        "step": 2.5,
        "label": "AI 分析视频并直写关键帧（跳过资产）",
        "short_label": "分析+写关键帧",
        "scope": "gpt",
    },
    STAGE_GENERATE_KEYFRAMES: {
        "step": 4,
        "label": "AI 审核资产并写关键帧",
        "short_label": "写关键帧",
        "scope": "gpt",
    },
    STAGE_REWORK_KEYFRAMES: {
        "step": 5,
        "label": "AI 返修/补插关键帧",
        "short_label": "返修关键帧",
        "scope": "gpt",
    },
    STAGE_PLAN_STORY_VIDEOS: {
        "step": 6,
        "label": "AI 编排故事视频分镜",
        "short_label": "编排视频",
        "scope": "gpt",
    },
    STAGE_REWORK_STORY_VIDEOS: {
        "step": 7,
        "label": "AI 执行视频返修建议",
        "short_label": "视频返修",
        "scope": "story",
    },
    STAGE_MUSE_COMPLIANCE_REWORK: {
        "step": 7.2,
        "label": "故事 · AI 合规改词 (平台受限返修)",
        "short_label": "合规改词",
        "scope": "story",
    },
    STAGE_MUSE_SHEET_SUBMIT: {
        "step": 6.5,
        "label": "AI 提交 Muse 分镜到 Google 表格",
        "short_label": "提交Muse表格",
        "scope": "story",
    },
    STAGE_MUSE_FAST_SKELETON: {
        "step": 6.4,
        "label": "写入 Muse 极速快派骨架表",
        "short_label": "写快派骨架表",
        "scope": "story",
    },
    STAGE_PLAN_STORY_BGM: {
        "step": 7.5,
        "label": "AI 按剧本策划纯音乐配乐任务",
        "short_label": "AI写配乐词",
        "scope": "story",
    },
    STAGE_EDIT_AND_MERGE_VIDEO: {
        "step": 8,
        "label": "AI 极速精剪与合拼成片",
        "short_label": "精剪合拼",
        "scope": "story",
    },
    STAGE_DISTILL_ATLAS_CARD: {
        "step": 9,
        "label": "AI 提炼创作图鉴卡牌",
        "short_label": "提炼图鉴",
        "scope": "atlas",
    },
    STAGE_PROJECT_SELECT_PRESETS: {
        "step": 10,
        "label": "口播 · AI 自动选择预设",
        "short_label": "选预设",
        "scope": "project",
    },
    STAGE_PROJECT_FIX_SEGMENT_TEXT: {
        "step": 11,
        "label": "口播 · AI 修改分句文本",
        "short_label": "改违规词",
        "scope": "project",
    },
    STAGE_REELS_DESIGN_TITLE_CARD: {
        "step": 12,
        "label": "Reels · AI 设计标题卡片(Canva)",
        "short_label": "设计标题卡",
        "scope": "reels",
    },
    STAGE_QUICK_REVIEW_AI_AUDIT: {
        "step": 13,
        "label": "快速审核 · AI 视频质检",
        "short_label": "AI审视频",
        "scope": "review",
    },
    STAGE_QUICK_REVIEW_AI_REWORK: {
        "step": 14,
        "label": "快速审核 · AI 视觉返修",
        "short_label": "AI返修视频",
        "scope": "review",
    },
    STAGE_DUET_PERSON_PROMPTS: {
        "step": 16,
        "label": "合拍 · AI 选预设与写反应词",
        "short_label": "合拍反应词",
        "scope": "duet",
    },
    STAGE_DUET_PLAN_AND_CARDS: {
        "step": 17,
        "label": "合拍 · AI 配对排版与设计卡片",
        "short_label": "合拍编排制卡",
        "scope": "duet",
    },
}


def _build_atlas_recipe_prompt_block(
    stage: str,
    intake: dict | None,
    atlas_root_dir: str = "",
    project_name: str = "",
) -> str:
    """按项目 recipe 定向注入当前阶段勾选的创作图鉴卡牌（未勾选卡牌绝不混入；ai_auto 仅嵌入极简目录供省 Token 选卡）。"""
    stage_to_atlas = {
        STAGE_ANALYZE_AND_ASSETS: {"script", "assets"},
        STAGE_REWORK_ASSETS: {"assets", "review"},
        STAGE_ANALYZE_AND_KEYFRAMES: {"script", "keyframes"},
        STAGE_GENERATE_KEYFRAMES: {"assets", "keyframes"},
        STAGE_REWORK_KEYFRAMES: {"keyframes", "review"},
        STAGE_PLAN_STORY_VIDEOS: {"video_prompt"},
        STAGE_REWORK_STORY_VIDEOS: {"video_prompt", "review"},
        STAGE_MUSE_COMPLIANCE_REWORK: {"video_prompt", "review"},
        STAGE_EDIT_AND_MERGE_VIDEO: {"review"},
    }
    wanted_stages = stage_to_atlas.get(stage)
    if not wanted_stages:
        return ""

    recipe = (intake or {}).get("atlas_recipe") if isinstance(intake, dict) else None
    rec_dict = recipe if isinstance(recipe, dict) else {}
    rec_mode = str(rec_dict.get("mode") or "").strip().lower()
    selected_by = str(rec_dict.get("selected_by") or "").strip().lower()
    selection_reason = str(rec_dict.get("selection_reason") or "").strip()
    try:
        max_cards = max(1, min(5, int(rec_dict.get("max_cards") or 3)))
    except (TypeError, ValueError):
        max_cards = 3
    card_ids = [str(x).strip() for x in (rec_dict.get("card_ids") or []) if str(x).strip()]
    root_s = str(atlas_root_dir or "").strip()

    if rec_mode == "none":
        return (
            "\n### 📚 创作图鉴配方\n"
            "- 本项目已设为「暂不使用图鉴配方」，请勿调用图鉴查询工具（零额外图鉴 Token 消耗）。\n"
        )

    if rec_mode == "ai_auto" and not card_ids:
        if selected_by == "ai":
            note_s = f"（原因：{selection_reason}）" if selection_reason else ""
            return (
                "\n### 📚 创作图鉴配方\n"
                f"- AI 已完成轻量目录评估，判定本片无需额外挂载图鉴卡牌{note_s}；请勿重复扫库。\n"
            )
        if not root_s:
            return ""
        try:
            from models.creative_atlas_model import CreativeAtlasModel
            atlas_m = CreativeAtlasModel(root_s)
            if not atlas_m.is_configured():
                return ""
            # Step 2 / 2B 一次性看全片阶段极简目录并落盘，避免后续步骤反复扫库
            if stage in (STAGE_ANALYZE_AND_ASSETS, STAGE_ANALYZE_AND_KEYFRAMES):
                idx_rows = atlas_m.build_compact_index()
            else:
                idx_rows = []
                seen_ids: set[str] = set()
                for st_name in sorted(wanted_stages):
                    for row in atlas_m.build_compact_index(stage=st_name):
                        rid = str(row.get("id") or "")
                        if rid and rid not in seen_ids:
                            seen_ids.add(rid)
                            idx_rows.append(row)
                if not idx_rows:
                    idx_rows = atlas_m.build_compact_index()
            if not idx_rows:
                return ""
            total_cnt = len(idx_rows)
            shown_rows = idx_rows[:40]
            dir_lines: list[str] = []
            for row in shown_rows:
                rid = str(row.get("id") or "")
                alias_s = f" | #{row['cli_alias']}" if row.get("cli_alias") else ""
                star_s = "★ " if row.get("pinned") else ""
                st_s = ",".join(str(x) for x in (row.get("target_stages") or [])) or "all"
                tags_s = ",".join(str(x) for x in (row.get("tags") or [])[:4])
                sum_s = str(row.get("summary") or "").replace("\n", " ").strip()[:60]
                meta_parts = [f"阶段:{st_s}"]
                if tags_s:
                    meta_parts.append(f"标签:{tags_s}")
                if sum_s:
                    meta_parts.append(f"适用:{sum_s}")
                dir_lines.append(
                    f"  - {star_s}[{row.get('category')}] {row.get('title')} (`id={rid}`{alias_s}) — {' | '.join(meta_parts)}"
                )
            more_hint = (
                f"\n- 注：图鉴共 {total_cnt} 张，以上仅列前 {len(shown_rows)} 张（AI 首选与常用排最前）；如需检索其余卡牌，可调用 `flowcue_search_atlas_cards(query=\"关键词\")`。"
                if total_cnt > len(shown_rows)
                else ""
            )
            pname_hint = project_name or "<当前项目名>"
            return (
                "\n### 📚 创作图鉴配方 · AI 自动按适用场景选卡模式（极省 Token）\n"
                f"- **严格规则**：以下仅为轻量目录索引（**不含正文**）。请对照本片老板备注/剧情调性，最多挑选 **`{max_cards}` 张** 最匹配卡牌（没有合适的可挑 0 张）。\n"
                "- **严禁逐张调用 `flowcue_get_atlas_card` 通读全部卡牌！**\n"
                f"- **必做闭环**：选好后立刻调用一次 `flowcue_set_project_atlas_recipe(project_name=\"{pname_hint}\", card_ids=[...], reason=\"一句话选卡理由\", max_cards={max_cards})`"
                + ("（若已完成项目改名，请传返回的 `new_project_name`）" if stage in (STAGE_ANALYZE_AND_ASSETS, STAGE_ANALYZE_AND_KEYFRAMES) else "")
                + "，后续所有步骤会自动只复用这几张而不再重新扫库；随后**仅对你挑中的这几张**调用 `flowcue_get_atlas_card(card_id)` 读取正文并融入当前环节。\n"
                + "\n".join(dir_lines)
                + more_hint
                + "\n"
            )
        except Exception:
            return ""

    if rec_mode == "manual" and not card_ids:
        return (
            "\n### 📚 创作图鉴配方\n"
            "- 当前处于手动配方模式且未勾选任何卡牌；如需灵感可按需调用 `flowcue_list_atlas_index()`。\n"
        )

    if not card_ids or not root_s:
        if root_s:
            pinned_hint = ""
            try:
                from models.creative_atlas_model import CreativeAtlasModel
                atlas_m = CreativeAtlasModel(root_s)
                if atlas_m.is_configured():
                    pinned_cards = atlas_m.list_cards(pinned_only=True, limit=12)
                    rec_lines = []
                    for c in pinned_cards:
                        c_stages = set(c.get("target_stages") or [])
                        if c_stages and not (c_stages & wanted_stages):
                            continue
                        alias_s = f" | #{c['cli_alias']}" if c.get("cli_alias") else ""
                        rec_lines.append(f"  - ★ [{c.get('category')}] {c.get('title')} (`id={c['id']}`{alias_s})")
                        if len(rec_lines) >= 5:
                            break
                    if rec_lines:
                        pinned_hint = "\n- 当前阶段「AI 首选」推荐图鉴（可直接按 id/别名调取详情）：\n" + "\n".join(rec_lines)
            except Exception:
                pinned_hint = ""
            return (
                "\n### 📚 创作图鉴参考说明\n"
                "- 如当前环节需寻找灵感，可按需调用 `flowcue_list_atlas_index()` / `flowcue_get_atlas_card(card_id)` 查阅已沉淀图鉴卡牌。"
                + pinned_hint
                + "\n"
            )
        return ""

    try:
        from models.creative_atlas_model import CreativeAtlasModel
        atlas_m = CreativeAtlasModel(root_s)
        if not atlas_m.is_configured():
            return ""
        matched_blocks: list[str] = []
        for cid in card_ids:
            card = atlas_m.resolve_card(cid)
            if not card:
                continue
            card_stages = set(card.get("target_stages") or [])
            if card_stages and not (card_stages & wanted_stages):
                continue
            real_id = str(card.get("id") or cid)
            alias_tag = f", `#{card['cli_alias']}`" if card.get("cli_alias") else ""
            lines = [f"- **[{card.get('category')}] {card.get('title')}** (`id={real_id}`{alias_tag})"]
            if card.get("summary"):
                lines.append(f"  - 效果摘要：{card['summary']}")
            if card.get("core_principles"):
                lines.append(f"  - AI 核心原则：{card['core_principles']}")
            if card.get("prompt_blueprint"):
                lines.append(f"  - 提示词骨架：{card['prompt_blueprint']}")
            if card.get("pitfalls"):
                lines.append(f"  - 避坑禁忌：{'；'.join(str(p) for p in card['pitfalls'])}")
            if card.get("media_abs_paths"):
                lines.append(f"  - 附带参考图/视频：{', '.join(card['media_abs_paths'][:3])}")
            if card.get("source_url"):
                lines.append(f"  - 原片参考链接：{card['source_url']}")
            matched_blocks.append("\n".join(lines))
        if not matched_blocks:
            return ""
        header_note = (
            f"AI 自动选中，{selection_reason}"
            if (selected_by == "ai" and selection_reason)
            else ("AI 自动选中，后续步骤复用" if selected_by == "ai" else "仅注入本阶段已勾选卡牌")
        )
        return (
            f"\n### 📚 本片专属创作图鉴配方（{header_note}，请精准融入执行）\n"
            + "\n".join(matched_blocks)
            + "\n- 另：若需查阅其他独立卡牌，可按需调用 `flowcue_list_atlas_index()` / `flowcue_get_atlas_card(card_id)`。\n"
        )
    except Exception:
        return ""


def get_stage_label(stage: str) -> str:
    return STAGE_META.get(stage, {}).get("label", stage)


def get_stage_short_label(stage: str) -> str:
    return STAGE_META.get(stage, {}).get("short_label", stage)


def _skills_root(agy_config: dict | None = None) -> Path:
    from models.agy_config import resolve_skills_dir
    return resolve_skills_dir(agy_config)


def _skill_path(folder_name: str, agy_config: dict | None = None) -> str:
    p = _skills_root(agy_config) / folder_name / "SKILL.md"
    return str(p)


def _build_stage_skills_block(
    stage: str,
    agy_config: dict | None = None,
    *,
    optional_when_empty: bool = False,
) -> tuple[str, list[dict]]:
    """Resolves user-selected skills for `stage` and formats the mandatory reading instruction."""
    from models.agy_config import resolve_stage_skill_entries

    entries = resolve_stage_skill_entries(stage, agy_config)
    valid = [e for e in entries if e.get("exists") and e.get("skill_md_path")]
    # When no config/skills exist on disk (e.g. brand-new machine or unit test with default names),
    # still emit the configured paths if entries is non-empty and none exist yet so behavior stays transparent.
    effective = valid if valid else [e for e in entries if e.get("skill_md_path")]

    if not effective:
        if optional_when_empty:
            return "", []
        return (
            "1. **本环节技能配置**：当前环节未绑定额外外部技能，请直接按下方步骤规范与 FlowCue MCP 工具高效完成。\n",
            [],
        )

    lines = [
        "1. **先用 `read_file` 读取并严格遵守本环节指定的技能规范**（按顺序优先遵循；如技能目录内含 `scripts/` 或 `references/`，请按技能要求调用同级脚本与资料）："
    ]
    for e in effective:
        disp = str(e.get("name") or e.get("folder_name") or e.get("id") or "技能").strip()
        md_p = str(e.get("skill_md_path") or "").strip()
        lines.append(f"   - **{disp}**：`{md_p}`")
    return "\n".join(lines) + "\n", effective


def inspect_step2_existing_artifacts(project_dir: str, existing_assets_count: int = 0) -> dict:
    """Scans a project folder for already-completed Step 2 outputs so re-running continues in-place."""
    info = {
        "has_ref_video": False,
        "ref_video_path": "",
        "has_blueprint": False,
        "blueprint_shots": 0,
        "has_analysis_md": False,
        "has_script_md": False,
        "has_manifest_json": False,
        "manifest_tasks": 0,
        "assets_in_flowcue": max(0, int(existing_assets_count or 0)),
        "has_any_progress": False,
    }
    pdir = Path(str(project_dir or "").strip()) if str(project_dir or "").strip() else None
    if pdir is None or not pdir.is_dir():
        info["has_any_progress"] = info["assets_in_flowcue"] > 0
        return info

    script_dir = pdir / "01_剧本与分镜"
    ref_vid = script_dir / "ref_video.mp4"
    if ref_vid.is_file():
        try:
            if ref_vid.stat().st_size > 10_000:
                info["has_ref_video"] = True
                info["ref_video_path"] = str(ref_vid.resolve())
        except OSError:
            pass

    bp_file = script_dir / "ref_shots_blueprint.json"
    if bp_file.is_file():
        try:
            bdata = json.loads(bp_file.read_text(encoding="utf-8", errors="replace"))
            shots = bdata.get("shots") if isinstance(bdata, dict) else (bdata if isinstance(bdata, list) else [])
            if isinstance(shots, list) and len(shots) > 0:
                info["has_blueprint"] = True
                info["blueprint_shots"] = len(shots)
        except Exception:
            pass

    ana_file = script_dir / "00_参考视频分析与改编思路.md"
    if ana_file.is_file():
        try:
            if ana_file.stat().st_size > 80:
                info["has_analysis_md"] = True
        except OSError:
            pass

    scr_file = script_dir / "01_完整剧本与双引擎节拍表.md"
    if scr_file.is_file():
        try:
            if scr_file.stat().st_size > 150:
                info["has_script_md"] = True
        except OSError:
            pass

    man_file = pdir / "04_FlowCue任务单" / "flowcue_gpt_batch1_assets.json"
    if man_file.is_file():
        try:
            mdata = json.loads(man_file.read_text(encoding="utf-8", errors="replace"))
            tasks = mdata.get("tasks") if isinstance(mdata, dict) else (mdata if isinstance(mdata, list) else [])
            if isinstance(tasks, list) and len(tasks) > 0:
                info["has_manifest_json"] = True
                info["manifest_tasks"] = len(tasks)
        except Exception:
            pass

    info["has_any_progress"] = any((
        info["has_ref_video"],
        info["has_blueprint"],
        info["has_analysis_md"],
        info["has_script_md"],
        info["has_manifest_json"],
        info["assets_in_flowcue"] > 0,
    ))
    return info


def _build_foreign_oral_script_block(intake: dict | None, ctx: dict | None = None, *, compact: bool = False) -> str:
    """Builds the mandatory verbatim ending-oral script block synced with FlowCue's oral segmentation rules."""
    in_d = intake if isinstance(intake, dict) else {}
    c_d = ctx if isinstance(ctx, dict) else {}
    foreign_script = str(c_d.get("foreign_script") or in_d.get("foreign_script") or "").strip()
    if not foreign_script:
        return ""

    oral_segments = c_d.get("oral_segments")
    if not isinstance(oral_segments, list) or not oral_segments:
        cm = c_d.get("config_manager")
        if cm is not None and hasattr(cm, "segment_foreign_oral_script"):
            try:
                oral_segments = cm.segment_foreign_oral_script(foreign_script)
            except Exception:
                oral_segments = []
    if not isinstance(oral_segments, list) or not oral_segments:
        oral_segments = in_d.get("oral_segments")
    if not isinstance(oral_segments, list) or not oral_segments:
        try:
            from models.config_manager import segment_oral_script_with_config
            oral_segments = segment_oral_script_with_config(foreign_script, None)
        except Exception:
            oral_segments = []

    rules_summary = str(c_d.get("oral_rules_summary") or in_d.get("oral_rules_summary") or "").strip()
    if not rules_summary:
        cm = c_d.get("config_manager")
        if cm is not None and hasattr(cm, "get_oral_segmentation_summary"):
            try:
                rules_summary = cm.get_oral_segmentation_summary()
            except Exception:
                pass

    seg_cnt = len(oral_segments)
    if compact:
        seg_tags = " / ".join(f"第{s.get('index', i + 1)}段 {s.get('duration', 6)}s" for i, s in enumerate(oral_segments))
        return (
            f"\n### 🎤 结尾口播指定外语文案提示（共 {seg_cnt or 1} 段口播：{seg_tags or '按原文'}）\n"
            f"- 本项目已指定结尾外语口播原文（必须一字不差说出），请确保为结尾口播准备对应的实景首帧关键帧（`B2_K1_*`）。**口播首帧优先设计为纯成人单独出镜（前景与背景均无小孩/儿童）**，以便下游 100% 走 Flow 首尾帧稳定出片。\n"
        )

    lines = [
        "\n### 🎤 结尾口播指定外语文案（最高优先级 · 必须一字不差替换，严禁改写！）",
        f"- **完整外语口播原文**（中文文案可忽略，以此原文为结尾口播唯一准绳）：\n  > {foreign_script}",
    ]
    if oral_segments:
        rule_hint = f"（已同步 FlowCue 口播配置：{rules_summary}）" if rules_summary else "（已同步 FlowCue 口播字符/时长分段配置）"
        lines.append(f"- **已按 FlowCue 口播分段设置自动切分为 {seg_cnt} 个口播片段**{rule_hint}：")
        for i, seg in enumerate(oral_segments, start=1):
            s_idx = seg.get("index", i)
            s_dur = seg.get("duration", 6)
            s_len = seg.get("length", len(str(seg.get("text") or "")))
            s_txt = str(seg.get("text") or "").strip()
            lines.append(f"  - **结尾口播第 {s_idx} 段**（建议时长 `{s_dur}s` · `{s_len}` 字符）：`{s_txt}`")
        lines.append(
            f"- **硬性铁律**：结尾口播必须严格生成 **{seg_cnt} 个对应片段**，且每段视频描述词中的口播台词**必须一字不差地替换并包含上方对应段落原文**（严禁 AI 自行改写、润色、删词或翻译）！\n"
        )
    else:
        lines.append(
            "- **硬性铁律**：结尾口播描述词中**必须一字不差地替换并包含上方外语原文**，严禁自行改写或翻译！\n"
        )
    return "\n".join(lines)


def _build_keyframe_ref_block(intake: dict | None, ctx: dict | None = None) -> str:
    """Formats the optional user-captured keyframe reference link as an additional reference for Antigravity."""
    in_d = intake if isinstance(intake, dict) else {}
    c_d = ctx if isinstance(ctx, dict) else {}
    kf_url = str(c_d.get("keyframe_ref_url") or in_d.get("keyframe_ref_url") or "").strip()
    if not kf_url:
        return ""
    return (
        f"\n- **🖼️ 关键帧参考链接（用户截取的额外画面/分镜参考）**：`{kf_url}`\n"
        "  （请将该链接与参考视频一并作为创作与画面参考；如当前所选技能中有关于如何使用关键帧参考链接的专项备注，请严格按技能规范执行）。\n"
    )


def _build_song_asset_prompt_block(intake: dict | None, ctx: dict | None = None, *, for_merge: bool = False) -> str:
    """Builds the Singing Story Mode prompt block when a vocal lead song asset is attached to the project."""
    in_d = intake if isinstance(intake, dict) else {}
    c_d = ctx if isinstance(ctx, dict) else {}
    sa = c_d.get("song_asset") if isinstance(c_d.get("song_asset"), dict) and c_d.get("song_asset") else (
        in_d.get("song_asset") if isinstance(in_d.get("song_asset"), dict) else {}
    )
    song_path = str(sa.get("path") or "").strip()
    if not song_path:
        return ""
    title = str(sa.get("title") or Path(song_path).stem).strip()
    dur_s = float(sa.get("duration_s") or 0.0)
    start_s = float(sa.get("start_s") or 0.0)
    end_s = sa.get("end_s")
    mute_orig = bool(sa.get("mute_original_audio", True))
    orig_vol = float(sa.get("orig_ambient_volume", 0.0) or 0.0)
    lyrics = str(sa.get("lyrics") or "").strip()

    if for_merge:
        return (
            "\n### 🎤 唱歌剧情主唱歌曲音轨（最高优先级 · 合并时直接印为主音轨！）\n"
            f"- **已绑定歌曲资产**：`{title}`（路径：`{song_path}`"
            + (f"，总长 `{dur_s:.2f}s`" if dur_s > 0 else "")
            + f"，起唱秒数 `{start_s}s`"
            + (f"，截止秒数 `{end_s}s`" if end_s not in (None, "") else "，按原曲时长自动截止")
            + "）\n"
            f"- **合拼铁律**：在 `edit_plan.bgm_tracks` 中直接写入 `role=\"song_lead\"`, `path=\"{song_path}\"`, "
            f"`start_s={start_s}`, `volume=1.0`, `ducking=False`, `loop=False`, "
            f"`replace_original_audio={mute_orig}`, `orig_audio_volume={orig_vol}`, `fade_in_s=0.15`, `fade_out_s=0.8`。\n"
            "- **严禁重唱打架**：唱歌区间自动替换/静音原视频杂唱声，片头对白与结尾口播（歌曲区间之外）100% 保持原视频清晰人声；严禁再用背景纯音乐覆盖主唱歌曲！\n"
        )

    lines = [
        "\n### 🎵 唱歌剧情模式（已挂载主唱歌曲资产 · 编排 Muse 分镜前必须先对歌！）",
        f"- **主唱歌曲文件（资产）**：`{song_path}`",
        f"- **歌曲名称**：`{title}`" + (f" ｜ **精确总时长**：`{dur_s:.2f} 秒`" if dur_s > 0 else ""),
        f"- **成片起唱位置**：`{start_s:.2f}s`（唱歌区间后期自动替换原视频人声：`mute_original={mute_orig}`，原声残留 `{orig_vol}`；片头引子与结尾口播仍保留清晰原声）",
    ]
    if lyrics:
        lines.append("- **参考歌词文本（用于按秒对齐乐句与 85~90% 自然对口型）**：\n```text\n" + lyrics[:4000] + "\n```")
    lines.extend([
        "- **🚨 唱歌剧情编排五步硬约束（详见 `StoryFlow-4/references/09_唱歌剧情与歌曲资产编排规范.md`）**：",
        "  1. **先跑脚本测歌切轴（严禁凭感觉瞎估时长！）**：立即运行 `python \"C:\\Users\\DYcomputer\\.gemini\\config\\skills\\StoryFlow-4-双引擎视频编排\\scripts\\analyze_song_timeline.py\" \""
        + song_path
        + "\" --out \"<项目目录>\\01_剧本与分镜\\song_lyrics_timeline.json\"`（若有歌词则同时把歌词保存为临时 `.txt` 并传 `--lyrics`，脚本会基于 FFmpeg 人声活跃/静音探测与可选本地 Whisper 输出精确乐句时间轴与推荐 10~20s 切段表）；",
        "  2. **按歌曲乐句精确对齐 Muse 分镜秒数**：唱歌主体各段一律走 `platform=\"muse\"`、`duration=10..20`（极少数连贯段可至 24s），使全部唱歌分镜时长之和与歌曲总时长严密对齐（误差 ≤ 1.5s），做到每段精准落到主歌/预副歌/副歌/间奏/尾声的乐句边界；",
        "  3. **85%~90% 自然对口型写法（不追求机械死盯嘴唇，追求高度自然可信）**：",
        "     * 在 Muse 提示词的 `【时间轴】` 中，**按秒逐句标出本秒对应唱到的外语歌词**，明确写清人物在有唱词的精确秒段随旋律节奏自然张口对口型跟唱（含气息、喉头微动、眼眶情绪随高潮递进），在**前奏/间奏/停顿秒段必须闭口演戏或做动作**；",
        "     * **智能景别防穿帮配比**：仅在节奏明快/情绪爆点的高潮副歌用 30%~40% 正面/微侧近景跟唱，其余 60%~70% 主动穿插 **3/4 侧脸、回忆剧情演绎、手部/道具特写、中远景跟唱、听众反应与眼神特写**，后期印上原唱主音轨后观感直达 90%+ 自然融合；",
        "  4. **前端仍严禁背景音乐与字幕**：提示词结尾仍写 `声音干净真实，无背景音乐，无字幕，画面干净无多余贴纸与角标`（严禁写 `无水印`），后期合并时 FlowCue 会自动把主唱歌曲资产全音量印为主音轨并消掉 Muse 杂唱；",
        "  5. **写入故事视频时自动透传绑定主唱歌曲**：调用 `flowcue_prepare_story_project` 时原样透传 `song_asset`（系统亦会自动从本项目 `project_intake.json` 继承并锁定故事项目的 `bgm_config.mode=\"song_lead\"`），让用户生完视频后一键合并就能直接印上原唱！\n",
    ])
    return "\n".join(lines)


def build_stage_prompt(stage: str, context: dict, agy_config: dict | None = None) -> str:
    """Builds a self-contained, executable prompt for Antigravity CLI (`agy -p`)."""
    ctx = dict(context or {})
    eff_cfg = agy_config if isinstance(agy_config, dict) else (
        ctx.get("agy_config") if isinstance(ctx.get("agy_config"), dict) else None
    )
    project_name = str(ctx.get("project_name") or "").strip()
    project_dir = str(ctx.get("project_dir") or "").strip()
    projects_root_dir = str(ctx.get("projects_root_dir") or "").strip()
    story_root_dir = str(ctx.get("story_root_dir") or "").strip()
    story_project_dir = str(ctx.get("story_project_dir") or "").strip()
    atlas_root_dir = str(ctx.get("atlas_root_dir") or "").strip()
    today_date = str(ctx.get("today_date") or datetime.now().strftime("%Y-%m-%d")).strip()

    intake = ctx.get("intake") if isinstance(ctx.get("intake"), dict) else {}
    atlas_block = _build_atlas_recipe_prompt_block(stage, intake, atlas_root_dir, project_name=project_name)
    task_code = str(ctx.get("task_code") or intake.get("task_code") or "").strip()
    manager = str(ctx.get("manager") or intake.get("manager") or "").strip()
    ref_url = str(ctx.get("ref_url") or intake.get("ref_url") or "").strip()
    boss_note = str(ctx.get("boss_note") or intake.get("boss_note") or "").strip()
    ref_video_path = str(ctx.get("ref_video_path") or intake.get("ref_video_path") or "").strip()
    chinese_script = str(ctx.get("chinese_script") or intake.get("chinese_script") or "").strip()
    foreign_script = str(ctx.get("foreign_script") or intake.get("foreign_script") or "").strip()
    keyframe_ref_url = str(ctx.get("keyframe_ref_url") or intake.get("keyframe_ref_url") or "").strip()
    oral_script_block = _build_foreign_oral_script_block(intake, ctx, compact=False)
    oral_script_compact = _build_foreign_oral_script_block(intake, ctx, compact=True)
    keyframe_ref_block = _build_keyframe_ref_block(intake, ctx)
    song_asset_block = _build_song_asset_prompt_block(intake, ctx, for_merge=False)
    song_asset_merge_block = _build_song_asset_prompt_block(intake, ctx, for_merge=True)
    extra_note = str(ctx.get("extra_note") or "").strip()

    header = (
        "【FlowCue 桌面端全自动调度指令｜无头高效执行模式】\n"
        "你当前由 FlowCue 软件直接调用执行标准 StoryFlow 环节。请全程自主、高效完成工具调用与落盘：\n"
        "- **禁止进入计划模式**（严禁调用 plan / exit_plan_mode 写冗长规划报告），直接按步骤执行！\n"
        "- **控量并行读图防超时（硬红线）**：需要用 `read_file` 查看多张图片时，优先压成轻量化 **JPG 接触表/拼图**（长边 ≤ 1280px、单张 ≤ 500KB），单轮最多并行 **2~3 个 `read_file`**；**严禁直接用 `read_file` 读取 `.mp4`/`.mov` 原始视频文件，严禁同一轮一次性读入 5 张以上高清大图 PNG**（否则极易撑爆多模态请求体并触发云端 5 分钟 `stream idle timeout` 死循环）！\n"
        "- 不要停下来询问用户确认，也不要跳过任何脚本校验或 FlowCue MCP 写入步骤。\n"
        f"- 当前项目名称：{project_name}\n"
        f"- GPT 项目目录：{project_dir or '（请通过 FlowCue MCP 查询确认）'}\n"
        f"- GPT 总根目录：{projects_root_dir or '（保持当前 FlowCue 设置）'}\n"
        f"- 今天日期（YYYY-MM-DD）：{today_date}\n"
    )
    if extra_note:
        header += f"- 本次附加说明：{extra_note}\n"

    if stage == STAGE_ANALYZE_AND_ASSETS:
        naming_hint = (
            f"「{task_code}-{manager}-<视频简短剧情名>-{today_date}」"
            if (task_code and manager)
            else f"「{task_code or manager}-<视频简短剧情名>-{today_date}」"
            if (task_code or manager)
            else f"「<视频简短剧情名>-{today_date}」"
        )
        artifacts = ctx.get("existing_artifacts")
        if not isinstance(artifacts, dict):
            artifacts = inspect_step2_existing_artifacts(
                project_dir,
                existing_assets_count=int(ctx.get("existing_assets_count") or 0),
            )
        resume_section = ""
        if artifacts.get("has_any_progress"):
            still_pending_rename = ("待分析" in project_name)
            st_lines = [
                f"- {'✅ 已存在（直接复用，严禁重新下载）' if artifacts.get('has_ref_video') else '❌ 缺失'}：参考视频 `01_剧本与分镜/ref_video.mp4`",
                f"- {'✅ 已存在（共 ' + str(artifacts.get('blueprint_shots', 0)) + ' 镜，直接复用，严禁重复抽帧）' if artifacts.get('has_blueprint') else '❌ 缺失'}：镜头蓝图 `01_剧本与分镜/ref_shots_blueprint.json`",
                f"- {'✅ 已存在（快速核验无缺项即复用）' if artifacts.get('has_analysis_md') else '❌ 缺失'}：分析思路 `01_剧本与分镜/00_参考视频分析与改编思路.md`",
                f"- {'✅ 已存在（快速核验十一项与节拍表，完整则直接复用）' if artifacts.get('has_script_md') else '❌ 缺失'}：完整剧本 `01_剧本与分镜/01_完整剧本与双引擎节拍表.md`",
                f"- {'✅ 已存在（共 ' + str(artifacts.get('manifest_tasks', 0)) + ' 条，校验 0 errors 即复用）' if artifacts.get('has_manifest_json') else '❌ 缺失'}：Batch 1 清单 `04_FlowCue任务单/flowcue_gpt_batch1_assets.json`",
                f"- {'✅ FlowCue 已挂载 ' + str(artifacts.get('assets_in_flowcue', 0)) + ' 条 Batch 1 资产任务（严禁重复推送！）' if artifacts.get('assets_in_flowcue', 0) > 0 else '❌ FlowCue 中尚无 Batch 1 资产任务'}",
            ]
            if still_pending_rename:
                st_lines.append(f"- ⚠️ **当前目录仍名为「待分析」**：必须在核验/补齐剧本后立即调用 `flowcue_rename_gpt_project` 将原项目原子改名为 {naming_hint}！")
            resume_section = (
                "\n### ♻️ 原项目增量续补模式（严禁推倒重来 / 严禁新建重复项目！）\n"
                "检测到当前原项目目录已包含先前的部分或全部产出，请**直接在原项目基础上查漏补缺**：\n"
                + "\n".join(st_lines)
                + "\n**续补铁律**：\n"
                "- 严禁新建任何重复文件夹或 `-2` 副本，一切操作必须在当前原项目上完成；\n"
                "- 标记为 ✅ 的产出请直接核验复用，只补做标记为 ❌ 或 ⚠️ 的缺失项；\n"
                "- 若 FlowCue 中已挂载与清单一致的 Batch 1 资产任务，严禁再次 `flowcue_add_gpt_image_tasks` 重复推单（仅在缺失时补推；调用 `flowcue_rename_gpt_project` 改名会自动把已有资产任务同步迁移到新项目名下）！\n"
            )
        skills_block, _ = _build_stage_skills_block(STAGE_ANALYZE_AND_ASSETS, eff_cfg)
        return (
            header
            + "\n## 本次目标：步骤 2 — 参考视频全镜头拆解 + 爆款剧本创作 + 项目改名 + 生成 Batch 1 绿幕资产任务\n"
            + resume_section
            + "### 一、表格导入元信息（老板备注与指定外语口播文案具有最高优先级）\n"
            + f"- 任务编号：{task_code or '（空）'}\n"
            + f"- 管理员：{manager or '（空）'}\n"
            + f"- 参考视频原链接：{ref_url or '（无参考链接，直接按老板备注原创）'}\n"
            + f"- 已预下载本地参考视频路径：{ref_video_path or '（未预下载；如有参考链接请先调用 flowcue_download_ref_video）'}\n"
            + (f"- 关键帧参考链接（用户截取的额外参考，请结合所选技能按需使用）：{keyframe_ref_url}\n" if keyframe_ref_url else "")
            + (f"- 中文文案（可忽略，仅作备查，严禁替代外语口播原文）：{chinese_script[:200]}{'...' if len(chinese_script) > 200 else ''}\n" if chinese_script else "")
            + f"- 老板备注（最高优先级）：\n{boss_note or '（无特别指定，默认西班牙人/西班牙场地/es-ES 对白）'}\n"
            + oral_script_block + "\n"
            + "### 二、必读技能与严格执行顺序\n"
            + skills_block
            + "2. 调用 `flowcue_get_project_intake` 核对当前项目完整信息。如果本地参考视频尚未落盘且存在参考链接，先调用 `flowcue_download_ref_video` 下载并校验到 `01_剧本与分镜/ref_video.mp4`。\n"
            + "3. **全镜头切镜拆解与创新剧本**：\n"
            + "   - 若存在 `ref_video.mp4`，按上方所选技能的切镜拆解规范（如含 `extract_ref_shots.py` 则运行它抽齐原片每一个独立切镜，严禁稀疏 16 格），优先通过生成的镜头接触表/拼图快速通览全镜（仅对关键细节帧补充并行 `read_file`），落盘 `01_剧本与分镜/ref_shots_blueprint.json` 与《00_参考视频分析与改编思路.md》；\n"
            + "   - 结合老板备注与上方所选技能的剧本方法论创作完整剧本《01_完整剧本与双引擎节拍表.md》，确保“只能多、不能少（M >= N）”，并完成技能要求的全部核验项。\n"
            + "4. **原子重命名大任务（极其重要）**：\n"
            + f"   - 根据改编后视频剧情起一个简短、抓人、无非法路径字符的中文剧情名（建议 4~10 字），立即调用 MCP 工具 **`flowcue_rename_gpt_project`** 将项目重命名为：{naming_hint}。\n"
            + "   - 参数示例：`flowcue_rename_gpt_project(old_project_name=\""
            + project_name
            + "\", short_title=\"<你的简短剧情名>\", date_str=\""
            + today_date
            + "\")`。\n"
            + "   - 重命名成功后，后续所有文件读写与 MCP 推单**一律使用返回的新 `new_project_name` 与 `new_project_dir`**！\n"
            + "5. **构建 Batch 1 绿幕资产任务**：\n"
            + "   - 按上方所选资产技能规范盘点全部角色（如单服 16:9 1×4 纯 `#00FF00` 绿幕四宫格、多套造型先出 CX 锁脸）、场景正反空景（`9:16` 严格无人无字）、暗线/核心道具（`#00FF00` 纯绿幕）；\n"
            + "   - 落盘 `04_FlowCue任务单/flowcue_gpt_batch1_assets.json` 并运行技能配套校验脚本（如 `validate_flowcue_gpt_manifest.py --allow-missing-refs`）直至 0 errors；\n"
            + "   - **极速整单推送**：直接调用 `flowcue_add_gpt_image_tasks(project_name=<新项目名>, stage=\"assets\", manifest_path=\"<新项目目录>/04_FlowCue任务单/flowcue_gpt_batch1_assets.json\", clear_existing=false)` 一次性秒推全部任务（严禁手工逐条抄写 JSON 到 tasks 参数）；\n"
            + "   - 最后调用 `flowcue_refresh_ui({})` 并给出简洁中文完成报告（写明新项目名、资产张数与拆镜总数）。\n"
            + atlas_block
        )

    if stage == STAGE_ANALYZE_AND_KEYFRAMES:
        naming_hint = (
            f"「{task_code}-{manager}-<视频简短剧情名>-{today_date}」"
            if (task_code and manager)
            else f"「{task_code or manager}-<视频简短剧情名>-{today_date}」"
            if (task_code or manager)
            else f"「<视频简短剧情名>-{today_date}」"
        )
        p_root = Path(project_dir) if project_dir else None
        kf_manifest_p = (p_root / "04_FlowCue任务单" / "flowcue_gpt_batch2_keyframes.json") if p_root else None
        has_kf_manifest = bool(kf_manifest_p and kf_manifest_p.is_file())
        existing_kf_cnt = int(ctx.get("existing_keyframes_count") or 0)
        artifacts = ctx.get("existing_artifacts")
        if not isinstance(artifacts, dict):
            artifacts = inspect_step2_existing_artifacts(
                project_dir,
                existing_assets_count=int(ctx.get("existing_assets_count") or 0),
            )
        resume_section = ""
        if artifacts.get("has_ref_video") or has_kf_manifest or existing_kf_cnt > 0:
            still_pending_rename = ("待分析" in project_name)
            st_lines = [
                f"- {'✅ 已存在（直接复用，严禁重新下载）' if artifacts.get('has_ref_video') else '❌ 缺失'}：参考视频 `01_剧本与分镜/ref_video.mp4`",
                f"- {'✅ 已存在（校验 0 errors 即复用）' if has_kf_manifest else '❌ 缺失'}：直出关键帧清单 `04_FlowCue任务单/flowcue_gpt_batch2_keyframes.json`",
                f"- {'✅ FlowCue 已挂载 ' + str(existing_kf_cnt) + ' 条剧情关键帧任务（严禁重复推送！）' if existing_kf_cnt > 0 else '❌ FlowCue 中尚无剧情关键帧任务'}",
            ]
            if still_pending_rename:
                st_lines.append(f"- ⚠️ **当前目录仍名为「待分析」**：必须在核验/补齐剧本后立即调用 `flowcue_rename_gpt_project` 将原项目原子改名为 {naming_hint}！")
            resume_section = (
                "\n### ♻️ 原项目增量续补模式（严禁推倒重来 / 严禁新建重复项目！）\n"
                "检测到当前原项目目录已包含先前的部分产出，请直接在原项目基础上查漏补缺：\n"
                + "\n".join(st_lines) + "\n"
            )
        skills_block, _ = _build_stage_skills_block(STAGE_ANALYZE_AND_KEYFRAMES, eff_cfg)
        return (
            header
            + "\n## 本次目标：步骤 2B — 效果短片参考拆解 + 项目改名 + 跳过绿幕资产直写剧情关键帧（stage=\"keyframes\"）\n"
            + resume_section
            + "### 一、表格导入元信息（老板备注与指定外语口播文案具有最高优先级）\n"
            + f"- 任务编号：{task_code or '（空）'}\n"
            + f"- 管理员：{manager or '（空）'}\n"
            + f"- 参考视频原链接：{ref_url or '（无参考链接，直接按老板备注原创）'}\n"
            + f"- 已预下载本地参考视频路径：{ref_video_path or '（未预下载；如有参考链接请先调用 flowcue_download_ref_video）'}\n"
            + (f"- 关键帧参考链接（用户截取的参考帧，贴了几张可优先对齐参考构图）：{keyframe_ref_url}\n" if keyframe_ref_url else "")
            + (f"- 中文文案（仅作备查，严禁替代外语口播原文）：{chinese_script[:200]}{'...' if len(chinese_script) > 200 else ''}\n" if chinese_script else "")
            + f"- 老板备注（最高优先级）：\n{boss_note or '（无特别指定：默认单套方案、西班牙语、西班牙人或拉美人群；圣经故事严格走古代中东历史人物；天使走圣洁欧美形象且严禁超然蛮力）'}\n"
            + oral_script_block + "\n"
            + "### 二、必读技能与严格执行顺序（彻底跳过 Batch 1 绿幕资产！）\n"
            + skills_block
            + "2. 调用 `flowcue_get_project_intake` 核对当前项目完整信息。如果本地参考视频尚未落盘且存在参考链接，先调用 `flowcue_download_ref_video` 下载并校验到 `01_剧本与分镜/ref_video.mp4`。\n"
            + "3. **视觉效果导向拆解与单套精炼规划（严禁擅自裂变多套！）**：\n"
            + "   - 若存在 `ref_video.mp4`，按上方所选技能提取轻量化 JPG 接触表并逐镜拆解，落盘 `01_剧本与分镜/00_短片参考拆解与视觉设计.md`，**必须明确标注原片每段是【一镜到底｜严禁切镜】还是【硬切多镜】、真实焦段运镜轨迹与人物情感弧线**（供下游 `StoryFlow-4` 运镜桥接消痕使用）；\n"
            + "   - 默认仅产出 **1 套** 高视觉冲击短片方案（除非老板备注明确指定出 N 套），落盘 `01_剧本与分镜/01_完整剧本与直出关键帧规划.md`：包含角色外貌与端庄服色锁死词（`STRICT IDENTITY & WARDROBE LOCK`）、全画幅电影焦段与 `S0→S6` 状态账本防提前穿帮、相邻关键帧桥接运镜预标；结尾如有口播，配 1 张 `35–50mm` 正面中近景、**嘴巴自然闭合、背景清晰不虚化**的 `B2_K1_*_Ending.png`。\n"
            + "4. **原子重命名大任务（极其重要）**：\n"
            + f"   - 根据视觉短片主题起一个简短抓人的中文剧情名（建议 4~10 字），立即调用 MCP 工具 **`flowcue_rename_gpt_project`** 将项目重命名为：{naming_hint}。\n"
            + "   - 参数示例：`flowcue_rename_gpt_project(old_project_name=\""
            + project_name
            + "\", short_title=\"<你的简短剧情名>\", date_str=\""
            + today_date
            + "\")`。\n"
            + "   - 重命名成功后，后续所有文件读写与 MCP 推单**一律使用返回的新 `new_project_name` 与 `new_project_dir`**！\n"
            + "5. **彻底跳过 Batch 1 绿幕资产，直接生成并推送 `stage=\"keyframes\"` 关键帧任务单**：\n"
            + "   - **严禁生成 `#00FF00` 绿幕四宫格或推单到 `stage=\"assets\"`！**\n"
            + "   - **零缺图死锁铁律**：首轮整批推送的直出关键帧任务，全部 `reference_images` 统一设为 `[]`（严禁引用尚未落盘的 `KF01.png`），靠每帧 `prompt` 开头写入一字不差的《STRICT IDENTITY & WARDROBE LOCK》（仅含本帧实际入镜角色）与统一 `CANONICAL LIGHTING & COLOR LOCK` 锁死人物与光影，且显式声明 `9:16 vertical, NO green screen, NO green color spill`；\n"
            + "   - 落盘 `04_FlowCue任务单/flowcue_gpt_batch2_keyframes.json`（顶层含 `\"direct_keyframes_mode\": true`），运行技能自带 `validate_flowcue_gpt_manifest.py --allow-direct-keyframes --allow-missing-refs` 校验直至 0 errors；\n"
            + "   - **极速整单推送**：直接调用 `flowcue_add_gpt_image_tasks(project_name=<新项目名>, stage=\"keyframes\", manifest_path=\"<新项目目录>/04_FlowCue任务单/flowcue_gpt_batch2_keyframes.json\", clear_existing=false)` 一次性秒推全部关键帧任务（严禁手工逐条抄写 JSON 到 tasks 参数）；\n"
            + "   - 最后调用 `flowcue_refresh_ui({})` 并给出简洁中文完成报告（写明新项目名、原片一镜到底/硬切判定与直出关键帧张数）。\n"
            + atlas_block
        )

    if stage == STAGE_REWORK_ASSETS:
        skills_block, _ = _build_stage_skills_block(STAGE_REWORK_ASSETS, eff_cfg)
        return (
            header
            + "\n## 本次目标：步骤 3 — 根据 FlowCue 审图返修备注，返修 Batch 1 绿幕资产图\n"
            + skills_block
            + f"2. 立即调用 `flowcue_get_gpt_image_review_notes(project_name=\"{project_name}\", stage=\"assets\")` 获取全部待返修（rework）与图间补插预留空位（inserts）。\n"
            + "3. 如有需要，用 `read_file` 查看旧资产图与 `01_剧本与分镜/01_完整剧本与双引擎节拍表.md`，精准理解返修意见；"
            + "若某四宫格仅第 2/4 格侧脸朝向反了而其余完全合格，可直接用 `fix_fourgrid_facing.py` 就地修正并更新状态；\n"
            + "4. 对需重画的资产项，按上方所选技能的资产提示词红线重写更精准的提示词，"
            + "调用 `flowcue_rework_gpt_image_tasks` 一次性无损归档旧图至 `返修/`、更新提示词并重置为 `pending`；\n"
            + "   - 对用户在资产库新增的补插空位（`inserts` 请求，软件已在列表按精确 `slot_order` 预留空位）：优先使用返回的 `task_id` 调用 `flowcue_update_gpt_image_task(task_id=..., name=..., prompt=..., image_paths=...)`（或 `flowcue_add_gpt_image_tasks(stage=\"assets\", output_filename=..., clear_existing=false)`）直接填入该空位，方便用户一键生图。\n"
            + "5. 若项目包含 `04_FlowCue任务单/flowcue_gpt_batch1_assets.json`，同步更新对应任务词。\n"
            + "6. 调用 `flowcue_refresh_ui({})`，输出本次返修条目与修改要点摘要。\n"
        )

    if stage == STAGE_GENERATE_KEYFRAMES:
        skills_block, _ = _build_stage_skills_block(STAGE_GENERATE_KEYFRAMES, eff_cfg)
        strat_kf = (
            ctx.get("video_strategy")
            or (intake.get("video_strategy") if isinstance(intake, dict) else None)
            or (eff_cfg.get("video_strategy") if isinstance(eff_cfg, dict) else None)
            or {}
        )
        dola_kf_policy = str(
            (strat_kf or {}).get("dola_keyframe_policy")
            or (eff_cfg.get("dola_keyframe_policy") if isinstance(eff_cfg, dict) else "")
            or "full_keyframes"
        ).strip().lower()
        if dola_kf_policy == "selective_keyframes":
            kf_policy_note = (
                "   - **🌱 Dola 关键帧策略（方案 B · 账号紧张省图模式）**：由于后续将使用 Dola Seedance 2.0 直接读取 `02_资产库_Batch1/`（原绿幕四宫格+空景+道具 ≤25 张），**温和 Dola 剧情段允许跳过生成 Batch 2 关键帧**！仅为以下镜头生成 Batch 2 关键帧：① 含 `[高敏-避开Dola]` 冲突动作的分镜（需转 PixVerse 4s / Colab H3 / Flow）；② 结尾纯成人站立口播段（`B2_K1_*`）；③ 必须精确锁定过渡机位的关键画面。\n"
                "   - 使用方案 B 跳过温和段时，必须在 `flowcue_gpt_batch2_keyframes.json` 顶层写入 `skipped_for_dola_shots`（例如 `[{\"ref_shot_id\": \"REF_S03\", \"reason\": \"温和Dola直吃Batch1资产\"}]`），并在校验时追加 `--dola-selective` 标志以通过蓝图校验！\n"
            )
            val_flag_hint = "（有蓝图请带 `--blueprint <ref_shots_blueprint.json> --dola-selective`）"
        else:
            kf_policy_note = (
                "   - **📌 Dola 关键帧策略（方案 A · 账号充足全量模式）**：全量生成所有剧情分镜与口播段的 Batch 2 实景关键帧（即便部分段后续用 Dola 直吃 Batch 1 资产，Batch 2 关键帧仍全量备齐作为多引擎切换兜底）。\n"
            )
            val_flag_hint = "（有蓝图则强制带 `--blueprint`）"
        return (
            header
            + "\n## 本次目标：步骤 4 — 全量视觉核验 Batch 1 资产 + 建立服色档案卡 + 生成 Batch 2 关键帧任务\n"
            + keyframe_ref_block
            + oral_script_compact
            + skills_block
            + f"2. 调用 `flowcue_list_gpt_image_tasks(project_name=\"{project_name}\", stage=\"assets\")` 核查 Batch 1 全部产出图；"
            + "按 4~6 张/批**并行调用 `read_file`** 核查 `02_资产库_Batch1/` 下已生成图片（切忌单张串行多轮耗时；若发现仅四宫格侧脸反向，先跑 `fix_fourgrid_facing.py` 修正）。\n"
            + "3. 对照**实际落盘通过的 Batch 1 图片**，编写 `<项目目录>/02_资产库_Batch1/角色固定外貌与全身服色档案卡.md`，"
            + "为每位角色固化完整 6 要素全身服色锁死词（年龄外貌+发型发色+外衣+内搭领口+下装+鞋饰）。\n"
            + "4. 读取 `01_剧本与分镜/ref_shots_blueprint.json`（若存在）与 `01_完整剧本与双引擎节拍表.md`，撰写 `01_剧本与分镜/02_空间轴线与机位规划.md`：\n"
            + kf_policy_note
            + "   - 严格遵守「原片全镜头基石零遗漏（M >= N）」与 180° 空间轴线，承接原片景别/运镜手法；\n"
            + "   - 单条任务 `reference_images` 控制在 <= 3 张，只锁本帧实际入镜角色的服色锁死词，显式声明 `9:16 vertical, NO green screen, NO green color spill`；\n"
            + "   - 结尾全成人视频口播段配 1 张 `B2_K1_*` 完整实景图。\n"
            + f"5. 落盘 `04_FlowCue任务单/flowcue_gpt_batch2_keyframes.json`（若关键帧较多，推荐用一段 Python 脚本一次性组装写出完整 JSON，避免反复局部编辑耗时），并运行 `validate_flowcue_gpt_manifest.py`{val_flag_hint}直至 0 errors。\n"
            + f"6. **极速整单推送（极其重要！）**：校验通过后直接调用 `flowcue_add_gpt_image_tasks(project_name=\"{project_name}\", stage=\"keyframes\", manifest_path=\"{project_dir}\\04_FlowCue任务单\\flowcue_gpt_batch2_keyframes.json\", clear_existing=false)` 一次 0.1 秒推完所有关键帧（**严禁分批把 JSON 文本手抄进 tasks 数组**！），然后调用 `flowcue_refresh_ui({{}})` 并汇报关键帧总数与蓝图覆镜结果。\n"
            + atlas_block
        )

    if stage == STAGE_REWORK_KEYFRAMES:
        skills_block, _ = _build_stage_skills_block(STAGE_REWORK_KEYFRAMES, eff_cfg)
        return (
            header
            + "\n## 本次目标：步骤 5 — 根据 FlowCue 关键帧审图备注，执行返修与图间补插新镜头\n"
            + keyframe_ref_block
            + skills_block
            + "   - 并同步读取 `<项目目录>/02_资产库_Batch1/角色固定外貌与全身服色档案卡.md` 确保人物服色一致。\n"
            + f"2. 立即调用 `flowcue_get_gpt_image_review_notes(project_name=\"{project_name}\", stage=\"keyframes\")` 获取全部待返修（rework）及图间补插（insert）请求。\n"
            + "3. 用 `read_file` 查看出问题的旧关键帧与对应 Batch 1 资产，精准修正人物脸型/服装颜色/景别/180° 轴线/道具状态问题：\n"
            + "   - 对单图返修项：调用 `flowcue_rework_gpt_image_tasks` 归档旧图至 `返修/`、更新提示词与参考图并重置为 `pending`；\n"
            + "   - 对图间补插新镜头（`insert` 请求，软件已在对应位置如 `04-加` 预留空位并给出 `task_id` 与 `output_filename`）：按前后关键帧因果与轴线编写新的 9:16 过渡关键帧，优先调用 `flowcue_update_gpt_image_task(task_id=..., prompt=..., image_paths=...)` 原位填入预留空位（或用 `flowcue_add_gpt_image_tasks(stage=\"keyframes\", output_filename=..., clear_existing=false)` 原位激活），绝不新建重复占位，方便用户一键生图。\n"
            + "4. 同步更新 `04_FlowCue任务单/flowcue_gpt_batch2_keyframes.json`（如存在），并调用 `flowcue_refresh_ui({})` 汇报完成情况。\n"
        )

    if stage == STAGE_PLAN_STORY_VIDEOS:
        default_plat, strategy_block = _build_step6_strategy_prompt_block(
            ctx.get("video_strategy"),
            intake,
        )
        skills_block, _ = _build_stage_skills_block(STAGE_PLAN_STORY_VIDEOS, eff_cfg)
        orch_source = str(ctx.get("orchestrate_source") or "").strip().lower()
        if orch_source == "assets":
            source_meta_line = (
                "- 视频编排底图来源：**🟢 绿幕/资产图直排（`orchestrate_source=\"assets\"`）** — "
                "直接使用 `02_资产库_Batch1/` 绿幕/资产图编排全部视频分镜，**无需生成、要求或等待 `03_剧情关键帧_Batch2/` 剧情关键帧**！\n"
            )
            goal_heading = (
                "\n## 本次目标：步骤 6（绿幕/资产图直排）— 直接基于「02_资产库_Batch1」绿幕/资产图按选定策略编排视频分镜并写入「🎬 故事视频」（无需等待剧情关键帧）\n"
            )
            step3_block = (
                f"3. 检查 `<项目目录>/02_资产库_Batch1/`、`flowcue_list_gpt_image_tasks(project_name=\"{project_name}\", stage=\"assets\")`、角色服色档案卡与剧本：\n"
                "   - **🚨 绿幕/资产图直排铁律（最高优先级）**：本次任务由用户在「🟢 1.绿幕/资产库」直接触发，**严禁要求、等待、补生成或以缺少 `03_剧情关键帧_Batch2/` 剧情关键帧为由拒绝/暂停编排**！\n"
                "   - 严格遵循上方已配置技能中的**「绿幕/资产图直排视频」**编排规范：直接从 `<项目目录>/02_资产库_Batch1/` 选用已生成的绿幕角色图（四宫格/定妆）、干净空景与道具图作为各段视频的参考图 `image_paths`（在提示词中明确指示忽略绿幕背景、严格锁定角色外貌服色并自然融入实景光影，同时遵守各平台单段参考图数量上限）；下方策略模板中凡提及“关键帧”之处，本模式下均直接以 `02_资产库_Batch1/` 绿幕/资产图执行，若支持 `input_source` 字段可显式标记 `input_source=\"assets\"`！\n"
            )
        elif orch_source == "keyframes":
            source_meta_line = (
                "- 视频编排底图来源：**🎬 剧情关键帧编排（`orchestrate_source=\"keyframes\"`）** — "
                "以 `03_剧情关键帧_Batch2/` 已生成剧情关键帧为主参考底图，并结合 `02_资产库_Batch1/` 资产参考与服色档案卡按所选技能规范编排视频分镜。\n"
            )
            goal_heading = (
                "\n## 本次目标：步骤 6（剧情关键帧编排）— 基于「03_剧情关键帧_Batch2」已生成剧情关键帧与资产参考，按选定策略编排视频分镜并写入「🎬 故事视频」\n"
            )
            step3_block = (
                f"3. 检查 `<项目目录>/03_剧情关键帧_Batch2/`、`<项目目录>/02_资产库_Batch1/` 与 `flowcue_list_gpt_image_tasks(project_name=\"{project_name}\", stage=\"keyframes\")`：\n"
                "   - **🎬 剧情关键帧编排规范**：严格按照上方已配置技能规范，使用 `<项目目录>/03_剧情关键帧_Batch2/` 已生成的剧情关键帧作为各段入镜核心参考图，并按需搭配 `02_资产库_Batch1/` 资产图与角色服色档案卡保持人物/服装/道具连贯（仅 `platform=\"dola\"` 或所选技能明确允许直吃资产的段落可直接挂载 Batch 1 绿幕四宫格/空景/道具）。\n"
            )
        else:
            source_meta_line = ""
            goal_heading = "\n## 本次目标：步骤 6 — 基于已过审关键帧，按选定策略编排视频分镜并写入「🎬 故事视频」\n"
            step3_block = (
                f"3. 检查 `<项目目录>/02_资产库_Batch1/`、`<项目目录>/03_剧情关键帧_Batch2/` 与 `flowcue_list_gpt_image_tasks(project_name=\"{project_name}\", stage=\"keyframes\")`：\n"
                "   - **允许 `platform=\"muse\"`（不限图数，10~30s 推荐 ≤20s）与 `platform=\"dola\"`（≤25 张）直接传 `02_资产库_Batch1/` 绿幕资产图（`input_source=\"assets\"`，Muse 可按需混挂少数 `03_剧情关键帧_Batch2/` 刚需说明帧）**；Flow / PixVerse / Colab H3 的入镜底图仍须使用完整实景关键帧！\n"
            )
        return (
            header
            + f"- 故事视频根目录：{story_root_dir or '（请先调用 flowcue_get_story_workspace 获取）'}\n"
            + source_meta_line
            + goal_heading
            + song_asset_block
            + oral_script_block
            + keyframe_ref_block
            + skills_block
            + "   - （当前支持 Dola Seedance 2.0、PixVerse V6 参考模式、Flow `omni_1_2_flash` 与 Colab H3，已停用旧版 Omni 1.1；RunningHub H3 仅历史兼容）。\n"
            + "2. 调用 `flowcue_get_story_workspace()` 获取最新 `story_root_dir`，调用 `flowcue_list_story_projects()` 确认目录状态。\n"
            + step3_block
            + strategy_block + "\n"
            + "5. 将各段提示词落盘至 `05_Muse视频提示词与派单/`，如所选技能配套防缩水校验脚本（如 `防缩水检查_v2.py`），逐段运行校验（Muse 段 `--mode muse`[自动执行 Muse Video 2 官方 6 大安全红线预检] / Dola 段 `--mode dola_10s` / PixVerse 4s 参考段 `--mode pixverse_4s` / Colab H3 段 `--mode h3_10s` / Flow 正片多图段 `--mode flow_story_13s` / Flow 口播段 `--mode flow_10s` / RH 备用长段 `--mode h3_15s`）直至 100% 通过！\n"
            + f"6. 调用 `flowcue_prepare_story_project(project_name=\"{project_name}\", auto_number=false, story_root_dir=..., default_platform=\"{default_plat}\", outline=..., segments=[...])` "
            + "完整写入「🎬 故事视频」，再用 `flowcue_set_story_segment_engines` 双重确认各段平台/模式/时长（Muse 段设 `platform=\"muse\", duration=10..30`[主力≤20s] 及按需 `input_source=\"assets\"`；Dola 段设 `input_source=\"assets\", duration=4..10`；PixVerse 段统一 `mode=\"REFERENCE\", duration=4`；Flow 段一律 `model=\"omni_1_2_flash\"`），最后调用 `flowcue_refresh_ui({})` 并汇报总段数、各段平台/秒数与素材/关键帧映射表。\n"
            + atlas_block
        )

    if stage == STAGE_REWORK_STORY_VIDEOS:
        target_ref = story_project_dir or project_name
        skills_block, _ = _build_stage_skills_block(STAGE_REWORK_STORY_VIDEOS, eff_cfg)
        return (
            header
            + f"- 故事视频目录：{story_project_dir or '（请通过 flowcue_list_story_projects 定位）'}\n"
            + "\n## 本次目标：步骤 7 — 读取视频审核返修建议并精准执行返修（四级分流）\n"
            + oral_script_block
            + keyframe_ref_block
            + skills_block
            + f"2. 立即调用 `flowcue_get_story_review_notes(project_name_or_dir=\"{target_ref}\")` 读取全部视频片段的审核状态与返修建议（focus on `rework` 片段）。\n"
            + "3. 仅针对标为「🔁 返修」或写有返修建议的片段处理，**绝不破坏已过关片段的 `.mp4` 原片**：\n"
            + "   - 必要时按所选技能配套诊断脚本（如 `视频截帧诊断工具.py`）抽帧并用 `read_file` 定位穿帮秒数；\n"
            + "   - 将不合格的旧视频文件无损移入同级 `videos/返修/`（不直接删除）；\n"
            + "   - 一级抽卡故障：保留合格关键帧，优化分镜 `.txt` 提示词并补防错限定词（如有防缩水脚本则校验通过）；\n"
            + "   - 二级关键帧缺陷/视角不对：直接调用内置 `image-generator` 局部微调或重绘 9:16 关键帧，验收后同步替换 `03_剧情关键帧_Batch2/` 与故事视频对应分镜目录下的参考图（旧图移入 `返修/`）；\n"
            + "   - **🛡️ Muse 平台限制（`[平台限制 · Muse 智能体]` / `integrity_check_failed`）保剧情合规返修（依据《Meta AI 服务条款》1.B + Muse Video 2 官方文档 + 08 规范 v3.0「保剧情优先 · 三级阶梯改词法」）**：\n"
            + "     * **核心铁律**：**力求 100% 保留原剧情走向、反转爽感与人物善恶对立，严禁擅自洗白恶人或把原冲突改歪！** 按拦截次数阶梯升级——能用 L1 解决绝不用 L2，能用 L2 解决绝不用 L3；\n"
            + "     * **⓪ 资产优先排除法（绿幕资产直出核心原则！）**：先核对同项目其他已成功出片的片段是否复用了相同的 Batch 1 绿幕人物/场景/道具资产！**只要共享资产已在同项目其他片段成功出片，即 100% 证明不是共享资产图的问题——严禁浪费时间修改或重绘 Batch 1 共享资产图，把 100% 精力聚焦于提示词客观动作白描、镜头借位与西语对白等价口语调整！**（仅当平台明确返回 `[参考图被拒]` 或本段独有一张其他成功段未用过的 Batch 2 高危说明帧时，才把该独有说明帧移入 `返修/` 备份并按 `@image1..M` 重排）；\n"
            + "     * **① L1 客观物理动作白描（默认首选 · 目标 100% 保原剧情）**：删掉一切犯罪/暴力/道德定性标签词（偷、盗、抢、小偷、打人、殴打、霸凌、羞辱、驱赶、欺压），直译为**不带道德评判的镜头级客观物理动作白描**（例：“偷钱包”→“趁对方转身看橱窗时迅速伸手从包口抽走/拿走皮夹，面不改色快步离开”；“主管欺压驱赶”→“脸色阴沉眉头紧锁、身体前倾猛抬手指向大门方向高声训斥，主角僵在原地攥紧衣角强忍泪水”）；西语对白同步把极端违禁词微调为保留原有气势与情绪张力的等价自然口语；\n"
            + "       - **彻底清除 `无水印` 与否定防审套话（`1.B.14`）**：全文禁用 `无水印`（一律改写为 `画面干净无多余贴纸与角标`），严禁写 `零肢体接触 / 保持安全肢体距离 / 无任何推搡踩踏 / 不要流血 / no violence` 等防审套话与否定词根，一律用自然体面的日常站位描写；\n"
            + "     * **② L2 电影借位与反应镜头（凡备注含【第 2 次拦截】触发 · 目标 90%~95% 保原剧情）**：依然绝不改变剧情结果与人物善恶立场！针对易触发视觉审核的实质击打/撞击/坠落/血腥瞬间，改用**「起势挥舞/急刹/碎石滑落」+「瞬间切至对方惊恐抬臂格挡、踉跄后退或旁人惊呼特写」**（例：“拿棍打人”→“怒目圆睁双手紧握木棍高高举起、用力向前挥舞带起风声，画面紧接切至对方惊恐抬臂格挡、踉跄后退一步，不拍棍棒直接击中人体或流血画面”）；\n"
            + "     * **③ L3 最小幅度合规弱化（凡备注含【第 3 次及以上拦截】或未成年人伤害/血腥重伤等绝对硬红线兜底触发）**：仅在前两级仍被连续拦截时，在确保前后分镜剧情因果不断裂的前提下，做最小幅度安全弱化（如安全地面困境/情绪反应镜头/积极行动推进），确保 100% 稳态过审；\n"
            + "     * **④ 校验与解除受限**：改完后运行 `防缩水检查_v2.py <段提示词.txt> --mode muse` 校验第 11 项安全预检与 `@image1..N` 数量 100% 对齐，然后清除该段在 `edit_notes.json` 的 `rework` 拦截状态（保留失败计数仅供追踪或置为待审核）并调用 `flowcue_refresh_ui({})` 以便用户直接重跑！\n"
            + "   - 三级引擎错配/含小孩被 Flow 拦截/段落过挤：通过 `flowcue_set_story_segment_engines` 纠正引擎（纯成人温和段可分流 Flow，高冲突短拍可改 PixVerse 4s，或按 Muse 官方安全规则合规改写后重跑）或拆分重配并重写提示词。\n"
            + "4. 完成后调用 `flowcue_refresh_ui({})`，输出每段返修处置摘要，提示用户可在「🎬 故事视频」直接重生成待返修段落。\n"
        )

    if stage == STAGE_MUSE_COMPLIANCE_REWORK:
        target_ref = story_project_dir or project_name
        skills_block, _ = _build_stage_skills_block(STAGE_MUSE_COMPLIANCE_REWORK, eff_cfg)
        return (
            header
            + f"- 故事视频目录：{story_project_dir or '（请通过 flowcue_list_story_projects 定位）'}\n"
            + "\n## 本次目标：步骤 7.2 — 故事 · AI 合规改词（Muse / Dola 平台受限分镜 · 保剧情优先三级阶梯改词法）\n"
            + oral_script_block
            + keyframe_ref_block
            + skills_block
            + f"2. 立即调用 `flowcue_get_story_review_notes(project_name_or_dir=\"{target_ref}\")` 读取全部标为「🔁 返修 / 🚫 平台限制」的受限分镜与拦截原因。\n"
            + "3. **严格按《Meta AI 服务条款》1.B + `08_Muse_官方安全合规与参考图风控规范.md` v3.0 仅处理受限分镜（绝不触碰已过关片段的 `.mp4`）**：\n"
            + "   - **核心铁律**：**力求 100% 保留原剧情走向、反转爽感与人物善恶对立，严禁擅自洗白恶人或改歪原剧情！** 按拦截次数阶梯升级（L1 能过绝不用 L2，L2 能过绝不用 L3）；\n"
            + "   - **⓪ 资产优先排除法（绿幕资产直出铁律）**：先核对同项目其他已成功出片片段是否复用了相同的 Batch 1 绿幕人物/场景/道具资产！**只要共享资产在其他片段已成功出片，即 100% 证明不是共享资产图的问题——严禁浪费时间修改或重绘 Batch 1 共享资产图！**（仅当明确返回 `[参考图被拒]` 或本段独有一张其他成功段未用过的 Batch 2 高危说明帧时，才将该独有说明帧移入 `返修/` 备份并按 `@image1..M` 重排）；\n"
            + "   - **① L1 客观物理动作白描（默认首选 · 目标 100% 保原剧情）**：\n"
            + "     * **去定性标签词、改镜头级客观物理动作**：删掉“偷、盗、抢、小偷、打人、殴打、霸凌、羞辱、驱赶、欺压”等道德/犯罪标签词，直写动作本身——例：“偷钱包”→“趁对方转身看橱窗时迅速伸手从包口抽走/拿走皮夹，面不改色快步离开”；“刁难驱赶”→“脸色阴沉猛抬手指向大门方向高声训斥，主角攥紧衣角僵在原地”；\n"
            + "     * **西语对白等价口语化**：去掉脏话或极端违禁词，保留原有气势、急迫感与情绪张力；\n"
            + "     * **零残留规范**：全文清除 `无水印`（统一写 `画面干净无多余贴纸与角标`），并彻底清除 `零肢体接触 / 保持安全距离 / 舒适安全距离 / 无任何推搡踩踏` 等否定词根与防审套话；\n"
            + "   - **② L2 电影借位与反应镜头（凡备注含【第 2 次拦截】触发 · 目标 90%~95% 保原剧情）**：依然不改剧情结果与人物立场！对暴力/撞击/坠落等实质接触瞬间，改为**「起势挥舞/急刹/碎石滑落」+「切至对方惊恐抬臂格挡、踉跄后退或旁人惊呼特写」**（例：“拿棍打人”→“怒目圆睁双手紧握木棍高高举起、用力向前挥舞带起风声，紧接切至对方惊恐抬臂格挡、踉跄后退一步，不拍棍棒直接击中人体或流血画面”）；\n"
            + "   - **③ L3 最小幅度合规弱化（凡备注含【第 3 次及以上拦截】或未成年人伤害/血腥重伤等硬红线兜底触发）**：仅在前两级仍被连续拦截时，在保住前后分镜因果不断裂前提下做最小幅度安全弱化（如安全地面困境/情绪反应镜头/积极行动推进），确保 100% 稳态过审；\n"
            + "   - **④ 校验与解除受限**：每改完一段立即运行 `防缩水检查_v2.py <段提示词.txt> --mode muse` 校验第 11 项安全预检与 `@image1..N` 与分镜图片数量对齐，随后更新 `edit_notes.json` 清除受限标记（`note_mode=\"none\"`, `rework_note=\"\"`, `review_status=\"待审核\"`，保留 `platform_block_count` 供后续追踪）。\n"
            + "4. 调用 `flowcue_refresh_ui({})`，输出每段改词前后的阶梯档位（L1/L2/L3）与动作描写对照摘要，提示用户可直接点击「🚀 去生成」重跑受限段落。\n"
        )

    if stage == STAGE_PLAN_STORY_BGM:
        target_ref = story_project_dir or project_name
        opt_skills_block, opt_skills = _build_stage_skills_block(
            STAGE_PLAN_STORY_BGM, eff_cfg, optional_when_empty=True
        )
        skills_header_section = f"### 本环节指定技能\n{opt_skills_block}\n" if opt_skills else ""
        return (
            header
            + f"- 故事视频目录：{story_project_dir or '（请通过 flowcue_list_story_projects 定位）'}\n"
            + f"- 剧本与分镜工程目录：{project_dir or '（若已知可读取其下 01_完整剧本与双引擎节拍表.md）'}\n"
            + "\n## 本次目标：按非口播正片长短与情绪高潮策划高张力无歌词纯音乐配乐，并写入 FlowCue「🎵 音乐库与配乐」排队\n"
            + skills_header_section
            + "1. **读取剧本与已有音乐库，先剔除口播段再合理定曲数（严禁短片硬凑多首！）**：\n"
            + "   - 读取本片剧本文件（优先 `01_完整剧本与双引擎节拍表.md`、`00_参考视频分析与改编思路.md` 及故事目录下的 `story_outline.txt`），先剔除所有人物口播/结尾口播段（**口播段严格零配乐**），再按**非口播正片分镜数与有效时长**合理定曲数：\n"
            + "     * **短故事片（非口播正片 ≤ 5 段或 ≤ 60 秒）**：只需 **`1` 首**（确有两个截然相反的大高潮最多 **`1~2` 首**），**严禁硬凑 3~4 首导致碎乱**；\n"
            + "     * **中长故事片（非口播正片 6~10 段且 60~130 秒）**：建议 **`1~2` 首**（大转折最多 `3` 首）；\n"
            + "     * **多幕长故事片（非口播正片 ≥ 11 段或 > 130 秒）**：按核心情绪高潮配 **`2~3` 首**（最多 `4` 首）。\n"
            + "   - 平时日常铺垫留白，**仅在四大高潮节点**（极度悲伤高潮 / 剧情反转高潮 / 温馨感人高潮 / 特别喜悦高潮）切入配乐，音量采用 **60% 轻柔克制基准**（FFmpeg 线性 `0.08~0.11`，悲伤/温馨 `0.08~0.10`，反转/喜悦硬上限 `≤ 0.12`，严禁误填线性 `0.60`）。\n"
            + "   - 调用 `flowcue_list_bgm_library` 查看本地音乐库已有曲目与常用标签，避免重复起名。\n"
            + "2. **撰写「8 分拉到 10 分」高张力纯音乐提示词（严禁平淡泛悠扬！严禁任何歌声/人声！）**：\n"
            + "   - 每一幕高潮专属 1 首定制曲，情绪必须贴合剧情并把感染力**从 8 分拉满到 10 分**：凄惨低谷就写得撕心裂肺/悲凉揪心（禁写 `pleasant/peaceful`），温馨转暖就写得真挚暖心催泪，反转登场/亢奋高潮就写得昂扬振奋/气势磅礴。\n"
            + "   - 为每一首高潮曲编写 1 条可直接喂给 Gemini 网页版「制作音乐 -> 纯音乐」的英文描述词（`prompt`），包含曲风、核心乐器、动态爆发、速度 BPM、留出中频人声空间等要素，并明确写出 `instrumental only, no vocals, no lyrics, no singing, clean mid-range space for dialogue`。\n"
            + "   - 为每首歌起 1 个好记的中文曲名（`title`）并选定 1~2 个精准情绪标签（`tags`，例如 `[\"悲伤\", \"压抑\"]`、`[\"温情\", \"感人\"]`、`[\"燃向\", \"反转\"]`）。\n"
            + "3. **批量推送任务并写入高潮配乐表（不要调用付费 API！）**：\n"
            + f"   - 调用 **`flowcue_add_bgm_tasks`** 一次性提交本片实际需要的高潮曲任务（按上述短片 `1~2` 首 / 中片 `1~2` 首 / 长片 `2~3` 首，最多 `4` 首；每条均带 `linked_project_name=\"{project_name}\"`, `linked_project_dir=\"{target_ref}\"`），获取按顺序返回的 `task_id` 列表。\n"
            + f"   - 调用 **`flowcue_set_project_bgm(project_name_or_dir=\"{target_ref}\", mode=\"generate\", bgm_task_id=first_task_id, bgm_tracks=[{{\"act\": \"高潮1\", \"emotion\": \"凄惨低谷\", \"segment_range\": \"SEG03-SEG04\", \"bgm_task_id\": tid1, \"bgm_title\": title1, \"tags\": tags1, \"volume\": 0.09}}, ...])`**，仅把高潮段落对应的 `bgm_task_id` 与区间登记清楚（口播段严禁划入区间！）；用户在「🎵 音乐库与配乐」逐首出歌后，系统会自动按 `task_id` 回填到各自槽位而互不覆盖。\n"
            + "   - 调用 **`flowcue_refresh_ui(scope=\"bgm\")`** 刷新界面，向用户汇报各幕情绪定位、曲名、提示词与 `task_id`，提醒点击「🚀 开始批量生乐」由浏览器插件通过 Gemini 网页版免费生成。\n"
        )

    if stage == STAGE_EDIT_AND_MERGE_VIDEO:
        target_ref = story_project_dir or project_name
        opt_skills_block, opt_skills = _build_stage_skills_block(
            STAGE_EDIT_AND_MERGE_VIDEO, eff_cfg, optional_when_empty=True
        )
        skills_header_section = (
            f"### 本环节指定技能\n{opt_skills_block}\n" if opt_skills else ""
        )
        no_extra_skill_hint = (
            ""
            if opt_skills
            else "   - **不要浪费轮次**去读取无关技能文档或重复查询已拿到的规则。\n"
        )
        return (
            header
            + f"- 故事视频目录：{story_project_dir or '（请通过 flowcue_list_story_projects 定位）'}\n"
            + "\n## 本次目标：步骤 8 — AI 极速精剪与合拼成片（遵循全局通用要求 + 单片备注 + 成品复审备注）\n"
            + song_asset_merge_block
            + skills_header_section
            + f"1. **一次拿齐全部信息**：立即调用 `flowcue_get_story_review_notes(project_name_or_dir=\"{target_ref}\")` —— 一次获取：\n"
            + "   - `global_edit_rules`（全局剪辑通用要求、水印 PNG、自动响度、调色、硬件加速）；\n"
            + "   - `bgm_config`（本片配乐/歌曲配置：`mode` 为 `song_lead`[唱歌剧情主唱音轨]/`library`/`ai_auto_library`/`generate`/`none`，以及已绑定的主唱歌曲 `bgm_path` 或分幕高潮 `bgm_tracks`/音量/闪避设置）与 **`bgm_track_budget`**（按非口播时长推荐曲数：短片 1 首/最多 1~2 首，中片 1~2 首，长片 2~3 首/最多 4 首）；\n"
            + "   - 每段视频路径与 `edit_segments`（单段裁剪、静音、穿帮遮挡等备注）；\n"
            + "   - `final_review`（成片复审状态与最新重剪修改意见，如用户点了「🔁 需 AI 重剪」必须优先逐条落实！）。\n"
            + "   - 若返回 `can_enter_editing == false`（存在待返修片段），立即停止并返回待返修清单，严禁强行合拼。\n"
            + no_extra_skill_hint
            + "2. **轻量级音视频检测（严控多模态体积，防止 5 分钟 `stream idle timeout`！）**：\n"
            + "   - **严禁直接用 `read_file` 读取任何 `.mp4` 原始视频文件**；**严禁修改或覆盖 `videos/` 原片**；\n"
            + "   - 用 **1 条快速 Python/FFprobe/FFmpeg 命令**批量获取所有片段的时长、是否有音轨以及首尾多余静音区间（`silencedetect`），仅输出精简文本摘要；\n"
            + "   - **画面抽帧巡检必须极度轻量化**：\n"
            + "     * 全片常规巡检（检查明显穿帮/国旗/车牌/中文标牌）：最多把全片抽样拼成 **1~2 张轻量 JPG 总览接触表**（例如每段首/中/尾抽 3 帧、单帧缩至宽 `240px`、`-q:v 6`，每张总图 ≤ 400KB，临时存放在 `merged/_tmp_check/`），**单轮最多 `read_file` 2 张 JPG**；绝对禁止为每段单独生成高清 PNG 并一口气并行读 4~6 张！\n"
            + "     * 仅对**有用户剪辑备注 / 复审意见**或总览中发现异常的特定片段，再单独抽 **1 张轻量 JPG 细节接触表**（单帧宽 `360px`、`-q:v 6`、≤ 400KB）精确定位裁切秒数或归一化遮挡坐标 `[x, y, w, h]`。\n"
            + "   - 注意：**响度均衡（含结尾口播放大）、画面色彩增强、顶层水印、首尾短淡入淡出**均由 FlowCue 本地渲染引擎自动按 `global_edit_rules` 执行，无需 AI 手写重编码命令。\n"
            + "3. **构造规范 `edit_plan` JSON（务必使用引擎标准字段名）**：\n"
            + "   - 顶层字段：`project_dir`、`clips`（片段数组，按顺序排列）、`auto_lufs`（可省略以自动继承全局规则）、`color`（可省略以自动继承全局规则）、`watermark`（可省略以自动继承全局规则）、可选 `bgm_tracks` / `subtitles` / `hw_accel`；\n"
            + "   - **唱歌剧情主唱歌曲（`bgm_config.mode == \"song_lead\"` · 最高优先级！）**：若 `bgm_config.mode == \"song_lead\"` 且存在已落盘的 `bgm_path`，**严禁用背景纯音乐覆盖**！直接向 `bgm_tracks` 写入主唱歌曲轨：`{\"path\": bgm_path, \"role\": \"song_lead\", \"start_s\": song_start_s, \"end_s\": song_end_s(可省略按歌曲真实时长自动截止), \"volume\": 1.0, \"ducking\": False, \"loop\": False, \"replace_original_audio\": song_mute_original, \"orig_audio_volume\": song_orig_volume, \"fade_in_s\": 0.15, \"fade_out_s\": 0.8}`，唱歌区间内自动消掉 Muse 原视频杂唱防双声打架，片头对白与结尾口播（区间外）自动保持原视频清晰人声！\n"
            + "   - **关键高潮点缀配乐落实（非 song_lead 时，严禁短片强塞多首！）**：\n"
            + "     * 严格遵循 `bgm_track_budget`（剔除口播段后：**短故事片 ≤ 5 段或 ≤ 60s 只选 `1` 首、最多 `1~2` 首**；**中片 6~10 段且 ≤ 130s 选 `1~2` 首、最多 `3` 首**；**长片 ≥ 11 段或 > 130s 选 `2~3` 首、最多 `4` 首**，严禁短片强塞多首）；\n"
            + "     * 平时日常铺垫留白、**仅在四大情绪高潮节点**（极度悲伤/剧情反转/温馨感人/特别喜悦）切入配乐；\n"
            + "     * **人物口播段（含结尾口播）绝对零背景音乐**（前一段高潮配乐的 `end_s` 必须早于口播起始时间并提前淡出归零）；\n"
            + "     * 音量按 **60% 轻柔克制标准**（FFmpeg 线性 `0.08~0.11`，悲伤/温馨 `0.08~0.10`，反转/喜悦硬上限 `≤ 0.12`，**严禁误填线性 `0.60`**）+ `ducking: true`；\n"
            + "     * 优先按 `bgm_config.bgm_tracks` 中各幕已落盘的 `bgm_path` 写入对应高潮区间；若仅有单首 `bgm_config.bgm_path` 且 `mode == \"library\"`，仅在高潮区间写入该曲；若 `mode == \"ai_auto_library\"`，先调用 `flowcue_list_bgm_library` 严格按 `bgm_track_budget` 挑选对应数量的本地高潮纯音乐填入 `bgm_tracks`（幕间留白或 `0.8~1.5s` 柔和淡出）。\n"
            + "   - 每个 `clips[i]` 支持：`source`（视频路径或文件名）、`role`（`story` 或 `oral`）、`trim` (`[start_s, end_s]`) / `trims` / `exclude_ranges`、`mute`、`gain_db`、`auto_lufs`、`fade_in_s`、`fade_out_s`、`blur_boxes` (`[[t0, t1, x, y, w, h, sigma]]`，支持 `0..1` 归一化坐标)。\n"
            + "4. **提交本地 GPU 极速渲染**：调用 **`flowcue_submit_story_edit_plan`** 提交 `edit_plan`，拿到 `job_id` 后轮询 **`flowcue_get_story_edit_job`** 直至渲染完成（`status == 'completed'` 或 `'failed'`）。\n"
            + "5. **收尾清理与汇报**：删除临时抽帧目录 `merged/_tmp_check/`（如有），调用 `flowcue_refresh_ui({})`，汇报最终成片路径、总时长、使用编码器与各段响度均衡结果（无需在渲染后批量读取多张大图）。\n"
            + atlas_block
        )

    if stage == STAGE_DISTILL_ATLAS_CARD:
        distill = ctx.get("distill_request") if isinstance(ctx.get("distill_request"), dict) else {}
        d_cat = str(distill.get("category") or "auto").strip()
        d_hint = str(distill.get("title_hint") or "").strip()
        d_ref_url = str(distill.get("ref_url") or "").strip()
        d_notes = str(distill.get("notes") or "").strip()
        d_media = list(distill.get("media_paths") or [])
        media_line = ", ".join(str(p) for p in d_media) if d_media else "（无本地多媒体附件）"
        opt_skills_block, opt_skills = _build_stage_skills_block(
            STAGE_DISTILL_ATLAS_CARD, eff_cfg, optional_when_empty=True
        )
        skills_header_section = (
            f"### 本环节指定技能\n{opt_skills_block}\n" if opt_skills else ""
        )
        is_auto_cat = d_cat.lower() in ("", "auto")
        cat_desc = (
            "auto（自动横向识别并拆解原片中有 S/A 级复用价值的全部板块，精选 2~6 张正交技法卡）"
            if is_auto_cat
            else f"`{d_cat}`（聚焦该板块提炼 1~2 张高纯度技法卡）"
        )
        index_call = (
            "flowcue_list_atlas_index()"
            if is_auto_cat
            else f'flowcue_list_atlas_index(category="{d_cat}")'
        )
        return (
            header
            + f"- 创作图鉴根目录：{atlas_root_dir or '（请先调用 flowcue_list_atlas_index 获取）'}\n"
            + "\n## 本次目标：AI 一键提炼参考素材并图文入库「📚 创作图鉴」独立方法论卡牌\n"
            + skills_header_section
            + "1. **下载与视觉拆解输入素材**：\n"
            + f"   - **目标板块策略**：{cat_desc}\n"
            + f"   - **主题提示**：{d_hint or '（请AI拟定精准干练的方法论卡牌标题）'}\n"
            + f"   - **参考视频/网页链接**：{d_ref_url or '（未单独填写；如笔记中有链接也可一并提取）'}\n"
            + f"   - **参考说明 / 笔记**：\n{d_notes or '（无）'}\n"
            + f"   - **本地参考图片/视频路径**：{media_line}\n"
            + "   - **一键下载与脚本拆解**：若存在参考视频链接（`d_ref_url` 或笔记中的链接），立即调用 **`flowcue_download_ref_video(ref_url=\"...\", target_dir=\"%TEMP%\\\\flowcue_atlas_work\\\\<short_id>\")`** 下载规范化 MP4；随后对视频运行本环节技能配套脚本 `scripts/atlas_video_distill.py --mode inspect` 生成轻量 JPG 览片接触表并用 `read_file` 查看（单轮最多读 2 张 JPG，**严禁直接 read_file 读取 `.mp4`**）；若是多张本地图片，用 `--mode image-slide` 合成素材幻灯片。\n"
            + f"2. **查重与去剧情化筛选**：调用 `{index_call}` 检查现有图鉴库。必须剥离具体人名与一次性剧情，每张卡仅沉淀单一可复用技法（如与现有卡牌高度重合则传 `card_id` 增量升级素材与正文，绝不新建重复废卡）。\n"
            + "3. **逐卡提炼字段并截取封面 + 素材幻灯片**：\n"
            + "   - 每张卡精选 2~5 个黄金时间点（第 1 个为最佳 Hero 封面），运行 `scripts/atlas_video_distill.py --mode extract` 产出 `[01_cover, 02_storyboard_slide, 03_frame...]` 作为 `media_paths`；\n"
            + "   - `summary`: 一句话核心亮点与适用剧情桥段（含核心解决的问题）；\n"
            + "   - `core_principles`: 给创作/出图/分镜 AI 看的 5 条编号可执行规范（含推荐焦段、色温、反应延迟、切点及 FlowCue 五大引擎分工与 Dola 合规护栏）；\n"
            + "   - `prompt_blueprint`: 可直接套用的英文/结构化提示词模板骨架；\n"
            + "   - `pitfalls`: 常见翻车避坑禁忌数组；\n"
            + "   - `target_stages`: 从 `[\"script\", \"assets\", \"keyframes\", \"video_prompt\", \"review\"]` 中精准勾选适用阶段。\n"
            + "4. **调用 MCP 入库并清理缓存**：对每张卡牌立即调用 **`flowcue_save_atlas_card`**（传入 `media_paths` 与 `source_url`，使软件自动复制到卡牌目录并生成封面），全部完成后调用 `flowcue_refresh_ui(scope=\"atlas\")`、运行 `--mode cleanup` 清理临时目录，并汇报所有新建/更新卡牌 ID、别名与要点摘要。\n"
        )

    if stage == STAGE_PROJECT_SELECT_PRESETS:
        ws_id = str(ctx.get("workspace_id") or "").strip()
        proj_id = str(ctx.get("project_id") or project_name).strip()
        user_note = str(ctx.get("user_note") or "").strip()
        skills_block, _ = _build_stage_skills_block(STAGE_PROJECT_SELECT_PRESETS, eff_cfg)
        note_line = f"- 用户补充要求：{user_note}\n" if user_note else ""
        batch_projects = [
            p for p in (ctx.get("projects") or [])
            if isinstance(p, dict) and str(p.get("project_id") or "").strip()
        ]
        if len(batch_projects) > 1:
            proj_lines = []
            for idx, bp in enumerate(batch_projects, start=1):
                bp_id = str(bp.get("project_id") or "").strip()
                bp_dir = str(bp.get("project_dir") or "").strip()
                proj_lines.append(f"   {idx}. `{bp_id}`" + (f"  （目录：`{bp_dir}`）" if bp_dir else ""))
            proj_block = "\n".join(proj_lines)
            return (
                header
                + f"- 所属口播工作区 ID：`{ws_id or '（默认当前工作区）'}`\n"
                + f"- 本次打包处理项目总数：**{len(batch_projects)} 个**（单队列一次全部完成，绝不遗漏任何一个）\n"
                + note_line
                + "\n## 本次目标：一次性为以下全部勾选的口播视频项目批量选择最佳提示词模板、运镜预设与分句配图\n"
                + skills_block
                + f"2. **待处理的 {len(batch_projects)} 个项目清单（请按顺序全部完成，切勿只做第一个）**：\n"
                + proj_block + "\n"
                + "3. 高效执行流程：\n"
                + "   - 先调用 **一次** `flowcue_list_presets()` 获取当前所有可用的提示词模板预设（templates）与运镜预设（motions）；\n"
                + f"   - 随后针对上方全部 {len(batch_projects)} 个项目逐一（或小批并行）调用：\n"
                + f"     • `flowcue_get_project_detail(project_id=\"<项目ID>\", workspace_id=\"{ws_id}\")`\n"
                + f"     • `flowcue_list_project_images(project_id=\"<项目ID>\", workspace_id=\"{ws_id}\")`（必要时按技能要求用 `read_file` 核查图片）；\n"
                + "   - 严格按照本环节技能规范，为**每一个**项目选定项目级统一模板 `selected_template_id`、统一运镜 `selected_motion_id` 及各分句 `index` 对应的 `template_id`、`motion_id`、`image_name`（仅使用该项目中真实存在的图片文件名，绝不编造）；\n"
                + f"   - 每完成一个项目的匹配，立即调用 `flowcue_update_project_segments(project_id=\"<项目ID>\", workspace_id=\"{ws_id}\", selected_template_id=..., selected_motion_id=..., segment_updates=[...])` 写回落盘。\n"
                + f"4. 全部 {len(batch_projects)} 个项目写回保存完成后，调用一次 `flowcue_refresh_ui({{}})` 通知桌面端刷新，并用简洁清单汇报这 {len(batch_projects)} 个项目各自的预设与配图结果。\n"
            )
        return (
            header
            + f"- 所属口播工作区 ID：`{ws_id or '（默认当前工作区）'}`\n"
            + f"- 口播项目 ID：`{proj_id}`\n"
            + note_line
            + "\n## 本次目标：为口播视频项目自动选择最佳提示词模板、运镜预设与分句配图\n"
            + skills_block
            + "2. 立即并行调用以下 FlowCue MCP 工具拉齐全部上下文：\n"
            + "   - `flowcue_list_presets()`：获取当前所有可用的提示词模板预设（templates）与运镜预设（motions）；\n"
            + f"   - `flowcue_get_project_detail(project_id=\"{proj_id}\", workspace_id=\"{ws_id}\")`：获取本项目完整分句文案、当前预设状态与可用图片清单；\n"
            + f"   - `flowcue_list_project_images(project_id=\"{proj_id}\", workspace_id=\"{ws_id}\")`：核对 `downloads/` 下全部人物图片（必要时用 `read_file` 轻量抽查关键图片以精准匹配人物情绪/服装/场景）。\n"
            + "3. 严格按照本环节技能规范，为该项目选定：\n"
            + "   - 项目级统一模板 `selected_template_id` 与统一运镜 `selected_motion_id`；\n"
            + "   - 如有逐句差异化需求，为各分句 `index` 精准分配 `template_id`、`motion_id`、`image_name`（仅使用 `downloads/` 中真实存在的图片文件名，绝不编造）。\n"
            + f"4. 调用 `flowcue_update_project_segments(project_id=\"{proj_id}\", workspace_id=\"{ws_id}\", selected_template_id=..., selected_motion_id=..., segment_updates=[...])` 一次性写回保存。\n"
            + "5. 调用 `flowcue_refresh_ui({})` 通知桌面端刷新，并简明汇报所选预设与逐句匹配结果。\n"
        )

    if stage == STAGE_PROJECT_FIX_SEGMENT_TEXT:
        ws_id = str(ctx.get("workspace_id") or "").strip()
        proj_id = str(ctx.get("project_id") or project_name).strip()
        target_segments = list(ctx.get("target_segments") or [])
        user_note = str(ctx.get("user_note") or "").strip()
        skills_block, _ = _build_stage_skills_block(STAGE_PROJECT_FIX_SEGMENT_TEXT, eff_cfg)
        seg_lines = []
        for ts in target_segments:
            if not isinstance(ts, dict):
                continue
            s_idx = ts.get("index")
            s_lbl = ts.get("label") or (int(s_idx) + 1 if isinstance(s_idx, int) else "?")
            s_txt = str(ts.get("text") or "").strip()
            s_dur = ts.get("duration", "")
            seg_lines.append(f"   - 分句 #{s_lbl} (`index={s_idx}`, 当前时长={s_dur}s, 字数={len(s_txt)}): `{s_txt}`")
        seg_block = "\n".join(seg_lines) if seg_lines else "   - （请先调用 `flowcue_get_project_detail` 读取待修改分句）"
        note_line = f"- 用户修改说明 / 报错原因：{user_note}\n" if user_note else ""
        return (
            header
            + f"- 所属口播工作区 ID：`{ws_id or '（默认当前工作区）'}`\n"
            + f"- 口播项目 ID：`{proj_id}`\n"
            + note_line
            + "\n## 本次目标：修改顽固报错 / 违规的口播分句文本，并同步更新时长、提示词与分段字幕文本\n"
            + skills_block
            + "2. 待修改的目标分句如下（**仅修改指定分句，绝不无故改动其他正常分句**）：\n"
            + seg_block + "\n"
            + f"3. 立即调用 `flowcue_get_project_detail(project_id=\"{proj_id}\", workspace_id=\"{ws_id}\")` 获取完整上下文，重点读取：\n"
            + "   - 目标分句前后衔接的口播文本；\n"
            + "   - 当前项目的 `custom_srt_text`（分段字幕文本，用于后期核对与生成 SRT 字幕）。\n"
            + "4. 严格按本环节技能规则改写目标分句文本（规避 Flow 违规/敏感触发词，保持语意自然、口播顺畅、语言与上下文一致）：\n"
            + "   - **字符数、时长与提示词联动**：写回 `text` 后，FlowCue 会自动按当前模型字符规则重算 `length` 与 `duration`，并自动用新文本刷新最终生成提示词（若原句有旧 `custom_prompt` 请同步改写或传 `clear_custom_prompt: true` 以重新套用模板）；\n"
            + "   - **同步修改分段字幕文本（极其重要！）**：若项目的 `custom_srt_text` 非空，必须把其中与被改分句对应的那些单词/短语同步替换成改写后的新词（保留原有断行结构），并通过 `custom_srt_text` 参数一并提交！\n"
            + f"5. 调用 `flowcue_update_project_segments(project_id=\"{proj_id}\", workspace_id=\"{ws_id}\", segment_updates=[{{\"index\": ..., \"text\": \"...\", \"auto_recalc_duration\": true, \"clear_custom_prompt\": true}}], custom_srt_text=..., sync_spanish_text=true)` 保存。\n"
            + "6. 调用 `flowcue_refresh_ui({})` 通知界面刷新，并汇报修改前后对比（旧文本 → 新文本、字数/时长变化、以及 `custom_srt_text` 同步替换点）。\n"
        )

    if stage == STAGE_REELS_DESIGN_TITLE_CARD:
        from services.reels_card_helper import extract_canva_template_name
        ws_id = str(ctx.get("workspace_id") or "").strip()
        proj_id = str(ctx.get("project_id") or project_name).strip()
        title_brief = str(ctx.get("title_brief") or "").strip()
        title_spoken = str(ctx.get("title_spoken_text") or "").strip()
        title_cards_dir = str(ctx.get("title_cards_dir") or "").strip()
        suggested_png = str(ctx.get("suggested_title_card_path") or "").strip()
        opening_text = str(ctx.get("opening_text") or "").strip()
        canva_tpl = str(ctx.get("canva_template_name") or "").strip() or extract_canva_template_name(
            proj_id,
            col1_name=str(ctx.get("col1_name") or ""),
            col7_notes=str(ctx.get("col7_notes") or ""),
            title_brief=title_brief,
        )
        skills_block, _ = _build_stage_skills_block(STAGE_REELS_DESIGN_TITLE_CARD, eff_cfg)
        batch_cards = [
            p for p in (ctx.get("projects") or [])
            if isinstance(p, dict) and str(p.get("project_id") or "").strip()
        ]
        if len(batch_cards) > 1:
            card_blocks = []
            for idx, bc in enumerate(batch_cards, start=1):
                bc_id = str(bc.get("project_id") or "").strip()
                bc_ws = str(bc.get("workspace_id") or ws_id).strip()
                bc_tb = str(bc.get("title_brief") or "").strip()
                bc_sp = str(bc.get("title_spoken_text") or "").strip()
                bc_png = str(bc.get("suggested_title_card_path") or "").strip()
                bc_open = str(bc.get("opening_text") or "").strip()
                bc_tpl = str(bc.get("canva_template_name") or "").strip() or extract_canva_template_name(
                    bc_id,
                    col1_name=str(bc.get("col1_name") or ""),
                    col7_notes=str(bc.get("col7_notes") or ""),
                    title_brief=bc_tb,
                )
                lines = [
                    f"### 卡片 {idx}/{len(batch_cards)}：`{bc_id}`" + (f"（workspace_id=`{bc_ws}`）" if bc_ws else ""),
                    f"- **自动识别的 Canva 模板名**：`{bc_tpl or '（请从任务名称开头的 某某-某某 识别）'}`",
                    f"- **标题文案与备注 (`title_brief`)**：{bc_tb or '（请先调用 flowcue_get_project_detail 读取）'}",
                    f"- **提取的纯标题正文**：`{bc_sp or '（请从上方正文或引号中精准识别，剔除设计备注）'}`",
                    f"- **目标 PNG 保存路径（当日日期夹 YYYY-MM-DD）**：`{bc_png or (bc_id + '_title_card.png')}`",
                ]
                if bc_open:
                    lines.append(f"- **开头口播参考**：`{bc_open[:220]}`")
                card_blocks.append("\n".join(lines))
            cards_section = "\n\n".join(card_blocks)
            return (
                header
                + f"- 所属口播工作区 ID：`{ws_id or '（默认当前工作区）'}`\n"
                + f"- 当日标题卡片保存目录（YYYY-MM-DD）：`{title_cards_dir or '（按每张卡片各自目标路径保存）'}`\n"
                + f"- 本次批量制作标题卡总数：**{len(batch_cards)} 张**（单队列一次全部完成，绝不遗漏任何一张）\n"
                + "\n## 本次目标：在同一次会话中，使用 Canva MCP 批量设计并导出全部 1080×1920 透明背景 PNG 标题卡片并回写 FlowCue\n"
                + skills_block
                + f"2. **待制作的 {len(batch_cards)} 张标题卡片明细（请全部制作完成并逐一回写）**：\n\n"
                + cards_section + "\n\n"
                + "3. 批量高效执行要求：\n"
                + "   - **Canva 模板自动匹配规则**：用户今后通常只填标题文案而不再手写模板名；请直接依据每张卡片的**「自动识别的 Canva 模板名」**（提取自任务名开头的 `某某-某某`，如 `小溪-黑框男`、`苏兰-神父`，已剔除后缀主题词与数字编号）到 Canva 主模板中查找对应页面。若第二段末尾粘连了主题词（如 `小溪-光头男埃及`），请结合 Canva 主文档现有模板页名做前缀模糊匹配（如匹配 `小溪-光头男`）；若 `title_brief` 中明确另行指定了模板名或高亮色要求，以显式指令为准。\n"
                + f"   - 严格按照本环节技能规范 + 每张卡片各自的标题文案与模板页，通过 **Canva MCP** 一次性批量排版并导出全部 **{len(batch_cards)} 张 1080×1920 透明背景 PNG 标题卡片**；\n"
                + "   - **按当天日期夹保存**：将每张最终导出的透明背景 PNG 文件精准保存到上方各自的「目标 PNG 保存路径」（已按当天日期自动定位到 `<标题卡大目录>\\YYYY-MM-DD\\`，文件名保持按任务命名；若目录尚不存在请自动创建，确保文件真实存在且为带透明通道的 PNG）；\n"
                + "   - 核对每张卡片最终使用的纯标题正文 `title_spoken_text`（不含任何设计备注，用于 FlowCue 自动对齐成片开头逐词时间轴）；\n"
                + f"   - 对全部 {len(batch_cards)} 个项目逐一调用 FlowCue MCP 工具 **`flowcue_update_project_reels_cards(project_id=\"<项目ID>\", workspace_id=\"<工作区ID>\", title_card_path=\"<实际PNG绝对路径>\", title_spoken_text=\"<纯标题文字>\")`** 回写落盘。\n"
                + f"4. 全部 {len(batch_cards)} 张卡片落盘并回写完毕后，调用一次 `flowcue_refresh_ui({{}})` 通知桌面端刷新，并汇总汇报全部 {len(batch_cards)} 张卡片使用的模板名、PNG 路径与纯标题正文。\n"
            )
        return (
            header
            + f"- 所属口播工作区 ID：`{ws_id or '（默认当前工作区）'}`\n"
            + f"- 项目 ID：`{proj_id}`\n"
            + f"- 自动识别的 Canva 模板名：`{canva_tpl or '（请从任务名称开头的 某某-某某 识别）'}`\n"
            + f"- 当日标题卡片保存目录（YYYY-MM-DD）：`{title_cards_dir or '（请在项目 merged_output/cards/ 下保存）'}`\n"
            + f"- 目标 PNG 保存路径：`{suggested_png or (proj_id + '_title_card.png')}`\n"
            + "\n## 本次目标：使用 Canva MCP 为本项目设计 1080×1920 透明背景 PNG 标题卡片并自动回写 FlowCue\n"
            + skills_block
            + "2. 本项目识别的模板与标题文案如下：\n"
            + f"   - **自动识别的 Canva 模板名**：`{canva_tpl or '（请从任务名称开头的 某某-某某 识别）'}`（从任务名开头 `某某-某某` 提取；若第二段末尾粘连主题词，请结合 Canva 模板页名做前缀模糊匹配；若 `title_brief` 另有显式模板指定则以显式为准）\n"
            + f"   - **标题文案与备注 (`title_brief`)**：\n```\n{title_brief or '（请先调用 flowcue_get_project_detail 读取）'}\n```\n"
            + f"   - **提取的纯标题正文**：`{title_spoken or '（请从上方正文或引号中精准识别，剔除设计备注）'}`\n"
            + (f"   - **开头口播参考**：`{opening_text[:260]}`\n" if opening_text else "")
            + "3. 严格按照本环节技能规范，定位对应 Canva 模板页并替换为上述标题文案，导出 **1080×1920 透明背景 PNG 标题卡片**（卡片版面位置按技能规范排版到位，用户后续在批量Reels内仍可按需微调）：\n"
            + f"   - **按当天日期夹保存**：将最终导出的透明背景 PNG 文件保存到：`{suggested_png or title_cards_dir}`（已定位至当日 `YYYY-MM-DD` 子目录且文件名保持按任务命名；若目录尚不存在请先创建，确保文件存在且为真实带透明通道的 PNG）。\n"
            + "4. 核对最终卡片上实际使用的纯标题正文 `title_spoken_text`（不含任何设计备注，用于 FlowCue 自动对齐成片开头逐词时间轴计算卡片结束秒数）。\n"
            + f"5. 立即调用 FlowCue MCP 工具 **`flowcue_update_project_reels_cards(project_id=\"{proj_id}\", workspace_id=\"{ws_id}\", title_card_path=\"<实际保存的PNG绝对路径>\", title_spoken_text=\"<纯标题文字>\")`** 回写落盘。\n"
            + "6. 调用 `flowcue_refresh_ui({})` 通知桌面端刷新，并汇报匹配的 Canva 模板名、设计链接、已落盘 PNG 路径与用于时长对齐的标题正文。\n"
        )

    if stage == STAGE_QUICK_REVIEW_AI_AUDIT:
        suite_dirs = [str(s).strip() for s in (ctx.get("suite_dirs") or []) if str(s or "").strip()]
        only_unreviewed = bool(ctx.get("only_unreviewed", False))
        user_note = str(ctx.get("user_note") or "").strip()
        skills_block, _ = _build_stage_skills_block(STAGE_QUICK_REVIEW_AI_AUDIT, eff_cfg)
        suites_lines = "\n".join(f"   - `{sd}`" for sd in suite_dirs) if suite_dirs else "   - （请先调用 `flowcue_get_quick_review_items` 获取当前任务目录）"
        suites_json = json.dumps(suite_dirs, ensure_ascii=False)
        extra_note = f"- 用户附加审核说明：{user_note}\n" if user_note else ""
        return (
            header
            + f"- 待审核目录（共 {len(suite_dirs)} 套）：\n{suites_lines}\n"
            + f"- 仅审核未审片段：`{'是 (only_unreviewed=true)' if only_unreviewed else '否（复核目录内全部片段）'}`\n"
            + extra_note
            + "\n## 本次目标：逐片对视频素材进行 AI 质量审核，并写入「通过 / 待返修」标签与具体返修原因备注\n"
            + skills_block
            + "2. 立即调用 FlowCue MCP 工具拉取待审核片段清单（返回结果中包含每套的 `reference_images` 人物参考原图与 `items` 视频片段列表）：\n"
            + f"   - `flowcue_get_quick_review_items(suite_dirs={suites_json}, only_unreviewed={str(only_unreviewed).lower()})`\n"
            + "3. 严格按照本环节绑定的视频审核技能（默认 `口播视频视觉质检`），先核对 `reference_images` 中的原始人物面貌/发型/服装标准，再使用技能脚本批量抽帧拼图**逐个片段**检查所有关键缺陷与左右方向一致性：\n"
            + "   - **审核通过**的片段（无明显硬伤，极细微不易察觉的瑕疵放行）：标记 `status=\"approved\"`、`flip_suggested=false`，`note` 可留空；\n"
            + "   - **仅左右镜像方向反了的片段**（画面本身无其他畸变，但人物朝向/麦夹/领带/道具位置与本套绝大多数片段或参考图镜像相反）：标记 `status=\"rework\"`、`flip_suggested=true`，并在 `note` 中写明 `左右镜像相反（如麦克风/服装方向与多数片段相反），建议左右翻转修复`（用户可在界面一键水平翻转）；\n"
            + "   - **存在明显视觉硬伤需返修**的片段（脸/眼/发型/服装突变、话筒或手中道具悬空/消失、人物穿模讲台或头与屏幕重合、舞台/观众穿帮、明显多指/黑屏/花屏/乱码等）：标记 `status=\"rework\"`，**必须在 `note` 字段中写明具体缺陷类型与大致秒数**（例如：`第 2.5s 手中话筒悬空消失；第 4.0s 人物肩部穿过讲台`）；\n"
            + "   - 绝不可编造未检查过的片段，也不要删除或覆写原始视频文件。\n"
            + "4. 每完成一套（或全部完成后），立即调用 FlowCue MCP 工具写回落盘：\n"
            + "   - `flowcue_save_quick_review_results(results=[{\"suite_dir\": \"<套目录绝对路径>\", \"item_key\": \"<相对路径或文件名>\", \"status\": \"approved\"|\"rework\", \"flip_suggested\": false|true, \"note\": \"<待返修具体原因或空>\"}, ...])`\n"
            + "5. 全部写回完毕后，调用 `flowcue_refresh_ui({\"scope\": \"quick_review\"})` 通知桌面端立即刷新标签与筛选统计，并用清晰清单汇报总审核条数、`✅ 通过` 数、`🔧 待返修` 数、`🔄 建议翻转` 数以及每条异常片段的原因。\n"
        )

    if stage == STAGE_QUICK_REVIEW_AI_REWORK:
        suite_dir = str(ctx.get("suite_dir") or project_dir or "").strip()
        if not suite_dir:
            sdirs = [str(s).strip() for s in (ctx.get("suite_dirs") or []) if str(s or "").strip()]
            suite_dir = sdirs[0] if sdirs else ""
        item_keys = [str(k).strip() for k in (ctx.get("item_keys") or []) if str(k or "").strip()]
        user_note = str(ctx.get("user_note") or "").strip()
        skills_block, _ = _build_stage_skills_block(STAGE_QUICK_REVIEW_AI_REWORK, eff_cfg)
        keys_arg = f", item_keys={json.dumps(item_keys, ensure_ascii=False)}" if item_keys else ""
        extra_note = f"- 用户附加返修说明：{user_note}\n" if user_note else ""
        return (
            header
            + f"- 目标项目目录：`{suite_dir or '（请检查上下文目录）'}`\n"
            + (f"- 指定待返修片段数：{len(item_keys)} 条\n" if item_keys else "- 处理范围：该项目内所有已确认标记为「🔧 待返修」的片段（自动跳过仅需一键左右翻转的镜像片段）\n")
            + extra_note
            + "\n## 本次目标：将已确认待返修的视频安全移入项目根目录「返修/」腾出空位，并按审核备注为对应分句追加精准英文防穿帮限定词\n"
            + skills_block
            + "2. **第一步（安全归档腾位）**：立即调用 FlowCue MCP 工具将确认待返修的废片移入 `<项目根目录>/返修/`：\n"
            + f"   - `flowcue_archive_rework_videos(suite_dir={json.dumps(suite_dir, ensure_ascii=False)}{keys_arg}, skip_flip_only=true)`\n"
            + "   - 该工具会自动安全移动废片并保留原片备查（绝不删文件、绝不破坏其他已通过片段的审核状态），并在返回结果中给出 `workspace_id`、`project_id` 以及每条归档视频精确匹配的 `matched_segments`（含 `index`、`segment_key`、`review_note`、`text`、`effective_prompt`、`existing_rework_constraints`）。\n"
            + "3. **第二步（不动预设、不动模板、不动台词，精准追加英文防穿帮限定词）**：\n"
            + "   - 严格遵循本环节技能规范，逐条阅读 `matched_segments` 中的 `review_note`（审核发现的具体穿帮问题）；\n"
            + "   - **绝对禁止修改**分句的 `template_id`（提示词模板）、`motion_id`（运镜预设）和 `text`（西语口播台词），也不要重写整段提示词覆盖模板；\n"
            + "   - 仅针对每条待返修分句的具体视觉缺陷，编写简洁、强物理锚定的**正向英文视觉限定词（25~55 英文词）**，写入 `rework_constraints` 字段（如该句之前已有 `existing_rework_constraints`，请合并去重保留有效约束，避免无限堆叠变长）；\n"
            + "   - 调用 `flowcue_update_project_segments(project_id=\"<project_id>\", workspace_id=\"<workspace_id>\", segment_updates=[{\"index\": <index>, \"rework_constraints\": \"<English visual constraints>\"}, ...])` 保存落盘（FlowCue 导出任务与全局托管时会自动将其追加到最终提示词末尾）。\n"
            + "4. 若某套不属于口播项目（无 `metadata.json` / `project_id` 为空），仅完成第 2 步归档腾位并汇报归档清单即可。\n"
            + "5. 全部完成后调用 `flowcue_refresh_ui({\"scope\": \"all\"})` 刷新桌面端，并汇总列出：归档到 `返修/` 的视频清单、跳过的仅镜像翻转片段（如有）、以及每个分句追加的英文防穿帮限定词。\n"
        )

    if stage == STAGE_MUSE_FAST_SKELETON:
        from services.muse_sheet_service import _ps_quote
        script_path = str(ctx.get("script_path") or "").strip()
        result_path = str(ctx.get("result_path") or "").strip()
        sheet_id = str(ctx.get("sheet_id") or "").strip()
        sheet_tab = str(ctx.get("sheet_tab") or "Muse快派").strip()
        item_count = int(ctx.get("item_count") or 0)
        ps_script = _ps_quote(script_path)
        return (
            header
            + f"- 目标 Google 表格 ID：`{sheet_id}`（分页：`{sheet_tab}`）\n"
            + f"- 预计写入骨架行数：{item_count} 条（0 图片上传，纯 10 列极简骨架）\n"
            + f"- 预生成执行脚本：`{script_path}`\n"
            + f"- 结果 JSON：`{result_path}`\n\n"
            + "## 本次目标（2 步极速完成）\n"
            + "### 第 1 步：运行预生成脚本写入极简骨架行\n"
            + "```powershell\n"
            + f"powershell -NoProfile -ExecutionPolicy Bypass -File {ps_script}\n"
            + "```\n"
            + "### 第 2 步：核验结果 JSON 并简洁汇报\n"
            + f"- 用 `read_file` 读取 `{result_path}`，确认 `ok == true`、`written_count` 与 `row_map`。\n"
            + "- 简洁回复写入行数与行号范围即可，无需修改其他分页或上传任何图片。\n"
        )

    if stage == STAGE_MUSE_SHEET_SUBMIT:
        from services.muse_sheet_service import _ps_quote, build_batch_upload_ps1_snippet
        manifest_path = str(ctx.get("manifest_path") or "").strip()
        script_path = str(ctx.get("script_path") or "").strip()
        project_dir_s = str(ctx.get("project_dir") or "").strip()
        sheet_id = str(ctx.get("sheet_id") or "").strip()
        sheet_tab = str(ctx.get("sheet_tab") or "故事视频").strip()
        drive_root_id = str(ctx.get("drive_root_id") or "").strip()
        result_path = str(ctx.get("result_path") or "").strip()
        aux_dir = str(ctx.get("aux_dir") or "").strip()
        item_count = int(ctx.get("item_count") or 0)
        project_count = int(ctx.get("project_count") or 1)
        project_names = [str(p).strip() for p in (ctx.get("project_names") or []) if str(p or "").strip()]
        total_images = int(ctx.get("total_images") or 0)
        unique_upload_images = int(ctx.get("unique_upload_images") or total_images)
        reused_images = int(ctx.get("reused_images") or 0)
        void_count = int(ctx.get("void_count") or 0)
        assign_mode = "open_pool" if str(ctx.get("assign_mode") or "").strip().lower() == "open_pool" else "auto_assign"
        assign_desc = (
            "**自动分配在岗组员（`auto_assign`）**：读取脚本导出的轻量「人员表」与「授权与测试」及 `active_workload`，按负载均衡仅回填新增行范围的 `分配给（Muse）` 列（及 `进度=已分配`），并发布「重要通知」提醒副组长；若暂无可用组员则保留脚本已写好的 `进度=待领取`。"
            if assign_mode == "auto_assign"
            else "**开放抢单池（`open_pool`）**：脚本已将新增行直接写成 `分配给（Muse）=''`、`进度=待领取`，你只需核验结果并发布 1 条合并「重要通知」（如存在该分页）。"
        )
        ps_sid = _ps_quote(sheet_id)

        # 新版联合批次 + 软件预生成确定性脚本模式（零并发抢行、极省 AI 额度！）
        if script_path:
            ps_script = _ps_quote(script_path)
            assign_ops_path = str(Path(aux_dir) / "assign_notice_ops.json") if aux_dir else str(Path(script_path).parent / "aux" / "assign_notice_ops.json")
            ps_assign_ops = _ps_quote(assign_ops_path)
            proj_list_str = "、".join(project_names[:6]) + (f" 等 {len(project_names)} 个项目" if len(project_names) > 6 else "")
            step3_block = (
                "### 第 3 步：仅做轻量 AI 派人 + 发「重要通知」（严禁重读完整任务表！）\n"
                f"- 当前模式：`{assign_mode}`。\n"
                "- 用 `read_file` 仅读取结果 JSON 中 `aux_files.members`（`人员表`）、`aux_files.auth`（`授权与测试`）与 `aux_files.notices`（`重要通知`）；**在手任务数直接用结果 JSON 里的 `active_workload`**，绝不重新读取主任务表全文！\n"
                "- 从 `members.json`（按表头名称定位 `Muse名称 / 角色 / 状况 / 负责板块 / 最后巡检时间`）收集：\n"
                "  1. **在岗副组长名单**：`角色` 含 `副组长` 且 `状况 == 在岗`；\n"
                "  2. **可用候选组员**：`角色` 含 `成员`、`状况 == 在岗`、`负责板块` 含 `故事视频`（若 0 人，再尝试包含在岗且负责 `故事视频` 的 `副组长`）；若 `auth.json` 有有效数据行，进一步要求该成员 `授权测试结论` 以 `通过` 开头。\n"
                "- 按 `(active_workload 升序, 最后巡检时间 降序)` 为 `written_rows`（行号 `appended_start_row..appended_end_row`）轮询分配（每分 1 条该成员负载 +1）。\n"
                f"- 生成 1 份轻量 `{assign_ops_path}`（全部 `\"value_input\": \"RAW\"`），仅包含：\n"
                "  1. 若有可用组员：仅批量回填 `col_letters.assigned_to`（如 G 列 `分配给（Muse）`）与 `col_letters.status_raw`（如 J 列 `进度` 改为 `已分配`）对应的 `appended_start_row..appended_end_row` 单列块；**若 0 名可用组员，不改任务表**（脚本已自动写好 `待领取`）；\n"
                "  2. 若 `notices.json` 存在表头，在末尾下一空行追加 1 条合并通知：`发布时间`=`YYYY-MM-DD HH:MM`、`重要级别`=`重要`、`发布人`=`组长（FlowCue）`、`通知内容` 汇总本次全部项目名、`written_count`（含返修条数）、分配明细（或兜底抢单池说明），并提醒在岗 `副组长` 巡逻盯盘。\n"
                f"- 用 1 条命令执行写回：`gsheets mutate batch {ps_sid} -f {ps_assign_ops} --value-input RAW`\n\n"
                if assign_mode == "auto_assign"
                else
                "### 第 3 步：发合并「重要通知」（任务行已是 `待领取` 抢单池，无需改任务表！）\n"
                f"- 当前模式：`{assign_mode}`。脚本已将全部新增行写入 `分配给（Muse）=''`、`进度=待领取`。\n"
                "- 读取结果 JSON 中 `aux_files.members`（提取在岗 `副组长` 名单）与 `aux_files.notices`；若 `重要通知` 分页存在表头，生成 1 份只含 1 行新增通知的 `{assign_ops_path}`（汇总全部项目、总条数、返修条数，提醒各位在岗成员前往抢单池双读认领，并提醒在岗 `副组长` 巡逻盯盘），用 1 条命令写入：`gsheets mutate batch {ps_sid} -f {ps_assign_ops} --value-input RAW`（若无 `重要通知` 分页则直接跳过）。\n\n"
            )
            return (
                header
                + f"- 联合提交清单 JSON：`{manifest_path}`\n"
                + f"- 本次合并范围：{project_count} 个项目（{proj_list_str or project_name}），共 {item_count} 条 Muse 分镜（参考图共 {total_images} 张：预计新传 {unique_upload_images} 张 / 哈希复用 {reused_images} 张；需作废旧行 {void_count} 条）\n"
                + f"- 软件预生成一键执行脚本：`{script_path}`\n"
                + f"- 执行结果 JSON：`{result_path}`\n"
                + f"- 目标 Google 表格 ID：`{sheet_id}`（工作表：`{sheet_tab}`）\n"
                + f"- Google Drive 参考图上传根目录 ID：`{drive_root_id}`\n"
                + f"- 派单分配模式：{assign_desc}\n"
                + "\n## 本次目标（3 步极简执行 · 全部确定性上传与写表均已由软件脚本封装！）\n"
                + "- **严禁**拆成多次上传图片或手写重写 21 列数据脚本——软件已将全部项目打包进同一份联合清单与自包含 PowerShell 脚本，直接运行即可零竞态完成上传与批量写表。\n"
                + "- 严禁修改表格或云端目录的公开共享权限；若 `gdrive`/`gsheets` 提示需授权或权限确认，请按内置 `gdrive`/`gsheets` `SKILL.md` 规范处理后重跑脚本（脚本 100% 幂等，不会重复上传或写重行）。\n\n"
                + "### 第 1 步：单次运行软件预生成的批量上传与写表脚本\n"
                + "- 在 1 次终端调用中直接运行：\n"
                + "```powershell\n"
                + f"powershell -NoProfile -ExecutionPolicy Bypass -File {ps_script}\n"
                + "```\n"
                + "- 该脚本会自动完成：在线实表去重 → `gdrive mutate upload` 按 SHA-256 去重批量传图与创建项目 `上传目录ID` → 将返修旧行标为 `已作废（返修替换）` → 一次性 `gsheets mutate batch --value-input RAW` 写入全部项目的 21 列新行（默认 `进度=待领取`）→ 导出轻量 `members.json`/`auth.json`/`notices.json` 与 `active_workload` → 落盘结果 JSON。\n\n"
                + "### 第 2 步：核验脚本执行结果\n"
                + f"- 用 `read_file` 读取 `{result_path}`，核对 `ok == true`、`uploaded_count`、`reused_image_count`、`written_count`、`voided_count`、`skipped_live_count`、`appended_range` 与 `written_rows`。\n"
                + "- 若 `written_count == 0`（全部已在表跳过），**跳过第 3 步（不要发空通知）**，直接进入第 4 步汇报！\n\n"
                + step3_block
                + "### 第 4 步：刷新桌面端并简洁汇报\n"
                + "- 调用 `flowcue_refresh_ui({\"scope\": \"story\"})`（若 MCP 可用）。\n"
                + "- 用简洁中文汇总：涉及项目数、成功写入/在线跳过/作废旧行条数、新上传/复用图片张数、写入行范围（`appended_range`）、成员分配明细（或抢单池状态）以及是否已发「重要通知」提醒副组长。\n"
            )

        # 兼容旧版单项目直接传入 context（无 script_path 时保留原有内联执行模板）
        tmp_dir = str((Path(project_dir_s) / ".muse_sync_tmp")) if project_dir_s else str(Path(manifest_path).parent / ".muse_sync_tmp")
        skip_ids_path = str(Path(tmp_dir) / "skip_ids.json")
        upload_map_path = str(Path(tmp_dir) / "upload_map.json")
        ops_path = str(Path(tmp_dir) / "sheet_ops.json")
        ps1_snippet = build_batch_upload_ps1_snippet(manifest_path, skip_ids_path, upload_map_path)
        ps_tmp = _ps_quote(tmp_dir)
        ps_rng_story = _ps_quote(f"{sheet_tab}!A1:Z2000")
        ps_ops = _ps_quote(ops_path)
        return (
            header
            + f"- 提交清单 JSON：`{manifest_path}`（共 {item_count} 条待提交 Muse 分镜）\n"
            + f"- 目标 Google 表格 ID：`{sheet_id}`\n"
            + f"- 目标工作表（分页）名：`{sheet_tab}`\n"
            + f"- Google Drive 参考图上传根目录 ID：`{drive_root_id}`\n"
            + f"- 派单分配模式：{assign_desc}\n"
            + f"- 临时同步目录：`{tmp_dir}`（完成后清理）\n"
            + f"- 执行结果回写 JSON：`{result_path or '（无需落盘，终端汇总即可）'}`\n"
            + "\n## 本次目标（完整 4 步派单闭环 · 极省 AI 额度！）\n"
            + "请严格用 **4 轮极简命令** 完成：**① 批量读表 → ② 一条 Shell 循环脚本传完所有参考图 → ③ Python 生成表头驱动 `sheet_ops.json`（含去重/返修作废/自动派人/重要通知+提醒副组长）→ ④ 一次 `gsheets mutate batch` 写表并校验**。\n"
            + "- **⚠️ OAuth 代理硬约束**：`gsheets` 与 `gdrive` **必须直接写在 Shell 命令文本中**（例如直接内联在 PowerShell `foreach` 循环里），**严禁**嵌在 Python `subprocess.run` 中调用，否则可能无法走插件 OAuth 代理而报 `invalid_grant`！\n"
            + "- **⚠️ 严禁逐张单独调工具上传图片！** 全项目所有参考图必须在第 2 步的**同一条** PowerShell 循环命令中一次性上传完毕。\n"
            + "- **⚠️ 严禁硬编码列字母（A/B/J/K/M/P）！** 所有分表读写均**按表头名称**（去除括号说明后匹配）动态定位列，绝不覆盖用户自定义列，也绝不修改表格或云端目录的公开共享权限。\n\n"
            + "### 第 1 步：读技能/清单 + 一次性批量读取协同分表\n"
            + f"- 先用 `read_file` 阅读内置 `gdrive` 与 `gsheets` 技能的 `SKILL.md` 及 `{manifest_path}`。\n"
            + "- 用**同一条** PowerShell 命令（设置 UTF-8 编码）把以下 5 个分页直接导出为 JSON 存入临时目录（若某个辅助分页不存在，忽略该报错继续）：\n"
            + "```powershell\n"
            + "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; $OutputEncoding = [System.Text.Encoding]::UTF8\n"
            + "$utf8 = New-Object System.Text.UTF8Encoding($false)\n"
            + f"New-Item -ItemType Directory -Force -Path {ps_tmp} | Out-Null\n"
            + f"function _Dump($rng, $fn) {{ $r = gsheets readonly read {ps_sid} $rng --json 2>$null; if ($LASTEXITCODE -eq 0 -and $r) {{ [System.IO.File]::WriteAllText((Join-Path {ps_tmp} $fn), ($r -join \"`n\"), $utf8) }} else {{ [System.IO.File]::WriteAllText((Join-Path {ps_tmp} $fn), '[]', $utf8) }} }}\n"
            + f"_Dump {ps_rng_story} 'story.json'\n"
            + "_Dump '人员表!A1:M500' 'members.json'\n"
            + "_Dump '授权与测试!A1:M500' 'auth.json'\n"
            + "_Dump '重要通知!A1:F200' 'notices.json'\n"
            + "_Dump '总控看板!A1:D30' 'dashboard.json'\n"
            + "Write-Host 'DUMP_DONE=1'\n"
            + "```\n"
            + f"- 用一小段 Python 对比 `story.json` 与清单，找出 `子任务编号`（或 `任务ID`）已存在且 `进度`（或 `状态`）不含 `作废` 的 `task_id`，写成 JSON 数组存入 `{skip_ids_path}`（若全为新单写 `[]`），同时打印还需上传的条数。\n\n"
            + "### 第 2 步：一条 PowerShell 循环脚本批量上传全部参考图（省 85%+ 额度）\n"
            + "- **若全部已被跳过则直接跳过本步**；否则将下方完整脚本**直接粘贴进单次 PowerShell 命令**执行（不要拆成多次，也不要用 Python `subprocess`；若某项有 `reuse_ref_images_text`/`reuse_folder_url` 或目标夹已有同名文件会自动跳过复用）：\n"
            + "```powershell\n"
            + ps1_snippet
            + "\n```\n\n"
            + f"### 第 3 步：用 Python 计算派单分配并生成 `{ops_path}`（全部 `RAW` 模式）\n"
            + "编写并运行一段 Python 脚本读取 `manifest`、`story.json`、`members.json`、`auth.json`、`notices.json`、`dashboard.json` 与 `upload_map.json`，严格按以下规则生成 `gsheets mutate batch` 的 `ops` 列表（**每条 write 均设 `\"value_input\": \"RAW\"`**，彻底防止多行提示词逗号串列或开头 `=` 报错）：\n"
            + f"1. **表头定位（`{sheet_tab}`）**：\n"
            + "   - 若 `story.json` 为空，先追加一条 write 把 `manifest['default_headers']`（21 列标准「故事分镜任务」表头）写入第 1 行；\n"
            + "   - 否则在前 10 行定位包含 `子任务编号/任务ID` 与 `进度/状态` 的表头行，按**去除括号说明后的主名称**构建 `字段 -> 列字母` 映射（缺失列直接跳过，绝不覆写用户自定义列）。\n"
            + "2. **返修旧行作废（绝不删行）**：\n"
            + "   - 对每个含 `supersede_task_id` 的新项，找到 `子任务编号 == supersede_task_id` 的旧行号 `r`，生成精确单格 write：把 `进度`（或 `状态`）改为 `已作废（返修替换）`，并在 `返修历史归档`（或 `不合格问题`/`失败/备注`）追加 `已被 <task_id> 替换`。\n"
            + "3. **成员负载均衡分配**：\n"
            + f"   - 当前模式：`{assign_mode}`。\n"
            + "   - **先收集在岗副组长名单**：从 `members.json`（按表头定位 `Muse名称 / 角色 / 状况`）找 `角色` 含 `副组长` 且 `状况 == 在岗` 的人员（供第 5 步重要通知提醒）。\n"
            + "   - 若 `assign_mode == 'auto_assign'`：\n"
            + "     * 从 `members.json` 筛选：`角色` 含 `成员`、`状况 == 在岗`、`负责板块` 含 `故事视频`（若 0 人，再尝试包含在岗且负责 `故事视频` 的 `副组长`）；\n"
            + "     * 若 `auth.json` 存在且含有效数据行，进一步要求该成员在 `授权与测试` 的 `授权测试结论` 以 `通过` 开头；\n"
            + "     * 统计 `story.json` 中每位候选成员当前名下有效未完数（`分配给` 或 `领取人` 为该成员，且 `进度` 为 `已分配/进行中/生成中/待修改`）；\n"
            + "     * 将新提交分镜按 `(当前在手任务数升序, 最后巡检时间降序)` 轮询分配（每分 1 条该成员计数 +1），写入 `分配给（Muse）= 成员名`、`进度 = 已分配`；\n"
            + "     * **若筛选出 0 名可用成员**：自动兜底 `分配给（Muse）= ''`、`进度 = 待领取`，并记录兜底原因。\n"
            + "   - 若 `assign_mode == 'open_pool'`：`分配给（Muse）= ''`、`进度 = 待领取`。\n"
            + "4. **追加新任务行**（从 `story.json` 末尾下一空行 `next_row` 起，只写有值的列，其余留空给 Muse/组长）：\n"
            + "   - `子任务编号`/`任务ID` ← `task_id`；`所属故事主任务`/`项目名` ← `project_name`；`段落类型` ← `segment_type`；`时长(秒)` ← `str(duration)`；\n"
            + "   - `参考图链接清单` ← 若复用则填 `reuse_ref_images_text`，否则按 `upload_map[tid]['files']` 顺序拼成 `@image1(文件名): <url>\\n@image2(文件名): <url>`（若仅有旧版 `素材链接`/`图序清单` 列，则分别填 `folder_url` 与 `image_order_text`）；\n"
            + "   - `完整视频提示词`/`提示词` ← 完整 `prompt`（绝不截断/改写）；`分配给` ← 分配结果；`进度`/`状态` ← `已分配` 或 `待领取`；\n"
            + "   - `标准对白文案` ← `standard_dialogue`；`剪辑备忘` ← `edit_memo`；若 `notes` 非空且为返修写入 `不合格问题`（旧版表写 `注意事项`）；\n"
            + "   - 若表中存在 `上传目录ID` 列且从 `dashboard.json` 读到了老板填的成品上传根目录有效 Drive Folder ID，则填入纯 Folder ID（勿填 URL），否则留空；\n"
            + "   - 若表中存在可选列 `分镜名`/`轮次`/`尺寸`/`指定模型`/`提交时间`，按表头一并写入。\n"
            + "5. **自动发布「重要通知」并提醒副组长巡逻（仅当本次实际新增 ≥ 1 条时执行！）**：\n"
            + "   - 若 `notices.json` 存在表头（按表头定位 `发布时间/日期`、`重要级别`、`通知内容`、`发布人`），在末尾下一空行追加 1 条通知：\n"
            + "     * `发布时间`：`YYYY-MM-DD HH:MM`；`重要级别`：`重要`；`发布人`：`组长（FlowCue）`；\n"
            + "     * `通知内容`：`【新批次派单】项目「<项目名>」已发布 <N> 条 Muse 分镜（其中返修重提 <R> 条，目标分页：<sheet_tab>）。分配明细：<成员A X条 / 成员B Y条；或“暂无在岗已授权组员，已放入待领取抢单池”>。<若 assign_mode==auto_assign：请被分配到的成员立即双读确认并连续开工，严禁中途停机请示；否则：请各位在岗成员立即前往抢单池双读认领开工。>请副组长（<在岗副组长名单或“在岗副组长”>）开启巡逻盯盘，及时改派失败单、超 60 分钟未领单及超 2 小时卡单！`\n"
            + "   - *(若本次 0 条新增，**不要**发空通知刷屏！)*\n\n"
            + "### 第 4 步：一次批量写入 + 抽查核验 + 清理临时目录 + 汇报\n"
            + f"- 在 Shell 直接运行：`gsheets mutate batch {ps_sid} -f {ps_ops} --value-input RAW`（仅当 `ops` 非空时）。\n"
            + f"- 抽查读回刚写入的首尾行与 `重要通知` 最末 1 行，确认 `子任务编号` 与 `进度`、`分配给` 对齐无错位。\n"
            + (
                f"- 将结果 JSON 写入 `{result_path}`，包含 `ok`、`assign_mode`、`submitted`、`skipped`、`superseded`、`assignment_summary`、`vice_leads_notified`、`notice_posted`、`failed`；\n"
                if result_path
                else ""
            )
            + f"- 成功后删除临时目录 `{tmp_dir}`（`Remove-Item -LiteralPath {ps_tmp} -Recurse -Force -ErrorAction SilentlyContinue`）。\n"
            + "- 调用 `flowcue_refresh_ui({\"scope\": \"story\"})`（若 MCP 可用），用简洁中文汇报：成功提交/跳过/作废旧行条数、分配明细（及是否兜底抢单池）、是否已发「重要通知」并提醒副组长、失败条数（如有）。\n"
        )

    if stage == STAGE_DUET_PERSON_PROMPTS:
        ds = str(context.get("date") or datetime.now().strftime("%Y-%m-%d")).strip()
        skills_block, _ = _build_stage_skills_block(stage, agy_config)
        return (
            header
            + f"- 合拍人物任务日期夹：`{ds}`\n"
            + f"{skills_block}"
            + "## 本次目标（合拍 · 人物反应描述词与预设规划）\n"
            + "1. 先调用 `flowcue_list_duet_person_tasks(date_str=\"" + ds + "\")` 与 `flowcue_list_duet_reaction_presets()` 读取当日全部人物图片任务及已有反应预设。\n"
            + "2. 调用 `flowcue_list_atlas_index(category=\"duet_reaction\")` 查阅「📚 创作图鉴 → 😮 合拍·人物反应」板块的方法论卡牌（如有 S 级置顶卡，优先调用 `flowcue_get_atlas_card` 读取其反应微表情法则）。\n"
            + "3. 逐张查看当日人物图片（`read_file` 每次并行不超过 3 张，按人物年龄、性别、神态、构图与光线特征），为每条任务决定最佳反应策略：\n"
            + "   - 优先从已有反应预设中匹配最贴合的预设；若发现现有预设不足，可先调用 `flowcue_save_duet_reaction_preset` 新增高复用预设；\n"
            + "   - 或直接为该人物定制英文反应提示词。\n"
            + "   - **🚨 绝对铁律**：人物反应视频最终会被静音，提示词必须明确 **静默观看、严禁张嘴说话（Strictly silent reaction, NO talking, NO speaking, NO lip-syncing）**，锁定人物五官/服装/环境不变，动作克制自然、眼神聚焦屏幕方向。\n"
            + "4. 调用 `flowcue_update_duet_person_tasks(date_str=\"" + ds + "\", updates=[...])` 一次性回写每条任务的 `preset_id` / `prompt`（如需语义命名也可同步优化 `new_name`），并调用 `flowcue_refresh_ui(scope=\"duet\")`。\n"
            + "5. 简明汇总每张人物的反应定位、所用预设/定制词要点。\n"
        )

    if stage == STAGE_DUET_PLAN_AND_CARDS:
        ds = str(context.get("date") or datetime.now().strftime("%Y-%m-%d")).strip()
        pds = str(context.get("person_date") or ds).strip()
        skills_block, _ = _build_stage_skills_block(stage, agy_config)
        return (
            header
            + f"- 合拍编排日期：`{ds}`（人物视频池来源日期：`{pds}`）\n"
            + f"{skills_block}"
            + "## 本次目标（合拍 · 智能配对原视频/人物/模板 + 依据图鉴设计标题卡与电话卡）\n"
            + "1. 首先调用 `flowcue_get_duet_merge_workspace(date_str=\"" + ds + "\", person_date=\"" + pds + "\")` 一次性获取：\n"
            + "   - 用户输入的全部标题文案与电话号码清单（标题数量 = 输出合拍视频数）；\n"
            + "   - 原视频库紧凑索引（前 20 秒语音转写、标题摘要、时长、首帧截图路径、已用次数）；\n"
            + "   - 当日已生成就绪的人物反应视频池；\n"
            + "   - 48 套合拍排版模板清单、187 套 QPainter 卡片预设摘要，以及创作图鉴 4 个合拍板块索引。\n"
            + "2. **参考创作图鉴（强制查阅）**：若 `atlas_duet_index` 中存在 `duet_layout` / `duet_title_card` / `duet_phone_card` 卡牌，调用 `flowcue_get_atlas_card` 读取其版式原则、安全区与配色规范，并在参考基础上创新设计！\n"
            + "3. **原视频语义匹配与标题结束秒数精准计算**：\n"
            + "   - 根据每条用户标题的含义，从 `viral_videos` 中选出最匹配的原视频（若多条命中，优先选择历史 `use_count` 低的视频，避免总复读同一条；若确实需要复用同一原视频，必须为其分配不同的模板、不同人物和不同标题卡风格！）；\n"
            + "   - 调用 `flowcue_get_duet_viral_detail(video_id=...)` 读取逐词时间戳 `opening_words`，精确判断标题在原片中读完的秒数作为 `title_end_sec`（从 0.0s 持续至该秒数）。\n"
            + "4. **当日人物均衡分配与多样化模板搭配**：\n"
            + "   - 统计 `ready_person_videos` 数量，确保所有人物被**尽可能平均使用**（例如 20 条输出 ÷ 10 个人物 ≈ 每人 2 次）；\n"
            + "   - 合理混搭单人模板（上下分屏、斜线分屏、画中画）与双人/多人模板（如 `平行分屏·上1 / 下2`、`画中画·全屏背景 + 双小窗`）以防止画面重复；\n"
            + "   - **🚨 硬红线**：同一条视频内绝不允许重复分配同一个人！\n"
            + "5. **标题卡片与电话卡片设计（默认本地双引擎，无需等云端限流）**：\n"
            + "   - 优先使用 `flowcue_render_duet_card_png(engine=\"html\", ...)` 依据图鉴原则编写高精度 HTML/CSS/SVG（支持 `Oswald`/`Montserrat`/`Anton`/`Bebas Neue`/`Playfair Display` 等本地字体、渐变底框、局部关键词高亮、SVG WhatsApp/电话图标、精准避开分屏人脸区），输出 `1080×1920` 无损透明 PNG 并校验 `transparent_corners == True`；\n"
            + "   - 相同电话号码的电话卡可只设计渲染 1~2 款并复用其透明 PNG 路径，电话卡默认从 `30.0s` 显示至结尾（若原片不足 35s，自动适配为 55% 进度处或遵循项目规则）；\n"
            + "   - 若用户备注明确指定内置 QPainter 预设，则可设为 `mode=\"qpainter\"` + `preset` + `cfg` 微调。\n"
            + "6. 调用 `flowcue_save_duet_merge_plan(date_str=\"" + ds + "\", person_date=\"" + pds + "\", task_plans=[...])` 一次性回写全套编排与卡片路径，并调用 `flowcue_refresh_ui(scope=\"duet\")` 让用户在界面直接预览确认后一键导出。\n"
            + "7. 用清晰表格汇总每条任务的匹配原视频、合拍模板、人物分配、标题结束秒数、电话起始秒数与卡片风格说明。\n"
        )

    raise ValueError(f"未知的 Antigravity 阶段标识: {stage}")
