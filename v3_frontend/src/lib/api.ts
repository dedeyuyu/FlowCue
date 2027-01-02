import type {
  AiQueueSnapshot,
  AtlasCard,
  AtlasOverview,
  AutoImageOverview,
  AutoImageStageSlots,
  BatchExportResult,
  BatchOverview,
  BatchProjectItem,
  BrowserOverview,
  ColabNode,
  ColabOverview,
  ComposerClip,
  GatewayStatus,
  HostedSnapshot,
  MusicOverview,
  PresetGroupItem,
  ProjectDetail,
  ProjectMediaImage,
  ProjectsOverview,
  QuickReviewPayload,
  QuickReviewPrefs,
  ReelsAutoEquipReport,
  ReelsEngineStatus,
  ReelsMergedProject,
  ReelsOverview,
  ReelsPresetBackupInfo,
  ReelsTaskItem,
  StoryDetail,
  StoryOverview,
  TutorialCatalogResponse,
  TutorialItem,
  SkillPackCatalogResponse,
  VideoCheckProjectReport,
  VideoCompareState,
  WorkspaceProjectEntry,
} from './types';

let _baseUrl = 'http://127.0.0.1:18190';
let _coreToken = '';

export async function initApiBaseUrl(): Promise<string> {
  if (window.flowcueNative?.getBackendUrl) {
    try {
      const u = await window.flowcueNative.getBackendUrl();
      if (u) _baseUrl = u.replace(/\/+$/, '');
    } catch {
      // fallback to default
    }
  }
  if (window.flowcueNative?.getCoreToken) {
    try {
      const t = await window.flowcueNative.getCoreToken();
      if (typeof t === 'string') _coreToken = t.trim();
    } catch {
      // fallback to empty
    }
  }
  return _baseUrl;
}

export function getApiBaseUrl(): string {
  return _baseUrl;
}

export function getCoreToken(): string {
  return _coreToken;
}

export function mediaStreamUrl(filePath: string, version?: number | string): string {
  const qs = new URLSearchParams({ path: filePath });
  if (version !== undefined && version !== '') qs.set('v', String(version));
  if (_coreToken) qs.set('token', _coreToken);
  return `${_baseUrl}/api/media/stream?${qs.toString()}`;
}

export function mediaThumbUrl(filePath: string, version?: number | string, maxDim = 560): string {
  const qs = new URLSearchParams({ path: filePath, max_dim: String(maxDim) });
  if (version !== undefined && version !== '') qs.set('v', String(version));
  if (_coreToken) qs.set('token', _coreToken);
  return `${_baseUrl}/api/media/thumb?${qs.toString()}`;
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const authHeaders: Record<string, string> = _coreToken ? { 'X-FlowCue-Core-Token': _coreToken } : {};
  const res = await fetch(`${_baseUrl}${path}`, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      ...authHeaders,
      ...(init?.headers || {}),
    },
  });
  const text = await res.text();
  let data: any = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { detail: text };
  }
  if (!res.ok) {
    const msg = data?.detail || data?.error || `HTTP ${res.status}`;
    throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
  }
  return data as T;
}

