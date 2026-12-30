export interface ServerConfig {
  host: string;
  port: number;
  user: string;
  password: string;
  remote_dir: string;
  auto_upload: boolean;
  auto_delete: boolean;
}

export interface SourcesConfig {
  enabled: string[];
  qq_cookie: string;
  quality: string;
  ffmpeg_path: string;
}

export interface AppConfig {
  library_dir: string;
  preview_cache_dir: string;
  usb_use_subfolder: boolean;
  usb_subfolder_name: string;
  player_volume: number;
  player_mode: string;
  fast_delete: boolean;
  skip_favorites_in_library: boolean;
  show_lyric_drawer: boolean;
  show_taskbar_player: boolean;
  auto_check_update: boolean;
  last_song_id: number | null;
  last_song_file: string;
  window_geometry: number[] | null;
  window_maximized: boolean;
  server: ServerConfig;
  sources: SourcesConfig;
}

export interface InitialAppState {
  config: AppConfig;
  library_dir: string;
  version: string;
  install_mode: string;
  fallback_msg: string;
  qq_vip_active: boolean;
  ffmpeg_path: string;
}

export interface SongRecord {
  id: number;
  title: string;
  artist: string;
  album: string;
  duration: number;
  file: string;
  cover: string;
  lyric: string;
  favorite: boolean;
  favorited_at?: number | null;
}

export interface OrphanScanInfo {
  total_songs: number;
  valid_cover_count: number;
  valid_lyric_count: number;
  orphan_covers: string[];
  orphan_lyrics: string[];
}

export interface LibrarySnapshot {
  songs: SongRecord[];
  dup_song_ids: number[];
  dup_group_count: number;
  total_bytes: number;
  orphan_info: OrphanScanInfo;
}

export interface LyricEntry {
  time_ms: number;
  text: string;
}

export interface OnlineSongItem {
  id: string;
  media_mid: string;
  title: string;
  artist: string;
  album: string;
  duration: number;
  cover_url: string;
  source: string;
  is_vip: boolean;
  size_128: number;
  size_320: number;
  size_flac: number;
  quality_label: string;
  reason: string;
  preview_source: string;
  custom_lrc: string;
  local_cache_path: string;
  in_library: boolean;
}

export interface PlayerSnapshot {
  current_song: SongRecord | null;
  online_song: OnlineSongItem | null;
  is_preview: boolean;
  preview_label: string;
  playing: boolean;
  loading: boolean;
  position_ms: number;
  duration_ms: number;
  volume: number;
  muted: boolean;
  play_mode: string;
  fast_delete: boolean;
  cover_path: string;
  lrc_entries: LyricEntry[];
  lyric_raw: string;
  lyric_offset_ms: number;
  lyric_line_index: number;
  lyric_text: string;
}

export interface DeletedRecord {
  id: number;
  title: string;
  artist: string;
  file: string;
  cover_name: string;
  lyric_name: string;
  remove_file: boolean;
  remove_cover: boolean;
  remove_lyric: boolean;
}

export interface SoftDeleteBatch {
  batch_id: string;
  trash_dir: string;
  created_at: number;
  items: unknown[];
}

export interface DeleteSongsResponse {
  batch: SoftDeleteBatch | null;
  deleted_records: DeletedRecord[];
  errors: string[];
  will_sync_cloud: boolean;
  next_song: SongRecord | null;
}

export interface DailyPayload {
  date: string;
  generated_at: number;
  taste_artists: string[];
  songs: OnlineSongItem[];
}

export interface LyricCandidate {
  source: string;
  source_label: string;
  id: string;
  title: string;
  artist: string;
  album: string;
  duration: number;
  duration_diff: number | null;
}

export interface QqCookieCheckResult {
  ok: boolean;
  message: string;
  detail: {
    uin: string;
    vip: boolean;
    mp3_320: boolean;
    flac: boolean;
  };
}

export interface QrStartResult {
  session_id: string;
  provider: string;
  qr_data_url: string;
  message: string;
}

export interface QrPollResult {
  status: string;
  message: string;
  cookie_str: string | null;
  nickname: string | null;
}

export interface DriveInfo {
  mount: string;
  fstype: string;
  is_removable: boolean;
  free_bytes: number;
  total_bytes: number;
  free_gb: number;
  total_gb: number;
  label: string;
  is_custom: boolean;
}

export interface CopyFileEntry {
  name: string;
  size: number;
}

export interface UsbDiffInfo {
  actual_target: string;
  mp3_to_copy: CopyFileEntry[];
  covers_to_copy: CopyFileEntry[];
  lyrics_to_copy: CopyFileEntry[];
  need_playlist: boolean;
  total_bytes: number;
  free_bytes: number;
  space_enough: boolean;
}

export interface CloudStatusEvent {
  text: string;
  color: string;
  pending_count: number;
  failed_count: number;
}

export interface ReleaseAsset {
  name: string;
  url: string;
  sha256: string;
  size: number;
}

export interface ReleaseInfo {
  tag_name: string;
  version: string;
  published_at: string;
  notes: string;
  html_url: string;
  portable: ReleaseAsset | null;
  installer: ReleaseAsset | null;
  source: string;
}

export interface UpdateCheckResponse {
  current_version: string;
  install_mode: string;
  has_update: boolean;
  info: ReleaseInfo;
  recommended_asset: ReleaseAsset | null;
  effective_mode: string;
}

export interface UpdateProgressEvent {
  downloaded: number;
  total: number;
  speed_bps: number;
  status: string;
}

export interface TaskbarStatus {
  visible: boolean;
  x: number;
  y: number;
  width: number;
  height: number;
  is_light: boolean;
  is_fullscreen: boolean;
}
