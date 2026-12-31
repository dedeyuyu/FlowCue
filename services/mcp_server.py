# -*- coding: utf-8 -*-
"""
Standard MCP (Model Context Protocol) JSON-RPC 2.0 stdio Server for FlowCue.
Works natively with Antigravity, Codex, Muse, Cursor, and any MCP client.
All protocol traffic uses UTF-8 on stdin/stdout; diagnostics go strictly to stderr.
"""

from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path
from typing import Callable

from services.mcp_core import FlowCueMCPCore
from version import __version__

SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)


def get_mcp_tools_schema() -> list[dict]:
    """Returns MCP tool definitions with clean Chinese+English schemas."""
    return [
        {
            "name": "flowcue_get_status",
            "description": "获取 FlowCue 当前状态：数据目录、所有项目管理工作区及路径、故事视频根目录(story_root_dir)、默认 RunningHub 模型/分辨率，以及实时界面连接状态。",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "flowcue_list_workspaces",
            "description": "列出 FlowCue 中配置的所有「项目管理」工作区 (workspace_id、名称、本地存储路径 base_path、项目数)。",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "flowcue_list_presets",
            "description": "读取 FlowCue 的提示词模板 (templates) 与运镜预设 (motions) 列表及分组信息。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["all", "template", "motion"], "default": "all"},
                    "group_id": {"type": "string", "description": "可选：按预设组合 ID 过滤"},
                    "keyword": {"type": "string", "description": "可选：按名称或正文关键词过滤"},
                },
            },
        },
        {
            "name": "flowcue_create_preset",
            "description": "新增一条提示词模板或运镜预设，并立即通知运行中的 FlowCue 界面刷新。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["template", "motion"], "description": "template=提示词模板, motion=运镜预设"},
                    "name": {"type": "string"},
                    "content": {"type": "string", "description": "提示词模板建议包含 {spanish_text} 和 {camera_motion}"},
                    "color": {"type": "string", "description": "可选背景色键：pink/green/blue/yellow/purple/orange/cyan/rose/teal/lime"},
                    "group_id": {"type": "string", "description": "可选：同时加入指定预设组 ID"},
                },
                "required": ["kind", "name", "content"],
            },
        },
        {
            "name": "flowcue_update_preset",
            "description": "修改现有提示词模板或运镜预设的名称、正文内容或卡片颜色，并实时刷新界面。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["template", "motion"]},
                    "preset_id": {"type": "string", "description": "预设 ID（也兼容精确预设名称）"},
                    "name": {"type": "string"},
                    "content": {"type": "string"},
                    "color": {"type": "string"},
                },
                "required": ["kind", "preset_id"],
            },
        },
        {
            "name": "flowcue_delete_preset",
            "description": "删除指定的提示词模板或运镜预设，并同步清理预设分组引用。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["template", "motion"]},
                    "preset_id": {"type": "string"},
                },
                "required": ["kind", "preset_id"],
            },
        },
        {
            "name": "flowcue_list_projects",
            "description": "列出指定或当前激活工作区下的所有 Flow 口播项目及各项目图片/分句数量。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "可选：工作区 ID（留空则读取当前激活工作区）"},
                },
            },
        },
        {
            "name": "flowcue_get_project_detail",
            "description": "读取指定口播项目的完整文案、每一句分镜当前绑定的预设、以及 downloads/ 中全部图片的完整本地路径列表。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string", "description": "项目文件夹 ID（如 01_xxx-flow）或序号"},
                    "workspace_id": {"type": "string"},
                },
                "required": ["project_id"],
            },
        },
        {
            "name": "flowcue_list_project_images",
            "description": "读取指定项目 downloads/ 目录中所有可用图片的完整绝对路径与文件名；也可附带扫描 extra_dir 目录供选图。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "workspace_id": {"type": "string"},
                    "extra_dir": {"type": "string", "description": "可选：额外扫描的本地素材文件夹路径"},
                },
                "required": ["project_id"],
            },
        },
        {
            "name": "flowcue_create_project",
            "description": "在指定工作区新建/导入一条 Flow 口播项目文案：自动按规则断句（或使用传入 segments）、导入参考图、可选绑定默认预设并实时同步界面。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "col1_name": {"type": "string", "description": "项目名称"},
                    "spanish_text": {"type": "string", "description": "外语/西班牙语原文文案"},
                    "chinese_text": {"type": "string", "description": "中文文案"},
                    "col7_notes": {"type": "string", "description": "备注/后缀"},
                    "google_drive_url": {"type": "string"},
                    "custom_srt_text": {"type": "string"},
                    "segments": {
                        "type": "array",
                        "description": "可选：自定义分句列表（留空则按 FlowCue 断句规则自动切分 spanish_text）",
                        "items": {
                            "type": "object",
                            "properties": {
                                "text": {"type": "string"},
                                "duration": {"type": "integer"},
                                "template_id": {"type": "string"},
                                "motion_id": {"type": "string"},
                                "image_path": {"type": "string"},
                                "image_name": {"type": "string"},
                                "resolution": {"type": "string", "description": "可选：单句分辨率覆盖（'720p' / '360p' / '' 跟随规则）"},
                            },
                        },
                    },
                    "image_paths": {"type": "array", "items": {"type": "string"}, "description": "可选：复制到 downloads/ 的本地图片路径列表"},
                    "selected_template_id": {"type": "string"},
                    "selected_motion_id": {"type": "string"},
                    "selected_resolution": {"type": "string", "description": "可选：项目级分辨率规则（''=跟随全局 / '720p' / '360p' / 'head_720p'）"},
                    "head_720p_count": {"type": "integer", "description": "可选：当 selected_resolution='head_720p' 时，前 N 个片段使用 720p，其余自动 360p"},
                    "workspace_id": {"type": "string"},
                },
                "required": ["col1_name"],
            },
        },
        {
            "name": "flowcue_update_project_segments",
            "description": "为项目设置统一模板/运镜，或逐句精准分配模板/运镜/图片路径，以及修改分句文本（自动按规则重算字符数与时长、刷新提示词并支持同步更新 custom_srt_text 字幕分段文本），实时刷新界面。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "workspace_id": {"type": "string"},
                    "selected_template_id": {"type": "string", "description": "项目统一提示词模板 ID 或精确名称"},
                    "selected_motion_id": {"type": "string", "description": "项目统一运镜预设 ID 或精确名称"},
                    "selected_resolution": {"type": "string", "description": "可选：项目级视频分辨率规则（''=跟随全局 / '720p'=全720p / '360p'=全360p / 'head_720p'=前N句720p其余360p）"},
                    "head_720p_count": {"type": "integer", "description": "可选：当 selected_resolution='head_720p' 时，开头使用 720p 的片段个数（默认 3）"},
                    "enable_end_frame": {"type": "boolean"},
                    "chinese_text": {"type": "string"},
                    "spanish_text": {"type": "string"},
                    "custom_srt_text": {"type": "string", "description": "同步更新项目的自定义分段字幕文本（用于后期 SRT 字幕核对与合成）"},
                    "sync_spanish_text": {"type": "boolean", "default": False, "description": "为 true 时按更新后的各分句文本自动同步拼接全文 spanish_text"},
                    "copy_external_images": {"type": "boolean", "default": True, "description": "当传入项目目录外图片路径时自动复制到 downloads/"},
                    "segment_updates": {
                        "type": "array",
                        "description": "逐句更新列表；index 为 0 起始索引或 'all'",
                        "items": {
                            "type": "object",
                            "properties": {
                                "index": {"description": "分句索引（0-based 整数）或 'all'"},
                                "template_id": {"type": "string", "description": "单句提示词模板 ID/名称；空串表示跟随项目统一"},
                                "motion_id": {"type": "string", "description": "单句运镜 ID/名称；空串表示跟随项目统一"},
                                "image_path": {"type": "string", "description": "首选：图片路径（downloads 内或外部路径）"},
                                "image_name": {"type": "string", "description": "downloads 内文件名"},
                                "end_image_path": {"type": "string"},
                                "end_image_name": {"type": "string"},
                                "text": {"type": "string"},
                                "duration": {"type": "integer"},
                                "auto_recalc_duration": {"type": "boolean", "description": "修改 text 后自动按字数规则重算时长"},
                                "clear_custom_prompt": {"type": "boolean", "description": "清空旧 custom_prompt 使新文本套用模板生成新提示词"},
                                "custom_prompt": {"type": "string"},
                                "rework_constraints": {"type": "string", "description": "单句英文防穿帮返修限定词（自动拼接在原模板+运镜+台词提示词之后，不破坏原预设与台词）"},
                                "clear_rework_constraints": {"type": "boolean", "description": "为 true 时清空该句的返修限定词"},
                                "mode": {"type": "string"},
                                "resolution": {"type": "string", "description": "单句视频分辨率覆盖：'720p' / '360p'，传空字符串 '' 恢复跟随项目或全局规则"},
                            },
                            "required": ["index"],
                        },
                    },
                },
                "required": ["project_id"],
            },
        },
        {
            "name": "flowcue_update_project_reels_cards",
            "description": "回写项目的批量Reels透明背景 PNG 标题卡片路径、纯标题文本/结束秒数以及电话卡片名称/路径与起始秒数，并刷新桌面端。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "workspace_id": {"type": "string"},
                    "title_brief": {"type": "string", "description": "标题文字与设计备注"},
                    "title_spoken_text": {"type": "string", "description": "提取出的纯标题正文（用于自动对齐片头口播逐词时间戳）"},
                    "title_card_path": {"type": "string", "description": "AI 通过 Canva 导出下载到本地的透明 PNG 标题卡片绝对路径"},
                    "title_card_end_sec": {"type": "number", "description": "可选：显式指定标题卡片结束秒数（不传则合成时按标题正文自动对齐）"},
                    "phone_card_name": {"type": "string", "description": "本地电话卡片名称"},
                    "phone_card_path": {"type": "string", "description": "本地透明 PNG 电话卡片绝对路径"},
                    "phone_card_start_sec": {"type": "number", "description": "电话卡片起始秒数（默认 30.0，持续至视频结束）"},
                },
                "required": ["project_id"],
            },
        },
        {
            "name": "flowcue_get_story_workspace",
            "description": "自动获取 FlowCue 当前配置的故事视频根目录(story_root_dir)、RunningHub H3 与 Google Flow（默认首尾帧单首帧 VIDEO_FRAMES）默认生成参数及全部故事项目概览。",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "flowcue_set_story_root",
            "description": "修改并保存 FlowCue「🎬 故事视频」的故事根目录(story_root_dir)，并实时通知界面刷新扫描。",
            "inputSchema": {
                "type": "object",
                "properties": {"story_root_dir": {"type": "string"}},
                "required": ["story_root_dir"],
            },
        },
        {
            "name": "flowcue_list_story_projects",
            "description": "扫描故事根目录下的所有故事项目、分镜文件夹、引擎与模式(RH H3 / Flow 首尾帧单首帧 / Flow 素材模式)、参考图路径、缺图警告（Flow VIDEO_FRAMES 无需 @image1）及视频完成状态。",
            "inputSchema": {
                "type": "object",
                "properties": {"story_root_dir": {"type": "string", "description": "可选：不填则使用 FlowCue 当前已配置的故事目录"}},
            },
        },
        {
            "name": "flowcue_prepare_story_project",
            "description": (
                "直接向 FlowCue 故事目录写入或更新故事项目与分镜（自动建壳 videos/、merged/、story_outline.txt），支持正片 RunningHub H3 与结尾口播 Google Flow 分离配置。"
                "当分镜 platform='flow' 时默认采用首尾帧单首帧模式 mode='VIDEO_FRAMES'（仅挂载第 1 张图作为首帧、不传尾帧、提示词按纯中文口播模板原样写入且无需 @image1）；"
                "也兼容可选 mode='VIDEO_REFERENCES'（多图素材模式）。写入后自动通知 FlowCue 界面热刷新。"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_name": {"type": "string", "description": "项目名（支持自动编号如 02_xxx）"},
                    "story_root_dir": {"type": "string", "description": "可选：留空则自动写入 FlowCue 当前故事根目录"},
                    "outline": {"type": "string", "description": "可选：故事大纲"},
                    "auto_number": {"type": "boolean", "default": True},
                    "default_platform": {"type": "string", "enum": ["dola", "pixverse", "colab_h3", "flow", "muse", "runninghub"], "description": "可选：项目默认生成引擎 (dola / pixverse / colab_h3 / flow / muse / runninghub)"},
                    "default_flow_mode": {"type": "string", "enum": ["VIDEO_FRAMES", "VIDEO_REFERENCES"], "description": "可选：项目 Flow 分镜默认模式（默认 VIDEO_FRAMES 首尾帧·仅首帧）"},
                    "song_asset": {
                        "type": "object",
                        "description": "可选（唱歌剧情模式）：主唱歌曲资产配置，写入后自动绑定到故事项目 edit_notes.json (mode='song_lead')，合并时自动压为主唱主音轨；若省略但同名 GPT 项目已挂载歌曲资产，系统会自动继承！",
                        "properties": {
                            "path": {"type": "string"},
                            "title": {"type": "string"},
                            "duration_s": {"type": "number"},
                            "start_s": {"type": "number"},
                            "end_s": {"type": "number"},
                            "mute_original_audio": {"type": "boolean"},
                            "orig_ambient_volume": {"type": "number"},
                            "lyrics": {"type": "string"},
                        },
                    },
                    "segments": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string", "description": "分镜目录名（如 EP01_SC01_SEG01_0-10s_10s_开场）"},
                                "platform": {"type": "string", "enum": ["dola", "pixverse", "colab_h3", "flow", "muse", "runninghub"], "description": "可选：单分镜生成引擎 (dola / pixverse / colab_h3 / flow / muse / runninghub)"},
                                "mode": {"type": "string", "enum": ["SEEDANCE_2_0", "REFERENCE", "VIDEO_FRAMES", "VIDEO_REFERENCES", "R2VA_MULTI_REF", "FL2VA_FRAMES"], "description": "可选：Dola (SEEDANCE_2_0) / PixVerse 参考 (REFERENCE) / Flow (VIDEO_FRAMES/VIDEO_REFERENCES) / Colab H3 (R2VA_MULTI_REF/FL2VA_FRAMES)"},
                                "input_source": {"type": "string", "enum": ["keyframes", "assets"], "description": "可选：Muse / Dola 支持 'assets' 直接传 Batch 1 绿幕资产图（可混挂少数关键说明帧），其余引擎默认 'keyframes'"},
                                "model": {"type": "string", "description": "可选：指定模型 (如 Seedance 2.0, PixVerse V6, omni_1_2_flash)"},
                                "duration": {"type": "integer", "minimum": 3, "maximum": 30, "description": "分镜时长（秒）：Muse 10~30s（主力推荐10~20s，少量可至30s）/ Dola 4~10s / PixVerse 固定4s / Flow 3~13s(付费≤15s) / Colab H3 6~10s"},
                                "prompt": {"type": "string", "description": "视频生成提示词（Muse/Dola/PixVerse/素材模式使用 @image1..N；Flow VIDEO_FRAMES 首尾帧口播模式直接写纯中文口播正文）"},
                                "image_paths": {"type": "array", "items": {"type": "string"}},
                                "readme": {"type": "string"},
                            },
                            "required": ["name"],
                        },
                    },
                },
                "required": ["project_name"],
            },
        },
        {
            "name": "flowcue_set_story_segment_engines",
            "description": (
                "为 AI 提供故事分镜批量或逐段切换生成引擎与模式（Muse 10~30s 表格派单[不限图数，支持绿幕资产直出 input_source='assets']、Google Flow Omni 1.2 首尾帧单首帧 VIDEO_FRAMES / 素材模式 VIDEO_REFERENCES、Colab H3、Dola、PixVerse、RunningHub H3），"
                "持久化写入 .story_meta.json 并校验约束（Muse 支持 10~30s[主力推荐≤20s]且不设图数硬上限；VIDEO_FRAMES 自动取第 1 张作首帧；VIDEO_REFERENCES 支持 3~15s ≤10 图；Colab R2VA 支持 1~9 图、FL2VA 支持 1~2 帧）。"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_name_or_dir": {"type": "string"},
                    "story_root_dir": {"type": "string"},
                    "default_platform": {"type": "string", "enum": ["dola", "pixverse", "colab_h3", "flow", "muse", "runninghub"], "description": "项目默认生成平台"},
                    "flow_mode": {"type": "string", "enum": ["VIDEO_FRAMES", "VIDEO_REFERENCES"], "description": "可选：项目默认 Flow 生成模式（默认 VIDEO_FRAMES 首尾帧·仅首帧）"},
                    "apply_all": {"type": "boolean", "default": False, "description": "为 True 时把项目下全部分镜统一切换为 default_platform"},
                    "segment_updates": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "segment_name": {"type": "string"},
                                "platform": {"type": "string", "enum": ["dola", "pixverse", "colab_h3", "flow", "muse", "runninghub"]},
                                "mode": {"type": "string", "enum": ["SEEDANCE_2_0", "REFERENCE", "VIDEO_FRAMES", "VIDEO_REFERENCES", "R2VA_MULTI_REF", "FL2VA_FRAMES"], "description": "可选：引擎子模式"},
                                "input_source": {"type": "string", "enum": ["keyframes", "assets"], "description": "可选：Muse / Dola 绿幕资产直出标记 ('assets' 或 'keyframes')"},
                                "duration": {"type": "integer", "minimum": 3, "maximum": 30, "description": "分镜时长（秒）：Muse 10~30s（主力推荐≤20s，少量可至30s）/ Dola 4~10s / PixVerse 固定4s / Flow 3~13s(付费≤15s) / Colab H3 6~10s"},
                                "model": {"type": "string"},
                            },
                            "required": ["segment_name"],
                        },
                    },
                },
                "required": ["project_name_or_dir"],
            },
        },
        {
            "name": "flowcue_get_story_review_notes",
            "description": (
                "读取指定故事项目在 FlowCue「🎬 视频审核与备注」填写的片段剪辑备注或返修要求，并自动附带全局「📋 剪辑通用要求」(`global_edit_rules`)与「🎬 成品验收与复审」(`final_review` 状态与备注)，同时生成 AI后期合成指令.md。"
                "任何新窗口 AI 一次调用即可拿齐「通用要求 + 单片备注 + 成品复审备注」。"
                "注意：若 `stage == 'rework'` (`can_enter_editing == false`)，说明存在待返修片段，严禁进入剪辑。"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_name_or_dir": {"type": "string"},
                    "story_root_dir": {"type": "string"},
                },
                "required": ["project_name_or_dir"],
            },
        },
        {
            "name": "flowcue_get_edit_rules",
            "description": "获取全局持久化「📋 剪辑通用要求」配置（水印图路径与开关、自动响度均衡开关、画面色彩增强参数、硬件加速开关、通用文字要求及可用 GPU 编码器探测结果）。",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "flowcue_submit_story_edit_plan",
            "description": (
                "向 FlowCue 本地「AI 极速剪辑与合拼引擎」提交标准化 edit_plan JSON，触发后台多线程 GPU 加速渲染并实时更新 FlowCue 界面进度条，返回 job_id。"
                "支持片段排序/多段裁剪(trim/trims/exclude_ranges)/L-cut/静音/自定义增益/auto_lufs自动响度均衡/eq调色/blur_boxes局部高斯模糊([t0,t1,x,y,w,h,sigma])/分段配乐+sidechaincompress闪避/ASS字幕/顶层水印PNG。"
                "严禁修改 videos/ 原片，统一输出 1080x1920@24fps + AAC 48kHz 192k 至 merged/<项目名>_AI精剪成片.mp4。"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "edit_plan": {
                        "type": "object",
                        "description": "标准化剪辑方案 JSON（可含 project_dir/project_name/clips/auto_lufs/color/watermark/subtitles/bgm_tracks/hw_accel 等）",
                    },
                    "project_name_or_dir": {"type": "string", "description": "可选：故事项目名或绝对路径（若 edit_plan 中未填 project_dir 时自动补齐）"},
                    "story_root_dir": {"type": "string", "description": "可选：覆盖默认故事根目录"},
                },
                "required": ["edit_plan"],
            },
        },
        {
            "name": "flowcue_get_story_edit_job",
            "description": "查询本地 AI 极速剪辑任务实时进度：百分比、当前阶段、当前片段、编码器、耗时、预计剩余时间、成片路径、报错信息及各段响度对比统计。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "由 flowcue_submit_story_edit_plan 返回的 job_id"},
                    "project_name_or_dir": {"type": "string", "description": "可选：未传 job_id 时按故事项目查询最近一次剪辑任务"},
                    "story_root_dir": {"type": "string", "description": "可选：覆盖默认故事根目录"},
                },
            },
        },
        {
            "name": "flowcue_get_story_asset_notes",
            "description": (
                "读取故事项目在「🖼️ 全部资产备注」窗口为图片素材添加的修改意见与同步副本路径。"
                "若留空 project_name_or_dir，则自动聚合整个故事根目录下所有带资产备注的任务，生成统一批量修改指令。"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_name_or_dir": {"type": "string", "description": "可选：指定单个项目；留空则读取全部有资产备注的故事任务"},
                    "story_root_dir": {"type": "string", "description": "可选：覆盖默认故事根目录"},
                    "include_all_assets": {"type": "boolean", "default": False, "description": "是否一并返回各项目全部资产路径清单"},
                },
            },
        },
        {
            "name": "flowcue_list_gpt_image_tasks",
            "description": "查询 FlowCue「🎨 GPT 生图」任务列表、总项目根目录、各大任务双阶段统计与真实落盘文件列表（可按 status / project_name / stage 过滤）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "status": {
                        "type": "string",
                        "description": "可选：按状态过滤 (pending / running / success / failed)",
                    },
                    "project_name": {
                        "type": "string",
                        "description": "可选：按大任务名称精确过滤",
                    },
                    "stage": {
                        "type": "string",
                        "enum": ["assets", "keyframes"],
                        "description": "可选：按阶段过滤 (assets / keyframes)",
                    },
                },
            },
        },
        {
            "name": "flowcue_add_gpt_image_tasks",
            "description": (
                "向 FlowCue「🎨 GPT 生图」批量写入生图任务。强烈推荐在已落盘 flowcue_gpt_batch1_assets.json / "
                "flowcue_gpt_batch2_keyframes.json 时直接传 manifest_path 一键整单秒推（0.1秒完成，自动映射 task_id/reference_images/aspect_ratio，无需手抄 tasks 数组）；"
                "也支持直接传 tasks 数组。"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "manifest_path": {
                        "type": "string",
                        "description": "推荐：本地 StoryFlow 任务单 JSON 文件绝对路径（如 .../04_FlowCue任务单/flowcue_gpt_batch2_keyframes.json），服务端直接秒读入库",
                    },
                    "tasks": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "prompt": {"type": "string"},
                                "size": {"type": "string"},
                                "image_paths": {"type": "array", "items": {"type": "string"}},
                                "project_name": {"type": "string"},
                                "stage": {"type": "string", "enum": ["assets", "keyframes"]},
                                "output_dir": {"type": "string"},
                            },
                            "required": ["name", "prompt"],
                        },
                    },
                    "project_name": {"type": "string", "description": "可选：批量指定整批任务的默认大任务名称"},
                    "stage": {"type": "string", "enum": ["assets", "keyframes"], "description": "可选：批量指定默认阶段"},
                    "projects_root_dir": {"type": "string", "description": "可选：同步设置固定总项目根目录"},
                    "default_output_dir": {"type": "string", "description": "可选（向后兼容）：同步更新旧版默认输出目录"},
                    "clear_existing": {"type": "boolean", "default": False, "description": "是否清空全部已有任务后再写入"},
                },
            },
        },
        {
            "name": "flowcue_update_gpt_image_task",
            "description": "修改指定 GPT 生图任务的名称、描述词、尺寸、参考图、大任务、阶段、审核状态/备注或执行状态。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string"},
                    "name": {"type": "string"},
                    "prompt": {"type": "string"},
                    "size": {"type": "string"},
                    "image_paths": {"type": "array", "items": {"type": "string"}},
                    "project_name": {"type": "string"},
                    "stage": {"type": "string", "enum": ["assets", "keyframes"]},
                    "output_dir": {"type": "string"},
                    "status": {"type": "string", "enum": ["pending", "success", "failed"]},
                    "review_status": {"type": "string", "enum": ["pending", "approved", "rework"]},
                    "review_note": {"type": "string"},
                },
                "required": ["task_id"],
            },
        },
        {
            "name": "flowcue_delete_gpt_image_tasks",
            "description": "按 task_ids、按大任务/阶段删除 GPT 生图任务，或 clear_all=true 清空全部任务。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "task_ids": {"type": "array", "items": {"type": "string"}},
                    "project_name": {"type": "string", "description": "可选：删除指定大任务下的队列任务"},
                    "stage": {"type": "string", "enum": ["assets", "keyframes"], "description": "可选：配合 project_name 仅删除某阶段任务"},
                    "clear_all": {"type": "boolean", "default": False},
                },
            },
        },
        {
            "name": "flowcue_set_gpt_image_settings",
            "description": "设置 GPT 生图固定总项目根目录、并行并发数、单账号上限、超时、>3图拼图、补发、网页搜索及清除今日异常账号。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "projects_root_dir": {"type": "string", "description": "固定总项目根目录"},
                    "default_output_dir": {"type": "string"},
                    "batch_concurrency": {"type": "integer", "description": "每批同时并行生图的账号/任务数 (1-20)"},
                    "max_tasks_per_account": {"type": "integer"},
                    "task_timeout_sec": {"type": "integer", "description": "单条任务最大等待出图秒数 (30-1800)"},
                    "collage_over_3": {"type": "boolean"},
                    "auto_nudge": {"type": "boolean"},
                    "web_search": {"type": "boolean"},
                    "browser_group": {"type": "string"},
                    "clear_today_anomalies": {"type": "boolean", "default": False},
                },
            },
        },
        {
            "name": "flowcue_get_gpt_image_review_notes",
            "description": "读取 GPT 生图审片结果、大任务整体总备注（整体剧情/全局修改）、单图待返修清单、图间「＋ 补插新镜头/关键帧」槽位（含前后相邻帧路径与补充要求）及已手动删图记录，供 AI 自动返修、整体剧情调整、补插过渡帧或排片对齐。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_name": {"type": "string", "description": "可选：仅查看指定大任务；留空返回全部大任务"},
                    "stage": {"type": "string", "enum": ["assets", "keyframes"], "description": "可选：按阶段过滤"},
                },
            },
        },
        {
            "name": "flowcue_rework_gpt_image_tasks",
            "description": (
                "安全无损发起 GPT 生图返修：自动将需重做任务的现存旧图移入同级 返修/ 文件夹（防重名自动加时间戳，永不删除用户图片），"
                "按传入的新 prompt/image_paths/size 更新任务并重置为 pending。"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "task_id": {"type": "string"},
                                "name": {"type": "string"},
                                "project_name": {"type": "string"},
                                "stage": {"type": "string", "enum": ["assets", "keyframes"]},
                                "image_path": {"type": "string"},
                                "prompt": {"type": "string"},
                                "image_paths": {"type": "array", "items": {"type": "string"}},
                                "size": {"type": "string"},
                                "archive_subdir": {"type": "string", "default": "返修"},
                                "clear_review_note": {"type": "boolean", "default": True},
                            },
                        },
                    },
                },
                "required": ["items"],
            },
        },
        {
            "name": "flowcue_get_project_intake",
            "description": "读取 GPT 生图大任务的 4 列导入元信息（任务编号、管理员、参考视频链接、老板备注、已下载参考视频路径与导入日期）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_name": {"type": "string", "description": "指定大任务名；留空则返回全部大任务的导入信息"},
                },
            },
        },
        {
            "name": "flowcue_rename_gpt_project",
            "description": "原子安全重命名 GPT 生图大任务目录（按 编号-管理员-简短剧情名-YYYY-MM-DD 规则），并自动同步重映射任务路径、审图备注、固定占位与 intake 文件，实时通知 GUI 刷新。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "old_project_name": {"type": "string", "description": "当前大任务名称（如 T000033-慕辰-待分析-2026-12-07）"},
                    "new_project_name": {"type": "string", "description": "直接指定的完整新项目名（与 short_title 二选一）"},
                    "short_title": {"type": "string", "description": "视频简短剧情名称（传入后自动拼接为 <编号>-<管理员>-<short_title>-<YYYY-MM-DD>）"},
                    "date_str": {"type": "string", "description": "可选日期后缀（默认当天 YYYY-MM-DD）"},
                },
                "required": ["old_project_name"],
            },
        },
        {
            "name": "flowcue_download_ref_video",
            "description": "使用 FlowCue 内置 FFmpeg + yt-dlp / gdown 下载并规范化参考视频（支持 Facebook、Instagram、TikTok、Google Drive 及本地文件）到项目 01_剧本与分镜/ref_video.mp4。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_name": {"type": "string", "description": "目标 GPT 大任务名称（会自动读取 project_intake.json 中的链接并下载到其 01_剧本与分镜/）"},
                    "ref_url": {"type": "string", "description": "可选参考视频链接或本地路径（覆盖 intake 中记录）"},
                    "target_dir": {"type": "string", "description": "可选输出目录（未传 project_name 时必填）"},
                    "force": {"type": "boolean", "default": False, "description": "是否强制重新下载覆盖已有 ref_video.mp4"},
                },
            },
        },
        {
            "name": "flowcue_list_atlas_index",
            "description": "获取「📚 创作图鉴」的轻量目录索引（含 id、cli_alias、pinned、标题、板块、摘要、标签与作用阶段，AI 首选自动排最前），供按需挑选卡牌后调用 flowcue_get_atlas_card 读取正文。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "description": "可选过滤分类（plot/character/costume/scene_prop/image_look/camera_motion/video_fx/sound_music 等）"},
                    "stage": {"type": "string", "description": "可选过滤作用阶段（script/assets/keyframes/video_prompt/review）"},
                    "pinned_only": {"type": "boolean", "description": "可选：仅返回标记为「AI 首选」的精选卡牌", "default": False},
                },
            },
        },
        {
            "name": "flowcue_search_atlas_cards",
            "description": "按关键词/分类/阶段/AI首选标记检索「📚 创作图鉴」中的方法论卡牌。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "category": {"type": "string"},
                    "stage": {"type": "string"},
                    "pinned_only": {"type": "boolean", "default": False},
                    "limit": {"type": "integer", "default": 20},
                },
            },
        },
        {
            "name": "flowcue_get_atlas_card",
            "description": "按 card_id 或 CLI 短别名（如 `#dolly-zoom`）读取单张图鉴卡牌的完整方法论细节（core_principles、prompt_blueprint、pitfalls 及附带封面/参考素材绝对路径）。",
            "inputSchema": {
                "type": "object",
                "properties": {"card_id": {"type": "string", "description": "卡牌 ID 或 cli_alias 短别名（可带 # 前缀）"}},
                "required": ["card_id"],
            },
        },
        {
            "name": "flowcue_save_atlas_card",
            "description": "新建或更新「📚 创作图鉴」卡牌（将分析总结的方法论、核心原则、避坑提示、提示词骨架与参考图片/视频自包含落盘并刷新 UI）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "card_id": {"type": "string", "description": "可选：更新已有卡牌时传入"},
                    "title": {"type": "string"},
                    "category": {"type": "string", "description": "板块 ID（plot/character/costume/scene_prop/image_look/camera_motion/video_fx/sound_music 或自定义分类）"},
                    "summary": {"type": "string"},
                    "core_principles": {"type": "string"},
                    "prompt_blueprint": {"type": "string"},
                    "pitfalls": {"type": "array", "items": {"type": "string"}},
                    "target_stages": {"type": "array", "items": {"type": "string", "enum": ["script", "assets", "keyframes", "video_prompt", "review"]}},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "media_paths": {"type": "array", "items": {"type": "string"}},
                    "source_project": {"type": "string"},
                    "source_url": {"type": "string", "description": "可选：原始参考视频/网页链接（便于回看原片与溯源）"},
                    "pinned": {"type": "boolean", "description": "可选：设为 AI 首选置顶推荐", "default": False},
                    "cli_alias": {"type": "string", "description": "可选：短别名（便于 CLI / AI 快捷引用）"},
                },
                "required": ["title", "category", "summary", "core_principles", "prompt_blueprint"],
            },
        },
        {
            "name": "flowcue_set_project_atlas_recipe",
            "description": "将 AI 根据轻量目录索引筛选出的 1~5 张最匹配创作图鉴卡牌保存到指定 GPT 大任务的 project_intake.json（atlas_recipe），供后续所有步骤按阶段精确复用而无需重复扫库（极其省 Token）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_name": {"type": "string", "description": "目标 GPT 大任务名称"},
                    "card_ids": {"type": "array", "items": {"type": "string"}, "description": "最终选中的卡牌 ID 或 #cli_alias 列表（可为空数组表示本片无需图鉴）"},
                    "reason": {"type": "string", "description": "一句话说明选卡原因（可选）"},
                    "max_cards": {"type": "integer", "description": "最多保留张数（1~5，默认 3）", "default": 3},
                },
                "required": ["project_name", "card_ids"],
            },
        },
        {
            "name": "flowcue_list_batch_projects",
            "description": "列出「🚀 批量生成」中的所有批量任务，并返回当前配置的独立「批量生成目录 (batch_generate_dir)」、「批量浏览器下载目录 (batch_browser_download_dir)」以及可选视频模型列表（omni_1_2_flash、veo_3_1_lite [普通号固定8秒·10分]、veo_3_1_lite_ultra [Ultra号4/6/8秒·5分]、veo_3_1_lite_low_priority [Ultra免费无水印，别名 veo-3.1-lite-no-watermark-public]）。",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "flowcue_get_batch_project",
            "description": "读取指定「🚀 批量生成」任务的完整详情，包括每条任务的图片路径、描述词、时长、模型（含最终生效模型）与下载路径（含最终生效下载路径）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id_or_name": {"type": "string", "description": "批量任务 ID（如 batch-xxxx）或名称（如 批量生成一）"},
                },
                "required": ["project_id_or_name"],
            },
        },
        {
            "name": "flowcue_create_batch_project",
            "description": "在「🚀 批量生成」中新建批量视频任务，支持直接编写每条任务的图片路径、描述词、下载路径、时长和模型，并立即刷新桌面 UI。可选模型包括 omni_1_2_flash（Omni 1.2 Flash）与 veo-3.1-lite-no-watermark-public（Ultra 免费无水印模型，0积分）等。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "可选：批量任务名称（留空则自动按 批量生成一/二... 命名）"},
                    "model": {
                        "type": "string",
                        "description": "可选：整组默认视频模型，如 omni_1_2_flash（默认）或 veo-3.1-lite-no-watermark-public（Ultra免费无水印）/ veo_3_1_lite（普通号固定8秒·10分）/ veo_3_1_lite_ultra（Ultra号4/6/8秒·5分）/ veo_3_1_lite_low_priority",
                    },
                    "duration": {"type": "integer", "description": "可选：整组默认视频时长（秒，3~15，默认 8）"},
                    "aspect_ratio": {"type": "string", "enum": ["9:16", "16:9"], "description": "可选：画面比例（默认 9:16）"},
                    "resolution": {"type": "string", "description": "可选：整组分辨率规则（''=跟随全局 / '720p' / '360p' / 'head_720p'）"},
                    "head_720p_count": {"type": "integer", "description": "可选：resolution='head_720p' 时前 N 条使用 720p，其余 360p"},
                    "points_cost": {"type": "integer", "description": "可选：每批积分上限（1~1000，默认 50）"},
                    "output_dir": {"type": "string", "description": "可选：本任务专属输出目录（留空则使用统一设置的「批量生成目录」）"},
                    "template_id": {"type": "string", "description": "可选：整组批量预设 ID"},
                    "items": {
                        "type": "array",
                        "description": "任务条目列表，每条可编写图片路径、描述词、下载路径、时长、模型",
                        "items": {
                            "type": "object",
                            "properties": {
                                "image_path": {"type": "string", "description": "图片本地绝对路径（也可传 path）"},
                                "path": {"type": "string", "description": "image_path 的别名"},
                                "prompt": {"type": "string", "description": "视频生成描述词 / 提示词"},
                                "download_path": {"type": "string", "description": "可选：该条视频自定义下载路径（支持完整 .mp4 文件路径或输出目录路径；留空则按批量生成目录自动落盘）"},
                                "duration": {"type": "integer", "description": "可选：该条视频时长（秒，3~15）"},
                                "model": {"type": "string", "description": "可选：该条单独使用的视频模型（如 omni_1_2_flash 或 veo-3.1-lite-no-watermark-public；留空则跟随任务整体模型）"},
                                "resolution": {"type": "string", "description": "可选：该条单独使用的分辨率（'720p' / '360p'；留空则跟随任务或全局规则）"},
                                "template_id": {"type": "string", "description": "可选：该条单独预设 ID"},
                            },
                        },
                    },
                },
                "required": ["items"],
            },
        },
        {
            "name": "flowcue_update_batch_project",
            "description": "修改「🚀 批量生成」中的已有任务：支持更新任务名称、整体模型、时长、比例、输出目录，以及整表替换 (items)、追加条目 (append_items) 或按索引逐条修改 (item_updates：图片路径/描述词/下载路径/时长/模型)，并立即刷新桌面 UI。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id_or_name": {"type": "string", "description": "批量任务 ID 或名称"},
                    "name": {"type": "string"},
                    "model": {"type": "string", "description": "整组视频模型（如 omni_1_2_flash / veo-3.1-lite-no-watermark-public）"},
                    "duration": {"type": "integer", "description": "整组默认时长（秒，3~15）"},
                    "aspect_ratio": {"type": "string", "enum": ["9:16", "16:9"]},
                    "resolution": {"type": "string", "description": "可选：整组分辨率规则（''=跟随全局 / '720p' / '360p' / 'head_720p'）"},
                    "head_720p_count": {"type": "integer", "description": "可选：resolution='head_720p' 时前 N 条 720p"},
                    "points_cost": {"type": "integer"},
                    "output_dir": {"type": "string", "description": "本任务专属输出目录（传空字符串清空并恢复跟随统一设置「批量生成目录」）"},
                    "template_id": {"type": "string"},
                    "items": {"type": "array", "description": "可选：全量替换任务条目列表", "items": {"type": "object"}},
                    "append_items": {"type": "array", "description": "可选：在末尾追加的任务条目列表", "items": {"type": "object"}},
                    "item_updates": {
                        "type": "array",
                        "description": "可选：按 0-based index 精确修改部分条目",
                        "items": {
                            "type": "object",
                            "properties": {
                                "index": {"type": "integer", "description": "0-based 条目索引"},
                                "image_path": {"type": "string"},
                                "path": {"type": "string"},
                                "prompt": {"type": "string"},
                                "download_path": {"type": "string", "description": "自定义下载路径（传空字符串清除覆盖）"},
                                "duration": {"type": "integer"},
                                "model": {"type": "string", "description": "单条模型覆盖（传空字符串恢复跟随整体模型）"},
                                "resolution": {"type": "string", "description": "单条分辨率覆盖（'720p' / '360p' / '' 恢复跟随规则）"},
                                "template_id": {"type": "string"},
                            },
                            "required": ["index"],
                        },
                    },
                },
                "required": ["project_id_or_name"],
            },
        },
        {
            "name": "flowcue_delete_batch_project",
            "description": "删除「🚀 批量生成」中的指定任务配置（不删除磁盘上的图片与已生成视频文件），并刷新桌面 UI。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id_or_name": {"type": "string", "description": "批量任务 ID 或名称"},
                },
                "required": ["project_id_or_name"],
            },
        },
        {
            "name": "flowcue_set_batch_dir",
            "description": "设置统一设置中的独立「🚀 批量生成目录」(batch_generate_dir) 与「📥 批量浏览器下载目录」(batch_browser_download_dir，供批量生成归位扫描其下 Flow/<任务名>/ 目录)；传空字符串则恢复默认回退。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "batch_generate_dir": {"type": "string", "description": "可选：批量生成视频归位目标总目录绝对路径（或空字符串）"},
                    "batch_browser_download_dir": {"type": "string", "description": "可选：浏览器下载 Flow 视频的根目录绝对路径（归位时扫描其下 Flow/<任务名>/；留空默认系统 Downloads）"},
                },
            },
        },
        {
            "name": "flowcue_get_quick_review_items",
            "description": "获取「👁️ 快速审核」工作台中一个或多个项目/外部文件夹的视频片段列表、绝对路径、当前审核标签（通过/待返修/暂缓/未审）与返修备注，供 AI 视频质检使用。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "suite_dirs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "待审核的一个或多个项目目录 / 外部文件夹绝对路径列表",
                    },
                    "folder_path": {
                        "type": "string",
                        "description": "单个总目录或任务目录绝对路径（当未传 suite_dirs 时使用）",
                    },
                    "only_unreviewed": {
                        "type": "boolean",
                        "default": False,
                        "description": "是否仅返回尚未审核（status=unreviewed）的片段",
                    },
                    "include_images": {
                        "type": "boolean",
                        "default": False,
                        "description": "是否同时包含图片素材（默认仅返回视频片段）",
                    },
                },
            },
        },
        {
            "name": "flowcue_save_quick_review_results",
            "description": "将 AI 视频审核结果批量写回对应目录的 flowcue_review.json（含标签 approved=通过 / rework=待返修 / deferred=暂缓 / rejected=淘汰、flip_suggested=是否建议左右翻转 与具体返修原因备注 note），并实时刷新桌面端「👁️ 快速审核」界面。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "folder_path": {
                        "type": "string",
                        "description": "可选：若 results 项中未单独传 suite_dir，则默认写入此目录",
                    },
                    "source": {
                        "type": "string",
                        "default": "ai",
                        "description": "审核来源标识（默认 ai）",
                    },
                    "results": {
                        "type": "array",
                        "description": "逐条视频审核结果数组",
                        "items": {
                            "type": "object",
                            "properties": {
                                "suite_dir": {"type": "string", "description": "所属套/任务目录绝对路径"},
                                "item_key": {"type": "string", "description": "片段在 suite_dir 下的相对路径或文件名（如 downloads/videos/01.mp4 或 01.mp4）"},
                                "file_path": {"type": "string", "description": "可选：视频绝对路径（未提供 item_key 时自动推导）"},
                                "status": {
                                    "type": "string",
                                    "enum": ["approved", "rework", "deferred", "rejected", "unreviewed"],
                                    "description": "审核标签：approved=通过, rework=待返修, deferred=暂缓, rejected=淘汰, unreviewed=未审",
                                },
                                "flip_suggested": {
                                    "type": "boolean",
                                    "default": False,
                                    "description": "若片段本身画质正常但左右方向与本套多数片段镜像相反，设为 true（界面将高亮并支持一键左右翻转修复）",
                                },
                                "note": {"type": "string", "description": "具体返修原因或审核备注（status=rework 时务必写清楚具体问题与秒数）"},
                            },
                            "required": ["status"],
                        },
                    },
                },
                "required": ["results"],
            },
        },
        {
            "name": "flowcue_archive_rework_videos",
            "description": "将指定项目目录中已标记为「🔧 待返修」的视频片段从 downloads/videos/ 安全移入 `<项目根目录>/返修/` 腾出待生成空位（默认自动跳过仅需一键左右翻转的镜像片段，不破坏其他通过/未审状态），并返回每条归档视频对应的分句索引、原提示词与审核备注，供 AI 追加英文防穿帮限定词。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "suite_dir": {"type": "string", "description": "项目/套目录绝对路径"},
                    "item_keys": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选：仅归档指定的 item_key/文件名列表；留空则归档该目录下全部确认待返修的视频",
                    },
                    "skip_flip_only": {
                        "type": "boolean",
                        "default": True,
                        "description": "是否自动跳过仅因左右镜像相反可一键翻转修复的片段（默认 true，避免浪费积分重生成）",
                    },
                },
                "required": ["suite_dir"],
            },
        },
        {
            "name": "flowcue_list_bgm_library",
            "description": "查看本地统一配乐库中的所有可用背景音乐（含曲名、标签、时长、描述词及文件路径），供 AI 从旧库选曲或避重命名。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "tag": {"type": "string", "default": "", "description": "可选：按标签过滤（如 温暖治愈 / 压抑委屈）"},
                    "search": {"type": "string", "default": "", "description": "可选：按关键词检索"},
                },
            },
        },
        {
            "name": "flowcue_list_bgm_tasks",
            "description": "查看 Gemini 网页版纯音乐生成任务队列（pending/running/done/failed）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "default": ""},
                    "project_name": {"type": "string", "default": ""},
                },
            },
        },
        {
            "name": "flowcue_add_bgm_tasks",
            "description": "向 FlowCue「🎵 音乐库与配乐」推送 Gemini 网页纯音乐生成任务（含曲名、情绪标签、无歌词纯英文配乐词及可选关联故事项目）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "tasks": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string", "description": "中文曲名"},
                                "tags": {"type": "array", "items": {"type": "string"}, "description": "1~2个情绪标签"},
                                "prompt": {"type": "string", "description": "Gemini 纯音乐英文提示词（需标明 instrumental only, no vocals, no lyrics）"},
                                "linked_project_name": {"type": "string", "default": ""},
                                "linked_project_dir": {"type": "string", "default": ""},
                            },
                            "required": ["title", "prompt"],
                        },
                    }
                },
                "required": ["tasks"],
            },
        },
        {
            "name": "flowcue_set_project_bgm",
            "description": "设置故事项目的合并配乐或主唱歌曲配置（按非口播正片长短合理选曲：短片 1 首/最多 1~2 首，中片 1~2 首，长片 2~3 首/最多 4 首；或唱歌剧情主唱歌曲 song_lead；mode=none/library/ai_auto_library/generate/song_lead）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_name_or_dir": {"type": "string"},
                    "mode": {"type": "string", "enum": ["none", "library", "ai_auto_library", "generate", "song_lead"]},
                    "bgm_path": {"type": "string", "default": ""},
                    "bgm_title": {"type": "string", "default": ""},
                    "bgm_task_id": {"type": "string", "default": ""},
                    "song_start_s": {"type": "number", "default": 0.0, "description": "仅 song_lead 模式：主唱歌曲从成片第几秒起唱"},
                    "song_end_s": {"type": "number", "description": "仅 song_lead 模式：可选截止秒数（留空按歌曲真实时长自动截止，之后结尾口播恢复原声）"},
                    "song_duration_s": {"type": "number", "default": 0.0},
                    "song_mute_original": {"type": "boolean", "default": True, "description": "仅 song_lead 模式：唱歌区间是否自动静音原视频人声防重唱"},
                    "song_orig_volume": {"type": "number", "default": 0.0, "description": "仅 song_lead 模式：唱歌区间保留原视频环境音比例 (0.0~1.0)"},
                    "song_lyrics": {"type": "string", "default": ""},
                    "bgm_tracks": {
                        "type": "array",
                        "description": "可选分幕高潮配乐计划（按非口播正片长度配置：短片 1 首/最多 1~2 首，中片 1~2 首，长片 2~3 首/最多 4 首；仅放关键高潮区间、口播段严禁配乐），出歌后按 bgm_task_id 自动回填互不覆盖",
                        "items": {
                            "type": "object",
                            "properties": {
                                "act": {"type": "string"},
                                "emotion": {"type": "string"},
                                "segment_range": {"type": "string"},
                                "start_s": {"type": "number"},
                                "end_s": {"type": "number"},
                                "bgm_task_id": {"type": "string"},
                                "bgm_path": {"type": "string"},
                                "bgm_title": {"type": "string"},
                                "tags": {"type": "array", "items": {"type": "string"}},
                                "volume": {"type": "number"},
                                "fade_in_s": {"type": "number"},
                                "fade_out_s": {"type": "number"},
                                "ducking": {"type": "boolean"},
                            },
                        },
                    },
                    "volume": {"type": "number", "default": 0.16},
                    "ducking": {"type": "boolean", "default": True},
                    "fade_in_s": {"type": "number", "default": 0.6},
                    "fade_out_s": {"type": "number", "default": 1.5},
                    "story_root_dir": {"type": "string", "default": ""},
                },
                "required": ["project_name_or_dir", "mode"],
            },
        },
        {
            "name": "flowcue_list_duet_viral_videos",
            "description": "列出合拍「原视频库」中全部爆帖视频的紧凑索引（含前20秒转写、前15秒标题摘要、时长、分辨率、首帧路径、历史已用次数）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "可选：按文件名或开头文案关键词过滤"},
                    "limit": {"type": "integer", "default": 200},
                },
            },
        },
        {
            "name": "flowcue_get_duet_viral_detail",
            "description": "读取合拍「原视频库」单条视频的完整详情（含前20秒逐词时间戳 opening_words，可用于精确计算标题卡片结束秒数）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "video_id": {"type": "string", "description": "原视频 video_id 或文件名"},
                },
                "required": ["video_id"],
            },
        },
        {
            "name": "flowcue_list_duet_person_tasks",
            "description": "读取合拍指定日期（默认今天 YYYY-MM-DD）的人物图片任务列表（含图片绝对路径、模型/分辨率/时长/提示词及当日已生成就绪的人物视频池）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "date_str": {"type": "string", "description": "可选日期 YYYY-MM-DD，留空默认今天"},
                },
            },
        },
        {
            "name": "flowcue_update_duet_person_tasks",
            "description": "批量更新合拍当日人物任务的命名、反应预设、自定义反应描述词、Flow模型、分辨率、时长、画幅比例或首尾闭环开关，并实时刷新界面。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "date_str": {"type": "string", "description": "可选日期 YYYY-MM-DD，留空默认今天"},
                    "updates": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "task_id": {"type": "string"},
                                "index": {"type": "integer"},
                                "new_name": {"type": "string"},
                                "preset_id": {"type": "string"},
                                "prompt": {"type": "string"},
                                "model": {"type": "string"},
                                "resolution": {"type": "string"},
                                "duration": {"type": "integer"},
                                "aspect_ratio": {"type": "string"},
                                "seamless_loop_end_frame": {"type": "boolean"},
                                "review_state": {"type": "string"},
                            },
                        },
                    },
                },
                "required": ["updates"],
            },
        },
        {
            "name": "flowcue_list_duet_reaction_presets",
            "description": "列出合拍人物反应提示词预设库全部预设（供 AI 选用或避免重复建预设）。",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "flowcue_save_duet_reaction_preset",
            "description": "新增或更新一条合拍人物反应提示词预设（需强调静默专注反应、不说话防嘴型穿帮），并实时刷新界面。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "prompt": {"type": "string"},
                    "preset_id": {"type": "string"},
                    "category": {"type": "string", "default": "自定义反应"},
                    "description": {"type": "string"},
                },
                "required": ["name", "prompt"],
            },
        },
        {
            "name": "flowcue_get_duet_merge_workspace",
            "description": "一次性读取合拍编排全部上下文：用户输入的标题与电话清单、当日已生成人物视频池、原视频库紧凑索引、48套合拍模板摘要、标题/电话卡预设摘要以及创作图鉴 4 个合拍板块卡牌索引。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "date_str": {"type": "string", "description": "编排日期 YYYY-MM-DD，留空默认今天"},
                    "person_date": {"type": "string", "description": "人物视频池日期 YYYY-MM-DD，留空默认跟随编排日期"},
                },
            },
        },
        {
            "name": "flowcue_render_duet_card_png",
            "description": "离线渲染一张 1080×1920 透明背景 PNG 标题卡片或电话卡片（支持 engine='html' 由 AI 自由编写 HTML/CSS/SVG 结合本地字体库创新设计，或 engine='qpainter' 套用内置187预设并微调）。返回 PNG 绝对路径及四角透明通道校验结果。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "engine": {"type": "string", "enum": ["html", "qpainter"], "default": "html"},
                    "out_filename": {"type": "string", "description": "输出文件名（如 title_01.png / phone_default.png）"},
                    "html_content": {"type": "string", "description": "当 engine='html' 时必填：完整 HTML 或 body 内片段（透明底，绝对定位控制画面落点）"},
                    "extra_css": {"type": "string"},
                    "font_families": {"type": "array", "items": {"type": "string"}, "description": "要注册的本地字体族名（如 ['Oswald', 'Montserrat', 'Anton']）"},
                    "preset_name": {"type": "string", "description": "当 engine='qpainter' 时可选的预设名"},
                    "text": {"type": "string", "description": "当 engine='qpainter' 时的文字内容"},
                    "cfg": {"type": "object", "description": "当 engine='qpainter' 时的样式覆盖参数"},
                    "width": {"type": "integer", "default": 1080},
                    "height": {"type": "integer", "default": 1920},
                    "split_y": {"type": "integer", "default": 960},
                },
            },
        },
        {
            "name": "flowcue_save_duet_merge_plan",
            "description": "批量回写合拍任务的完整编排方案（匹配原视频、均衡分配人物视频且单片绝不重复、合拍模板、标题结束秒数、电话起始秒数、标题/电话卡片模式与透明PNG/HTML/预设），并实时通知桌面端刷新预览。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "date_str": {"type": "string"},
                    "person_date": {"type": "string"},
                    "render_cards": {"type": "boolean", "default": True},
                    "task_plans": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "task_id": {"type": "string"},
                                "index": {"type": "integer"},
                                "viral_video_id": {"type": "string"},
                                "template_name": {"type": "string"},
                                "person_ids": {"type": "array", "items": {"type": "string"}},
                                "person_names": {"type": "array", "items": {"type": "string"}},
                                "title_card_mode": {"type": "string", "enum": ["qpainter", "html", "image", "none"]},
                                "title_card_preset": {"type": "string"},
                                "title_card_cfg": {"type": "object"},
                                "title_card_html": {"type": "string"},
                                "title_card_png": {"type": "string"},
                                "title_end_sec": {"type": "number"},
                                "phone_card_mode": {"type": "string", "enum": ["qpainter", "html", "image", "none"]},
                                "phone_card_preset": {"type": "string"},
                                "phone_card_cfg": {"type": "object"},
                                "phone_card_html": {"type": "string"},
                                "phone_card_png": {"type": "string"},
                                "phone_start_sec": {"type": ["number", "null"]},
                                "output_name": {"type": "string"},
                                "match_reason": {"type": "string"},
                            },
                        },
                    },
                },
                "required": ["task_plans"],
            },
        },
        {
            "name": "flowcue_refresh_ui",
            "description": "手动触发运行中的 FlowCue 桌面窗口立即重载指定模块界面。",
            "inputSchema": {
                "type": "object",
                "properties": {"scope": {"type": "string", "enum": ["all", "presets", "projects", "batch", "story", "gpt_images", "atlas", "bgm", "quick_review", "duet"], "default": "all"}},
            },
        },
    ]


