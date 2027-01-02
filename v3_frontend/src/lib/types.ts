export type TabId =
  | 'quick_review'
  | 'auto_image'
  | 'projects'
  | 'story_video'
  | 'composer'
  | 'atlas'
  | 'music_library'
  | 'batch_gen'
  | 'colab'
  | 'hosted'
  | 'browser_manager'
  | 'batch_reels'
  | 'tutorials'
  | 'skill_pack';

export type ReviewStatus = 'unreviewed' | 'approved' | 'rework' | 'deferred' | 'rejected';

export interface QuickReviewItem {
  index: number;
  suite_dir: string;
  suite_name: string;
  item_key: string;
  file_name: string;
  file_path: string;
  media_type: 'video' | 'image';
  size_bytes: number;
  mtime: number;
  duration: number;
  width: number;
  height: number;
  status: ReviewStatus;
  note: string;
  flip_suggested: boolean;
  source: string;
  updated_at: string;
}

export interface ReviewSummary {
  total: number;
  flip: number;
  approved: number;
  rework: number;
  deferred: number;
  rejected: number;
  unreviewed: number;
}

export interface QuickReviewSuite {
  suite_dir: string;
  suite_name: string;
  is_flowcue_project: boolean;
  summary: ReviewSummary;
  true_rework_count: number;
  items: QuickReviewItem[];
}

export interface QuickReviewPayload {
  suites: QuickReviewSuite[];
  summary: ReviewSummary;
  suite_count: number;
  true_rework_suites: number;
  true_rework_clips: number;
  batch_flip_running: boolean;
}

export interface QuickReviewPrefs {
  bg_speed: string;
  hover_speed: string;
  hover_sound: boolean;
  audio_device_id: string;
  quick_delete: boolean;
  auto_advance: boolean;
  card_size: '小图' | '中图' | '大图';
  ai_review_enabled: boolean;
  ai_only_unreviewed: boolean;
}

export interface WorkspaceProjectEntry {
  label: string;
  path: string;
  group: string;
}

export interface GatewayStatus {
  status: string;
  ports: number[];
  target_ports: number[];
  last_error: string;
  online_total: number;
  by_platform: Record<string, number>;
}

export interface McpBridgeStatus {
  online: boolean;
  port: number;
  pid?: number;
  data_dir?: string;
  bridge_file?: string;
}

export type GlobalModalId =
  | null
  | 'unified_settings'
  | 'presets'
  | 'mcp_config'
  | 'update_runtime'
  | 'ai_queue_detail';

export interface AiJob {
  job_id: string;
  stage: string;
  stage_label: string;
  scope: string;
  project_name: string;
  project_dir: string;
  status: 'queued' | 'running' | 'done' | 'failed' | 'cancelled';
  progress_text: string;
  error: string;
  created_at: string;
  elapsed_sec: number;
  log_tail: string[];
}

export interface AiQueueSnapshot {
  running: number;
  queued: number;
  max_concurrency: number;
  model: string;
  timeout_sec: number;
  agy_binary: string;
  jobs: AiJob[];
}

export interface AutoImageProjectSummary {
  project_name: string;
  assets?: { total?: number; done?: number; duplicate?: number; rework?: number };
  keyframes?: { total?: number; done?: number; duplicate?: number; rework?: number };
  assets_total?: number;
  assets_done?: number;
  assets_dup?: number;
  assets_rework?: number;
  keyframes_total?: number;
  keyframes_done?: number;
  keyframes_dup?: number;
  keyframes_rework?: number;
  total_tasks?: number;
  done_tasks?: number;
  pending_tasks?: number;
  running_tasks?: number;
  failed_tasks?: number;
  has_story?: boolean;
  intake_meta?: {
    task_code?: string;
    manager?: string;
    has_oral_segments?: boolean;
    atlas_recipe_count?: number;
    has_song_asset?: boolean;
    rework_note_count?: number;
    insert_count?: number;
    has_project_note?: boolean;
  };
  story_status?: {
    matched?: boolean;
    story_name?: string;
    story_dir?: string;
    completed_segments?: number;
    total_segments?: number;
    has_merged?: boolean;
  };
  [key: string]: unknown;
}