export const api = {
  // System & AI Queue
  getSystemStatus: () =>
    req<{
      ok: boolean;
      version: string;
      legacy_version: string;
      pid: number;
      data_dir: string;
      gateway: GatewayStatus;
      mcp_bridge?: { online: boolean; port: number };
      ai_queue: AiQueueSnapshot;
    }>('/api/system/status'),

  retryPluginGateway: () =>
    req<{ ok: boolean; gateway: GatewayStatus }>('/api/system/plugin-gateway/retry', { method: 'POST' }),

  launchLegacyApp: () =>
    req<{ ok: boolean; launched?: string; error?: string }>('/api/system/launch-legacy', { method: 'POST' }),

  getAiQueue: () => req<AiQueueSnapshot>('/api/ai-queue'),
  cancelAiJob: (jobId: string) => req<{ ok: boolean; ai_queue: AiQueueSnapshot }>(`/api/ai-queue/${encodeURIComponent(jobId)}/cancel`, { method: 'POST' }),
  retryAiJob: (jobId: string) => req<{ ok: boolean; job: any; ai_queue: AiQueueSnapshot }>(`/api/ai-queue/${encodeURIComponent(jobId)}/retry`, { method: 'POST' }),
  clearFinishedAiJobs: () => req<{ ok: boolean; removed: number; deduped: number; ai_queue: AiQueueSnapshot }>('/api/ai-queue/clear-finished', { method: 'POST' }),
  getAiJobLog: (jobId: string) => req<{ ok: boolean; job_id: string; log: string; log_path: string }>(`/api/ai-queue/${encodeURIComponent(jobId)}/log`),
  stopAllAiJobs: () => req<{ ok: boolean; stopped: number; ai_queue: AiQueueSnapshot }>('/api/ai-queue/stop-all', { method: 'POST' }),
  getAiConfig: () => req<Record<string, any>>('/api/ai-queue/config'),
  updateAiConfig: (updates: Record<string, any>) =>
    req<{ ok: boolean; config: Record<string, any> }>('/api/ai-queue/config', {
      method: 'PUT',
      body: JSON.stringify(updates),
    }),

  // Unified Settings, Presets, AGY Skills, MCP, Voices, Updates & Runtime
  getUnifiedSettings: () => req<Record<string, any>>('/api/system/settings'),
  saveUnifiedSettings: (updates: Record<string, any>) =>
    req<{ ok: boolean; settings: Record<string, any> }>('/api/system/settings', {
      method: 'PUT',
      body: JSON.stringify(updates),
    }),
  applyModelDefaults: (model: string) =>
    req<{ ok: boolean; model: string; char_duration_rules: any[]; duration_points_rules: any[]; duration_points_rules_360p: any[] }>(
      '/api/system/settings/apply-model-defaults',
      { method: 'POST', body: JSON.stringify({ model }) },
    ),
  restoreOralDefaults: () =>
    req<Record<string, any>>('/api/system/settings/restore-oral-defaults', { method: 'POST' }),

  presetsGetAll: () =>
    req<{ templates: any[]; motions: any[]; batch_templates: any[]; batch_categories: string[]; color_palette: any[] }>('/api/presets/all'),
  presetsSave: (body: { kind: 'template' | 'motion' | 'batch_template'; id?: string; name: string; content: string; color?: string; group?: string; category?: string }) =>
    req<{ ok: boolean; templates: any[]; motions: any[]; batch_templates: any[]; batch_categories: string[] }>('/api/presets/save', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  presetsDelete: (kind: 'template' | 'motion' | 'batch_template', id: string) =>
    req<{ ok: boolean; templates: any[]; motions: any[]; batch_templates: any[]; batch_categories: string[] }>('/api/presets/delete', {
      method: 'POST',
      body: JSON.stringify({ kind, id }),
    }),
  presetsReorder: (kind: 'template' | 'motion' | 'batch_template', ordered_ids: string[]) =>
    req<{ ok: boolean; templates: any[]; motions: any[]; batch_templates: any[] }>('/api/presets/reorder', {
      method: 'POST',
      body: JSON.stringify({ kind, ordered_ids }),
    }),
  presetsReset: (kind: 'template' | 'motion' | 'batch_template') =>
    req<{ ok: boolean; templates: any[]; motions: any[]; batch_templates: any[]; batch_categories: string[] }>('/api/presets/reset', {
      method: 'POST',
      body: JSON.stringify({ kind }),
    }),
  presetsBatchCategories: (action: 'add' | 'delete' | 'assign', category: string, template_ids: string[] = []) =>
    req<{ ok: boolean; batch_templates: any[]; batch_categories: string[] }>('/api/presets/batch-categories', {
      method: 'POST',
      body: JSON.stringify({ action, category, template_ids }),
    }),
  presetsImportTable: (body: { kind: 'template' | 'motion' | 'batch_template'; text: string; mode: 'append' | 'overwrite'; category?: string }) =>
    req<{ ok: boolean; added: number; updated: number; templates: any[]; motions: any[]; batch_templates: any[] }>('/api/presets/import-table', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  presetsExportJson: () => req<Record<string, any>>('/api/presets/export-json'),
  presetsImportJson: (payload: Record<string, any>) =>
    req<{ ok: boolean; templates: any[]; motions: any[]; batch_templates: any[]; batch_categories: string[] }>('/api/presets/import-json', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  agyProbe: () =>
    req<{ ok: boolean; installed: boolean; binary: string; version: string; mcp_registered: boolean; error?: string; mcp_output?: string }>(
      '/api/system/agy/probe',
      { method: 'POST' },
    ),
  agyListModels: () =>
    req<{ ok: boolean; models: string[]; raw?: string; error?: string }>('/api/system/agy/models', { method: 'POST' }),
  agyRegisterMcp: () =>
    req<{ ok: boolean; output: string }>('/api/system/agy/register-mcp', { method: 'POST' }),
  agyGetSkills: () =>
    req<{ skills_dir: string; available_skills: any[]; stages: any[]; external_skills: string[] }>('/api/system/agy/skills'),
  agySetSkillsDir: (skills_dir: string) =>
    req<{ ok: boolean; skills_dir: string }>('/api/system/agy/skills-dir', { method: 'PUT', body: JSON.stringify({ skills_dir }) }),
  agyImportSkill: (source_path: string, mode: 'link' | 'import' | 'remove_external') =>
    req<{ ok: boolean; external_skills?: string[]; result?: any }>('/api/system/agy/skills/import', {
      method: 'POST',
      body: JSON.stringify({ source_path, mode }),
    }),
  agySaveStageSkills: (body: { stage: string; skills?: string[]; reset_default?: boolean; reset_all?: boolean }) =>
    req<{ ok: boolean; stage_skills: Record<string, string[]> }>('/api/system/agy/stage-skills', {
      method: 'PUT',
      body: JSON.stringify(body),
    }),

  mcpGetInfo: () =>
    req<{ ok: boolean; bridge: { online: boolean; port: number; data_dir?: string; bridge_file?: string }; command: string; args: string[]; mcp_json: string; codex_cmd: string; tools: { name: string; description: string }[]; tool_count: number }>(
      '/api/system/mcp/info',
    ),
  mcpSelfTest: () =>
    req<{ ok: boolean; status?: any; error?: string }>('/api/system/mcp/self-test', { method: 'POST' }),

  voicesList: () => req<{ ok: boolean; voices: { name: string; style?: string; desc?: string; is_custom?: boolean }[] }>('/api/system/voices'),
  voicesAdd: (name: string, style = '', desc = '') =>
    req<{ ok: boolean; voice: any; voices: any[] }>('/api/system/voices', { method: 'POST', body: JSON.stringify({ name, style, desc }) }),
  voicesDelete: (name: string) =>
    req<{ ok: boolean; voices: any[] }>(`/api/system/voices/${encodeURIComponent(name)}`, { method: 'DELETE' }),

  updateCheck: () =>
    req<{ ok: boolean; current_version: string; latest_version?: string; has_update?: boolean; notes?: string; page_url?: string; setup_url?: string; ext_url?: string; error?: string }>(
      '/api/system/update/check',
    ),
  updateSyncExtension: (target_dir = '') =>
    req<{ ok: boolean; bundled_dir: string; bundled_version: string; discovered_dirs?: string[]; synced: any[] }>(
      '/api/system/update/sync-extension',
      { method: 'POST', body: JSON.stringify({ target_dir }) },
    ),
  runtimeStatus: () =>
    req<{ ok: boolean; ffmpeg_path: string; ffmpeg_ready: boolean; ffprobe_path: string; ffprobe_ready: boolean; videokit_dir: string; videokit_ready: boolean; bundled_extension_dir: string; bundled_extension_version: string }>(
      '/api/system/runtime/status',
    ),

  // Quick Review
  qrWorkspaceProjects: () =>
    req<{ base_path: string; story_root_dir: string; projects: WorkspaceProjectEntry[] }>('/api/quick-review/workspace-projects'),

  qrGetSuites: () => req<QuickReviewPayload>('/api/quick-review/suites'),

  qrLoadSuites: (paths: string[], append = false) =>
    req<QuickReviewPayload>('/api/quick-review/load-suites', {
      method: 'POST',
      body: JSON.stringify({ paths, append }),
    }),

  qrRefresh: () => req<QuickReviewPayload>('/api/quick-review/refresh', { method: 'POST' }),

  qrRemoveOrClear: (suiteDir = '') =>
    req<QuickReviewPayload>(
      suiteDir ? `/api/quick-review/suites?suite_dir=${encodeURIComponent(suiteDir)}` : '/api/quick-review/suites',
      { method: 'DELETE' },
    ),

  qrUpdateItem: (body: {
    suite_dir: string;
    item_key?: string;
    file_path?: string;
    status?: string;
    note?: string;
    flip_suggested?: boolean;
    source?: string;
  }) =>
    req<{ ok: boolean; saved: any; item: any }>('/api/quick-review/item/update', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  qrDeferItem: (file_path: string, suite_dir = '') =>
    req<{ ok: boolean; dest_path: string }>('/api/quick-review/item/defer', {
      method: 'POST',
      body: JSON.stringify({ file_path, suite_dir }),
    }),

  qrDeleteItem: (file_path: string, suite_dir = '') =>
    req<{ ok: boolean }>('/api/quick-review/item/delete', {
      method: 'POST',
      body: JSON.stringify({ file_path, suite_dir }),
    }),

  qrFlipItem: (file_path: string, suite_dir = '') =>
    req<{ ok: boolean; item: any }>('/api/quick-review/item/flip', {
      method: 'POST',
      body: JSON.stringify({ file_path, suite_dir }),
    }),

  qrBatchFlip: () =>
    req<{ ok: boolean; started?: boolean; total?: number; message?: string; error?: string }>('/api/quick-review/batch-flip', {
      method: 'POST',
    }),

  qrAiAudit: (body: { all_suites: boolean; suite_dirs: string[]; only_unreviewed: boolean }) =>
    req<{ ok: boolean; queued: number; already_queued?: number; suite_count?: number; clip_count?: number; message?: string; error?: string }>(
      '/api/quick-review/ai-audit',
      { method: 'POST', body: JSON.stringify(body) },
    ),

  qrAiRework: (body: { all_suites: boolean; suite_dirs: string[] }) =>
    req<{ ok: boolean; queued: number; already_queued?: number; suite_count?: number; clip_count?: number; skipped_flip_only?: number; message?: string; error?: string }>(
      '/api/quick-review/ai-rework',
      { method: 'POST', body: JSON.stringify(body) },
    ),

  qrReveal: (path: string) =>
    req<{ ok: boolean }>('/api/quick-review/reveal', { method: 'POST', body: JSON.stringify({ path }) }),

  qrGetPrefs: () => req<QuickReviewPrefs>('/api/quick-review/prefs'),
  qrSavePrefs: (prefs: Partial<QuickReviewPrefs>) =>
    req<{ ok: boolean; prefs: QuickReviewPrefs }>('/api/quick-review/prefs', {
      method: 'PUT',
      body: JSON.stringify(prefs),
    }),

  // Auto Image
  aiOverview: () => req<AutoImageOverview>('/api/auto-image/overview'),
  aiProjectSlots: (projectName: string, stage: 'assets' | 'keyframes') =>
    req<AutoImageStageSlots>(`/api/auto-image/projects/${encodeURIComponent(projectName)}/slots?stage=${stage}`),
  aiReviewItems: (projectName: string, stage: 'assets' | 'keyframes') =>
    req<{ project_name: string; stage: string; project_review_note: string; inserts: any[]; items: any[] }>(
      `/api/auto-image/projects/${encodeURIComponent(projectName)}/review-items?stage=${stage}`,
    ),
  aiCreateProject: (project_name: string) =>
    req<{ ok: boolean; project: any }>('/api/auto-image/projects', {
      method: 'POST',
      body: JSON.stringify({ project_name }),
    }),
  aiRefresh: (project_name = '') =>
    req<{ ok: boolean; synced_changes: number; overview: AutoImageOverview }>(
      project_name ? `/api/auto-image/refresh?project_name=${encodeURIComponent(project_name)}` : '/api/auto-image/refresh',
      { method: 'POST' },
    ),
  aiAddTasks: (body: { items: any[]; replace_existing?: boolean; default_project_name?: string; default_stage?: string }) =>
    req<{ ok: boolean; added_count: number; tasks: any[] }>('/api/auto-image/tasks', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  aiUpdateTask: (taskId: string, fields: Record<string, any>) =>
    req<{ ok: boolean; task: any }>(`/api/auto-image/tasks/${encodeURIComponent(taskId)}`, {
      method: 'PUT',
      body: JSON.stringify(fields),
    }),
  aiDeleteTasks: (task_ids: string[]) =>
    req<{ ok: boolean; deleted_count: number }>('/api/auto-image/tasks/delete', {
      method: 'POST',
      body: JSON.stringify({ task_ids }),
    }),
  aiReworkTasks: (task_ids: string[]) =>
    req<{ ok: boolean; archived_count?: number; reworked_count?: number }>('/api/auto-image/tasks/rework', {
      method: 'POST',
      body: JSON.stringify({ task_ids }),
    }),
  aiRetryFailed: () =>
    req<{ ok: boolean; total: number; failed: number; running: number }>('/api/auto-image/tasks/retry-failed', {
      method: 'POST',
    }),
  aiInsertEmpty: (project_name: string, stage: 'assets' | 'keyframes', name = '', size = '9:16') =>
    req<{ ok: boolean; task: any }>('/api/auto-image/tasks/insert-empty', {
      method: 'POST',
      body: JSON.stringify({ project_name, stage, name, size }),
    }),
  aiImportTable: (body: { text: string; default_project_name: string; default_stage: string; replace_existing: boolean }) =>
    req<{ ok: boolean; added_count: number }>('/api/auto-image/import-table', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  aiUpdateSettings: (settings: Record<string, any>) =>
    req<{ ok: boolean; settings: Record<string, any> }>('/api/auto-image/settings', {
      method: 'PUT',
      body: JSON.stringify(settings),
    }),
  aiClearAnomalies: (clear_cooldown = true, clear_usage = false) =>
    req<{ ok: boolean; cleared_anomalies: number; cleared_usage: number }>('/api/auto-image/anomalies/clear', {
      method: 'POST',
      body: JSON.stringify({ clear_cooldown, clear_usage }),
    }),
  aiReviewUpdateItem: (body: {
    project_name: string;
    stage: string;
    image_path?: string;
    task_id?: string;
    review_status?: string;
    review_note?: string;
  }) =>
    req<{ ok: boolean; result: any }>('/api/auto-image/review/item', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  aiReviewProjectNote: (project_name: string, note: string) =>
    req<{ ok: boolean }>('/api/auto-image/review/project-note', {
      method: 'POST',
      body: JSON.stringify({ project_name, note }),
    }),
  aiReviewDeleteImage: (body: {
    project_name: string;
    stage: string;
    image_path: string;
    task_id?: string;
    name?: string;
    remove_empty_task?: boolean;
  }) =>
    req<{ ok: boolean; undo_token?: any }>('/api/auto-image/review/delete-image', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  aiReviewRestoreImage: (undo_token: any) =>
    req<{ ok: boolean }>('/api/auto-image/review/restore-image', {
      method: 'POST',
      body: JSON.stringify({ undo_token }),
    }),
  aiReviewKeepOnly: (body: {
    project_name: string;
    stage: string;
    keep_path: string;
    all_paths?: string[];
    task_id?: string;
    name?: string;
  }) =>
    req<{ ok: boolean }>('/api/auto-image/review/keep-only', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  aiReviewReworkImage: (project_name: string, stage: string, image_path: string) =>
    req<{ ok: boolean }>('/api/auto-image/review/rework-image', {
      method: 'POST',
      body: JSON.stringify({ project_name, stage, image_path }),
    }),
  aiStartRun: (body: { scope: string; project_name: string; stage: string; checked_projects: string[] }) =>
    req<{ ok: boolean; dispatched?: number; platform?: string; error?: string }>('/api/auto-image/run/start', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  aiStopRun: () =>
    req<{ ok: boolean; stopped_browsers: number; reverted_tasks: number }>('/api/auto-image/run/stop', {
      method: 'POST',
    }),
  aiTriggerStage: (stage: string, project_names: string[], orchestrate_source = '') =>
    req<{ ok: boolean; queued: number; skipped_no_notes?: string[]; jobs: any[] }>('/api/auto-image/ai-stage', {
      method: 'POST',
      body: JSON.stringify({ stage, project_names, orchestrate_source }),
    }),

  // Auto Image M5 Extended APIs
  aiSetRoot: (root_dir: string) =>
    req<{ ok: boolean; projects_root_dir: string }>('/api/auto-image/root', {
      method: 'POST',
      body: JSON.stringify({ root_dir }),
    }),
  aiIntakePreview: (body: { html?: string; text?: string; column_mapping?: string[] | null }) =>
    req<{ ok: boolean; count: number; rows: any[] }>('/api/auto-image/intake/preview', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  aiIntakeImport: (body: { rows: any[]; import_date?: string; skip_existing?: boolean }) =>
    req<{ ok: boolean; created_count: number; created: any[]; skipped: any[] }>('/api/auto-image/intake/import', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  aiGetProjectIntake: (project_name: string) =>
    req<{ ok: boolean; project_name: string; intake: Record<string, any>; song_asset: Record<string, any> }>(
      `/api/auto-image/projects/${encodeURIComponent(project_name)}/intake`,
    ),
  aiSaveProjectIntake: (project_name: string, body: Record<string, any>) =>
    req<{ ok: boolean; project_name: string; intake: Record<string, any> }>(
      `/api/auto-image/projects/${encodeURIComponent(project_name)}/intake`,
      { method: 'PUT', body: JSON.stringify(body) },
    ),
  aiAttachSongAsset: (project_name: string, body: { audio_path: string; title?: string; lyrics?: string; start_s?: number; end_s?: number | null; mute_original_audio?: boolean }) =>
    req<{ ok: boolean; song_asset: Record<string, any> }>(
      `/api/auto-image/projects/${encodeURIComponent(project_name)}/song-asset`,
      { method: 'POST', body: JSON.stringify(body) },
    ),
  aiClearSongAsset: (project_name: string) =>
    req<{ ok: boolean }>(`/api/auto-image/projects/${encodeURIComponent(project_name)}/song-asset`, { method: 'DELETE' }),
  aiArchiveProject: (project_name: string) =>
    req<{ ok: boolean; dest_dir: string; removed_tasks: number }>(
      `/api/auto-image/projects/${encodeURIComponent(project_name)}/archive`,
      { method: 'POST' },
    ),
  aiAddReviewInsert: (body: { project_name: string; stage: string; after_key?: string; after_name?: string; after_image_path?: string; before_key?: string; before_name?: string; before_image_path?: string; note?: string; slot_name?: string }) =>
    req<{ ok: boolean; insert: any }>('/api/auto-image/review/inserts', { method: 'POST', body: JSON.stringify(body) }),
  aiUpdateReviewInsert: (insert_id: string, body: { project_name: string; note?: string }) =>
    req<{ ok: boolean; insert: any }>(`/api/auto-image/review/inserts/${encodeURIComponent(insert_id)}`, {
      method: 'PUT',
      body: JSON.stringify(body),
    }),
  aiDeleteReviewInsert: (insert_id: string, project_name: string) =>
    req<{ ok: boolean; undo_token: any }>(`/api/auto-image/review/inserts/${encodeURIComponent(insert_id)}?project_name=${encodeURIComponent(project_name)}`, {
      method: 'DELETE',
    }),
  aiDeleteReviewSlot: (body: { project_name: string; stage: string; task_id?: string; image_paths?: string[]; name?: string; insert_id?: string }) =>
    req<{ ok: boolean; undo_token?: any }>('/api/auto-image/review/delete-slot', { method: 'POST', body: JSON.stringify(body) }),
  aiReviewBrief: (project_name = '', stage = '') =>
    req<{ ok: boolean; count: number; rework_count: number; insert_count: number; ai_rework_brief: string }>(
      '/api/auto-image/review/brief',
      { method: 'POST', body: JSON.stringify({ project_name, stage }) },
    ),
  aiRunSelected: (task_ids: string[], project_name = '', stage = 'assets') =>
    req<{ ok: boolean; dispatched?: number; platform?: string; error?: string }>('/api/auto-image/tasks/run-selected', {
      method: 'POST',
      body: JSON.stringify({ task_ids, project_name, stage }),
    }),
  aiKeepPrimary: (task_id: string) =>
    req<{ ok: boolean }>('/api/auto-image/tasks/keep-primary', { method: 'POST', body: JSON.stringify({ task_id }) }),
  aiPreviewAllocation: (body: { scope: string; project_name: string; stage: string; checked_projects: string[]; only_task_ids?: string[] }) =>
    req<{
      ok: boolean;
      engine: string;
      platform: string;
      pending_count: number;
      batch_concurrency: number;
      auto_launch: boolean;
      single_window: boolean;
      eligible_online: any[];
      candidate_profiles: any[];
      cooldown_count: number;
      quota_done_count: number;
      not_logged_in_count: number;
      sample_tasks: any[];
    }>('/api/auto-image/run/preview', { method: 'POST', body: JSON.stringify(body) }),

  // Browser Manager (Phase 2)
  bmOverview: () => req<BrowserOverview>('/api/browsers/overview'),
  bmRefresh: () => req<BrowserOverview>('/api/browsers/refresh', { method: 'POST' }),
  bmScan: () =>
    req<{ ok: boolean; installations_added: number; profiles_added: number; profiles_updated: number; overview: BrowserOverview }>(
      '/api/browsers/scan',
      { method: 'POST' },
    ),
  bmCreateGroup: (name: string, color = '') =>
    req<{ ok: boolean; overview: BrowserOverview }>('/api/browsers/groups/create', {
      method: 'POST',
      body: JSON.stringify({ name, color }),
    }),
  bmDeleteGroup: (name: string) =>
    req<{ ok: boolean; overview: BrowserOverview }>('/api/browsers/groups/delete', {
      method: 'POST',
      body: JSON.stringify({ name }),
    }),
  bmProfileGroups: (profile_ids: string[], group_name: string, action: 'add' | 'remove' | 'toggle' = 'add') =>
    req<{ ok: boolean; affected: number; overview: BrowserOverview }>('/api/browsers/profiles/groups', {
      method: 'POST',
      body: JSON.stringify({ profile_ids, group_name, action }),
    }),
  bmSetVidsTier: (profile_ids: string[], tier: 'normal' | 'pro') =>
    req<{ ok: boolean; affected: number; overview: BrowserOverview }>('/api/browsers/profiles/vids-tier', {
      method: 'POST',
      body: JSON.stringify({ profile_ids, tier }),
    }),
  bmClearCooldown: (profile_ids: string[], platform = 'all') =>
    req<{ ok: boolean; cleared: number; overview: BrowserOverview }>('/api/browsers/profiles/clear-cooldown', {
      method: 'POST',
      body: JSON.stringify({ profile_ids, platform }),
    }),
  bmResetUrls: (profile_ids: string[]) =>
    req<{ ok: boolean; affected: number; overview: BrowserOverview }>('/api/browsers/profiles/reset-urls', {
      method: 'POST',
      body: JSON.stringify({ profile_ids }),
    }),
  bmDeleteProfiles: (profile_ids: string[]) =>
    req<{ ok: boolean; removed: number; overview: BrowserOverview }>('/api/browsers/profiles/delete', {
      method: 'POST',
      body: JSON.stringify({ profile_ids }),
    }),
  bmUpdateProfile: (profileId: string, fields: Record<string, any>) =>
    req<{ ok: boolean; profile: any }>(`/api/browsers/profiles/${encodeURIComponent(profileId)}`, {
      method: 'PUT',
      body: JSON.stringify(fields),
    }),
  bmLaunch: (profile_ids: string[], target: string, custom_url = '') =>
    req<{ ok: boolean; launched: number; failed: string[] }>('/api/browsers/launch', {
      method: 'POST',
      body: JSON.stringify({ profile_ids, target, custom_url }),
    }),
  bmClose: (profile_ids: string[]) =>
    req<{ ok: boolean; closed: number }>('/api/browsers/close', {
      method: 'POST',
      body: JSON.stringify({ profile_ids }),
    }),
  bmLocate: (client_id: string) =>
    req<{ ok: boolean }>('/api/browsers/locate', {
      method: 'POST',
      body: JSON.stringify({ client_id }),
    }),
  // Browser Manager M6 Extended APIs
  bmRenameGroup: (old_name: string, new_name: string) =>
    req<{ ok: boolean; overview: BrowserOverview }>('/api/browsers/groups/rename', { method: 'POST', body: JSON.stringify({ old_name, new_name }) }),
  bmSetGroupColor: (name: string, color: string) =>
    req<{ ok: boolean; overview: BrowserOverview }>('/api/browsers/groups/color', { method: 'POST', body: JSON.stringify({ name, color }) }),
  bmSetVidsLimits: (normal_limit: number, pro_limit: number) =>
    req<{ ok: boolean; normal: number; pro: number }>('/api/browsers/vids-limits', { method: 'PUT', body: JSON.stringify({ normal_limit, pro_limit }) }),
  bmAddInstallation: (body: { name?: string; exe_path: string; user_data_dir?: string; browser_kind?: string; profile_dir?: string; display_name?: string; group?: string }) =>
    req<{ ok: boolean; added: number; overview: BrowserOverview }>('/api/browsers/installations/add', { method: 'POST', body: JSON.stringify(body) }),
  bmImportShortcuts: (paths: string[], group = '默认分组') =>
    req<{ ok: boolean; imported: number; skipped: string[]; overview: BrowserOverview }>('/api/browsers/import-shortcuts', { method: 'POST', body: JSON.stringify({ paths, group }) }),
  bmRememberOnline: (client_ids: string[] = []) =>
    req<{ ok: boolean; updated: number; overview: BrowserOverview }>('/api/browsers/remember-online', { method: 'POST', body: JSON.stringify({ client_ids }) }),
  bmBatchUrls: (profile_ids: string[], urls: Record<string, string>) =>
    req<{ ok: boolean; affected: number; overview: BrowserOverview }>('/api/browsers/batch-urls', { method: 'POST', body: JSON.stringify({ profile_ids, urls }) }),
  bmAddCustomEntry: (name: string, url: string) =>
    req<{ ok: boolean; entry: any; entries: any[] }>('/api/browsers/custom-entries', { method: 'POST', body: JSON.stringify({ name, url }) }),
  bmDeleteCustomEntry: (entry_id: string) =>
    req<{ ok: boolean; entries: any[] }>(`/api/browsers/custom-entries/${encodeURIComponent(entry_id)}`, { method: 'DELETE' }),
  bmLaunchVidsBatch: (body: { group?: string; count?: number; stagger_sec?: number; skip_exhausted?: boolean }) =>
    req<{ ok: boolean; launched: number; failed?: string[]; error?: string }>('/api/browsers/launch-vids-batch', { method: 'POST', body: JSON.stringify(body) }),

  // Project Management (Phase 2)
  projOverview: (basePath = '') =>
    req<ProjectsOverview>(basePath ? `/api/projects/overview?base_path=${encodeURIComponent(basePath)}` : '/api/projects/overview'),
  projSwitchWorkspace: (base_path: string) =>
    req<{ ok: boolean; base_path: string }>('/api/projects/workspace', {
      method: 'POST',
      body: JSON.stringify({ base_path }),
    }),
  projDetail: (path: string) => req<ProjectDetail>(`/api/projects/detail?path=${encodeURIComponent(path)}`),
  projSaveDetail: (
    path: string,
    fields: Record<string, any>,
    opts?: { auto_recalc?: boolean; strip_punctuation?: boolean },
  ) =>
    req<{ ok: boolean }>('/api/projects/detail', {
      method: 'PUT',
      body: JSON.stringify({
        path,
        fields,
        auto_recalc: opts?.auto_recalc ?? true,
        strip_punctuation: opts?.strip_punctuation ?? false,
      }),
    }),
  projApplyResolutionRule: (project_paths: string[], rule: string, head_720p_count = 3) =>
    req<{ ok: boolean; updated_projects: number }>('/api/projects/apply-resolution-rule', {
      method: 'POST',
      body: JSON.stringify({ project_paths, rule, head_720p_count }),
    }),
  projBatchMetadata: (updates: Record<string, any>[]) =>
    req<{ ok: boolean; updated_count: number }>('/api/projects/batch-metadata', {
      method: 'POST',
      body: JSON.stringify({ updates }),
    }),
  projImport: (
    text: string,
    base_path = '',
    opts?: { html?: string; use_import_columns?: boolean; auto_download_links?: boolean },
  ) =>
    req<{ ok: boolean; created_count: number; paths: string[]; download_jobs?: { project_path: string; job_id: string; entry_count: number }[] }>(
      '/api/projects/import',
      {
        method: 'POST',
        body: JSON.stringify({
          text,
          html: opts?.html || '',
          base_path,
          use_import_columns: opts?.use_import_columns,
          auto_download_links: opts?.auto_download_links ?? true,
        }),
      },
    ),
  projDelete: (project_paths: string[]) =>
    req<{ ok: boolean; deleted: number; errors: string[] }>('/api/projects/delete', {
      method: 'POST',
      body: JSON.stringify({ project_paths }),
    }),
  projRelocate: (project_paths: string[] = []) =>
    req<{ ok: boolean; moved_count: number }>('/api/projects/relocate', {
      method: 'POST',
      body: JSON.stringify({ project_paths }),
    }),
  projSplice: (project_paths: string[]) =>
    req<{ ok: boolean; merged_count: number; outputs: string[]; errors: string[] }>('/api/projects/splice', {
      method: 'POST',
      body: JSON.stringify({ project_paths }),
    }),
  projAiSelectPresets: (project_paths: string[]) =>
    req<{ ok: boolean; job: any }>('/api/projects/ai-select-presets', {
      method: 'POST',
      body: JSON.stringify({ project_paths }),
    }),
  projAiTitleCards: (project_paths: string[]) =>
    req<{ ok: boolean; output_date_dir: string; job: any }>('/api/projects/ai-title-cards', {
      method: 'POST',
      body: JSON.stringify({ project_paths }),
    }),
  projAiFixSegment: (
    project_path: string,
    segment_index: number,
    reason = '',
    opts?: { segment_indices?: number[]; user_note?: string },
  ) =>
    req<{ ok: boolean; job: any }>('/api/projects/ai-fix-segment', {
      method: 'POST',
      body: JSON.stringify({
        project_path,
        segment_index,
        segment_indices: opts?.segment_indices || [],
        reason,
        user_note: opts?.user_note || '',
      }),
    }),

  // Project Management M2 Extended APIs
  projWorkspaceAdd: (name: string, base_path: string) =>
    req<{ ok: boolean; workspace: any; workspaces: any[]; active_workspace_id: string }>('/api/projects/workspaces/add', {
      method: 'POST',
      body: JSON.stringify({ name, base_path }),
    }),
  projWorkspaceUpdate: (ws_id: string, name: string, base_path = '') =>
    req<{ ok: boolean; workspace: any; workspaces: any[] }>(`/api/projects/workspaces/${encodeURIComponent(ws_id)}`, {
      method: 'PUT',
      body: JSON.stringify({ name, base_path }),
    }),
  projWorkspaceDelete: (ws_id: string) =>
    req<{ ok: boolean; workspaces: any[]; active_workspace_id: string }>(`/api/projects/workspaces/${encodeURIComponent(ws_id)}`, {
      method: 'DELETE',
    }),
  projWorkspaceSelect: (ws_id: string, base_path = '') =>
    req<{ ok: boolean; base_path: string; active_workspace_id: string }>('/api/projects/workspaces/select', {
      method: 'POST',
      body: JSON.stringify({ ws_id, base_path }),
    }),
  projGetCheckStates: (base_path = '') =>
    req<{ ok: boolean; checked_paths: string[] }>(
      base_path ? `/api/projects/check-states?base_path=${encodeURIComponent(base_path)}` : '/api/projects/check-states',
    ),
  projSaveCheckStates: (checked_paths: string[], base_path = '') =>
    req<{ ok: boolean; count: number }>('/api/projects/check-states', {
      method: 'PUT',
      body: JSON.stringify({ base_path, checked_paths }),
    }),
  projRename: (body: { path: string; index?: number; col1_name: string; col7_notes?: string }) =>
    req<{ ok: boolean; old_path: string; new_path: string; project_id: string }>('/api/projects/rename', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  projCheckVideos: (project_paths: string[] = [], custom_search_dir = '') =>
    req<{ ok: boolean; total_projects: number; ready_projects: number; total_pending: number; total_missing: number; reports: VideoCheckProjectReport[] }>(
      '/api/projects/check-videos',
      { method: 'POST', body: JSON.stringify({ project_paths, custom_search_dir }) },
    ),
  projResegment: (path: string, spanish_text: string, chinese_text?: string) =>
    req<{ ok: boolean; segment_count: number }>('/api/projects/resegment', {
      method: 'POST',
      body: JSON.stringify({ path, spanish_text, chinese_text }),
    }),
  projInsertSubSegment: (path: string, anchor_index: number, direction: 'before' | 'after', text: string, duration?: number) =>
    req<{ ok: boolean; index: number; segment: any }>('/api/projects/insert-sub-segment', {
      method: 'POST',
      body: JSON.stringify({ path, anchor_index, direction, text, duration }),
    }),
  projResetSegments: (path: string, action: 'reset_to_unified' | 'reset_uncompleted') =>
    req<{ ok: boolean; affected: number }>('/api/projects/reset-segments', {
      method: 'POST',
      body: JSON.stringify({ path, action }),
    }),
  projExportBatches: (project_paths: string[], fallback_template_id = '', fallback_motion_id = '') =>
    req<{ ok: boolean } & BatchExportResult>('/api/projects/export-batches', {
      method: 'POST',
      body: JSON.stringify({ project_paths, fallback_template_id, fallback_motion_id }),
    }),
  projImportReport: (path: string, report_json: string) =>
    req<{ ok: boolean; total: number; success_count: number; fail_count: number }>('/api/projects/import-report', {
      method: 'POST',
      body: JSON.stringify({ path, report_json }),
    }),
  projImportPreview: (text: string, html = '') =>
    req<{ ok: boolean; columns: string[]; row_count: number; rows: Record<string, string>[] }>('/api/projects/import-preview', {
      method: 'POST',
      body: JSON.stringify({ text, html }),
    }),
  projTableImportSegments: (body: {
    path: string;
    text: string;
    html?: string;
    skip_header?: boolean;
    text_col?: number;
    image_col?: number;
    preview_only?: boolean;
  }) =>
    req<{
      ok: boolean;
      count: number;
      applied: boolean;
      rows: { text: string; length: number; duration: number; raw_image: string; matched_image: string; image_status: string }[];
    }>('/api/projects/table-import-segments', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  presetsGetGroups: () =>
    req<{ ok: boolean; template_groups: PresetGroupItem[]; motion_groups: PresetGroupItem[] }>('/api/presets/groups'),
  presetsSaveGroup: (body: { kind: 'template' | 'motion'; id?: string; name: string; item_ids: string[] }) =>
    req<{ ok: boolean; template_groups: PresetGroupItem[]; motion_groups: PresetGroupItem[] }>('/api/presets/groups/save', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  presetsDeleteGroup: (kind: 'template' | 'motion', id: string) =>
    req<{ ok: boolean; template_groups: PresetGroupItem[]; motion_groups: PresetGroupItem[] }>('/api/presets/groups/delete', {
      method: 'POST',
      body: JSON.stringify({ kind, id }),
    }),
  projApplyPresetBatch: (body: {
    path: string;
    segment_indices: number[];
    template_id?: string | null;
    motion_id?: string | null;
    mode?: string | null;
    duration?: number | null;
    resolution?: string | null;
    image_name?: string | null;
    end_image_name?: string | null;
    group_kind?: string;
    group_id?: string;
    distribution?: 'round_robin' | 'block';
    reset_to_default?: boolean;
  }) =>
    req<{ ok: boolean; updated_count: number }>('/api/projects/apply-preset-batch', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  // Project Media Manager APIs
  projMediaUpload: (project_path: string, file_paths: string[]) =>
    req<{ ok: boolean; copied: string[]; copied_count: number; images: ProjectMediaImage[] }>('/api/projects/media/upload-local', {
      method: 'POST',
      body: JSON.stringify({ project_path, file_paths }),
    }),
  projMediaFlip: (project_path: string, image_names: string[]) =>
    req<{ ok: boolean; flipped: number; errors: string[]; images: ProjectMediaImage[] }>('/api/projects/media/flip', {
      method: 'POST',
      body: JSON.stringify({ project_path, image_names }),
    }),
  projMediaRename: (project_path: string, old_name: string, new_name: string) =>
    req<{ ok: boolean; old_name: string; new_name: string; updated_refs: number; images: ProjectMediaImage[] }>(
      '/api/projects/media/rename',
      { method: 'POST', body: JSON.stringify({ project_path, old_name, new_name }) },
    ),
  projMediaAutoNumber: (body: { scope: 'project' | 'workspace'; project_path?: string; base_path?: string; start_index?: number }) =>
    req<{ ok: boolean; scope: string; images?: ProjectMediaImage[]; projects_renumbered?: number; next_index?: number }>(
      '/api/projects/media/auto-number',
      { method: 'POST', body: JSON.stringify(body) },
    ),
  projMediaDelete: (project_path: string, image_names: string[]) =>
    req<{ ok: boolean; deleted: number; errors: string[]; images: ProjectMediaImage[] }>('/api/projects/media/delete', {
      method: 'POST',
      body: JSON.stringify({ project_path, image_names }),
    }),
  projMediaDownload: (project_path: string, urls_text: string, auto_rename = true) =>
    req<{ ok: boolean; job_id: string; entry_count: number }>('/api/projects/media/download', {
      method: 'POST',
      body: JSON.stringify({ project_path, urls_text, auto_rename }),
    }),
  projGdriveCookiesGet: () =>
    req<{ ok: boolean; file_path: string; exists: boolean; summary: Record<string, any> }>('/api/projects/media/gdrive-cookies'),
  projGdriveCookiesSave: (body: { file_path?: string; content?: string }) =>
    req<{ ok: boolean; file_path: string; summary: Record<string, any> }>('/api/projects/media/gdrive-cookies', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  projGdriveCookiesClear: () =>
    req<{ ok: boolean }>('/api/projects/media/gdrive-cookies', { method: 'DELETE' }),

  // Video Compare & Parallel Splice APIs
  vcGetState: (path: string) =>
    req<VideoCompareState>(`/api/video-compare/state?path=${encodeURIComponent(path)}`),
  vcUpdateCutPoints: (body: { path: string; segment_index: number; cut_in?: number; cut_out?: number; restore_ai?: boolean }) =>
    req<{ ok: boolean } & VideoCompareState>('/api/video-compare/cut-points', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  vcRecalcCuts: (path: string, pad_before: number, pad_after: number) =>
    req<{ ok: boolean; updated: number } & VideoCompareState>('/api/video-compare/recalc-cuts', {
      method: 'POST',
      body: JSON.stringify({ path, pad_before, pad_after }),
    }),
  vcMark: (
    path: string,
    action: 'mark_ok' | 'unmark' | 'mark_delete' | 'direct_delete' | 'delete_all_marked',
    segment_index = -1,
  ) =>
    req<{ ok: boolean; deleted: number } & VideoCompareState>('/api/video-compare/mark', {
      method: 'POST',
      body: JSON.stringify({ path, action, segment_index }),
    }),
  vcVerifyStart: (body: {
    project_paths: string[];
    engine?: string;
    parallel_tasks?: number;
    parallel_segments?: number;
    skip_verified?: boolean;
    ignore_cache?: boolean;
    pad_before?: number;
    pad_after?: number;
  }) =>
    req<{ ok: boolean; job_id?: string; error?: string }>('/api/video-compare/verify', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  vcVerifyStop: () => req<{ ok: boolean }>('/api/video-compare/verify/stop', { method: 'POST' }),
  vcVerifyStatus: () =>
    req<{ running: boolean; cancel: boolean; job_id: string; done: number; total: number; errors: string[] }>(
      '/api/video-compare/verify/status',
    ),
  vcSpliceStart: (body: {
    project_paths: string[];
    parallel_tasks?: number;
    reuse_existing?: boolean;
    custom_srt_by_path?: Record<string, string>;
    send_to_reels?: boolean;
  }) =>
    req<{ ok: boolean; job_id?: string; total?: number; error?: string }>('/api/video-compare/splice', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  vcSpliceStop: () => req<{ ok: boolean }>('/api/video-compare/splice/stop', { method: 'POST' }),
  vcSpliceStatus: () =>
    req<{
      running: boolean;
      cancel: boolean;
      job_id: string;
      done: number;
      total: number;
      outputs: string[];
      errors: string[];
      progress: Record<string, { pct: number; msg: string }>;
    }>('/api/video-compare/splice/status'),
  projGetRules: () => req<Record<string, any>>('/api/projects/rules'),
  projSaveRules: (rules: Record<string, any>) =>
    req<{ ok: boolean; rules: Record<string, any> }>('/api/projects/rules', {
      method: 'PUT',
      body: JSON.stringify(rules),
    }),
  projSavePreset: (body: { kind: 'template' | 'motion'; id?: string; name: string; content: string; color?: string; group?: string }) =>
    req<{ ok: boolean; templates: any[]; motions: any[] }>('/api/projects/presets', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  projDeletePreset: (kind: 'template' | 'motion', id: string) =>
    req<{ ok: boolean; templates: any[]; motions: any[] }>('/api/projects/presets/delete', {
      method: 'POST',
      body: JSON.stringify({ kind, id }),
    }),

  // Global Hosted Mode (Phase 2)
  hostedSnapshot: () => req<HostedSnapshot>('/api/hosted/snapshot'),
  hostedUpdateConfig: (cfg: Record<string, any>) =>
    req<HostedSnapshot>('/api/hosted/config', {
      method: 'PUT',
      body: JSON.stringify(cfg),
    }),
  hostedAllocate: (project_paths: string[], engine?: string, vids_quota_per_browser = 25, workspace_base_path = '') =>
    req<{ ok: boolean; engine: string; total_tasks: number; batch_count: number; batches: any[]; warnings: string[]; message?: string }>(
      '/api/hosted/allocate',
      {
        method: 'POST',
        body: JSON.stringify({ project_paths, engine, vids_quota_per_browser, workspace_base_path }),
      },
    ),
  hostedConfirmPreview: (project_paths: string[], engine?: string, vids_quota_per_browser = 25, workspace_base_path = '') =>
    req<{ ok: boolean; engine: string; default_aspect_ratio: string; is_landscape_16_9: boolean; total_tasks: number; total_points: number; estimated_batches: number; ratio_warnings: string[]; preset_warnings: string[]; image_warnings: string[] }>(
      '/api/hosted/confirm-preview',
      { method: 'POST', body: JSON.stringify({ project_paths, engine, vids_quota_per_browser, workspace_base_path }) },
    ),
  hostedPreupload: (flip_failed = false) =>
    req<{ ok: boolean; total?: number; done?: number; flipped?: number; sent_clients?: number; error?: string }>(
      '/api/hosted/preupload',
      { method: 'POST', body: JSON.stringify({ flip_failed }) },
    ),
  hostedCruise: (mode: 'once' | 'loop' | 'stop', group = '', interval_min = 10) =>
    req<{ ok: boolean; running: boolean; pinged?: number; mode?: string }>('/api/hosted/cruise', {
      method: 'POST',
      body: JSON.stringify({ mode, group, interval_min }),
    }),
  hostedSyncWindowTitles: () =>
    req<{ ok: boolean; synced: number }>('/api/hosted/sync-window-titles', { method: 'POST' }),
  hostedClear: () => req<{ ok: boolean }>('/api/hosted/clear', { method: 'POST' }),
  hostedStart: () => req<{ ok: boolean; dispatched_batches?: number; error?: string }>('/api/hosted/start', { method: 'POST' }),
  hostedStop: () => req<{ ok: boolean; stopped: number }>('/api/hosted/stop', { method: 'POST' }),
  hostedClearFlowMedia: () => req<{ ok: boolean; sent_flow_clients: number }>('/api/hosted/clear-flow-media', { method: 'POST' }),
  hostedRefreshPoints: () => req<{ ok: boolean; queried: number }>('/api/hosted/refresh-points', { method: 'POST' }),
  hostedCompletionSummary: () =>
    req<{
      total_projects: number;
      ready_projects: number;
      total_waiting_relocate: number;
      total_missing: number;
      rows: any[];
    }>('/api/hosted/completion-summary'),

  // ── Phase 3: Story Video ──────────────────────────────────────────────────
  storyOverview: (rootDir = '') =>
    req<StoryOverview>(rootDir ? `/api/story/overview?root_dir=${encodeURIComponent(rootDir)}` : '/api/story/overview'),
  storySetRoot: (story_root_dir: string) =>
    req<{ ok: boolean; story_root_dir: string }>('/api/story/root', {
      method: 'POST',
      body: JSON.stringify({ story_root_dir }),
    }),
  storyDetail: (path: string) => req<StoryDetail>(`/api/story/detail?path=${encodeURIComponent(path)}`),
  storySaveSegment: (body: {
    project_dir: string;
    segment_dir: string;
    segment_name: string;
    prompt?: string;
    platform?: string;
    duration?: number;
    model?: string;
    mode?: string;
    apply_all?: boolean;
  }) => req<{ ok: boolean }>('/api/story/segment', { method: 'PUT', body: JSON.stringify(body) }),
  storyReviewSegment: (body: {
    project_dir: string;
    segment_name: string;
    status: string;
    note?: string;
    tag_color?: string;
    global_note?: string;
    archive_video?: boolean;
    video_path?: string;
  }) => req<{ ok: boolean; archived_path: string }>('/api/story/review', { method: 'POST', body: JSON.stringify(body) }),
  storyDispatch: (project_dirs: string[], platform: string) =>
    req<{ ok: boolean; dispatched?: number; clients_used?: number; message?: string; error?: string }>('/api/story/dispatch', {
      method: 'POST',
      body: JSON.stringify({ project_dirs, platform }),
    }),
  storyMuseSync: (project_dirs: string[], sheet_url = '', auto_download = false) =>
    req<{ ok: boolean; rows_fetched: number; statuses: any[]; downloaded: number }>('/api/story/muse/sync', {
      method: 'POST',
      body: JSON.stringify({ project_dirs, sheet_url, auto_download }),
    }),
  storyMuseSubmitPacked: (
    project_dirs: string[],
    sheet_url = '',
    drive_folder_url = '',
    opts?: { mode?: string; tab_name?: string; only_segment_names?: string[]; assign_mode?: string; submit_to_ai?: boolean },
  ) =>
    req<{ ok: boolean; manifest_path?: string; ps1_path?: string; row_count?: number; skipped_count?: number; job?: any }>(
      '/api/story/muse/submit',
      {
        method: 'POST',
        body: JSON.stringify({
          project_dirs,
          sheet_url,
          drive_folder_url,
          mode: opts?.mode || 'all_pending',
          tab_name: opts?.tab_name || '',
          only_segment_names: opts?.only_segment_names || [],
          assign_mode: opts?.assign_mode || 'auto_assign',
          submit_to_ai: opts?.submit_to_ai ?? true,
        }),
      },
    ),
  storyMerge: (project_dir: string, bgm_path = '', bgm_volume = 0.16) =>
    req<{ ok: boolean; job: any }>('/api/story/merge', {
      method: 'POST',
      body: JSON.stringify({ project_dir, bgm_path, bgm_volume }),
    }),
  storyEditJob: (jobId: string) => req<{ ok: boolean; job: any }>(`/api/story/edit-job/${encodeURIComponent(jobId)}`),
  storySaveEditRules: (rules: Record<string, any>) =>
    req<{ ok: boolean; global_edit_rules: Record<string, any> }>('/api/story/edit-rules', {
      method: 'PUT',
      body: JSON.stringify(rules),
    }),
  storyAiStage: (
    stage: string,
    project_dirs: string[],
    opts?: { force?: boolean; strategy?: Record<string, any>; orchestrate_source?: string; atlas_recipe?: string[] },
  ) =>
    req<{ ok: boolean; queued?: number; jobs?: any[]; rework_blocked?: boolean; rework_count?: number; error?: string }>(
      '/api/story/ai-stage',
      {
        method: 'POST',
        body: JSON.stringify({
          stage,
          project_dirs,
          force: opts?.force ?? false,
          strategy: opts?.strategy,
          orchestrate_source: opts?.orchestrate_source || '',
          atlas_recipe: opts?.atlas_recipe || [],
        }),
      },
    ),

  // Story Video M4 Extended APIs
  storyFinalReview: (body: { project_dir: string; status: string; note?: string; merged_video_path?: string; trigger_ai_reedit?: boolean }) =>
    req<{ ok: boolean; final_review: any; job?: any }>('/api/story/final-review', { method: 'POST', body: JSON.stringify(body) }),
  storyGetStrategy: (path: string) =>
    req<{ ok: boolean; video_strategy: Record<string, any>; atlas_recipe: string[]; song_mode_enabled: boolean }>(
      `/api/story/strategy?path=${encodeURIComponent(path)}`,
    ),
  storySaveStrategy: (body: { project_dir: string; video_strategy: Record<string, any>; atlas_recipe?: string[]; song_mode_enabled?: boolean }) =>
    req<{ ok: boolean; project_meta: Record<string, any> }>('/api/story/strategy', { method: 'PUT', body: JSON.stringify(body) }),
  storySaveBgmConfig: (project_dir: string, bgm_config: Record<string, any>) =>
    req<{ ok: boolean; bgm_config: any }>('/api/story/bgm-config', { method: 'PUT', body: JSON.stringify({ project_dir, bgm_config }) }),
  storyImportSongAsset: (project_dir: string, audio_path: string, lyrics = '') =>
    req<{ ok: boolean; bgm_config: any }>('/api/story/song-asset/import', {
      method: 'POST',
      body: JSON.stringify({ project_dir, audio_path, lyrics }),
    }),
  storyClearSongAsset: (project_dir: string) =>
    req<{ ok: boolean; bgm_config: any }>(`/api/story/song-asset?project_dir=${encodeURIComponent(project_dir)}`, { method: 'DELETE' }),
  storyRefAdd: (segment_dir: string, source_paths: string[]) =>
    req<{ ok: boolean; images: any[] }>('/api/story/segment/ref-images/add', { method: 'POST', body: JSON.stringify({ segment_dir, source_paths }) }),
  storyRefReplace: (segment_dir: string, old_image_path: string, new_source_path: string) =>
    req<{ ok: boolean; new_path: string }>('/api/story/segment/ref-images/replace', {
      method: 'POST',
      body: JSON.stringify({ segment_dir, old_image_path, new_source_path }),
    }),
  storyRefRemove: (segment_dir: string, image_path: string) =>
    req<{ ok: boolean; images: any[] }>('/api/story/segment/ref-images/remove', { method: 'POST', body: JSON.stringify({ segment_dir, image_path }) }),
  storyRefMove: (segment_dir: string, image_path: string, delta: number) =>
    req<{ ok: boolean; images: any[] }>('/api/story/segment/ref-images/move', { method: 'POST', body: JSON.stringify({ segment_dir, image_path, delta }) }),
  storyDeleteRerun: (body: { project_dir: string; segment_name: string; video_path?: string; rerun_platform?: string }) =>
    req<{ ok: boolean; archived_path: string }>('/api/story/segment/delete-rerun', { method: 'POST', body: JSON.stringify(body) }),
  storyClearBlocked: (body: { project_dir: string; segment_dir?: string; segment_name: string; prompt?: string }) =>
    req<{ ok: boolean }>('/api/story/segment/clear-blocked', { method: 'POST', body: JSON.stringify(body) }),
  storyQuick10s: (project_dir: string, segment_name = '', apply_all = false, duration = 10) =>
    req<{ ok: boolean; updated: number }>('/api/story/segment/quick-10s', {
      method: 'POST',
      body: JSON.stringify({ project_dir, segment_name, apply_all, duration }),
    }),
  storyCopyJson: (project_dir: string, segment_name = '', platform = 'flow') =>
    req<{ ok: boolean; payload: any }>('/api/story/segment/copy-json', {
      method: 'POST',
      body: JSON.stringify({ project_dir, segment_name, platform }),
    }),
  storyGetAssets: (path: string) =>
    req<{ ok: boolean; assets: any[] }>(`/api/story/assets?path=${encodeURIComponent(path)}`),
  storySaveAssetNote: (project_dir: string, asset_key: string, note: string, asset_meta: Record<string, any> = {}) =>
    req<{ ok: boolean }>('/api/story/assets/note', { method: 'PUT', body: JSON.stringify({ project_dir, asset_key, note, asset_meta }) }),
  storyExportAssetBrief: (project_dirs: string[]) =>
    req<{ ok: boolean; path: string; markdown: string }>('/api/story/assets/export-brief', { method: 'POST', body: JSON.stringify({ project_dirs }) }),
  storyExportEditBrief: (project_dirs: string[], scope_label = '') =>
    req<{ ok: boolean; path: string; markdown: string }>('/api/story/export-brief', { method: 'POST', body: JSON.stringify({ project_dirs, scope_label }) }),
  storyCollectByDate: (project_dirs: string[], export_root_dir = '', date_str = '') =>
    req<{ ok: boolean; moved_count?: number; dest_dir?: string; skipped_count?: number; [key: string]: any }>(
      '/api/story/collect-by-date',
      { method: 'POST', body: JSON.stringify({ project_dirs, export_root_dir, date_str }) },
    ),
  storyArchiveCompleted: (project_dirs: string[]) =>
    req<{ ok: boolean; moved_count: number; moved: string[]; errors: string[] }>('/api/story/archive-completed', {
      method: 'POST',
      body: JSON.stringify({ project_dirs }),
    }),
  storyAdoptDownloads: (project_dirs: string[]) =>
    req<{ ok: boolean; adopted_count?: number; [key: string]: any }>('/api/story/adopt-downloads', {
      method: 'POST',
      body: JSON.stringify({ project_dirs }),
    }),
  storyImportOutlines: (raw_text: string, root_dir = '') =>
    req<{ ok: boolean; created_count: number; created: any[] }>('/api/story/outlines/import', {
      method: 'POST',
      body: JSON.stringify({ root_dir, raw_text }),
    }),
  storySaveOutline: (project_dir: string, outline: string) =>
    req<{ ok: boolean }>('/api/story/outline', { method: 'PUT', body: JSON.stringify({ project_dir, outline }) }),
  storyMusePrompts: (path = '') =>
    req<{ ok: boolean; templates: { id: string; title: string; prompt: string }[] }>(
      path ? `/api/story/muse/prompts?path=${encodeURIComponent(path)}` : '/api/story/muse/prompts',
    ),
  storyHostedStatus: () => req<{ ok: boolean; platforms: Record<string, any>; rh_cruise_running: boolean; online_by_platform: Record<string, number> }>('/api/story/hosted/status'),
  storyHostedStartPool: (body: { platform: string; project_dirs: string[]; group?: string; pro_group?: string; max_parallel?: number; single_window?: boolean }) =>
    req<{ ok: boolean; platform?: string; task_count?: number; batch_count?: number; error?: string }>('/api/story/hosted/start-pool', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  storyHostedStopPool: (platform: string) =>
    req<{ ok: boolean }>('/api/story/hosted/stop-pool', { method: 'POST', body: JSON.stringify({ platform }) }),
  storyHostedRhCruise: (enable: boolean) =>
    req<{ ok: boolean; running: boolean }>('/api/story/hosted/rh-cruise', { method: 'POST', body: JSON.stringify({ enable }) }),
  storyColabDispatch: (project_dirs: string[], only_incomplete = true) =>
    req<{ ok: boolean; task_count: number; online_colab: number; dispatched: number; payload: any }>('/api/story/colab/dispatch', {
      method: 'POST',
      body: JSON.stringify({ project_dirs, only_incomplete }),
    }),

  // ── Phase 3: Batch Reels ──────────────────────────────────────────────────
  reelsOverview: () => req<ReelsOverview>('/api/reels/overview'),
  reelsImport: (paths: string[], from_workspace = false) =>
    req<{ ok: boolean; added_count: number; tasks: ReelsTaskItem[] }>('/api/reels/import', {
      method: 'POST',
      body: JSON.stringify({ paths, from_workspace }),
    }),
  reelsAutoEquip: (body: {
    date_str?: string;
    apply_subtitle_preset?: boolean;
    apply_title_card?: boolean;
    trim_leading_subtitles?: boolean;
    apply_phone_card?: boolean;
    phone_card_start_sec?: number;
  }) =>
    req<{
      ok: boolean;
      matched_title: number;
      matched_phone: number;
      matched_sub: number;
      warnings?: string[];
      plan_summary?: Record<string, any>;
      tasks: ReelsTaskItem[];
    }>('/api/reels/auto-equip', { method: 'POST', body: JSON.stringify(body) }),
  reelsUpdateTask: (task_id: string, fields: Record<string, any>) =>
    req<{ ok: boolean; task: ReelsTaskItem }>('/api/reels/task', {
      method: 'PUT',
      body: JSON.stringify({ task_id, fields }),
    }),
  reelsDeleteTasks: (task_ids: string[]) =>
    req<{ ok: boolean; tasks: ReelsTaskItem[] }>('/api/reels/delete', {
      method: 'POST',
      body: JSON.stringify({ task_ids }),
    }),
  reelsManagePreset: (name: string, action: 'add' | 'delete' = 'add') =>
    req<{ ok: boolean; subtitle_presets: string[] }>('/api/reels/presets', {
      method: 'POST',
      body: JSON.stringify({ name, action }),
    }),
  reelsExport: (
    task_ids: string[] = [],
    output_dir = '',
    opts?: { limit_under_3min?: boolean; burn_subtitles?: boolean; parallel?: number },
  ) =>
    req<{ ok: boolean; exported: number; errors: string[]; tasks: ReelsTaskItem[] }>('/api/reels/export', {
      method: 'POST',
      body: JSON.stringify({
        task_ids,
        output_dir,
        limit_under_3min: opts?.limit_under_3min ?? true,
        burn_subtitles: opts?.burn_subtitles ?? true,
        parallel: opts?.parallel ?? 2,
      }),
    }),
  reelsExportCancel: () => req<{ ok: boolean }>('/api/reels/export/cancel', { method: 'POST' }),
  reelsMergedProjects: () =>
    req<{ ok: boolean; items: ReelsMergedProject[]; count: number }>('/api/reels/merged-projects'),
  reelsUpdateCardMeta: (body: { project_dir: string; title_brief?: string; phone_card_name?: string }) =>
    req<{ ok: boolean; project_dir: string; title_brief: string; title_spoken_text: string; phone_card_name: string; phone_card_path: string }>(
      '/api/reels/card-meta',
      { method: 'PUT', body: JSON.stringify(body) },
    ),
  reelsAiTitleCards: (project_dirs: string[]) =>
    req<{ ok: boolean; queued_count: number; job: any }>('/api/reels/ai-title-cards', {
      method: 'POST',
      body: JSON.stringify({ project_dirs }),
    }),
  reelsEngineStatus: () => req<ReelsEngineStatus>('/api/reels/engine/status'),
  reelsEngineStart: () => req<{ ok: boolean; runtime_installed?: boolean; error?: string }>('/api/reels/engine/start', { method: 'POST' }),
  reelsEngineStop: () => req<{ ok: boolean }>('/api/reels/engine/stop', { method: 'POST' }),
  reelsEngineRestart: () => req<{ ok: boolean }>('/api/reels/engine/restart', { method: 'POST' }),
  reelsEngineHost: (body: { parent_hwnd: number; x: number; y: number; width: number; height: number; visible: boolean; docked: boolean }) =>
    req<{ ok: boolean; docked?: boolean; visible?: boolean; hwnd?: number; error?: string }>('/api/reels/engine/host', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  reelsEngineLoadTask: (item: Record<string, any>) =>
    req<{ ok: boolean; error?: string; fileName?: string; segmentCount?: number }>('/api/reels/engine/load-task', {
      method: 'POST',
      body: JSON.stringify({ item }),
    }),
  reelsEngineLoadBatch: (items: Record<string, any>[]) =>
    req<{ ok: boolean; count?: number; totalTasks?: number; error?: string }>('/api/reels/engine/load-batch', {
      method: 'POST',
      body: JSON.stringify({ items }),
    }),
  reelsEngineSyncArchived: () => req<{ ok: boolean; addedCount?: number; prunedCount?: number; totalTasks?: number }>('/api/reels/engine/sync-archived', { method: 'POST' }),
  reelsEngineClearAll: () => req<{ ok: boolean; removedCount?: number; error?: string }>('/api/reels/engine/clear-all', { method: 'POST' }),
  reelsEnginePushCards: () => req<{ ok: boolean; updatedTasks?: number; totalCards?: number; error?: string }>('/api/reels/engine/push-cards', { method: 'POST' }),
  reelsEngineAutoEquip: (date_str = '') =>
    req<{ ok: boolean; error?: string } & Partial<ReelsAutoEquipReport>>('/api/reels/engine/auto-equip', {
      method: 'POST',
      body: JSON.stringify({ date_str }),
    }),
  reelsEngineRestoreSubtitles: () =>
    req<{ ok: boolean; restoredTasks?: number; error?: string }>('/api/reels/engine/restore-subtitles', { method: 'POST' }),
  reelsEngineLimit3Min: (enabled: boolean) =>
    req<{ ok: boolean }>('/api/reels/engine/limit-3min', { method: 'POST', body: JSON.stringify({ enabled }) }),
  reelsEngineSlimMode: (enabled: boolean) =>
    req<{ ok: boolean }>('/api/reels/engine/slim-mode', { method: 'POST', body: JSON.stringify({ enabled }) }),
  reelsEngineSyncKeys: () => req<{ ok: boolean; syncedCount?: number }>('/api/reels/engine/sync-keys', { method: 'POST' }),
  reelsEngineCommand: (endpoint: '/fit-preview' | '/toggle-header' | '/open-export-titles-presets') =>
    req<{ ok: boolean; error?: string }>('/api/reels/engine/command', { method: 'POST', body: JSON.stringify({ endpoint }) }),
  reelsPresetsInfo: () => req<{ ok: boolean } & ReelsPresetBackupInfo>('/api/reels/presets/info'),
  reelsPresetsBackup: () =>
    req<{ ok: boolean; synced_action: string; snapshot_created: string; pruned_count: number; snapshots: any[] }>(
      '/api/reels/presets/backup',
      { method: 'POST' },
    ),
  reelsExternalAsr: (body: { task_id?: string; video_path?: string; engine?: string }) =>
    req<{ ok: boolean; srt_path: string; cue_count: number; task: ReelsTaskItem }>('/api/reels/external-asr', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  reelsExportTitlesPresets: (use_engine = false) =>
    req<{ ok: boolean; opened_in_engine?: boolean; rows?: { title: string; preset: string; file_name: string }[]; tsv?: string; csv?: string; error?: string }>(
      '/api/reels/export-titles-presets',
      { method: 'POST', body: JSON.stringify({ use_engine }) },
    ),

  // ── Phase 3: Creative Atlas ───────────────────────────────────────────────
  atlasOverview: (category = '', query = '', domain = '', stage = '') => {
    const qs = new URLSearchParams();
    if (category) qs.set('category', category);
    if (query) qs.set('query', query);
    if (domain) qs.set('domain', domain);
    if (stage) qs.set('stage', stage);
    const s = qs.toString();
    return req<AtlasOverview>(s ? `/api/atlas/overview?${s}` : '/api/atlas/overview');
  },
  atlasSetRoot: (root_dir: string) =>
    req<{ ok: boolean; root_dir: string }>('/api/atlas/root', { method: 'POST', body: JSON.stringify({ root_dir }) }),
  atlasGetCard: (cardId: string) => req<{ ok: boolean; card: AtlasCard }>(`/api/atlas/card/${encodeURIComponent(cardId)}`),
  atlasSaveCard: (card: Partial<AtlasCard>, attach_media_paths: string[] = []) =>
    req<{ ok: boolean; card: AtlasCard }>('/api/atlas/card', { method: 'POST', body: JSON.stringify({ card, attach_media_paths }) }),
  atlasAddCategory: (body: { name: string; cat_id?: string; icon?: string; description?: string }) =>
    req<{ ok: boolean; category: any }>('/api/atlas/categories', { method: 'POST', body: JSON.stringify(body) }),
  atlasExportZip: (dest_path: string, card_ids: string[] | null = null) =>
    req<{ ok: boolean; zip_path: string }>('/api/atlas/export-zip', { method: 'POST', body: JSON.stringify({ card_ids, dest_path }) }),
  atlasImportZip: (zip_path: string) =>
    req<{ ok: boolean; imported_count: number }>('/api/atlas/import-zip', { method: 'POST', body: JSON.stringify({ zip_path }) }),
  atlasCollectFromImage: (body: { title: string; category?: string; summary?: string; prompt_blueprint?: string; image_paths: string[]; tags?: string[] }) =>
    req<{ ok: boolean; card: AtlasCard }>('/api/atlas/collect-from-image', { method: 'POST', body: JSON.stringify(body) }),
  atlasDeleteCard: (cardId: string) => req<{ ok: boolean }>(`/api/atlas/card/${encodeURIComponent(cardId)}`, { method: 'DELETE' }),
  atlasPinCard: (cardId: string, pinned: boolean) =>
    req<{ ok: boolean }>(`/api/atlas/pin/${encodeURIComponent(cardId)}?pinned=${pinned ? 'true' : 'false'}`, { method: 'POST' }),
  atlasAiDistill: (body: string | { material_text?: string; notes?: string; category?: string; title_hint?: string; ref_url?: string; media_paths?: string[] }, category = '', title_hint = '') => {
    const payload = typeof body === 'string'
      ? { material_text: body, notes: body, category: category || 'auto', title_hint }
      : { ...body, category: body.category || 'auto' };
    return req<{ ok: boolean; job: any }>('/api/atlas/ai-distill', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  // ── Phase 3: Music Library & BGM ──────────────────────────────────────────
  musicOverview: () => req<MusicOverview>('/api/music/overview'),
  musicSetRoot: (library_dir: string) =>
    req<{ ok: boolean; library_dir: string }>('/api/music/root', { method: 'POST', body: JSON.stringify({ library_dir }) }),
  musicImport: (file_paths: string[], tags: string[] = []) =>
    req<{ ok: boolean; imported: number }>('/api/music/import', { method: 'POST', body: JSON.stringify({ file_paths, tags }) }),
  musicToggleFav: (file_path: string) =>
    req<{ ok: boolean; favorite: boolean }>('/api/music/track/favorite', { method: 'POST', body: JSON.stringify({ file_path }) }),
  musicRenameTrack: (file_path: string, new_title: string, tags: string[] = []) =>
    req<{ ok: boolean; track: any }>('/api/music/track/rename', {
      method: 'POST',
      body: JSON.stringify({ file_path, new_title, tags }),
    }),
  musicDeleteTrack: (file_path: string) =>
    req<{ ok: boolean }>('/api/music/track/delete', { method: 'POST', body: JSON.stringify({ file_path }) }),
  musicAddTask: (title: string, prompt: string, tags: string[] = [], duration = 60, linked_project_name = '', linked_project_dir = '') =>
    req<{ ok: boolean; added: any }>('/api/music/tasks/add', {
      method: 'POST',
      body: JSON.stringify({ title, prompt, tags, duration, linked_project_name, linked_project_dir }),
    }),
  musicUpdateTask: (task_id: string, fields: Record<string, any>) =>
    req<{ ok: boolean; task: any }>(`/api/music/tasks/${encodeURIComponent(task_id)}`, {
      method: 'PUT',
      body: JSON.stringify(fields),
    }),
  musicDeleteTasks: (task_ids: string[]) =>
    req<{ ok: boolean; deleted: number }>('/api/music/tasks/delete', { method: 'POST', body: JSON.stringify({ task_ids }) }),
  musicDispatchGemini: (opts?: { browser_group?: string; auto_launch?: boolean; max_parallel?: number; warmup_sec?: number; task_ids?: string[] }) =>
    req<{ ok: boolean; dispatched?: number; message?: string; error?: string }>('/api/music/tasks/dispatch', {
      method: 'POST',
      body: JSON.stringify(opts || {}),
    }),
  musicStopGemini: () =>
    req<{ ok: boolean; reverted: number }>('/api/music/tasks/stop', { method: 'POST' }),
  musicRetryFailed: () =>
    req<{ ok: boolean; reset_count: number }>('/api/music/tasks/retry-failed', { method: 'POST' }),
  musicRunState: () =>
    req<{ is_running: boolean; active_clients: number; done_count: number; fail_count: number; gemini_clients?: any[]; logs: any[] }>('/api/music/run-state'),
  musicOpenBrowser: (browser_group = '') =>
    req<{ ok: boolean; profile_id?: string; name?: string; error?: string }>('/api/music/browser/open', {
      method: 'POST',
      body: JSON.stringify({ browser_group }),
    }),
  musicLocateBrowser: (client_id: string) =>
    req<{ ok: boolean; error?: string }>('/api/music/browser/locate', {
      method: 'POST',
      body: JSON.stringify({ client_id }),
    }),
  musicCloseBrowsers: (client_ids: string[]) =>
    req<{ ok: boolean; closed: number }>('/api/music/browser/close', {
      method: 'POST',
      body: JSON.stringify({ client_ids }),
    }),

  // ── Phase 3: Composer ─────────────────────────────────────────────────────
  composerScanFolder: (folder_path: string) =>
    req<{ ok: boolean; folder: string; clips: ComposerClip[] }>('/api/composer/scan-folder', {
      method: 'POST',
      body: JSON.stringify({ folder_path }),
    }),
  composerMerge: (body: {
    clip_paths: string[];
    output_path?: string;
    bgm_path?: string;
    bgm_volume?: number;
    reencode?: boolean;
  }) => req<{ ok: boolean; output_path: string }>('/api/composer/merge', { method: 'POST', body: JSON.stringify(body) }),

  // ── Phase 3: Batch Gen ────────────────────────────────────────────────────
  batchOverview: () => req<BatchOverview>('/api/batch/overview'),
  batchCreateProject: (name: string, images: any[] = []) =>
    req<{ ok: boolean; project: BatchProjectItem }>('/api/batch/projects', {
      method: 'POST',
      body: JSON.stringify({ name, images }),
    }),
  batchUpdateProject: (projectId: string, project: BatchProjectItem) =>
    req<{ ok: boolean; project: BatchProjectItem }>(`/api/batch/projects/${encodeURIComponent(projectId)}`, {
      method: 'PUT',
      body: JSON.stringify({ project }),
    }),
  batchDeleteProject: (projectId: string) =>
    req<{ ok: boolean }>(`/api/batch/projects/${encodeURIComponent(projectId)}`, { method: 'DELETE' }),
  batchPlanBatches: (body: { project_id: string; max_batch_points?: number; model?: string; aspect_ratio?: string; resolution?: string; skip_completed?: boolean; push_to_online?: boolean }) =>
    req<{ ok: boolean; total_tasks: number; skipped_completed: number; batch_count: number; batches: any[]; all_tasks_json: any[]; pushed_count: number }>(
      '/api/batch/plan-batches',
      { method: 'POST', body: JSON.stringify(body) },
    ),
  batchRelocateScan: () => req<any>('/api/batch/relocate/scan', { method: 'POST' }),
  batchRelocateExecute: (project_id = '') =>
    req<{ ok: boolean; moved_count: number; skipped_count: number; errors: any[] }>('/api/batch/relocate/execute', {
      method: 'POST',
      body: JSON.stringify({ project_id }),
    }),
  batchImportFolder: (folder_path: string, project_name = '') =>
    req<{ ok: boolean; project: BatchProjectItem; image_count: number }>('/api/batch/import-folder', {
      method: 'POST',
      body: JSON.stringify({ folder_path, project_name }),
    }),
  batchParseTable: (text: string, html = '') =>
    req<{ ok: boolean; count: number; items: any[] }>('/api/batch/parse-table', {
      method: 'POST',
      body: JSON.stringify({ text, html }),
    }),
  batchApplyPresets: (body: { project_id: string; mode: 'overall' | 'random_category'; template_id?: string; category?: string }) =>
    req<{ ok: boolean; project: BatchProjectItem }>('/api/batch/apply-presets', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  // ── Phase 3: Colab Pool ───────────────────────────────────────────────────
  colabOverview: () => req<ColabOverview>('/api/colab/overview'),
  colabUpsertNode: (node: Partial<ColabNode>) =>
    req<{ ok: boolean; node: ColabNode }>('/api/colab/node', { method: 'POST', body: JSON.stringify({ node }) }),
  colabDeleteNode: (nodeId: string) =>
    req<{ ok: boolean }>(`/api/colab/node/${encodeURIComponent(nodeId)}`, { method: 'DELETE' }),
  colabUpdateSettings: (settings: Record<string, any>) =>
    req<{ ok: boolean; settings: Record<string, any> }>('/api/colab/settings', {
      method: 'PUT',
      body: JSON.stringify(settings),
    }),
  colabProbeNode: (nodeId: string) =>
    req<{ ok: boolean; online: boolean; message?: string; error?: string }>(`/api/colab/probe/${encodeURIComponent(nodeId)}`, {
      method: 'POST',
    }),
  colabDeployScript: (profile: string, bridge_token = '', hf_token = '') =>
    req<{ ok: boolean; cell_code: string; bridge_token: string }>('/api/colab/deploy-script', {
      method: 'POST',
      body: JSON.stringify({ profile, bridge_token, hf_token }),
    }),
  colabConnectManual: (nodeId: string, bridge_url: string, bridge_token = '') =>
    req<{ ok: boolean; online: boolean; info?: any; error?: string }>(`/api/colab/nodes/${encodeURIComponent(nodeId)}/connect-manual`, {
      method: 'POST',
      body: JSON.stringify({ bridge_url, bridge_token }),
    }),
  colabDeployNode: (nodeId: string) =>
    req<{ ok: boolean; rpc_sent?: boolean; browser_launched?: boolean; cell_code?: string; bridge_token?: string; error?: string }>(
      `/api/colab/nodes/${encodeURIComponent(nodeId)}/deploy`,
      { method: 'POST' },
    ),
  colabShutdownNode: (nodeId: string, close_browser = true) =>
    req<{ ok: boolean; remote_shutdown?: boolean; closed_browser?: boolean }>(`/api/colab/nodes/${encodeURIComponent(nodeId)}/shutdown`, {
      method: 'POST',
      body: JSON.stringify({ close_browser }),
    }),
  colabShutdownAll: () => req<{ ok: boolean; count: number }>('/api/colab/shutdown-all', { method: 'POST' }),
  colabQueue: () => req<{ ok: boolean; running: boolean; queued_count: number; running_count: number; done_count: number; failed_count: number; tasks: any[]; logs: any[] }>('/api/colab/queue'),
  colabQueueCancel: () => req<{ ok: boolean; cancelled: number }>('/api/colab/queue/cancel', { method: 'POST' }),
  colabAnalyzeJson: (workflow_json: Record<string, any>, name = '') =>
    req<{ ok: boolean; analysis: any }>('/api/colab/packs/analyze-json', { method: 'POST', body: JSON.stringify({ workflow_json, name }) }),
  colabExtractIpynb: (body: { ipynb_path?: string; ipynb_json?: Record<string, any>; name?: string }) =>
    req<{ ok: boolean; pack: any }>('/api/colab/packs/extract-ipynb', { method: 'POST', body: JSON.stringify(body) }),
  colabSavePack: (pack: Record<string, any>) =>
    req<{ ok: boolean; pack: any }>('/api/colab/packs/save', { method: 'POST', body: JSON.stringify({ pack }) }),
  colabDeletePack: (pack_id: string) =>
    req<{ ok: boolean }>(`/api/colab/packs/${encodeURIComponent(pack_id)}`, { method: 'DELETE' }),
  agyInstallInfo: () =>
    req<{ ok: boolean; installed: boolean; agy_path: string; install_cmd: string; login_cmd: string }>('/api/system/agy/install-info'),

  // ── Tutorials Catalog ─────────────────────────────────────────────────────
  tutorialsCatalog: (params?: { section?: string; priority?: string; only_new?: boolean; query?: string }) => {
    const qs = new URLSearchParams();
    if (params?.section) qs.set('section', params.section);
    if (params?.priority) qs.set('priority', params.priority);
    if (params?.only_new) qs.set('only_new', 'true');
    if (params?.query) qs.set('query', params.query);
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return req<TutorialCatalogResponse>(`/api/tutorials/catalog${suffix}`);
  },
  tutorialsUnlock: (password: string) =>
    req<{ ok: boolean; unlocked: boolean }>('/api/tutorials/unlock', {
      method: 'POST',
      body: JSON.stringify({ password }),
    }),
  tutorialsRefresh: () =>
    req<{ ok: boolean; unlocked: boolean }>('/api/tutorials/refresh', { method: 'POST' }),
  tutorialsLock: () =>
    req<{ ok: boolean; unlocked: boolean }>('/api/tutorials/lock', { method: 'POST' }),

  // ── Skill Pack ────────────────────────────────────────────────────────────
  skillPackCatalog: (params?: { category?: string; query?: string; install_dir?: string }) => {
    const qs = new URLSearchParams();
    if (params?.category) qs.set('category', params.category);
    if (params?.query) qs.set('query', params.query);
    if (params?.install_dir) qs.set('install_dir', params.install_dir);
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return req<SkillPackCatalogResponse>(`/api/skills-pack/catalog${suffix}`);
  },
  skillPackUnlock: (password: string) =>
    req<{ ok: boolean; unlocked: boolean }>('/api/skills-pack/unlock', {
      method: 'POST',
      body: JSON.stringify({ password }),
    }),
  skillPackRefresh: () =>
    req<{ ok: boolean; unlocked: boolean }>('/api/skills-pack/refresh', { method: 'POST' }),
  skillPackLock: () =>
    req<{ ok: boolean; unlocked: boolean }>('/api/skills-pack/lock', { method: 'POST' }),
  skillPackInstall: (body: { skill_id?: string; all?: boolean; target_dir?: string }) =>
    req<{ ok: boolean; target_dir: string; folders: string[]; file_count: number }>('/api/skills-pack/install', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
};
