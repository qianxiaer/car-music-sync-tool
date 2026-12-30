pub mod audio;
pub mod cloud_sync;
pub mod config;
pub mod id3_meta;
pub mod library;
pub mod paths;
pub mod recommend;
pub mod sources;
pub mod updater;
pub mod usb;
pub mod win_native;

use chrono::Local;
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::time::Duration;
use tauri::menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, PhysicalPosition, PhysicalSize, State, WindowEvent};
use tauri_plugin_opener::OpenerExt;

use audio::{OnlinePreviewSong, PlayerEngine, PlayerSnapshot};
use cloud_sync::{CloudQueueManager, CloudStatusEvent, CloudTaskKind};
use config::{AppConfig, ServerConfig, SourcesConfig};
use library::{DeletedRecord, LibrarySnapshot, SoftDeleteBatch, SongRecord};
use recommend::DailyPayload;
use sources::lyrics::LyricCandidate;
use sources::qr_login::{QrPollResult, QrStartResult};
use sources::{OnlineSongItem, QqCookieCheckResult};
use updater::{ReleaseAsset, UpdateCheckResponse, UpdateProgressEvent};
use usb::{DriveInfo, UsbDiffInfo};

pub struct AppState {
    pub config: Mutex<AppConfig>,
    pub library_dir: Mutex<PathBuf>,
    pub fallback_msg: Mutex<String>,
    pub player: Arc<PlayerEngine>,
    pub cloud: Arc<CloudQueueManager>,
    pub force_quit: AtomicBool,
    pub download_cancel: Arc<AtomicBool>,
    pub download_running: AtomicBool,
    pub embed_cancel: Arc<AtomicBool>,
    pub embed_running: AtomicBool,
    pub mirror_cancel: Arc<AtomicBool>,
    pub mirror_running: AtomicBool,
    pub usb_cancel: Arc<AtomicBool>,
    pub usb_running: AtomicBool,
    pub update_cancel: Arc<AtomicBool>,
    pub hotkey_stop: Mutex<Option<mpsc::Sender<()>>>,
    pub taskbar_check_item: Mutex<Option<CheckMenuItem<tauri::Wry>>>,
    pub tray_now_item: Mutex<Option<MenuItem<tauri::Wry>>>,
    pub tray_fav_item: Mutex<Option<MenuItem<tauri::Wry>>>,
    pub tray_update_item: Mutex<Option<MenuItem<tauri::Wry>>>,
}