export interface AutoImageTaskSlot {
  id: string;
  name: string;
  slot_label: string;
  project_name: string;
  stage: 'assets' | 'keyframes';
  prompt: string;
  size: string;
  image_paths: string[];
  status: 'pending' | 'running' | 'success' | 'failed';
  assigned_client: string;
  attempts: number;
  message: string;
  review_status?: string;
  review_note?: string;
  existing_files: string[];
  file_count: number;
  primary_file: string;
  is_empty_prompt: boolean;
  rework_regenerated: boolean;
  rework_archive_count: number;
}

export interface AutoImageLogEntry {
  ts: string;
  level: string;
  text: string;
}

export interface AutoImageRunState {
  is_running: boolean;
  active_platform: string;
  dual_phase: string;
  batch_idx: number;
  done_count: number;
  fail_count: number;
  active_batch_count: number;
  in_flight_tasks: number;
  logs: AutoImageLogEntry[];
}

export interface AutoImageOverview {
  projects_root_dir: string;
  projects: AutoImageProjectSummary[];
  settings: Record<string, any>;
  browser_groups: string[];
  online: {
    gpt: number;
    flow: number;
    gpt_clients: any[];
    flow_clients: any[];
  };
  anomalies_count: number;
  anomalies: any[];
  run_state: AutoImageRunState;
  constants: {
    sizes: string[];
    engines: string[];
    flow_models: string[];
    flow_resolutions: string[];
    flow_thinking_levels: string[];
  };
}

export interface AutoImageStageSlots {
  project_name: string;
  stage: 'assets' | 'keyframes';
  stage_dir: string;
  audit: Record<string, any>;
  project_review_note: string;
  tasks: AutoImageTaskSlot[];
}

export interface AutoImageReviewItem {
  key?: string;
  task_id?: string;
  name?: string;
  slot_label?: string;
  image_path?: string;
  image_paths?: string[];
  prompt?: string;
  size?: string;
  review_status?: string;
  review_note?: string;
  is_missing?: boolean;
  is_duplicate?: boolean;
  rework_regenerated?: boolean;
  [key: string]: any;
}

export interface BrowserGroupInfo {
  name: string;
  color: string;
}

export interface BrowserProfileRow {
  id: string;
  display_name: string;
  profile_dir: string;
  user_data_dir: string;
  exe_path: string;
  browser_kind: string;
  email?: string;
  instance_id?: string;
  notes?: string;
  groups: string[];
  flow_url?: string;
  vids_url?: string;
  gpt_url?: string;
  muse_url?: string;
  dola_url?: string;
  pixverse_url?: string;
  runninghub_url?: string;
  flow_points?: number;
  flow_points_updated_at?: string;
  vids_tier?: string;
  vids_status: string;
  vids_remaining_sec: number;
  vids_cooldown_short: string;
  vids_limit: number;
  vids_is_pro: boolean;
  is_online: boolean;
  online_clients: {
    client_id: string;
    platform: string;
    status: string;
    remaining_points?: number;
    points_known?: boolean;
    email?: string;
    url?: string;
  }[];
  quota_summary?: Record<string, any>;
  leased_by?: string;
  [key: string]: any;
}

export interface BrowserOverview {
  profiles: BrowserProfileRow[];
  total_profiles: number;
  online_profiles: number;
  groups: BrowserGroupInfo[];
  vids_limits: { normal: number; pro: number };
  custom_entries?: { id: string; name: string; url: string }[];
  installations?: any[];
  default_urls: Record<string, string>;
  gateway: GatewayStatus;
}

export interface ProjectSummaryRow {
  id: string;
  path: string;
  index: number;
  col1_name: string;
  col7_notes: string;
  segment_count: number;
  completed_count: number;
  missing_count: number;
  total_points: number;
  p360_count: number;
  image_count: number;
  selected_template_id: string;
  selected_motion_id: string;
  selected_resolution: string;
  head_720p_count: number;
  title_brief: string;
  phone_card_name: string;
  spanish_text: string;
  chinese_text: string;
  custom_srt_text?: string;
  template_prefix: string;
}

export interface ProjectSegmentItem {
  index: number;
  segment_key: string;
  text: string;
  length?: number;
  duration: number;
  duration_locked?: boolean;
  resolution?: string;
  effective_resolution: string;
  points: number;
  template_id?: string;
  motion_id?: string;
  image_name?: string;
  end_image_name?: string;
  reference_images: string[];
  mode?: string;
  mode_overridden?: boolean;
  custom_prompt?: string;
  final_prompt?: string;
  rework_constraints?: string;
  has_video: boolean;
  video_path: string;
}