class FlowCueMCPDispatcher:
    """Routes MCP JSON-RPC requests to FlowCueMCPCore."""

    def __init__(self, core: FlowCueMCPCore):
        self.core = core
        self._tool_handlers: dict[str, Callable[[dict], dict]] = {
            "flowcue_get_status": lambda a: self.core.get_status(),
            "flowcue_list_workspaces": lambda a: self.core.list_workspaces(),
            "flowcue_list_presets": lambda a: self.core.list_presets(
                kind=a.get("kind", "all"),
                group_id=a.get("group_id", ""),
                keyword=a.get("keyword", ""),
            ),
            "flowcue_create_preset": lambda a: self.core.create_preset(
                kind=a["kind"],
                name=a["name"],
                content=a["content"],
                color=a.get("color", ""),
                group_id=a.get("group_id", ""),
            ),
            "flowcue_update_preset": lambda a: self.core.update_preset(
                kind=a["kind"],
                preset_id=a["preset_id"],
                name=a.get("name"),
                content=a.get("content"),
                color=a.get("color"),
            ),
            "flowcue_delete_preset": lambda a: self.core.delete_preset(
                kind=a["kind"],
                preset_id=a["preset_id"],
            ),
            "flowcue_list_projects": lambda a: self.core.list_projects(
                workspace_id=a.get("workspace_id", ""),
            ),
            "flowcue_get_project_detail": lambda a: self.core.get_project_detail(
                project_id=a["project_id"],
                workspace_id=a.get("workspace_id", ""),
            ),
            "flowcue_list_project_images": lambda a: self.core.list_project_images(
                project_id=a["project_id"],
                workspace_id=a.get("workspace_id", ""),
                extra_dir=a.get("extra_dir", ""),
            ),
            "flowcue_create_project": lambda a: self.core.create_project(
                col1_name=a["col1_name"],
                spanish_text=a.get("spanish_text", ""),
                chinese_text=a.get("chinese_text", ""),
                col7_notes=a.get("col7_notes", ""),
                google_drive_url=a.get("google_drive_url", ""),
                custom_srt_text=a.get("custom_srt_text", ""),
                segments=a.get("segments"),
                image_paths=a.get("image_paths"),
                selected_template_id=a.get("selected_template_id", ""),
                selected_motion_id=a.get("selected_motion_id", ""),
                selected_resolution=a.get("selected_resolution", ""),
                head_720p_count=a.get("head_720p_count"),
                workspace_id=a.get("workspace_id", ""),
            ),
            "flowcue_update_project_segments": lambda a: self.core.update_project_segments(
                project_id=a["project_id"],
                workspace_id=a.get("workspace_id", ""),
                selected_template_id=a.get("selected_template_id"),
                selected_motion_id=a.get("selected_motion_id"),
                selected_resolution=a.get("selected_resolution"),
                head_720p_count=a.get("head_720p_count"),
                enable_end_frame=a.get("enable_end_frame"),
                chinese_text=a.get("chinese_text"),
                spanish_text=a.get("spanish_text"),
                custom_srt_text=a.get("custom_srt_text"),
                sync_spanish_text=bool(a.get("sync_spanish_text", False)),
                segment_updates=a.get("segment_updates"),
                copy_external_images=a.get("copy_external_images", True),
            ),
            "flowcue_update_project_reels_cards": lambda a: self.core.update_project_reels_cards(
                project_id=a["project_id"],
                workspace_id=a.get("workspace_id", ""),
                title_brief=a.get("title_brief"),
                title_spoken_text=a.get("title_spoken_text"),
                title_card_path=a.get("title_card_path"),
                title_card_end_sec=a.get("title_card_end_sec"),
                phone_card_name=a.get("phone_card_name"),
                phone_card_path=a.get("phone_card_path"),
                phone_card_start_sec=a.get("phone_card_start_sec"),
            ),
            "flowcue_get_story_workspace": lambda a: self.core.get_story_workspace(),
            "flowcue_set_story_root": lambda a: self.core.set_story_root(
                story_root_dir=a["story_root_dir"],
            ),
            "flowcue_list_story_projects": lambda a: self.core.list_story_projects(
                story_root_dir=a.get("story_root_dir", ""),
            ),
            "flowcue_prepare_story_project": lambda a: self.core.prepare_story_project(
                project_name=a["project_name"],
                story_root_dir=a.get("story_root_dir", ""),
                outline=a.get("outline"),
                segments=a.get("segments"),
                auto_number=a.get("auto_number", True),
                default_platform=a.get("default_platform", ""),
                default_flow_mode=a.get("default_flow_mode") or a.get("flow_mode") or "",
                song_asset=a.get("song_asset"),
            ),
            "flowcue_set_story_segment_engines": lambda a: self.core.set_story_segment_engines(
                project_name_or_dir=a["project_name_or_dir"],
                story_root_dir=a.get("story_root_dir", ""),
                default_platform=a.get("default_platform", ""),
                flow_mode=a.get("flow_mode") or a.get("mode") or "",
                apply_all=bool(a.get("apply_all", False)),
                segment_updates=a.get("segment_updates"),
            ),
            "flowcue_get_story_review_notes": lambda a: self.core.get_story_review_notes(
                project_name_or_dir=a["project_name_or_dir"],
                story_root_dir=a.get("story_root_dir", ""),
            ),
            "flowcue_get_edit_rules": lambda a: self.core.get_edit_rules(),
            "flowcue_submit_story_edit_plan": lambda a: self.core.submit_story_edit_plan(
                edit_plan=a["edit_plan"],
                project_name_or_dir=a.get("project_name_or_dir", ""),
                story_root_dir=a.get("story_root_dir", ""),
            ),
            "flowcue_get_story_edit_job": lambda a: self.core.get_story_edit_job(
                job_id=a.get("job_id", ""),
                project_name_or_dir=a.get("project_name_or_dir", ""),
                story_root_dir=a.get("story_root_dir", ""),
            ),
            "flowcue_get_story_asset_notes": lambda a: self.core.get_story_asset_notes(
                project_name_or_dir=a.get("project_name_or_dir", ""),
                story_root_dir=a.get("story_root_dir", ""),
                include_all_assets=bool(a.get("include_all_assets", False)),
            ),
            "flowcue_list_gpt_image_tasks": lambda a: self.core.list_gpt_image_tasks(
                status=a.get("status", ""),
                project_name=a.get("project_name", ""),
                stage=a.get("stage", ""),
            ),
            "flowcue_add_gpt_image_tasks": lambda a: self.core.add_gpt_image_tasks(
                tasks=a.get("tasks"),
                project_name=a.get("project_name", ""),
                stage=a.get("stage", ""),
                projects_root_dir=a.get("projects_root_dir", ""),
                default_output_dir=a.get("default_output_dir", ""),
                clear_existing=bool(a.get("clear_existing", False)),
                manifest_path=a.get("manifest_path", ""),
            ),
            "flowcue_update_gpt_image_task": lambda a: self.core.update_gpt_image_task(
                task_id=a["task_id"],
                name=a.get("name"),
                prompt=a.get("prompt"),
                size=a.get("size"),
                image_paths=a.get("image_paths"),
                project_name=a.get("project_name"),
                stage=a.get("stage"),
                output_dir=a.get("output_dir"),
                status=a.get("status"),
                review_status=a.get("review_status"),
                review_note=a.get("review_note"),
            ),
            "flowcue_delete_gpt_image_tasks": lambda a: self.core.delete_gpt_image_tasks(
                task_ids=a.get("task_ids"),
                clear_all=bool(a.get("clear_all", False)),
                project_name=a.get("project_name", ""),
                stage=a.get("stage", ""),
            ),
            "flowcue_set_gpt_image_settings": lambda a: self.core.set_gpt_image_settings(
                projects_root_dir=a.get("projects_root_dir"),
                default_output_dir=a.get("default_output_dir"),
                max_tasks_per_account=a.get("max_tasks_per_account"),
                batch_concurrency=a.get("batch_concurrency"),
                task_timeout_sec=a.get("task_timeout_sec"),
                collage_over_3=a.get("collage_over_3"),
                auto_nudge=a.get("auto_nudge"),
                web_search=a.get("web_search"),
                browser_group=a.get("browser_group"),
                clear_today_anomalies=bool(a.get("clear_today_anomalies", False)),
            ),
            "flowcue_get_gpt_image_review_notes": lambda a: self.core.get_gpt_image_review_notes(
                project_name=a.get("project_name", ""),
                stage=a.get("stage", ""),
            ),
            "flowcue_rework_gpt_image_tasks": lambda a: self.core.rework_gpt_image_tasks(
                items=a["items"],
            ),
            "flowcue_get_project_intake": lambda a: self.core.get_project_intake(
                project_name=a.get("project_name", ""),
            ),
            "flowcue_rename_gpt_project": lambda a: self.core.rename_gpt_project(
                old_project_name=a["old_project_name"],
                new_project_name=a.get("new_project_name", ""),
                short_title=a.get("short_title", ""),
                date_str=a.get("date_str", ""),
            ),
            "flowcue_download_ref_video": lambda a: self.core.download_ref_video(
                project_name=a.get("project_name", ""),
                ref_url=a.get("ref_url", ""),
                target_dir=a.get("target_dir", ""),
                force=bool(a.get("force", False)),
            ),
            "flowcue_list_atlas_index": lambda a: self.core.list_atlas_index(
                category=a.get("category", ""),
                stage=a.get("stage", ""),
                pinned_only=bool(a.get("pinned_only", False)),
            ),
            "flowcue_search_atlas_cards": lambda a: self.core.search_atlas_cards(
                query=a.get("query", ""),
                category=a.get("category", ""),
                stage=a.get("stage", ""),
                pinned_only=bool(a.get("pinned_only", False)),
                limit=int(a.get("limit") or 20),
            ),
            "flowcue_get_atlas_card": lambda a: self.core.get_atlas_card(
                card_id=a["card_id"],
            ),
            "flowcue_save_atlas_card": lambda a: self.core.save_atlas_card(
                title=a["title"],
                category=a["category"],
                summary=a["summary"],
                core_principles=a["core_principles"],
                prompt_blueprint=a["prompt_blueprint"],
                pitfalls=a.get("pitfalls"),
                target_stages=a.get("target_stages"),
                tags=a.get("tags"),
                media_paths=a.get("media_paths"),
                card_id=a.get("card_id", ""),
                source_project=a.get("source_project", ""),
                source_url=a.get("source_url", ""),
                pinned=bool(a.get("pinned", False)),
                cli_alias=a.get("cli_alias", ""),
            ),
            "flowcue_set_project_atlas_recipe": lambda a: self.core.set_project_atlas_recipe(
                project_name=a["project_name"],
                card_ids=a.get("card_ids"),
                reason=a.get("reason", ""),
                max_cards=a.get("max_cards", 3),
            ),
            "flowcue_list_batch_projects": lambda a: self.core.list_batch_projects(),
            "flowcue_get_batch_project": lambda a: self.core.get_batch_project(
                project_id_or_name=a["project_id_or_name"],
            ),
            "flowcue_create_batch_project": lambda a: self.core.create_batch_project(
                items=a["items"],
                name=a.get("name", ""),
                model=a.get("model", ""),
                duration=a.get("duration", 8),
                aspect_ratio=a.get("aspect_ratio", "9:16"),
                resolution=a.get("resolution", ""),
                head_720p_count=a.get("head_720p_count", 3),
                points_cost=a.get("points_cost", 50),
                output_dir=a.get("output_dir", ""),
                template_id=a.get("template_id", ""),
            ),
            "flowcue_update_batch_project": lambda a: self.core.update_batch_project(
                project_id_or_name=a["project_id_or_name"],
                name=a.get("name"),
                model=a.get("model"),
                duration=a.get("duration"),
                aspect_ratio=a.get("aspect_ratio"),
                resolution=a.get("resolution"),
                head_720p_count=a.get("head_720p_count"),
                points_cost=a.get("points_cost"),
                output_dir=a.get("output_dir"),
                template_id=a.get("template_id"),
                items=a.get("items"),
                append_items=a.get("append_items"),
                item_updates=a.get("item_updates"),
            ),
            "flowcue_delete_batch_project": lambda a: self.core.delete_batch_project(
                project_id_or_name=a["project_id_or_name"],
            ),
            "flowcue_set_batch_dir": lambda a: self.core.set_batch_dir(
                batch_generate_dir=a.get("batch_generate_dir"),
                batch_browser_download_dir=a.get("batch_browser_download_dir"),
            ),
            "flowcue_get_quick_review_items": lambda a: self.core.get_quick_review_items(
                suite_dirs=a.get("suite_dirs"),
                folder_path=a.get("folder_path", ""),
                only_unreviewed=bool(a.get("only_unreviewed", False)),
                include_images=bool(a.get("include_images", False)),
            ),
            "flowcue_save_quick_review_results": lambda a: self.core.save_quick_review_results(
                results=a["results"],
                folder_path=a.get("folder_path", ""),
                source=a.get("source", "ai"),
            ),
            "flowcue_archive_rework_videos": lambda a: self.core.archive_rework_videos(
                suite_dir=a["suite_dir"],
                item_keys=a.get("item_keys"),
                skip_flip_only=bool(a.get("skip_flip_only", True)),
            ),
            "flowcue_list_bgm_library": lambda a: self.core.list_bgm_library(
                tag=a.get("tag", ""),
                search=a.get("search", ""),
            ),
            "flowcue_list_bgm_tasks": lambda a: self.core.list_bgm_tasks(
                status=a.get("status", ""),
                project_name=a.get("project_name", ""),
            ),
            "flowcue_add_bgm_tasks": lambda a: self.core.add_bgm_tasks(
                tasks=a.get("tasks") or [],
            ),
            "flowcue_set_project_bgm": lambda a: self.core.set_project_bgm(
                project_name_or_dir=a["project_name_or_dir"],
                mode=a.get("mode", "library"),
                bgm_path=a.get("bgm_path", ""),
                bgm_title=a.get("bgm_title", ""),
                bgm_task_id=a.get("bgm_task_id", ""),
                bgm_tracks=a.get("bgm_tracks"),
                volume=(float(a["volume"]) if "volume" in a and a["volume"] is not None else None),
                ducking=(bool(a["ducking"]) if "ducking" in a and a["ducking"] is not None else None),
                fade_in_s=(float(a["fade_in_s"]) if "fade_in_s" in a and a["fade_in_s"] is not None else None),
                fade_out_s=(float(a["fade_out_s"]) if "fade_out_s" in a and a["fade_out_s"] is not None else None),
                song_start_s=float(a.get("song_start_s", 0.0) or 0.0),
                song_end_s=(float(a["song_end_s"]) if a.get("song_end_s") not in (None, "") else None),
                song_duration_s=float(a.get("song_duration_s", 0.0) or 0.0),
                song_mute_original=bool(a.get("song_mute_original", True)),
                song_orig_volume=float(a.get("song_orig_volume", 0.0) or 0.0),
                song_lyrics=str(a.get("song_lyrics") or ""),
                story_root_dir=a.get("story_root_dir", ""),
            ),
            "flowcue_list_duet_viral_videos": lambda a: self.core.list_duet_viral_videos(
                query=a.get("query", ""),
                limit=int(a.get("limit") or 200),
            ),
            "flowcue_get_duet_viral_detail": lambda a: self.core.get_duet_viral_detail(
                video_id=a["video_id"],
            ),
            "flowcue_list_duet_person_tasks": lambda a: self.core.list_duet_person_tasks(
                date_str=a.get("date_str", ""),
            ),
            "flowcue_update_duet_person_tasks": lambda a: self.core.update_duet_person_tasks(
                updates=a.get("updates") or [],
                date_str=a.get("date_str", ""),
            ),
            "flowcue_list_duet_reaction_presets": lambda a: self.core.list_duet_reaction_presets(),
            "flowcue_save_duet_reaction_preset": lambda a: self.core.save_duet_reaction_preset(
                name=a["name"],
                prompt=a["prompt"],
                preset_id=a.get("preset_id", ""),
                category=a.get("category", "自定义反应"),
                description=a.get("description", ""),
            ),
            "flowcue_get_duet_merge_workspace": lambda a: self.core.get_duet_merge_workspace(
                date_str=a.get("date_str", ""),
                person_date=a.get("person_date", ""),
            ),
            "flowcue_render_duet_card_png": lambda a: self.core.render_duet_card_png(
                engine=a.get("engine", "html"),
                out_filename=a.get("out_filename", ""),
                html_content=a.get("html_content", ""),
                extra_css=a.get("extra_css", ""),
                font_families=a.get("font_families"),
                preset_name=a.get("preset_name", ""),
                text=a.get("text", ""),
                cfg=a.get("cfg"),
                width=int(a.get("width") or 1080),
                height=int(a.get("height") or 1920),
                split_y=int(a.get("split_y") or 960),
            ),
            "flowcue_save_duet_merge_plan": lambda a: self.core.save_duet_merge_plan(
                task_plans=a.get("task_plans") or [],
                date_str=a.get("date_str", ""),
                person_date=a.get("person_date", ""),
                render_cards=bool(a.get("render_cards", True)),
            ),
            "flowcue_refresh_ui": lambda a: self.core.refresh_ui(
                scope=a.get("scope", "all"),
            ),
        }

    def handle_message(self, msg: dict) -> dict | None:
        if not isinstance(msg, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}

        req_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        is_notification = "id" not in msg or req_id is None

        if method == "notifications/initialized" or method.startswith("notifications/"):
            return None

        if method == "initialize":
            client_ver = str(params.get("protocolVersion") or "2024-11-05")
            chosen_ver = client_ver if client_ver in SUPPORTED_PROTOCOL_VERSIONS else "2024-11-05"
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": chosen_ver,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "flowcue", "version": __version__},
                },
            }

        if method == "ping":
            return None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": get_mcp_tools_schema()}}

        if method == "resources/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}

        if method == "prompts/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}

        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            args = params.get("arguments")
            if args is None:
                args = {}
            if not isinstance(args, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": "arguments must be a JSON object"}], "isError": True},
                }
            handler = self._tool_handlers.get(tool_name)
            if handler is None:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"Unknown tool: {tool_name}"},
                }
            try:
                res = handler(args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}],
                        "isError": False,
                    },
                }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": f"Error: {exc}"}],
                        "isError": True,
                    },
                }

        if is_notification:
            return None
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }


def _read_next_jsonrpc(stream) -> tuple[dict | None, str]:
    """Reads either newline-delimited JSON or Content-Length framed JSON from stream."""
    while True:
        raw_line = stream.readline()
        if not raw_line:
            return None, "line"
        line = raw_line.strip()
        if not line:
            continue
        low = line.lower()
        if low.startswith("content-length:"):
            try:
                length = int(line.split(":", 1)[1].strip())
            except Exception:
                return None, "lsp"
            while True:
                hdr = stream.readline()
                if not hdr or not hdr.strip():
                    break
            body = stream.read(length)
            if not body:
                return None, "lsp"
            return json.loads(body), "lsp"
        return json.loads(line), "line"


def _write_jsonrpc(out_stream, obj: dict, mode: str = "line"):
    text = json.dumps(obj, ensure_ascii=False)
    if mode == "lsp":
        raw_bytes = text.encode("utf-8")
        out_stream.write(f"Content-Length: {len(raw_bytes)}\r\n\r\n{text}")
    else:
        out_stream.write(text + "\n")
    out_stream.flush()


def run_stdio_server(data_dir: Path | str, notify_ui: bool = True):
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    core = FlowCueMCPCore(data_dir=data_dir, notify_ui=notify_ui)
    dispatcher = FlowCueMCPDispatcher(core)

    while True:
        try:
            msg, mode = _read_next_jsonrpc(sys.stdin)
            if msg is None:
                break
        except json.JSONDecodeError as exc:
            err_resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}
            _write_jsonrpc(sys.stdout, err_resp, mode="line")
            continue
        except Exception as exc:
            sys.stderr.write(f"[FlowCue-MCP] fatal read error: {exc}\n")
            sys.stderr.flush()
            break

        try:
            resp = dispatcher.handle_message(msg)
            if resp is not None:
                _write_jsonrpc(sys.stdout, resp, mode=mode)
        except Exception as exc:
            sys.stderr.write(f"[FlowCue-MCP] dispatch error:\n{traceback.format_exc()}\n")
            sys.stderr.flush()
            if "id" in msg and msg["id"] is not None:
                _write_jsonrpc(
                    sys.stdout,
                    {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32603, "message": str(exc)}},
                    mode=mode,
                )