#[derive(Debug, Clone, Serialize)]
pub struct InitialAppState {
    pub config: AppConfig,
    pub library_dir: String,
    pub version: String,
    pub install_mode: String,
    pub fallback_msg: String,
    pub qq_vip_active: bool,
    pub ffmpeg_path: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DeleteSongsResponse {
    pub batch: Option<SoftDeleteBatch>,
    pub deleted_records: Vec<DeletedRecord>,
    pub errors: Vec<String>,
    pub will_sync_cloud: bool,
    pub next_song: Option<SongRecord>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RestoreDeleteResponse {
    pub restored_count: usize,
    pub first_song: Option<SongRecord>,
}

#[derive(Debug, Clone, Serialize)]
struct ProgressPayload {
    message: String,
    pct: u8,
}

#[derive(Debug, Clone, Serialize)]
struct DownloadProgressPayload {
    tag: String,
    index: usize,
    total: usize,
    message: String,
    done: bool,
    ok: bool,
    song_record: Option<SongRecord>,
}

fn is_server_ready(srv: &ServerConfig) -> bool {
    !srv.host.trim().is_empty()
        && !srv.user.trim().is_empty()
        && !srv.password.trim().is_empty()
        && !srv.remote_dir.trim().is_empty()
}

fn emit_player_snapshot(app: &AppHandle, snap: &PlayerSnapshot) {
    let _ = app.emit("player://state", snap);
}

fn restore_main_window(app: &AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.unminimize();
        let _ = win.show();
        let _ = win.set_focus();
    }
}

fn shutdown_and_exit(app: &AppHandle, state: &AppState) {
    state.force_quit.store(true, Ordering::Relaxed);
    state.download_cancel.store(true, Ordering::Relaxed);
    state.embed_cancel.store(true, Ordering::Relaxed);
    state.mirror_cancel.store(true, Ordering::Relaxed);
    state.usb_cancel.store(true, Ordering::Relaxed);

    if let Some(win) = app.get_webview_window("main") {
        let is_max = win.is_maximized().unwrap_or(false);
        let mut cfg = state.config.lock().unwrap();
        cfg.window_maximized = is_max;
        if !is_max {
            if let (Ok(pos), Ok(sz)) = (win.outer_position(), win.outer_size()) {
                cfg.window_geometry = Some(vec![pos.x, pos.y, sz.width as i32, sz.height as i32]);
            }
        }
        if let Ok(st) = state.player.state.lock() {
            if let Some(cur) = &st.snapshot.current_song {
                cfg.last_song_id = Some(cur.id);
                cfg.last_song_file = cur.file.clone();
            }
        }
        let _ = config::save_config(&cfg);
    }

    state.player.shutdown();
    if let Ok(mut hs) = state.hotkey_stop.lock() {
        if let Some(tx) = hs.take() {
            let _ = tx.send(());
        }
    }
    if let Some(tb) = app.get_webview_window("taskbar") {
        let _ = tb.close();
    }
    app.exit(0);
}

fn sync_playlist_into_player(state: &AppState, songs: &[SongRecord]) {
    let skip_fav = state
        .config
        .lock()
        .map(|c| c.skip_favorites_in_library)
        .unwrap_or(true);
    let filtered: Vec<SongRecord> = if skip_fav {
        let non_fav: Vec<SongRecord> = songs.iter().filter(|s| !s.favorite).cloned().collect();
        if non_fav.is_empty() {
            songs.to_vec()
        } else {
            non_fav
        }
    } else {
        songs.to_vec()
    };
    state.player.set_playlist(filtered);
}

// ----------------- Tauri Commands ----------------- #

#[tauri::command]
fn get_app_state(state: State<'_, AppState>) -> InitialAppState {
    let cfg = state.config.lock().unwrap().clone();
    let lib = state.library_dir.lock().unwrap().to_string_lossy().to_string();
    let fb = state.fallback_msg.lock().unwrap().clone();
    let ffmpeg_path = sources::find_ffmpeg(&cfg.sources.ffmpeg_path);
    InitialAppState {
        config: cfg,
        library_dir: lib,
        version: updater::APP_VERSION.to_string(),
        install_mode: updater::get_install_mode(),
        fallback_msg: fb,
        qq_vip_active: sources::is_qq_vip_active(),
        ffmpeg_path,
    }
}

#[tauri::command]
fn save_app_config(state: State<'_, AppState>, cfg: AppConfig) -> Result<AppConfig, String> {
    let mut guard = state.config.lock().unwrap();
    *guard = cfg.clone();
    paths::set_preview_cache_dir(&guard.preview_cache_dir);
    sources::configure_sources(&guard.sources);
    config::save_config(&guard)?;
    Ok(guard.clone())
}

#[tauri::command]
fn set_skip_favorites_in_library(state: State<'_, AppState>, skip: bool) -> Result<(), String> {
    let lib_dir = state.library_dir.lock().unwrap().clone();
    {
        let mut cfg = state.config.lock().unwrap();
        cfg.skip_favorites_in_library = skip;
        config::save_config(&cfg)?;
    }
    let songs = library::load_playlist(&lib_dir).songs;
    sync_playlist_into_player(&state, &songs);
    Ok(())
}

#[tauri::command]
fn set_show_lyric_drawer(state: State<'_, AppState>, show: bool) -> Result<(), String> {
    let mut cfg = state.config.lock().unwrap();
    cfg.show_lyric_drawer = show;
    config::save_config(&cfg)
}

#[tauri::command]
fn choose_library_dir(state: State<'_, AppState>, folder: String) -> Result<String, String> {
    let target = PathBuf::from(folder.trim());
    paths::ensure_writable_dir(&target)
        .map_err(|e| format!("所选曲库目录无法写入（{}）：{e}", target.display()))?;
    {
        let mut lib = state.library_dir.lock().unwrap();
        *lib = target.clone();
    }
    state.player.set_library_dir(target.clone());
    {
        let mut cfg = state.config.lock().unwrap();
        cfg.library_dir = target.to_string_lossy().to_string();
        config::save_config(&cfg)?;
    }
    Ok(target.to_string_lossy().to_string())
}

#[tauri::command]
fn reveal_file_in_explorer(path: String) -> Result<(), String> {
    win_native::reveal_in_explorer(Path::new(&path))
}

#[tauri::command]
fn load_library_snapshot(state: State<'_, AppState>) -> LibrarySnapshot {
    let lib_dir = state.library_dir.lock().unwrap().clone();
    let snap = library::load_library_snapshot(&lib_dir);
    sync_playlist_into_player(&state, &snap.songs);
    snap
}

#[tauri::command]
fn set_songs_favorite(
    app: AppHandle,
    state: State<'_, AppState>,
    song_ids: Vec<u64>,
    is_favorite: bool,
) -> (Vec<SongRecord>, usize) {
    let lib_dir = state.library_dir.lock().unwrap().clone();
    let (changed, total_fav) = library::set_songs_favorite(&lib_dir, &song_ids, is_favorite);
    let songs = library::load_playlist(&lib_dir).songs;
    sync_playlist_into_player(&state, &songs);

    if let Ok(mut st) = state.player.state.lock() {
        if let Some(cur) = &mut st.snapshot.current_song {
            if song_ids.contains(&cur.id) {
                cur.favorite = is_favorite;
                emit_player_snapshot(&app, &st.snapshot);
            }
        }
    }
    (changed, total_fav)
}

#[tauri::command]
fn soft_delete_songs(
    app: AppHandle,
    state: State<'_, AppState>,
    song_ids: Vec<u64>,
) -> DeleteSongsResponse {
    let lib_dir = state.library_dir.lock().unwrap().clone();
    let next_song = state.player.prepare_delete_current(&song_ids);
    let (batch, deleted_records, errors) = library::soft_delete_songs(&lib_dir, &song_ids);

    if !deleted_records.is_empty() {
        let bl_pairs: Vec<(String, String)> = deleted_records
            .iter()
            .map(|r| (r.title.clone(), r.artist.clone()))
            .collect();
        recommend::add_to_blacklist(&bl_pairs);
        for r in &deleted_records {
            recommend::remove_song_from_daily_cache(&r.title, &r.artist);
        }
    }

    let songs = library::load_playlist(&lib_dir).songs;
    sync_playlist_into_player(&state, &songs);

    if let Some(next_rec) = &next_song {
        if let Ok(snap) = state.player.play_local_song(next_rec.clone(), false, true, 0) {
            emit_player_snapshot(&app, &snap);
        }
    } else if let Ok(st) = state.player.state.lock() {
        emit_player_snapshot(&app, &st.snapshot);
    }

    let srv = state.config.lock().unwrap().server.clone();
    let will_sync_cloud = is_server_ready(&srv) && srv.auto_delete;

    DeleteSongsResponse {
        batch,
        deleted_records,
        errors,
        will_sync_cloud,
        next_song,
    }
}

#[tauri::command]
async fn commit_cloud_delete(
    state: State<'_, AppState>,
    records: Vec<DeletedRecord>,
) -> Result<(), String> {
    if records.is_empty() {
        return Ok(());
    }
    let lib_dir = state
        .library_dir
        .lock()
        .unwrap()
        .to_string_lossy()
        .to_string();
    state
        .cloud
        .enqueue(CloudTaskKind::Delete {
            library_dir: lib_dir,
            records,
        })
        .await;
    Ok(())
}

#[tauri::command]
fn restore_soft_delete(
    app: AppHandle,
    state: State<'_, AppState>,
    batch: SoftDeleteBatch,
) -> RestoreDeleteResponse {
    let lib_dir = state.library_dir.lock().unwrap().clone();
    let (restored_count, first_song) = library::restore_soft_deleted_batch(&lib_dir, &batch);
    if restored_count > 0 {
        let pairs: Vec<(String, String)> = batch
            .items
            .iter()
            .map(|i| (i.song.title.clone(), i.song.artist.clone()))
            .collect();
        recommend::remove_from_blacklist(&pairs);
        let songs = library::load_playlist(&lib_dir).songs;
        sync_playlist_into_player(&state, &songs);
        if let Some(s) = &first_song {
            if let Ok(snap) = state.player.play_local_song(s.clone(), false, true, 0) {
                emit_player_snapshot(&app, &snap);
            }
        }
    }
    RestoreDeleteResponse {
        restored_count,
        first_song,
    }
}

#[tauri::command]
fn cleanup_orphan_files(state: State<'_, AppState>) -> (usize, usize) {
    let lib_dir = state.library_dir.lock().unwrap().clone();
    library::cleanup_orphan_files(&lib_dir)
}

#[tauri::command]
async fn start_batch_embed(app: AppHandle, state: State<'_, AppState>, force: bool) -> Result<(), String> {
    if state.embed_running.swap(true, Ordering::SeqCst) {
        return Err("正在批量写入 ID3 标签，请稍候...".to_string());
    }
    state.embed_cancel.store(false, Ordering::Relaxed);
    let lib_dir = state.library_dir.lock().unwrap().clone();
    let cancel = Arc::clone(&state.embed_cancel);
    let app_c = app.clone();

    tokio::task::spawn_blocking(move || {
        let res = id3_meta::batch_embed_library(&lib_dir, force, &cancel, |msg, pct| {
            let _ = app_c.emit("embed://progress", ProgressPayload { message: msg, pct });
        });
        let _ = app_c.emit("embed://done", res);
        if let Some(st) = app_c.try_state::<AppState>() {
            st.embed_running.store(false, Ordering::SeqCst);
        }
    });
    Ok(())
}

#[tauri::command]
fn cancel_batch_embed(state: State<'_, AppState>) {
    state.embed_cancel.store(true, Ordering::Relaxed);
}

#[tauri::command]
fn save_song_lyric(
    app: AppHandle,
    state: State<'_, AppState>,
    song_id: u64,
    lrc_text: String,
    embed_mp3: bool,
) -> (bool, bool, String) {
    let lib_dir = state.library_dir.lock().unwrap().clone();
    let songs = library::load_playlist(&lib_dir).songs;
    let Some(song) = songs.into_iter().find(|s| s.id == song_id) else {
        return (false, false, "未找到对应歌曲".to_string());
    };

    let reopen_info = if embed_mp3 {
        let st = state.player.state.lock().unwrap();
        if !st.snapshot.is_preview
            && st.snapshot.current_song.as_ref().map(|s| s.id) == Some(song_id)
        {
            Some((st.snapshot.position_ms, st.snapshot.playing))
        } else {
            None
        }
    } else {
        None
    };

    if reopen_info.is_some() {
        state.player.stop_and_release();
        std::thread::sleep(Duration::from_millis(80));
    }

    let res = library::save_local_song_lyric(&lib_dir, &song, &lrc_text, embed_mp3);

    if let Some((pos_ms, was_playing)) = reopen_info {
        if let Ok(snap) = state
            .player
            .play_local_song(song.clone(), false, was_playing, pos_ms)
        {
            emit_player_snapshot(&app, &snap);
        }
    } else if res.0 {
        let snap = state.player.apply_live_lyrics(&lrc_text, true);
        emit_player_snapshot(&app, &snap);
    }
    res
}

// ----------------- 播放器 Commands ----------------- #

#[tauri::command]
fn player_play_local(
    app: AppHandle,
    state: State<'_, AppState>,
    song_id: u64,
    record_history: bool,
    auto_play: bool,
    start_ms: u64,
) -> Result<PlayerSnapshot, String> {
    let lib_dir = state.library_dir.lock().unwrap().clone();
    let songs = library::load_playlist(&lib_dir).songs;
    let song = songs
        .into_iter()
        .find(|s| s.id == song_id)
        .ok_or_else(|| "曲库中未找到该歌曲".to_string())?;
    let snap = state
        .player
        .play_local_song(song.clone(), record_history, auto_play, start_ms)?;
    {
        let mut cfg = state.config.lock().unwrap();
        cfg.last_song_id = Some(song.id);
        cfg.last_song_file = song.file.clone();
        let _ = config::save_config(&cfg);
    }
    emit_player_snapshot(&app, &snap);
    Ok(snap)
}

#[tauri::command]
fn player_toggle_play_pause(app: AppHandle, state: State<'_, AppState>) -> PlayerSnapshot {
    let snap = state.player.toggle_play_pause();
    emit_player_snapshot(&app, &snap);
    snap
}

#[tauri::command]
fn player_next(
    app: AppHandle,
    state: State<'_, AppState>,
    ignore_single: bool,
) -> Result<Option<PlayerSnapshot>, String> {
    let res = state.player.play_next(ignore_single)?;
    if let Some(snap) = &res {
        emit_player_snapshot(&app, snap);
    }
    Ok(res)
}

#[tauri::command]
fn player_previous(app: AppHandle, state: State<'_, AppState>) -> Result<Option<PlayerSnapshot>, String> {
    let res = state.player.play_previous()?;
    if let Some(snap) = &res {
        emit_player_snapshot(&app, snap);
    }
    Ok(res)
}

#[tauri::command]
fn player_seek(app: AppHandle, state: State<'_, AppState>, ms: u64) {
    state.player.seek(ms);
    if let Ok(st) = state.player.state.lock() {
        emit_player_snapshot(&app, &st.snapshot);
    }
}

#[tauri::command]
fn player_set_volume(app: AppHandle, state: State<'_, AppState>, volume: u8) -> PlayerSnapshot {
    let snap = state.player.set_volume(volume);
    {
        let mut cfg = state.config.lock().unwrap();
        cfg.player_volume = snap.volume;
        let _ = config::save_config(&cfg);
    }
    emit_player_snapshot(&app, &snap);
    snap
}

#[tauri::command]
fn player_toggle_mute(app: AppHandle, state: State<'_, AppState>) -> PlayerSnapshot {
    let snap = state.player.toggle_mute();
    emit_player_snapshot(&app, &snap);
    snap
}

#[tauri::command]
fn player_cycle_mode(app: AppHandle, state: State<'_, AppState>) -> PlayerSnapshot {
    let snap = state.player.cycle_play_mode();
    {
        let mut cfg = state.config.lock().unwrap();
        cfg.player_mode = snap.play_mode.clone();
        let _ = config::save_config(&cfg);
    }
    emit_player_snapshot(&app, &snap);
    snap
}

#[tauri::command]
fn player_set_fast_delete(state: State<'_, AppState>, enabled: bool) {
    state.player.set_fast_delete(enabled);
    let mut cfg = state.config.lock().unwrap();
    cfg.fast_delete = enabled;
    let _ = config::save_config(&cfg);
}

#[tauri::command]
fn player_enqueue_next(state: State<'_, AppState>, song_id: u64) -> Result<(), String> {
    let lib_dir = state.library_dir.lock().unwrap().clone();
    let songs = library::load_playlist(&lib_dir).songs;
    let song = songs
        .into_iter()
        .find(|s| s.id == song_id)
        .ok_or_else(|| "未找到该歌曲".to_string())?;
    state.player.enqueue_play_next(song);
    Ok(())
}

#[tauri::command]
fn player_nudge_lyric_offset(app: AppHandle, state: State<'_, AppState>, delta_ms: i64) -> PlayerSnapshot {
    let snap = state.player.nudge_lyric_offset(delta_ms);
    emit_player_snapshot(&app, &snap);
    snap
}

#[tauri::command]
fn player_apply_live_lyrics(
    app: AppHandle,
    state: State<'_, AppState>,
    lrc_text: String,
    reset_offset: bool,
) -> PlayerSnapshot {
    let snap = state.player.apply_live_lyrics(&lrc_text, reset_offset);
    emit_player_snapshot(&app, &snap);
    snap
}

#[tauri::command]
fn player_get_snapshot(state: State<'_, AppState>) -> PlayerSnapshot {
    state.player.state.lock().unwrap().snapshot.clone()
}

#[tauri::command]
async fn player_play_online_preview(
    app: AppHandle,
    state: State<'_, AppState>,
    song: OnlineSongItem,
    force_refresh: bool,
) -> Result<PlayerSnapshot, String> {
    let preview_obj = OnlinePreviewSong {
        id: song.id.clone(),
        title: song.title.clone(),
        artist: song.artist.clone(),
        album: song.album.clone(),
        duration: song.duration,
        source: song.source.clone(),
        cover_url: song.cover_url.clone(),
        quality_label: song.quality_label.clone(),
        media_mid: song.media_mid.clone(),
        reason: song.reason.clone(),
        preview_source: song.preview_source.clone(),
        custom_lrc: song.custom_lrc.clone(),
        local_cache_path: song.local_cache_path.clone(),
    };
    let loading_snap = state.player.set_online_loading(preview_obj.clone());
    let seq = state.player.state.lock().unwrap().play_seq;
    emit_player_snapshot(&app, &loading_snap);

    let (cache_path_str, source_label) =
        sources::downloader::resolve_preview_url(&song, true, force_refresh).await?;

    if state.player.state.lock().unwrap().play_seq != seq {
        return Ok(state.player.state.lock().unwrap().snapshot.clone());
    }

    let mut ready_item = preview_obj;
    ready_item.preview_source = source_label.clone();
    ready_item.local_cache_path = cache_path_str.clone();
    let snap = state
        .player
        .play_online_cached_file(ready_item, PathBuf::from(&cache_path_str), source_label);
    emit_player_snapshot(&app, &snap);

    // 异步拉取封面与歌词
    let app_meta = app.clone();
    let song_meta = song.clone();
    let sid_meta = song.id.clone();
    tokio::spawn(async move {
        let cov_bytes = sources::lyrics::fetch_online_cover_bytes(&song_meta).await;
        let lrc_text = if !song_meta.custom_lrc.trim().is_empty() {
            song_meta.custom_lrc.clone()
        } else {
            sources::lyrics::fetch_lrc(
                &song_meta.title,
                &song_meta.artist,
                Some(&song_meta),
                song_meta.duration,
            )
            .await
        };
        let mut cov_path = String::new();
        if let Some(bytes) = cov_bytes {
            let p = paths::get_preview_cache_dir("").join(format!("cover_{sid_meta}.jpg"));
            if std::fs::write(&p, &bytes).is_ok() {
                cov_path = p.to_string_lossy().to_string();
            }
        }
        if let Some(st) = app_meta.try_state::<AppState>() {
            let snap = st.player.apply_online_metadata(&sid_meta, cov_path, lrc_text);
            emit_player_snapshot(&app_meta, &snap);
        }
    });

    Ok(snap)
}

// ----------------- 搜歌、下载、歌词与扫码 Commands ----------------- #

#[tauri::command]
async fn search_online_songs(
    state: State<'_, AppState>,
    keyword: String,
    sources_list: Option<Vec<String>>,
) -> Result<Vec<OnlineSongItem>, String> {
    let mut items = sources::search_multi_sources(&keyword, 30, sources_list).await?;
    let lib_dir = state.library_dir.lock().unwrap().clone();
    let existing = library::load_playlist(&lib_dir).songs;
    let (pair_keys, file_keys) = library::build_existing_index(&existing);
    for it in &mut items {
        it.in_library = library::is_song_in_index(&it.title, &it.artist, &pair_keys, Some(&file_keys), None);
    }
    Ok(items)
}

#[tauri::command]
async fn download_online_songs(
    app: AppHandle,
    state: State<'_, AppState>,
    tag: String,
    songs: Vec<OnlineSongItem>,
) -> Result<(), String> {
    if state.download_running.swap(true, Ordering::SeqCst) {
        return Err("已有下载队列正在执行，请等待当前队列完成".to_string());
    }
    state.download_cancel.store(false, Ordering::Relaxed);
    let lib_dir = state.library_dir.lock().unwrap().clone();
    let cancel = Arc::clone(&state.download_cancel);
    let srv_cfg = state.config.lock().unwrap().server.clone();
    let auto_upload = is_server_ready(&srv_cfg) && srv_cfg.auto_upload;
    let cloud = Arc::clone(&state.cloud);

    tokio::spawn(async move {
        let total = songs.len();
        for (idx, item) in songs.into_iter().enumerate() {
            if cancel.load(Ordering::Relaxed) {
                let _ = app.emit(
                    "download://progress",
                    DownloadProgressPayload {
                        tag: tag.clone(),
                        index: idx,
                        total,
                        message: "已取消后续下载".to_string(),
                        done: true,
                        ok: false,
                        song_record: None,
                    },
                );
                break;
            }
            let cur_idx = idx + 1;
            let app_cb = app.clone();
            let tag_cb = tag.clone();
            match sources::downloader::download_song(&item, &lib_dir, true, |msg| {
                let _ = app_cb.emit(
                    "download://progress",
                    DownloadProgressPayload {
                        tag: tag_cb.clone(),
                        index: cur_idx,
                        total,
                        message: msg,
                        done: false,
                        ok: false,
                        song_record: None,
                    },
                );
            })
            .await
            {
                Ok((fname, rec)) => {
                    if auto_upload {
                        cloud
                            .enqueue(CloudTaskKind::Upload {
                                library_dir: lib_dir.to_string_lossy().to_string(),
                                song_record: rec.clone(),
                            })
                            .await;
                    }
                    let _ = app.emit(
                        "download://progress",
                        DownloadProgressPayload {
                            tag: tag.clone(),
                            index: cur_idx,
                            total,
                            message: format!("✓ 下载成功：{fname}"),
                            done: false,
                            ok: true,
                            song_record: Some(rec),
                        },
                    );
                }
                Err(err) => {
                    let _ = app.emit(
                        "download://progress",
                        DownloadProgressPayload {
                            tag: tag.clone(),
                            index: cur_idx,
                            total,
                            message: format!("✗ 《{}》失败：{err}", item.title),
                            done: false,
                            ok: false,
                            song_record: None,
                        },
                    );
                }
            }
        }
        let _ = app.emit(
            "download://progress",
            DownloadProgressPayload {
                tag,
                index: total,
                total,
                message: "队列处理结束".to_string(),
                done: true,
                ok: true,
                song_record: None,
            },
        );
        if let Some(st) = app.try_state::<AppState>() {
            st.download_running.store(false, Ordering::SeqCst);
        }
    });
    Ok(())
}

#[tauri::command]
fn cancel_online_download(state: State<'_, AppState>) {
    state.download_cancel.store(true, Ordering::Relaxed);
}

#[tauri::command]
async fn search_lyric_candidates(keyword: String, target_duration: u64) -> Vec<LyricCandidate> {
    sources::lyrics::search_lyric_candidates(&keyword, target_duration, 16).await
}

#[tauri::command]
async fn fetch_lrc_by_candidate(source: String, id: String) -> String {
    sources::lyrics::fetch_lrc_by_candidate(&source, &id).await
}

#[tauri::command]
fn get_source_config_cmd() -> SourcesConfig {
    sources::get_source_config()
}

#[tauri::command]
fn save_source_config_cmd(state: State<'_, AppState>, sources_cfg: SourcesConfig) -> Result<SourcesConfig, String> {
    let applied = sources::configure_sources(&sources_cfg);
    let mut cfg = state.config.lock().unwrap();
    cfg.sources = applied.clone();
    config::save_config(&cfg)?;
    Ok(applied)
}

#[tauri::command]
async fn check_qq_cookie_cmd(cookie_str: String) -> QqCookieCheckResult {
    sources::check_qq_cookie_status(&cookie_str).await
}

#[tauri::command]
async fn qr_login_start(provider: String) -> Result<QrStartResult, String> {
    sources::qr_login::start_qr_session(&provider).await
}

#[tauri::command]
async fn qr_login_poll(session_id: String) -> QrPollResult {
    sources::qr_login::poll_qr_session(&session_id).await
}

#[tauri::command]
async fn qr_login_cancel(session_id: String) {
    sources::qr_login::cancel_qr_session(&session_id).await;
}

// ----------------- 每日推荐 Commands ----------------- #

#[tauri::command]
fn load_daily_cache_cmd() -> Option<DailyPayload> {
    recommend::load_daily_cache(false)
}

#[tauri::command]
async fn generate_daily_recommendations_cmd(
    app: AppHandle,
    state: State<'_, AppState>,
    force: bool,
) -> Result<DailyPayload, String> {
    if !force {
        if let Some(cached) = recommend::load_daily_cache(false) {
            if !cached.songs.is_empty() {
                return Ok(cached);
            }
        }
    }
    let lib_dir = state.library_dir.lock().unwrap().clone();
    Ok(recommend::generate_daily_recommendations(&lib_dir, 25, |msg| {
        let _ = app.emit("daily://progress", serde_json::json!({ "message": msg }));
    })
    .await)
}

#[tauri::command]
fn dislike_daily_song_cmd(title: String, artist: String) {
    recommend::add_to_blacklist(&[(title.clone(), artist.clone())]);
    recommend::remove_song_from_daily_cache(&title, &artist);
}

// ----------------- 云端服务器 Commands ----------------- #

#[tauri::command]
async fn test_server_connection(srv: ServerConfig) -> (bool, String) {
    cloud_sync::test_connection(&srv).await
}

#[tauri::command]
fn save_server_config_cmd(state: State<'_, AppState>, srv: ServerConfig) -> Result<ServerConfig, String> {
    let mut cfg = state.config.lock().unwrap();
    cfg.server = srv.clone();
    config::save_config(&cfg)?;
    Ok(srv)
}

#[tauri::command]
async fn start_server_mirror(
    app: AppHandle,
    state: State<'_, AppState>,
    delete_remote_extra: bool,
) -> Result<(bool, String, cloud_sync::MirrorStats), String> {
    if state.mirror_running.swap(true, Ordering::SeqCst) {
        return Err("正在执行服务器镜像同步，请稍候".to_string());
    }
    state.mirror_cancel.store(false, Ordering::Relaxed);
    let srv = state.config.lock().unwrap().server.clone();
    let lib_dir = state.library_dir.lock().unwrap().clone();
    let cancel = Arc::clone(&state.mirror_cancel);

    let res = cloud_sync::mirror_sync_to_server(&srv, &lib_dir, delete_remote_extra, &cancel, |msg, pct| {
        let _ = app.emit(
            "cloud://mirror-progress",
            ProgressPayload { message: msg, pct },
        );
    })
    .await;

    state.mirror_running.store(false, Ordering::SeqCst);
    Ok(res)
}

#[tauri::command]
fn cancel_server_mirror(state: State<'_, AppState>) {
    state.mirror_cancel.store(true, Ordering::Relaxed);
}

#[tauri::command]
async fn cloud_queue_status(state: State<'_, AppState>) -> Result<CloudStatusEvent, String> {
    let (pending, failed, active) = state.cloud.counts().await;
    let srv = state.config.lock().unwrap().server.clone();
    let (text, color) = if !is_server_ready(&srv) {
        ("云端未配置", "#64748b")
    } else if active || pending > 0 {
        ("云端同步中", "#38bdf8")
    } else if failed > 0 {
        ("云端有待重试", "#f59e0b")
    } else {
        ("已与服务器同步", "#10b981")
    };
    Ok(CloudStatusEvent {
        text: text.to_string(),
        color: color.to_string(),
        pending_count: pending,
        failed_count: failed,
    })
}

#[tauri::command]
async fn cloud_queue_retry(state: State<'_, AppState>) -> Result<usize, String> {
    Ok(state.cloud.retry_failed().await)
}

#[tauri::command]
async fn cloud_queue_clear_failed(state: State<'_, AppState>) -> Result<(), String> {
    state.cloud.clear_failed().await;
    Ok(())
}

// ----------------- 车载 U 盘 Commands ----------------- #

#[tauri::command]
fn list_usb_drives() -> Vec<DriveInfo> {
    usb::get_removable_drives()
}

#[tauri::command]
fn scan_usb_diff_cmd(
    state: State<'_, AppState>,
    target_dir: String,
    use_subfolder: bool,
    subfolder_name: String,
) -> UsbDiffInfo {
    let lib_dir = state.library_dir.lock().unwrap().clone();
    {
        let mut cfg = state.config.lock().unwrap();
        cfg.usb_use_subfolder = use_subfolder;
        cfg.usb_subfolder_name = subfolder_name.clone();
        let _ = config::save_config(&cfg);
    }
    usb::scan_sync_diff(&lib_dir, Path::new(&target_dir), use_subfolder, Some(&subfolder_name))
}

#[tauri::command]
async fn start_usb_sync(
    app: AppHandle,
    state: State<'_, AppState>,
    target_dir: String,
    diff: UsbDiffInfo,
) -> Result<(bool, String), String> {
    if state.usb_running.swap(true, Ordering::SeqCst) {
        return Err("正在同步 U 盘，请稍候".to_string());
    }
    state.usb_cancel.store(false, Ordering::Relaxed);
    let lib_dir = state.library_dir.lock().unwrap().clone();
    let cancel = Arc::clone(&state.usb_cancel);
    let app_c = app.clone();
    let t_path = PathBuf::from(target_dir);

    let res = tokio::task::spawn_blocking(move || {
        usb::sync_to_usb(&lib_dir, &t_path, &diff, &cancel, |msg, pct| {
            let _ = app_c.emit("usb://progress", ProgressPayload { message: msg, pct });
        })
    })
    .await
    .map_err(|e| format!("U 盘同步线程异常: {e}"))?;

    state.usb_running.store(false, Ordering::SeqCst);
    Ok(res)
}

#[tauri::command]
fn cancel_usb_sync(state: State<'_, AppState>) {
    state.usb_cancel.store(true, Ordering::Relaxed);
}

// ----------------- 任务栏、窗口与托盘 Commands ----------------- #

#[tauri::command]
fn set_taskbar_player_enabled(app: AppHandle, state: State<'_, AppState>, enabled: bool) {
    {
        let mut cfg = state.config.lock().unwrap();
        cfg.show_taskbar_player = enabled;
        let _ = config::save_config(&cfg);
    }
    if let Ok(guard) = state.taskbar_check_item.lock() {
        if let Some(item) = &*guard {
            let _ = item.set_checked(enabled);
        }
    }
    if let Some(tb) = app.get_webview_window("taskbar") {
        if enabled {
            let st = win_native::compute_taskbar_status();
            if st.visible {
                let _ = tb.set_position(PhysicalPosition::new(st.x, st.y));
                let _ = tb.set_size(PhysicalSize::new(st.width as u32, st.height as u32));
                let _ = tb.show();
            }
        } else {
            let _ = tb.hide();
        }
    }
}

#[tauri::command]
fn minimize_to_tray(app: AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.hide();
    }
}