export interface ProjectDetail {
  path: string;
  project_id: string;
  index: number;
  col1_name: string;
  col7_notes: string;
  google_drive_url: string;
  chinese_text: string;
  spanish_text: string;
  selected_template_id: string;
  selected_motion_id: string;
  selected_voice: string;
  selected_voice_style: string;
  selected_resolution: string;
  head_720p_count: number;
  enable_end_frame: boolean | null;
  title_brief: string;
  title_spoken_text: string;
  title_card_path: string;
  phone_card_name: string;
  phone_card_path: string;
  phone_card_start_sec: number;
  custom_srt_text: string;
  images: { name: string; path: string }[];
  segments: ProjectSegmentItem[];
}

export interface PresetItem {
  id: string;
  name: string;
  content: string;
  color?: string;
  group?: string;
}

export interface ProjectsOverview {
  base_path: string;
  active_workspace_id?: string;
  workspaces: { id?: string; name?: string; base_path?: string; path?: string }[];
  projects: ProjectSummaryRow[];
  templates: PresetItem[];
  motions: PresetItem[];
  rules: Record<string, any>;
}

export interface PresetGroupItem {
  id: string;
  name: string;
  item_ids: string[];
}

export interface ProjectMediaImage {
  name: string;
  path: string;
  size_bytes?: number;
}

export interface VideoCompareWord {
  word?: string;
  text?: string;
  start: number;
  end: number;
  confidence?: number;
}

export interface VideoCompareDiffToken {
  type: 'equal' | 'wrong' | 'missing' | 'extra';
  expected: string;
  actual: string;
}

export interface VideoCompareSegment {
  index: number;
  segment_key: string;
  text: string;
  duration: number;
  has_video: boolean;
  video_path: string;
  video_duration: number;
  asr_text: string;
  words: VideoCompareWord[];
  similarity: number;
  diff: VideoCompareDiffToken[];
  cut_in: number;
  cut_out: number;
  verified_ok: boolean;
  marked_delete: boolean;
}

export interface VideoCompareState {
  path: string;
  project_id: string;
  col1_name: string;
  custom_srt_text: string;
  pad_before: number;
  pad_after: number;
  merged_video_path: string;
  manifest_path: string;
  segments: VideoCompareSegment[];
}

export interface VideoCheckProjectReport {
  project_id?: string;
  project_dir?: string;
  col1_name?: string;
  total_segments: number;
  already_count?: number;
  pending_count: number;
  missing_count: number;
  segments?: any[];
  items?: any[];
  [key: string]: any;
}

export interface BatchExportBatch {
  project_id: string;
  batch_no: number;
  task_count: number;
  total_points: number;
  tasks: any[];
  tasks_json: string;
  image_paths_str: string;
}

export interface BatchExportResult {
  batches: BatchExportBatch[];
  vids_all_json: string;
  vids_task_count: number;
  end_frame_column: string;
  tsv_text: string;
  is_16_9: boolean;
  missing_template_projects: string[];
}

export interface HostedBatchItem {
  batch_id: string;
  label: string;
  engine: 'flow' | 'vids';
  project_summary: string;
  segment_summary: string;
  task_count: number;
  total_points: number;
  quota_limit: number;
  quota_full: boolean;
  assigned_client: string;
  status: 'pending' | 'running' | 'done' | 'partial';
  done_count: number;
  fail_count: number;
}

export interface HostedSnapshot {
  is_running: boolean;
  engine: 'flow' | 'vids' | 'dual' | 'muse';
  flow_group: string;
  vids_group: string;
  muse_group?: string;
  max_parallel_browsers: number;
  single_window_mode: boolean;
  low_points_first?: boolean;
  max_tasks_per_browser?: number;
  split_by_project?: boolean;
  active_workspace_base?: string;
  cruise_running?: boolean;
  cruise_mode?: string;
  preupload_state?: { status: string; total: number; done: number; failed: string[]; flipped: number; sent_clients?: number };
  timeouts: {
    page_load_sec: number;
    upload_sec: number;
    fail_fast_sec: number;
    normal_gen_sec: number;
  };
  online_clients: any[];
  online_flow_count: number;
  online_vids_count: number;
  online_muse_count?: number;
  batches: HostedBatchItem[];
  logs: AutoImageLogEntry[];
}

