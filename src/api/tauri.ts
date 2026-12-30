import { convertFileSrc, invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";
import type {
  AppConfig,
  CloudStatusEvent,
  DailyPayload,
  DeleteSongsResponse,
  DeletedRecord,
  DriveInfo,
  InitialAppState,
  LibrarySnapshot,
  LyricCandidate,
  OnlineSongItem,
  PlayerSnapshot,
  QqCookieCheckResult,
  QrPollResult,
  QrStartResult,
  ReleaseAsset,
  ServerConfig,
  SoftDeleteBatch,
  SongRecord,
  SourcesConfig,
  UpdateCheckResponse,
  UsbDiffInfo,
} from "./types";

export function localFileUrl(absPath: string): string {
  if (!absPath) return "";
  return convertFileSrc(absPath);
}

export function formatDuration(sec: number): string {
  const s = Math.max(0, Math.floor(sec || 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
}

export function formatMs(ms: number): string {
  return formatDuration((ms || 0) / 1000);
}

export const api = {
  getAppState: () => invoke<InitialAppState>("get_app_state"),
  saveAppConfig: (cfg: AppConfig) => invoke<AppConfig>("save_app_config", { cfg }),
  setSkipFavoritesInLibrary: (skip: boolean) => invoke<void>("set_skip_favorites_in_library", { skip }),
  setShowLyricDrawer: (show: boolean) => invoke<void>("set_show_lyric_drawer", { show }),
  chooseLibraryDir: (folder: string) => invoke<string>("choose_library_dir", { folder }),
  revealFileInExplorer: (path: string) => invoke<void>("reveal_file_in_explorer", { path }),

  loadLibrarySnapshot: () => invoke<LibrarySnapshot>("load_library_snapshot"),
  setSongsFavorite: (songIds: number[], isFavorite: boolean) =>
    invoke<[SongRecord[], number]>("set_songs_favorite", { songIds, isFavorite }),
  softDeleteSongs: (songIds: number[]) => invoke<DeleteSongsResponse>("soft_delete_songs", { songIds }),
  commitCloudDelete: (records: DeletedRecord[]) => invoke<void>("commit_cloud_delete", { records }),
  restoreSoftDelete: (batch: SoftDeleteBatch) =>
    invoke<{ restored_count: number; first_song: SongRecord | null }>("restore_soft_delete", { batch }),
  cleanupOrphanFiles: () => invoke<[number, number]>("cleanup_orphan_files"),
  startBatchEmbed: (force: boolean) => invoke<void>("start_batch_embed", { force }),
  cancelBatchEmbed: () => invoke<void>("cancel_batch_embed"),
  saveSongLyric: (songId: number, lrcText: string, embedMp3: boolean) =>
    invoke<[boolean, boolean, string]>("save_song_lyric", { songId, lrcText, embedMp3 }),

  playerGetSnapshot: () => invoke<PlayerSnapshot>("player_get_snapshot"),
  playerPlayLocal: (songId: number, recordHistory = true, autoPlay = true, startMs = 0) =>
    invoke<PlayerSnapshot>("player_play_local", { songId, recordHistory, autoPlay, startMs }),
  playerTogglePlayPause: () => invoke<PlayerSnapshot>("player_toggle_play_pause"),
  playerNext: (ignoreSingle = false) => invoke<PlayerSnapshot | null>("player_next", { ignoreSingle }),
  playerPrevious: () => invoke<PlayerSnapshot | null>("player_previous"),
  playerSeek: (ms: number) => invoke<void>("player_seek", { ms }),
  playerSetVolume: (volume: number) => invoke<PlayerSnapshot>("player_set_volume", { volume }),
  playerToggleMute: () => invoke<PlayerSnapshot>("player_toggle_mute"),
  playerCycleMode: () => invoke<PlayerSnapshot>("player_cycle_mode"),
  playerSetFastDelete: (enabled: boolean) => invoke<void>("player_set_fast_delete", { enabled }),
  playerEnqueueNext: (songId: number) => invoke<void>("player_enqueue_next", { songId }),
  playerNudgeLyricOffset: (deltaMs: number) => invoke<PlayerSnapshot>("player_nudge_lyric_offset", { deltaMs }),
  playerApplyLiveLyrics: (lrcText: string, resetOffset: boolean) =>
    invoke<PlayerSnapshot>("player_apply_live_lyrics", { lrcText, resetOffset }),
  playerPlayOnlinePreview: (song: OnlineSongItem, forceRefresh = false) =>
    invoke<PlayerSnapshot>("player_play_online_preview", { song, forceRefresh }),

  searchOnlineSongs: (keyword: string, sourcesList: string[] | null) =>
    invoke<OnlineSongItem[]>("search_online_songs", { keyword, sourcesList }),
  downloadOnlineSongs: (tag: string, songs: OnlineSongItem[]) =>
    invoke<void>("download_online_songs", { tag, songs }),
  cancelOnlineDownload: () => invoke<void>("cancel_online_download"),
  searchLyricCandidates: (keyword: string, targetDuration: number) =>
    invoke<LyricCandidate[]>("search_lyric_candidates", { keyword, targetDuration }),
  fetchLrcByCandidate: (source: string, id: string) =>
    invoke<string>("fetch_lrc_by_candidate", { source, id }),

  getSourceConfig: () => invoke<SourcesConfig>("get_source_config_cmd"),
  saveSourceConfig: (sourcesCfg: SourcesConfig) =>
    invoke<SourcesConfig>("save_source_config_cmd", { sourcesCfg }),
  checkQqCookie: (cookieStr: string) => invoke<QqCookieCheckResult>("check_qq_cookie_cmd", { cookieStr }),
  qrLoginStart: (provider: string) => invoke<QrStartResult>("qr_login_start", { provider }),
  qrLoginPoll: (sessionId: string) => invoke<QrPollResult>("qr_login_poll", { sessionId }),
  qrLoginCancel: (sessionId: string) => invoke<void>("qr_login_cancel", { sessionId }),

  loadDailyCache: () => invoke<DailyPayload | null>("load_daily_cache_cmd"),
  generateDailyRecommendations: (force: boolean) =>
    invoke<DailyPayload>("generate_daily_recommendations_cmd", { force }),
  dislikeDailySong: (title: string, artist: string) =>
    invoke<void>("dislike_daily_song_cmd", { title, artist }),

  testServerConnection: (srv: ServerConfig) => invoke<[boolean, string]>("test_server_connection", { srv }),
  saveServerConfig: (srv: ServerConfig) => invoke<ServerConfig>("save_server_config_cmd", { srv }),
  startServerMirror: (deleteRemoteExtra: boolean) =>
    invoke<[boolean, string, Record<string, number>]>("start_server_mirror", { deleteRemoteExtra }),
  cancelServerMirror: () => invoke<void>("cancel_server_mirror"),
  cloudQueueStatus: () => invoke<CloudStatusEvent>("cloud_queue_status"),
  cloudQueueRetry: () => invoke<number>("cloud_queue_retry"),
  cloudQueueClearFailed: () => invoke<void>("cloud_queue_clear_failed"),

  listUsbDrives: () => invoke<DriveInfo[]>("list_usb_drives"),
  scanUsbDiff: (targetDir: string, useSubfolder: boolean, subfolderName: string) =>
    invoke<UsbDiffInfo>("scan_usb_diff_cmd", { targetDir, useSubfolder, subfolderName }),
  startUsbSync: (targetDir: string, diff: UsbDiffInfo) =>
    invoke<[boolean, string]>("start_usb_sync", { targetDir, diff }),
  cancelUsbSync: () => invoke<void>("cancel_usb_sync"),

  setTaskbarPlayerEnabled: (enabled: boolean) => invoke<void>("set_taskbar_player_enabled", { enabled }),
  minimizeToTray: () => invoke<void>("minimize_to_tray"),
  restoreMainWindow: () => invoke<void>("restore_main_window_cmd"),
  quitApplication: () => invoke<void>("quit_application_cmd"),

  checkForUpdates: () => invoke<UpdateCheckResponse>("check_for_updates"),
  startUpdateDownload: (asset: ReleaseAsset, targetVersion: string) =>
    invoke<string>("start_update_download", { asset, targetVersion }),
  cancelUpdateDownload: () => invoke<void>("cancel_update_download"),
  hasRunningBackgroundTasks: () => invoke<string[]>("has_running_background_tasks"),
  applyUpdateAndRestart: (packagePath: string, effectiveMode: string) =>
    invoke<void>("apply_update_and_restart", { packagePath, effectiveMode }),
  openReleasesPage: (url?: string) => invoke<void>("open_releases_page", { url: url ?? null }),

  onEvent: <T>(name: string, cb: (payload: T) => void): Promise<UnlistenFn> =>
    listen<T>(name, (ev) => cb(ev.payload)),
};