#[tauri::command]
fn restore_main_window_cmd(app: AppHandle) {
    restore_main_window(&app);
}

#[tauri::command]
fn quit_application_cmd(app: AppHandle, state: State<'_, AppState>) {
    shutdown_and_exit(&app, &state);
}

// ----------------- 自更新与一键重启 Commands ----------------- #

#[tauri::command]
async fn check_for_updates(app: AppHandle) -> Result<UpdateCheckResponse, String> {
    let info = updater::fetch_latest_release().await?;
    let mode = updater::get_install_mode();
    let has_update = updater::is_newer_version(&info.tag_name, updater::APP_VERSION);
    let (recommended_asset, effective_mode) = updater::select_asset_for_mode(&info, &mode);
    let res = UpdateCheckResponse {
        current_version: updater::APP_VERSION.to_string(),
        install_mode: mode,
        has_update,
        info: info.clone(),
        recommended_asset,
        effective_mode,
    };
    if let Some(st) = app.try_state::<AppState>() {
        if let Ok(guard) = st.tray_update_item.lock() {
            if let Some(item) = &*guard {
                let label = if has_update {
                    format!("更新至 {}...", info.tag_name)
                } else {
                    "检查更新...".to_string()
                };
                let _ = item.set_text(label);
            }
        }
    }
    Ok(res)
}