// ── Phase 3: Story Video ────────────────────────────────────────────────────
export interface StoryProjectSummary {
  name: string;
  project_dir: string;
  segment_count: number;
  completed_count: number;
  is_all_done?: boolean;
  platforms: string[];
  has_merged: boolean;
  merged_path: string;
  outline: string;
  rework_count?: number;
  edit_note_count?: number;
  approved_count?: number;
  blocked_count?: number;
  final_review_status?: 'pending' | 'approved' | 'reedit';
  collected_date?: string;
  collected_dest?: string;
  video_strategy?: Record<string, any>;
  has_song_lead?: boolean;
}

export interface StorySegmentItem {
  index: number;
  name: string;
  clean_stem: string;
  dir: string;
  prompt: string;
  readme: string;
  duration: number;
  platform: string;
  engine_label: string;
  engine_model: string;
  mode: string;
  images: string[];
  video_path: string;
  completed: boolean;
  muse_safety_hits: any[];
  dola_sensitive_hits: any[];
  review_status: 'unreviewed' | 'approved' | 'rework' | 'reworked' | 'edit';
  note_mode?: string;
  edit_note?: string;
  rework_note?: string;
  review_note: string;
  tag_color?: string;
  platform_block_count?: number;
  is_platform_blocked?: boolean;
  video_duration: number;
  video_width: number;
  video_height: number;
}

export interface StoryBgmTrackItem {
  act?: string;
  emotion?: string;
  segment_range?: string;
  bgm_task_id?: string;
  bgm_path?: string;
  bgm_title?: string;
  role?: 'bgm' | 'song_lead';
  volume?: number;
  fade_in_s?: number;
  fade_out_s?: number;
  ducking?: boolean;
  loop?: boolean;
  replace_original_audio?: boolean;
  orig_audio_volume?: number;
  start_s?: number;
  end_s?: number;
}

export interface StoryBgmConfig {
  mode: 'none' | 'library' | 'ai_auto_library' | 'generate' | 'song_lead';
  bgm_path: string;
  bgm_title: string;
  bgm_task_id?: string;
  bgm_tracks: StoryBgmTrackItem[];
  volume: number;
  ducking: boolean;
  fade_in_s: number;
  fade_out_s: number;
  song_start_s?: number;
  song_end_s?: number | null;
  song_duration_s?: number;
  song_mute_original?: boolean;
  song_orig_volume?: number;
  song_lyrics?: string;
}

export interface StoryDetail {
  name: string;
  project_dir: string;
  outline: string;
  segments: StorySegmentItem[];
  merged: { exists?: boolean; path?: string; [key: string]: any };
  global_note?: string;
  final_review?: { status: 'pending' | 'approved' | 'reedit'; note: string; updated_at?: string; merged_video_path?: string };
  bgm_config?: StoryBgmConfig;
  project_meta?: Record<string, any>;
  review_summary?: Record<string, any>;
  collected_info?: Record<string, any>;
  latest_edit_job: Record<string, any> | null;
}

export interface StoryOverview {
  story_root_dir: string;
  projects: StoryProjectSummary[];
  global_edit_rules: Record<string, any>;
  muse_sheet_url: string;
  online_by_platform: Record<string, number>;
  story_hosted?: Record<string, any> | null;
}

// ── Phase 3: Batch Reels ────────────────────────────────────────────────────
export interface SrtCue {
  start: number;
  end: number;
  text: string;
}

export interface ReelsTaskItem {
  id: string;
  name: string;
  video_path: string;
  source_type: 'workspace' | 'external';
  subtitle_path: string;
  subtitle_text: string;
  srt_segments: SrtCue[];
  subtitle_preset: string;
  title_card_path: string;
  title_card_end_sec: number;
  trim_leading_subtitles: boolean;
  trim_subtitle_before_sec?: number;
  phone_card_path: string;
  phone_card_start_sec: number;
  export_status: 'idle' | 'done' | 'failed';
  export_path: string;
}

export interface ReelsOverview {
  tasks: ReelsTaskItem[];
  subtitle_presets: string[];
  title_cards_dir: string;
  phone_cards_dir: string;
  encoder: string;
  hw_accelerated: boolean;
  today_str: string;
}