#[tauri::command]
async fn start_update_download(
    app: AppHandle,
    state: State<'_, AppState>,
    asset: ReleaseAsset,
    target_version: String,
) -> Result<String, String> {
    state.update_cancel.store(false, Ordering::Relaxed);
    let cancel = Arc::clone(&state.update_cancel);
    let app_c = app.clone();
    let path = updater::download_release_asset(&asset, &target_version, &cancel, 1024 * 1024, |d, t, spd, status| {
        let _ = app_c.emit(
            "update://progress",
            UpdateProgressEvent {
                downloaded: d,
                total: t,
                speed_bps: spd,
                status: status.to_string(),
            },
        );
    })
    .await?;
    Ok(path.to_string_lossy().to_string())
}

#[tauri::command]
fn cancel_update_download(state: State<'_, AppState>) {
    state.update_cancel.store(true, Ordering::Relaxed);
}

#[tauri::command]
async fn has_running_background_tasks(state: State<'_, AppState>) -> Result<Vec<String>, String> {
    let mut active = Vec::new();
    if state.download_running.load(Ordering::Relaxed) {
        active.push("下载队列".to_string());
    }
    if state.embed_running.load(Ordering::Relaxed) {
        active.push("ID3 标签写入".to_string());
    }
    if state.mirror_running.load(Ordering::Relaxed) {
        active.push("服务器镜像同步".to_string());
    }
    if state.usb_running.load(Ordering::Relaxed) {
        active.push("U 盘同步".to_string());
    }
    let (pending, _, c_active) = state.cloud.counts().await;
    if pending > 0 || c_active {
        active.push("云端自动上传/删除队列".to_string());
    }
    Ok(active)
}