export interface ReelsMergedProject {
  label: string;
  project_name: string;
  project_dir: string;
  workspace_id: string;
  workspace_name: string;
  video_path: string;
  srt_path: string;
  manifest_path: string;
  output_dir: string;
  duration: number;
  segments: any[];
  words: any[];
  cards_info: Record<string, any>;
  reels_card_overlays: any[];
}

export interface ReelsEngineStatus {
  ok: boolean;
  runtime_installed: boolean;
  videokit_root: string;
  running: boolean;
  ready: boolean;
  hwnd: number;
  docked: boolean;
  vite_port: number;
  ctrl_port: number;
  task_count: number;
  is_exporting: boolean;
  limit_under_3min: boolean;
  slim_mode: boolean;
  preset_paths: Record<string, string>;
}

export interface ReelsAutoEquipReport {
  plans: any[];
  stats: Record<string, any>;
  apply_res: Record<string, any>;
  title_cards_dir: string;
  phone_cards_dir: string;
}

export interface ReelsPresetBackupInfo {
  subtitle_presets: string[];
  overlay_presets: string[];
  raw_keys_count: number;
  primary_exists: boolean;
  backup_exists: boolean;
  paths: Record<string, string>;
  snapshots: { name: string; path: string; size_bytes: number; mtime: number }[];
}

// ── Phase 3: Creative Atlas ─────────────────────────────────────────────────
export interface AtlasCategory {
  id: string;
  name: string;
  icon?: string;
  group?: string;
  description?: string;
}

export interface AtlasCard {
  id: string;
  title: string;
  category: string;
  tags: string[];
  target_stages?: string[];
  summary: string;
  core_principles?: string;
  prompt_blueprint?: string;
  pitfalls?: string[];
  examples?: any[];
  cover_abs_path?: string;
  media_abs_paths?: string[];
  rating?: number;
  use_count?: number;
  pinned?: boolean;
  cli_alias?: string;
  source_project?: string;
  source_url?: string;
  created_at?: string;
  updated_at?: string;
  [key: string]: any;
}

export interface AtlasOverview {
  configured: boolean;
  root_dir: string;
  categories: (AtlasCategory | string)[];
  cards: AtlasCard[];
  stage_labels?: Record<string, string>;
  story_category_ids?: string[];
  duet_category_ids?: string[];
}

// ── Phase 3: Music Library & BGM ────────────────────────────────────────────
export interface BgmTrack {
  path?: string;
  file_path?: string;
  name?: string;
  title?: string;
  tags?: string[];
  favorite?: boolean;
  duration?: number;
  duration_sec?: number;
  size_bytes?: number;
  [key: string]: any;
}

export interface BgmTask {
  task_id: string;
  title: string;
  tags: string[];
  prompt: string;
  duration?: number;
  linked_project_name?: string;
  linked_project_dir?: string;
  status: string;
  output_path?: string;
  error?: string;
  progress_text?: string;
  created_at?: string;
  updated_at?: string;
}

export interface GeminiMusicClient {
  client_id: string;
  instance_id?: string;
  name?: string;
  email?: string;
  profile?: string;
  profile_id?: string;
  status: string;
  logged_in?: boolean | null;
  page_ready?: boolean | null;
  secondary_tab?: boolean;
  active_task_id?: string;
  active_task_title?: string;
  progress_text?: string;
}

export interface MusicOverview {
  library_dir: string;
  tracks: BgmTrack[];
  tasks: BgmTask[];
  tags: string[];
  preset_tags?: string[];
  browser_groups?: string[];
  story_projects?: { name: string; project_dir: string }[];
  gemini_online: number;
  gemini_clients?: GeminiMusicClient[];
  run_state?: Record<string, any>;
}

// ── Phase 3: Composer, Batch Gen, Colab ─────────────────────────────────────
export interface ComposerClip {
  name: string;
  path: string;
  size_bytes: number;
}

export interface BatchImageItem {
  path: string;
  prompt: string;
  template_id?: string;
  duration?: number;
  model?: string;
  download_path?: string;
  single_prompt?: boolean;
}

export interface BatchProjectItem {
  id: string;
  name: string;
  created_at?: string;
  images: BatchImageItem[];
  template_id?: string;
  duration?: number;
  aspect_ratio?: string;
  model?: string;
  output_dir?: string;
  [key: string]: any;
}

export interface BatchOverview {
  projects: BatchProjectItem[];
  total_projects: number;
  batch_templates: any[];
  batch_categories?: string[];
  voices?: any[];
  batch_generate_dir?: string;
  default_model?: string;
  default_resolution?: string;
}