#[tauri::command]
fn apply_update_and_restart(
    app: AppHandle,
    state: State<'_, AppState>,
    package_path: String,
    effective_mode: String,
) -> Result<(), String> {
    let pkg = PathBuf::from(&package_path);
    if effective_mode == "installer" {
        updater::apply_installer_update_and_launch(&pkg)?;
    } else {
        updater::apply_portable_update_and_launch(&pkg)?;
    }
    shutdown_and_exit(&app, &state);
    Ok(())
}

#[tauri::command]
fn open_releases_page(app: AppHandle, url: Option<String>) -> Result<(), String> {
    let target = url
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(updater::releases_page_url);
    app.opener()
        .open_url(target, None::<&str>)
        .map_err(|e| format!("打开浏览器失败: {e}"))
}

// ----------------- 后台协调循环与 Tauri 入口 ----------------- #

fn spawn_background_loops(app: AppHandle) {
    // 1. 播放器状态心跳 + 自动连播 + 托盘文案更新（200ms）
    let app_p = app.clone();
    tauri::async_runtime::spawn(async move {
        let mut last_song_label = String::new();
        let mut last_fav_label = String::new();
        let mut tick_count = 0u64;
        loop {
            tokio::time::sleep(Duration::from_millis(200)).await;
            tick_count += 1;
            let Some(st) = app_p.try_state::<AppState>() else { break };
            let (snap, ended) = st.player.sync_snapshot_from_audio();
            if ended {
                if let Ok(Some(next_snap)) = st.player.play_next(false) {
                    emit_player_snapshot(&app_p, &next_snap);
                } else {
                    emit_player_snapshot(&app_p, &snap);
                }
            } else if snap.playing || tick_count % 5 == 0 {
                emit_player_snapshot(&app_p, &snap);
            }

            let song_txt = if let Some(s) = &snap.current_song {
                format!("正在播放：{} - {}", s.artist, s.title)
            } else if let Some(o) = &snap.online_song {
                format!("在线试听：{} - {}", o.artist, o.title)
            } else {
                "未在播放".to_string()
            };
            if song_txt != last_song_label {
                last_song_label = song_txt.clone();
                if let Ok(g) = st.tray_now_item.lock() {
                    if let Some(it) = &*g {
                        let _ = it.set_text(&song_txt);
                    }
                }
            }
            let fav_txt = if snap.current_song.as_ref().map(|s| s.favorite).unwrap_or(false) {
                "取消收藏当前歌曲".to_string()
            } else {
                "收藏当前歌曲".to_string()
            };
            if fav_txt != last_fav_label {
                last_fav_label = fav_txt.clone();
                if let Ok(g) = st.tray_fav_item.lock() {
                    if let Some(it) = &*g {
                        let _ = it.set_text(&fav_txt);
                    }
                }
            }
        }
    });

    // 2. Win11 任务栏悬浮播放条位置与深浅主题检测（900ms）
    let app_tb = app.clone();
    tauri::async_runtime::spawn(async move {
        let mut last_rect = (0, 0, 0, 0);
        let mut last_light = false;
        let mut last_vis = false;
        loop {
            tokio::time::sleep(Duration::from_millis(900)).await;
            let Some(st) = app_tb.try_state::<AppState>() else { break };
            let enabled = st.config.lock().map(|c| c.show_taskbar_player).unwrap_or(true);
            let Some(tb_win) = app_tb.get_webview_window("taskbar") else { continue };
            if !enabled {
                if last_vis {
                    let _ = tb_win.hide();
                    last_vis = false;
                }
                continue;
            }
            let tb_st = win_native::compute_taskbar_status();
            let rect = (tb_st.x, tb_st.y, tb_st.width, tb_st.height);
            if tb_st.visible {
                if rect != last_rect || !last_vis {
                    let _ = tb_win.set_position(PhysicalPosition::new(tb_st.x, tb_st.y));
                    let _ = tb_win.set_size(PhysicalSize::new(tb_st.width as u32, tb_st.height as u32));
                }
                if !last_vis {
                    let _ = tb_win.show();
                    #[cfg(windows)]
                    if let Ok(hwnd) = tb_win.hwnd() {
                        win_native::apply_taskbar_no_activate(hwnd.0 as isize);
                    }
                    last_vis = true;
                }
                if tb_st.is_light != last_light || rect != last_rect {
                    let _ = app_tb.emit("taskbar://theme", &tb_st);
                }
                last_rect = rect;
                last_light = tb_st.is_light;
            } else if last_vis {
                let _ = tb_win.hide();
                last_vis = false;
            }
        }
    });

    // 3. 串行持久化云端同步队列工作器
    let app_cl = app.clone();
    tauri::async_runtime::spawn(async move {
        loop {
            let Some(st) = app_cl.try_state::<AppState>() else { break };
            let Some(task) = st.cloud.pop_next().await else {
                st.cloud.wait_notify().await;
                continue;
            };
            st.cloud.set_active(true);
            let srv = st.config.lock().unwrap().server.clone();
            let (pending, failed, _) = st.cloud.counts().await;
            let _ = app_cl.emit(
                "cloud://status",
                CloudStatusEvent {
                    text: format!("云端同步中 ({})", pending + 1),
                    color: "#38bdf8".to_string(),
                    pending_count: pending + 1,
                    failed_count: failed,
                },
            );

            let (ok, msg) = match &task.kind {
                CloudTaskKind::Upload {
                    library_dir,
                    song_record,
                } => {
                    cloud_sync::upload_song_to_server(&srv, Path::new(library_dir), song_record, |m| {
                        let _ = app_cl.emit("cloud://log", format!("[{}] {m}", Local::now().format("%H:%M:%S")));
                    })
                    .await
                }
                CloudTaskKind::Delete {
                    library_dir,
                    records,
                } => {
                    cloud_sync::delete_songs_from_server(&srv, Path::new(library_dir), records, |m| {
                        let _ = app_cl.emit("cloud://log", format!("[{}] {m}", Local::now().format("%H:%M:%S")));
                    })
                    .await
                }
            };

            let prefix = if ok { "✓" } else { "✗" };
            let _ = app_cl.emit(
                "cloud://log",
                format!("[{}] {prefix} {msg}", Local::now().format("%H:%M:%S")),
            );
            if ok {
                st.cloud.mark_done(&task.task_id).await;
            } else {
                st.cloud.mark_failed(task).await;
            }
            st.cloud.set_active(false);

            let (rem, fcnt, _) = st.cloud.counts().await;
            let (txt, col) = if rem > 0 {
                (format!("云端同步中 ({rem})"), "#38bdf8")
            } else if fcnt > 0 {
                (format!("云端 {fcnt} 项待重试"), "#f59e0b")
            } else {
                ("已与服务器同步".to_string(), "#10b981")
            };
            let _ = app_cl.emit(
                "cloud://status",
                CloudStatusEvent {
                    text: txt,
                    color: col.to_string(),
                    pending_count: rem,
                    failed_count: fcnt,
                },
            );
        }
    });

    // 4. 启动后异步任务：清理过期回收站/更新残留、恢复持久化云端队列、校验 QQ 会员、静默检查更新
    let app_boot = app.clone();
    tauri::async_runtime::spawn(async move {
        updater::cleanup_old_update_artifacts_async();

        tokio::time::sleep(Duration::from_millis(900)).await;
        if let Some(st) = app_boot.try_state::<AppState>() {
            let cnt = st.cloud.load_persisted().await;
            if cnt > 0 {
                let _ = app_boot.emit(
                    "cloud://log",
                    format!(
                        "[{}] 已自动恢复上次离线留存的 {cnt} 项云端同步任务并开始续传...",
                        Local::now().format("%H:%M:%S")
                    ),
                );
            }
        }

        tokio::time::sleep(Duration::from_millis(400)).await;
        let ck = sources::get_source_config().qq_cookie;
        if !ck.trim().is_empty() && sources::parse_qq_cookie(&ck).has_auth {
            let res = sources::check_qq_cookie_status(&ck).await;
            let _ = app_boot.emit("sources://cookie-checked", res);
        }

        tokio::time::sleep(Duration::from_millis(600)).await;
        if let Some(st) = app_boot.try_state::<AppState>() {
            let lib = st.library_dir.lock().unwrap().clone();
            tokio::task::spawn_blocking(move || {
                library::cleanup_old_trash(&lib, 3);
            });
        }

        tokio::time::sleep(Duration::from_millis(1600)).await;
        let auto_check = app_boot
            .try_state::<AppState>()
            .and_then(|st| st.config.lock().ok().map(|c| c.auto_check_update))
            .unwrap_or(true);
        if auto_check {
            if let Ok(info) = updater::fetch_latest_release().await {
                if updater::is_newer_version(&info.tag_name, updater::APP_VERSION) {
                    let mode = updater::get_install_mode();
                    let (asset, eff_mode) = updater::select_asset_for_mode(&info, &mode);
                    let resp = UpdateCheckResponse {
                        current_version: updater::APP_VERSION.to_string(),
                        install_mode: mode,
                        has_update: true,
                        info: info.clone(),
                        recommended_asset: asset,
                        effective_mode: eff_mode,
                    };
                    if let Some(st) = app_boot.try_state::<AppState>() {
                        if let Ok(guard) = st.tray_update_item.lock() {
                            if let Some(item) = &*guard {
                                let _ = item.set_text(format!("更新至 {}...", info.tag_name));
                            }
                        }
                    }
                    let _ = app_boot.emit("update://found", resp);
                }
            }
        }
    });
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let mut cfg = config::load_config();
    paths::set_preview_cache_dir(&cfg.preview_cache_dir);
    sources::configure_sources(&cfg.sources);
    let (lib_dir, changed, fallback_msg) = paths::resolve_library_dir(&cfg.library_dir);
    if changed {
        cfg.library_dir = lib_dir.to_string_lossy().to_string();
        let _ = config::save_config(&cfg);
    }

    let player = Arc::new(PlayerEngine::new(
        lib_dir.clone(),
        cfg.player_volume,
        cfg.player_mode.clone(),
        cfg.fast_delete,
    ));
    let playlist = library::load_playlist(&lib_dir);
    {
        let skip_fav = cfg.skip_favorites_in_library;
        let filtered: Vec<SongRecord> = if skip_fav {
            let nf: Vec<SongRecord> = playlist.songs.iter().filter(|s| !s.favorite).cloned().collect();
            if nf.is_empty() { playlist.songs.clone() } else { nf }
        } else {
            playlist.songs.clone()
        };
        player.set_playlist(filtered);
    }
    if let Some(last_id) = cfg.last_song_id {
        if let Some(song) = playlist.songs.iter().find(|s| s.id == last_id).cloned() {
            let _ = player.play_local_song(song, false, false, 0);
        }
    } else if !cfg.last_song_file.is_empty() {
        if let Some(song) = playlist
            .songs
            .iter()
            .find(|s| s.file == cfg.last_song_file)
            .cloned()
        {
            let _ = player.play_local_song(song, false, false, 0);
        }
    }

    let show_tb = cfg.show_taskbar_player;
    let state = AppState {
        config: Mutex::new(cfg),
        library_dir: Mutex::new(lib_dir),
        fallback_msg: Mutex::new(fallback_msg),
        player,
        cloud: Arc::new(CloudQueueManager::new()),
        force_quit: AtomicBool::new(false),
        download_cancel: Arc::new(AtomicBool::new(false)),
        download_running: AtomicBool::new(false),
        embed_cancel: Arc::new(AtomicBool::new(false)),
        embed_running: AtomicBool::new(false),
        mirror_cancel: Arc::new(AtomicBool::new(false)),
        mirror_running: AtomicBool::new(false),
        usb_cancel: Arc::new(AtomicBool::new(false)),
        usb_running: AtomicBool::new(false),
        update_cancel: Arc::new(AtomicBool::new(false)),
        hotkey_stop: Mutex::new(None),
        taskbar_check_item: Mutex::new(None),
        tray_now_item: Mutex::new(None),
        tray_fav_item: Mutex::new(None),
        tray_update_item: Mutex::new(None),
    };

    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            restore_main_window(app);
        }))
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .manage(state)
        .setup(move |app| {
            let handle = app.handle().clone();

            // 恢复窗口位置与最大化状态并显示主窗
            if let Some(main_win) = app.get_webview_window("main") {
                let (geom, is_max) = {
                    let st = handle.state::<AppState>();
                    let c = st.config.lock().unwrap();
                    (c.window_geometry.clone(), c.window_maximized)
                };
                if let Some(g) = geom {
                    if g.len() == 4 {
                        let w = g[2].clamp(1020, 3840) as u32;
                        let h = g[3].clamp(680, 2160) as u32;
                        let _ = main_win.set_size(PhysicalSize::new(w, h));
                        let _ = main_win.set_position(PhysicalPosition::new(g[0], g[1]));
                    }
                }
                if is_max {
                    let _ = main_win.maximize();
                }
                let _ = main_win.show();

                let h_close = handle.clone();
                main_win.on_window_event(move |event| {
                    if let WindowEvent::CloseRequested { api, .. } = event {
                        let st = h_close.state::<AppState>();
                        if !st.force_quit.load(Ordering::Relaxed) {
                            api.prevent_close();
                            if let Some(w) = h_close.get_webview_window("main") {
                                let _ = w.hide();
                            }
                        }
                    }
                });
            }

            // 构建系统托盘与右键全功能菜单
            let now_item = MenuItem::with_id(app, "now", "未在播放", false, None::<&str>)?;
            let play_item = MenuItem::with_id(app, "play_pause", "播放 / 暂停", true, None::<&str>)?;
            let next_item = MenuItem::with_id(app, "next", "下一首", true, None::<&str>)?;
            let fav_item = MenuItem::with_id(app, "favorite", "收藏当前歌曲", true, None::<&str>)?;
            let del_item = MenuItem::with_id(app, "delete", "删除当前歌曲并切下一首", true, None::<&str>)?;
            let tb_item = CheckMenuItem::with_id(app, "taskbar", "显示任务栏播放条", true, show_tb, None::<&str>)?;
            let upd_item = MenuItem::with_id(app, "update", "检查更新...", true, None::<&str>)?;
            let show_item = MenuItem::with_id(app, "show", "打开主界面", true, None::<&str>)?;
            let quit_item = MenuItem::with_id(app, "quit", "彻底退出", true, None::<&str>)?;

            let sep1 = PredefinedMenuItem::separator(app)?;
            let sep2 = PredefinedMenuItem::separator(app)?;
            let menu = Menu::with_items(
                app,
                &[
                    &now_item,
                    &sep1,
                    &play_item,
                    &next_item,
                    &fav_item,
                    &del_item,
                    &sep2,
                    &tb_item,
                    &upd_item,
                    &show_item,
                    &quit_item,
                ],
            )?;

            {
                let st = handle.state::<AppState>();
                *st.tray_now_item.lock().unwrap() = Some(now_item);
                *st.tray_fav_item.lock().unwrap() = Some(fav_item);
                *st.taskbar_check_item.lock().unwrap() = Some(tb_item.clone());
                *st.tray_update_item.lock().unwrap() = Some(upd_item);
            }

            let icon = app
                .default_window_icon()
                .cloned()
                .ok_or_else(|| tauri::Error::AssetNotFound("default icon".into()))?;
            let _tray = TrayIconBuilder::with_id("main-tray")
                .icon(icon)
                .tooltip(format!("车载音乐管家 {}", updater::APP_VERSION))
                .menu(&menu)
                .show_menu_on_left_click(false)
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        ..
                    }
                    | TrayIconEvent::DoubleClick {
                        button: MouseButton::Left,
                        ..
                    } = event
                    {
                        restore_main_window(tray.app_handle());
                    }
                })
                .on_menu_event(move |app, event| {
                    let st = app.state::<AppState>();
                    match event.id().as_ref() {
                        "play_pause" => {
                            let snap = st.player.toggle_play_pause();
                            emit_player_snapshot(app, &snap);
                        }
                        "next" => {
                            if let Ok(Some(snap)) = st.player.play_next(false) {
                                emit_player_snapshot(app, &snap);
                            }
                        }
                        "favorite" => {
                            let _ = app.emit("app://hotkey-favorite", ());
                        }
                        "delete" => {
                            let _ = app.emit("app://hotkey-delete", ());
                        }
                        "taskbar" => {
                            let checked = tb_item.is_checked().unwrap_or(true);
                            set_taskbar_player_enabled(app.clone(), st, checked);
                        }
                        "update" => {
                            restore_main_window(app);
                            let _ = app.emit("app://open-update", ());
                        }
                        "show" => {
                            restore_main_window(app);
                        }
                        "quit" => {
                            shutdown_and_exit(app, &st);
                        }
                        _ => {}
                    }
                })
                .build(app)?;

            // 注册 Windows 系统级全局热键
            #[cfg(windows)]
            {
                let h_hk = handle.clone();
                let stop_tx = win_native::spawn_global_hotkey_listener(move |hid| {
                    if let Some(st) = h_hk.try_state::<AppState>() {
                        match hid {
                            9001 => {
                                let snap = st.player.toggle_play_pause();
                                emit_player_snapshot(&h_hk, &snap);
                            }
                            9002 => {
                                if let Ok(Some(snap)) = st.player.play_next(false) {
                                    emit_player_snapshot(&h_hk, &snap);
                                }
                            }
                            9003 => {
                                if let Ok(Some(snap)) = st.player.play_previous() {
                                    emit_player_snapshot(&h_hk, &snap);
                                }
                            }
                            9004 => {
                                let _ = h_hk.emit("app://hotkey-delete", ());
                            }
                            9005 => {
                                let _ = h_hk.emit("app://hotkey-favorite", ());
                            }
                            _ => {}
                        }
                    }
                });
                let st = handle.state::<AppState>();
                *st.hotkey_stop.lock().unwrap() = Some(stop_tx);
            }

            spawn_background_loops(handle);
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            get_app_state,
            save_app_config,
            set_skip_favorites_in_library,
            set_show_lyric_drawer,
            choose_library_dir,
            reveal_file_in_explorer,
            load_library_snapshot,
            set_songs_favorite,
            soft_delete_songs,
            commit_cloud_delete,
            restore_soft_delete,
            cleanup_orphan_files,
            start_batch_embed,
            cancel_batch_embed,
            save_song_lyric,
            player_play_local,
            player_toggle_play_pause,
            player_next,
            player_previous,
            player_seek,
            player_set_volume,
            player_toggle_mute,
            player_cycle_mode,
            player_set_fast_delete,
            player_enqueue_next,
            player_nudge_lyric_offset,
            player_apply_live_lyrics,
            player_get_snapshot,
            player_play_online_preview,
            search_online_songs,
            download_online_songs,
            cancel_online_download,
            search_lyric_candidates,
            fetch_lrc_by_candidate,
            get_source_config_cmd,
            save_source_config_cmd,
            check_qq_cookie_cmd,
            qr_login_start,
            qr_login_poll,
            qr_login_cancel,
            load_daily_cache_cmd,
            generate_daily_recommendations_cmd,
            dislike_daily_song_cmd,
            test_server_connection,
            save_server_config_cmd,
            start_server_mirror,
            cancel_server_mirror,
            cloud_queue_status,
            cloud_queue_retry,
            cloud_queue_clear_failed,
            list_usb_drives,
            scan_usb_diff_cmd,
            start_usb_sync,
            cancel_usb_sync,
            set_taskbar_player_enabled,
            minimize_to_tray,
            restore_main_window_cmd,
            quit_application_cmd,
            check_for_updates,
            start_update_download,
            cancel_update_download,
            has_running_background_tasks,
            apply_update_and_restart,
            open_releases_page,
        ])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