export interface ColabNode {
  node_id: string;
  name: string;
  source_type?: string;
  profile_id?: string;
  account_tier?: string;
  preferred_gpu?: string;
  deploy_profile?: string;
  bridge_url?: string;
  bridge_token?: string;
  colab_notebook_url?: string;
  enabled?: boolean;
  state?: string;
  gpu_name?: string;
  vram_gb?: number;
  tasks_completed?: number;
  last_error?: string;
  detected_pipeline?: string;
  [key: string]: any;
}

export interface ColabOverview {
  nodes: ColabNode[];
  summary: { total: number; ready: number; busy: number; booting: number; online: number };
  settings: Record<string, any>;
  engine_packs: any[];
  online_colab_tabs: number;
}

export interface TutorialDisplayTag {
  kind: 'new' | 'required' | 'th_primary' | 'th_secondary' | 'st_primary' | 'st_secondary' | 'custom' | string;
  label: string;
  title?: string;
}

export interface TutorialItem {
  id: string;
  title: string;
  description: string;
  section: 'must_watch' | 'talking_head' | 'story_video';
  priority: 'required' | 'primary' | 'secondary';
  order: number;
  drive_url: string;
  stream_url?: string;
  view_url: string;
  preview_url: string;
  drive_file_id: string;
  published_at: string;
  new_days: number;
  duration: string;
  tags: string[];
  is_new: boolean;
  new_remaining_days: number;
  display_tags: TutorialDisplayTag[];
  has_video: boolean;
  locked?: boolean;
  is_user_override?: boolean;
  is_custom?: boolean;
}

export interface TutorialSectionGroup {
  id: 'must_watch' | 'talking_head' | 'story_video';
  title: string;
  emoji: string;
  subtitle: string;
  has_priority_groups: boolean;
  items: TutorialItem[];
  primary_items: TutorialItem[];
  secondary_items: TutorialItem[];
  total_count: number;
}

export interface TutorialCatalogResponse {
  ok: boolean;
  items: TutorialItem[];
  sections: TutorialSectionGroup[];
  folder_url?: string;
  read_only?: boolean;
  unlocked?: boolean;
  link_ttl_sec?: number;
  password_hint?: string;
  summary: {
    total: number;
    ready_count: number;
    new_count: number;
    must_watch_count: number;
    talking_head_count: number;
    story_video_count: number;
  };
}

export interface SkillPackCategory {
  id: string;
  label: string;
}

export interface SkillPackItem {
  id: string;
  order: number;
  category: string;
  folder_name: string;
  title: string;
  description: string;
  file_count: number;
  raw_size_bytes: number;
  zip_size_bytes: number;
  zip_filename: string;
  download_url: string;
  updated_at: string;
  installed?: boolean;
}

export interface SkillPackCatalogResponse {
  ok: boolean;
  unlocked: boolean;
  password_hint: string;
  warning_title: string;
  warning_text: string;
  default_install_dir: string;
  updated_at: string;
  total_count: number;
  bundle_filename: string;
  bundle_size_bytes: number;
  bundle_download_url: string;
  link_ttl_sec: number;
  categories: SkillPackCategory[];
  items: SkillPackItem[];
}

export interface FlowCueNativeBridge {
  isElectron: boolean;
  getBackendUrl: () => Promise<string>;
  getCoreToken?: () => Promise<string>;
  pickFolder: (opts?: { title?: string; defaultPath?: string; multi?: boolean }) => Promise<string[]>;
  pickFiles: (opts?: { title?: string; defaultPath?: string; multi?: boolean; filters?: { name: string; extensions: string[] }[] }) => Promise<string[]>;
  revealPath: (targetPath: string) => Promise<boolean>;
  setZoomFactor?: (factor: number) => Promise<number>;
  openExternal?: (url: string) => Promise<boolean>;
  getWindowHwnd?: () => Promise<number>;
  getWindowScale?: () => Promise<number>;
  saveTextFile?: (opts: {
    title?: string;
    defaultPath?: string;
    content: string;
    filters?: { name: string; extensions: string[] }[];
  }) => Promise<{ ok: boolean; filePath?: string; canceled?: boolean; error?: string }>;
  getPathForFile: (file: File) => string;
}

declare global {
  interface Window {
    flowcueNative?: FlowCueNativeBridge;
  }
}
