use rand::seq::SliceRandom;
use rodio::{Decoder, OutputStream, OutputStreamHandle, Sink, Source};
use serde::{Deserialize, Serialize};
use std::collections::VecDeque;
use std::fs::File;
use std::io::BufReader;
use std::path::PathBuf;
use std::sync::{mpsc, Arc, Mutex};
use std::thread;
use std::time::Duration;

use crate::library::{parse_lrc_file, parse_lrc_text, shift_lrc_timestamps, LyricEntry, SongRecord};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OnlinePreviewSong {
    pub id: String,
    pub title: String,
    pub artist: String,
    pub album: String,
    pub duration: u64,
    pub source: String,
    pub cover_url: String,
    pub quality_label: String,
    pub media_mid: String,
    pub reason: String,
    pub preview_source: String,
    pub custom_lrc: String,
    pub local_cache_path: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PlayerSnapshot {
    pub current_song: Option<SongRecord>,
    pub online_song: Option<OnlinePreviewSong>,
    pub is_preview: bool,
    pub preview_label: String,
    pub playing: bool,
    pub loading: bool,
    pub position_ms: u64,
    pub duration_ms: u64,
    pub volume: u8,
    pub muted: bool,
    pub play_mode: String,
    pub fast_delete: bool,
    pub cover_path: String,
    pub lrc_entries: Vec<LyricEntry>,
    pub lyric_raw: String,
    pub lyric_offset_ms: i64,
    pub lyric_line_index: i32,
    pub lyric_text: String,
}

impl Default for PlayerSnapshot {
    fn default() -> Self {
        Self {
            current_song: None,
            online_song: None,
            is_preview: false,
            preview_label: String::new(),
            playing: false,
            loading: false,
            position_ms: 0,
            duration_ms: 0,
            volume: 70,
            muted: false,
            play_mode: "shuffle".to_string(),
            fast_delete: false,
            cover_path: String::new(),
            lrc_entries: Vec::new(),
            lyric_raw: String::new(),
            lyric_offset_ms: 0,
            lyric_line_index: -1,
            lyric_text: "未在播放".to_string(),
        }
    }
}

enum AudioCmd {
    PlayFile {
        path: PathBuf,
        start_ms: u64,
        auto_play: bool,
    },
    TogglePlayPause,
    #[allow(dead_code)]
    Pause,
    #[allow(dead_code)]
    Resume,
    Seek(u64),
    SetVolume(f32),
    StopAndRelease(mpsc::Sender<()>),
    Shutdown,
}

struct AudioSharedStatus {
    playing: bool,
    ended: bool,
    position_ms: u64,
    duration_ms: u64,
    error: Option<String>,
}

pub struct PlayerEngine {
    tx: mpsc::Sender<AudioCmd>,
    shared: Arc<Mutex<AudioSharedStatus>>,
    pub state: Arc<Mutex<PlayerRuntimeState>>,
}

pub struct PlayerRuntimeState {
    pub library_dir: PathBuf,
    pub playlist: Vec<SongRecord>,
    pub history: Vec<SongRecord>,
    pub up_next: VecDeque<SongRecord>,
    pub snapshot: PlayerSnapshot,
    pub last_end_handled_id: u64,
    pub play_seq: u64,
}

impl PlayerEngine {
    pub fn new(library_dir: PathBuf, volume: u8, play_mode: String, fast_delete: bool) -> Self {
        let shared = Arc::new(Mutex::new(AudioSharedStatus {
            playing: false,
            ended: false,
            position_ms: 0,
            duration_ms: 0,
            error: None,
        }));
        let (tx, rx) = mpsc::channel::<AudioCmd>();
        let shared_thread = Arc::clone(&shared);
        thread::Builder::new()
            .name("AudioEngineThread".to_string())
            .spawn(move || audio_thread_loop(rx, shared_thread))
            .expect("failed to spawn audio engine thread");

        let mut snap = PlayerSnapshot::default();
        snap.volume = volume.min(100);
        snap.play_mode = if matches!(play_mode.as_str(), "shuffle" | "loop" | "single") {
            play_mode
        } else {
            "shuffle".to_string()
        };
        snap.fast_delete = fast_delete;
        let _ = tx.send(AudioCmd::SetVolume(snap.volume as f32 / 100.0));

        let state = Arc::new(Mutex::new(PlayerRuntimeState {
            library_dir,
            playlist: Vec::new(),
            history: Vec::new(),
            up_next: VecDeque::new(),
            snapshot: snap,
            last_end_handled_id: 0,
            play_seq: 0,
        }));

        Self { tx, shared, state }
    }

    pub fn set_library_dir(&self, dir: PathBuf) {
        if let Ok(mut st) = self.state.lock() {
            st.library_dir = dir;
        }
    }

    pub fn set_playlist(&self, songs: Vec<SongRecord>) {
        if let Ok(mut st) = self.state.lock() {
            st.playlist = songs;
        }
    }

    pub fn enqueue_play_next(&self, song: SongRecord) {
        if let Ok(mut st) = self.state.lock() {
            st.up_next.retain(|x| x.id != song.id);
            st.up_next.push_front(song);
        }
    }

    pub fn sync_snapshot_from_audio(&self) -> (PlayerSnapshot, bool) {
        let audio = self
            .shared
            .lock()
            .map(|s| (s.playing, s.ended, s.position_ms, s.duration_ms, s.error.clone()))
            .unwrap_or((false, false, 0, 0, None));

        let mut st = self.state.lock().unwrap();
        let (playing, ended, pos_ms, dur_ms, _err) = audio;
        if !st.snapshot.loading {
            st.snapshot.playing = playing;
            st.snapshot.position_ms = pos_ms;
            if dur_ms > 0 {
                st.snapshot.duration_ms = dur_ms;
            }
        }
        update_active_lyric_line(&mut st.snapshot);

        let should_advance = ended && !st.snapshot.is_preview && !st.snapshot.loading;
        (st.snapshot.clone(), should_advance)
    }

    pub fn play_local_song(&self, song: SongRecord, record_history: bool, auto_play: bool, start_ms: u64) -> Result<PlayerSnapshot, String> {
        let mut st = self.state.lock().unwrap();
        let mp3_path = st
            .library_dir
            .join(song.file.replace('/', std::path::MAIN_SEPARATOR_STR));
        if !mp3_path.is_file() {
            return Err(format!("找不到音频文件: {}", mp3_path.display()));
        }

        if record_history {
            if let Some(prev) = st.snapshot.current_song.clone() {
                if !st.snapshot.is_preview && prev.id != song.id {
                    st.history.push(prev);
                    if st.history.len() > 200 {
                        st.history.remove(0);
                    }
                }
            }
        }

        let cov_rel = if song.cover.is_empty() {
            format!("covers/{}.jpg", song.id)
        } else {
            song.cover.clone()
        };
        let cov_path = st
            .library_dir
            .join(cov_rel.replace('/', std::path::MAIN_SEPARATOR_STR));
        let lrc_rel = if song.lyric.is_empty() {
            format!("lyrics/{}.lrc", song.id)
        } else {
            song.lyric.clone()
        };
        let lrc_path = st
            .library_dir
            .join(lrc_rel.replace('/', std::path::MAIN_SEPARATOR_STR));

        let lyric_raw = if lrc_path.is_file() {
            std::fs::read_to_string(&lrc_path).unwrap_or_default()
        } else {
            String::new()
        };
        let lrc_entries = parse_lrc_file(&lrc_path);

        st.play_seq += 1;
        st.snapshot.current_song = Some(song.clone());
        st.snapshot.online_song = None;
        st.snapshot.is_preview = false;
        st.snapshot.preview_label.clear();
        st.snapshot.loading = false;
        st.snapshot.playing = auto_play;
        st.snapshot.position_ms = start_ms;
        st.snapshot.duration_ms = song.duration.saturating_mul(1000);
        st.snapshot.cover_path = if cov_path.is_file() {
            cov_path.to_string_lossy().to_string()
        } else {
            String::new()
        };
        st.snapshot.lyric_raw = lyric_raw;
        st.snapshot.lrc_entries = lrc_entries;
        st.snapshot.lyric_offset_ms = 0;
        st.snapshot.lyric_line_index = -1;
        st.snapshot.lyric_text = format!("{} - {}", song.artist, song.title);
        update_active_lyric_line(&mut st.snapshot);

        let _ = self.tx.send(AudioCmd::PlayFile {
            path: mp3_path,
            start_ms,
            auto_play,
        });
        Ok(st.snapshot.clone())
    }

    pub fn set_online_loading(&self, item: OnlinePreviewSong) -> PlayerSnapshot {
        let mut st = self.state.lock().unwrap();
        st.play_seq += 1;
        self.stop_and_release_locked();
        st.snapshot.current_song = None;
        st.snapshot.online_song = Some(item.clone());
        st.snapshot.is_preview = true;
        st.snapshot.preview_label = "正在缓冲试听...".to_string();
        st.snapshot.loading = true;
        st.snapshot.playing = false;
        st.snapshot.position_ms = 0;
        st.snapshot.duration_ms = item.duration.saturating_mul(1000);
        st.snapshot.cover_path.clear();
        st.snapshot.lyric_raw.clear();
        st.snapshot.lrc_entries.clear();
        st.snapshot.lyric_offset_ms = 0;
        st.snapshot.lyric_line_index = -1;
        st.snapshot.lyric_text = format!("正在解析《{}》试听线路...", item.title);
        st.snapshot.clone()
    }

    pub fn play_online_cached_file(
        &self,
        item: OnlinePreviewSong,
        file_path: PathBuf,
        source_label: String,
    ) -> PlayerSnapshot {
        let mut st = self.state.lock().unwrap();
        st.play_seq += 1;
        st.snapshot.current_song = None;
        st.snapshot.online_song = Some(item.clone());
        st.snapshot.is_preview = true;
        st.snapshot.preview_label = source_label;
        st.snapshot.loading = false;
        st.snapshot.playing = true;
        st.snapshot.position_ms = 0;
        st.snapshot.duration_ms = item.duration.saturating_mul(1000);
        st.snapshot.lyric_text = format!("在线试听 · {}", item.title);
        if !item.custom_lrc.is_empty() {
            st.snapshot.lyric_raw = item.custom_lrc.clone();
            st.snapshot.lrc_entries = parse_lrc_text(&item.custom_lrc);
        }
        let _ = self.tx.send(AudioCmd::PlayFile {
            path: file_path,
            start_ms: 0,
            auto_play: true,
        });
        st.snapshot.clone()
    }

    pub fn apply_online_metadata(&self, song_id: &str, cover_path: String, lrc_text: String) -> PlayerSnapshot {
        let mut st = self.state.lock().unwrap();
        if let Some(online) = &st.snapshot.online_song {
            if online.id == song_id {
                if !cover_path.is_empty() {
                    st.snapshot.cover_path = cover_path;
                }
                if !lrc_text.is_empty() {
                    st.snapshot.lyric_raw = lrc_text.clone();
                    st.snapshot.lrc_entries = parse_lrc_text(&lrc_text);
                    update_active_lyric_line(&mut st.snapshot);
                }
            }
        }
        st.snapshot.clone()
    }

    pub fn apply_live_lyrics(&self, lrc_text: &str, reset_offset: bool) -> PlayerSnapshot {
        let mut st = self.state.lock().unwrap();
        st.snapshot.lyric_raw = lrc_text.to_string();
        if reset_offset {
            st.snapshot.lyric_offset_ms = 0;
        }
        let shifted = shift_lrc_timestamps(&st.snapshot.lyric_raw, st.snapshot.lyric_offset_ms);
        st.snapshot.lrc_entries = parse_lrc_text(&shifted);
        update_active_lyric_line(&mut st.snapshot);
        st.snapshot.clone()
    }

    pub fn nudge_lyric_offset(&self, delta_ms: i64) -> PlayerSnapshot {
        let mut st = self.state.lock().unwrap();
        if delta_ms == 0 {
            st.snapshot.lyric_offset_ms = 0;
        } else {
            st.snapshot.lyric_offset_ms = (st.snapshot.lyric_offset_ms + delta_ms).clamp(-30000, 30000);
        }
        let shifted = shift_lrc_timestamps(&st.snapshot.lyric_raw, st.snapshot.lyric_offset_ms);
        st.snapshot.lrc_entries = parse_lrc_text(&shifted);
        update_active_lyric_line(&mut st.snapshot);
        st.snapshot.clone()
    }

    pub fn toggle_play_pause(&self) -> PlayerSnapshot {
        let _ = self.tx.send(AudioCmd::TogglePlayPause);
        if let Ok(mut st) = self.state.lock() {
            if st.snapshot.current_song.is_some() || st.snapshot.online_song.is_some() {
                st.snapshot.playing = !st.snapshot.playing;
            }
            return st.snapshot.clone();
        }
        PlayerSnapshot::default()
    }

    pub fn seek(&self, ms: u64) {
        let _ = self.tx.send(AudioCmd::Seek(ms));
        if let Ok(mut st) = self.state.lock() {
            st.snapshot.position_ms = ms;
            update_active_lyric_line(&mut st.snapshot);
        }
    }

    pub fn set_volume(&self, volume: u8) -> PlayerSnapshot {
        let vol = volume.min(100);
        let mut st = self.state.lock().unwrap();
        st.snapshot.volume = vol;
        st.snapshot.muted = vol == 0;
        let _ = self.tx.send(AudioCmd::SetVolume(vol as f32 / 100.0));
        st.snapshot.clone()
    }

    pub fn toggle_mute(&self) -> PlayerSnapshot {
        let mut st = self.state.lock().unwrap();
        st.snapshot.muted = !st.snapshot.muted;
        let eff = if st.snapshot.muted {
            0.0
        } else {
            st.snapshot.volume as f32 / 100.0
        };
        let _ = self.tx.send(AudioCmd::SetVolume(eff));
        st.snapshot.clone()
    }

    pub fn cycle_play_mode(&self) -> PlayerSnapshot {
        let mut st = self.state.lock().unwrap();
        st.snapshot.play_mode = match st.snapshot.play_mode.as_str() {
            "shuffle" => "loop".to_string(),
            "loop" => "single".to_string(),
            _ => "shuffle".to_string(),
        };
        st.snapshot.clone()
    }

    pub fn set_fast_delete(&self, enabled: bool) {
        if let Ok(mut st) = self.state.lock() {
            st.snapshot.fast_delete = enabled;
        }
    }

    pub fn pick_next_song(&self, exclude_id: Option<u64>, ignore_single: bool) -> Option<SongRecord> {
        let mut st = self.state.lock().unwrap();
        while let Some(queued) = st.up_next.pop_front() {
            if st.playlist.iter().any(|s| s.id == queued.id) && Some(queued.id) != exclude_id {
                return Some(queued);
            }
        }
        if st.playlist.is_empty() {
            return None;
        }
        if !ignore_single && st.snapshot.play_mode == "single" {
            if let Some(cur) = &st.snapshot.current_song {
                if Some(cur.id) != exclude_id && st.playlist.iter().any(|s| s.id == cur.id) {
                    return Some(cur.clone());
                }
            }
        }
        if st.snapshot.play_mode == "shuffle" {
            let mut candidates: Vec<SongRecord> = st
                .playlist
                .iter()
                .filter(|s| Some(s.id) != exclude_id && Some(s.id) != st.snapshot.current_song.as_ref().map(|c| c.id))
                .cloned()
                .collect();
            if candidates.is_empty() {
                candidates = st.playlist.clone();
            }
            let mut rng = rand::thread_rng();
            return candidates.choose(&mut rng).cloned();
        }
        // loop
        let cur_id = exclude_id.or_else(|| st.snapshot.current_song.as_ref().map(|c| c.id));
        if let Some(cid) = cur_id {
            if let Some(pos) = st.playlist.iter().position(|s| s.id == cid) {
                return Some(st.playlist[(pos + 1) % st.playlist.len()].clone());
            }
        }
        st.playlist.first().cloned()
    }

    pub fn play_next(&self, ignore_single: bool) -> Result<Option<PlayerSnapshot>, String> {
        let next = self.pick_next_song(None, ignore_single);
        if let Some(s) = next {
            return self.play_local_song(s, true, true, 0).map(Some);
        }
        Ok(None)
    }

    pub fn play_previous(&self) -> Result<Option<PlayerSnapshot>, String> {
        let prev = {
            let mut st = self.state.lock().unwrap();
            let mut found = None;
            while let Some(cand) = st.history.pop() {
                if st.playlist.iter().any(|s| s.id == cand.id) {
                    found = Some(cand);
                    break;
                }
            }
            found
        };
        if let Some(s) = prev {
            return self.play_local_song(s, false, true, 0).map(Some);
        }
        // 无历史时顺序上一首
        let fallback = {
            let st = self.state.lock().unwrap();
            if st.playlist.is_empty() {
                None
            } else if let Some(cur) = &st.snapshot.current_song {
                let pos = st.playlist.iter().position(|s| s.id == cur.id).unwrap_or(0);
                let prev_idx = if pos == 0 { st.playlist.len() - 1 } else { pos - 1 };
                Some(st.playlist[prev_idx].clone())
            } else {
                st.playlist.last().cloned()
            }
        };
        if let Some(s) = fallback {
            return self.play_local_song(s, false, true, 0).map(Some);
        }
        Ok(None)
    }

    fn stop_and_release_locked(&self) {
        let (ack_tx, ack_rx) = mpsc::channel();
        let _ = self.tx.send(AudioCmd::StopAndRelease(ack_tx));
        let _ = ack_rx.recv_timeout(Duration::from_millis(800));
    }

    pub fn stop_and_release(&self) {
        self.stop_and_release_locked();
        if let Ok(mut st) = self.state.lock() {
            st.snapshot.playing = false;
            st.snapshot.current_song = None;
            st.snapshot.online_song = None;
            st.snapshot.is_preview = false;
            st.snapshot.position_ms = 0;
            st.snapshot.duration_ms = 0;
            st.snapshot.cover_path.clear();
            st.snapshot.lrc_entries.clear();
            st.snapshot.lyric_raw.clear();
            st.snapshot.lyric_line_index = -1;
            st.snapshot.lyric_text = "未在播放".to_string();
        }
    }

    pub fn prepare_delete_current(&self, deleting_ids: &[u64]) -> Option<SongRecord> {
        let cur_id = {
            let st = self.state.lock().ok()?;
            st.snapshot.current_song.as_ref().map(|s| s.id)
        };
        let Some(cid) = cur_id else {
            return None;
        };
        if !deleting_ids.contains(&cid) {
            return None;
        }
        let next = self.pick_next_song(Some(cid), true);
        let next_filtered = next.filter(|n| !deleting_ids.contains(&n.id));
        self.stop_and_release();
        next_filtered
    }

    pub fn shutdown(&self) {
        let _ = self.tx.send(AudioCmd::Shutdown);
    }
}

fn update_active_lyric_line(snap: &mut PlayerSnapshot) {
    if snap.lrc_entries.is_empty() {
        snap.lyric_line_index = -1;
        if let Some(song) = &snap.current_song {
            if snap.lyric_text.is_empty() || snap.lyric_text == "未在播放" {
                snap.lyric_text = format!("{} - {}", song.artist, song.title);
            }
        }
        return;
    }
    let pos = snap.position_ms;
    let mut active_idx: i32 = -1;
    for (i, ent) in snap.lrc_entries.iter().enumerate() {
        if ent.time_ms <= pos {
            active_idx = i as i32;
        } else {
            break;
        }
    }
    snap.lyric_line_index = active_idx;
    if active_idx >= 0 {
        if let Some(ent) = snap.lrc_entries.get(active_idx as usize) {
            snap.lyric_text = ent.text.clone();
        }
    } else if let Some(first) = snap.lrc_entries.first() {
        snap.lyric_text = first.text.clone();
    }
}

fn audio_thread_loop(rx: mpsc::Receiver<AudioCmd>, shared: Arc<Mutex<AudioSharedStatus>>) {
    let mut output: Option<(OutputStream, OutputStreamHandle)> = OutputStream::try_default().ok();
    let mut sink: Option<Sink> = None;
    let mut current_path: Option<PathBuf> = None;
    let mut current_volume: f32 = 0.7;
    let mut current_dur_ms: u64 = 0;

    loop {
        match rx.recv_timeout(Duration::from_millis(80)) {
            Ok(cmd) => match cmd {
                AudioCmd::PlayFile {
                    path,
                    start_ms,
                    auto_play,
                } => {
                    sink = None;
                    current_path = Some(path.clone());
                    if output.is_none() {
                        output = OutputStream::try_default().ok();
                    }
                    let Some((_, handle)) = &output else {
                        if let Ok(mut s) = shared.lock() {
                            s.playing = false;
                            s.ended = false;
                            s.error = Some("未检测到可用音频输出设备".to_string());
                        }
                        continue;
                    };

                    let opened = File::open(&path).ok().and_then(|f| Decoder::new(BufReader::new(f)).ok());
                    let Some(decoder) = opened else {
                        // 设备可能热插拔失效，重建一次再试
                        output = OutputStream::try_default().ok();
                        if let Ok(mut s) = shared.lock() {
                            s.playing = false;
                            s.ended = false;
                            s.error = Some("音频解码失败".to_string());
                        }
                        continue;
                    };

                    current_dur_ms = decoder
                        .total_duration()
                        .map(|d| d.as_millis() as u64)
                        .unwrap_or(0);

                    match Sink::try_new(handle) {
                        Ok(new_sink) => {
                            new_sink.set_volume(current_volume);
                            new_sink.append(decoder);
                            if start_ms > 0 {
                                let _ = new_sink.try_seek(Duration::from_millis(start_ms));
                            }
                            if !auto_play {
                                new_sink.pause();
                            }
                            sink = Some(new_sink);
                            if let Ok(mut s) = shared.lock() {
                                s.playing = auto_play;
                                s.ended = false;
                                s.position_ms = start_ms;
                                s.duration_ms = current_dur_ms;
                                s.error = None;
                            }
                        }
                        Err(_) => {
                            // 音频输出设备变化导致旧 Handle 失效，立即重建一次
                            output = OutputStream::try_default().ok();
                            if let (Some((_, new_handle)), Ok(f)) = (&output, File::open(&path)) {
                                if let (Ok(dec2), Ok(new_sink)) =
                                    (Decoder::new(BufReader::new(f)), Sink::try_new(new_handle))
                                {
                                    new_sink.set_volume(current_volume);
                                    new_sink.append(dec2);
                                    if start_ms > 0 {
                                        let _ = new_sink.try_seek(Duration::from_millis(start_ms));
                                    }
                                    if !auto_play {
                                        new_sink.pause();
                                    }
                                    sink = Some(new_sink);
                                }
                            }
                        }
                    }
                }
                AudioCmd::TogglePlayPause => {
                    if let Some(sk) = &sink {
                        if sk.is_paused() {
                            sk.play();
                        } else {
                            sk.pause();
                        }
                    }
                }
                AudioCmd::Pause => {
                    if let Some(sk) = &sink {
                        sk.pause();
                    }
                }
                AudioCmd::Resume => {
                    if let Some(sk) = &sink {
                        sk.play();
                    }
                }
                AudioCmd::Seek(ms) => {
                    if let Some(sk) = &sink {
                        let _ = sk.try_seek(Duration::from_millis(ms));
                    }
                }
                AudioCmd::SetVolume(vol) => {
                    current_volume = vol.clamp(0.0, 1.0);
                    if let Some(sk) = &sink {
                        sk.set_volume(current_volume);
                    }
                }
                AudioCmd::StopAndRelease(ack) => {
                    if let Some(sk) = sink.take() {
                        sk.stop();
                        drop(sk);
                    }
                    current_path = None;
                    if let Ok(mut s) = shared.lock() {
                        s.playing = false;
                        s.ended = false;
                        s.position_ms = 0;
                    }
                    let _ = ack.send(());
                }
                AudioCmd::Shutdown => {
                    if let Some(sk) = sink.take() {
                        sk.stop();
                        drop(sk);
                    }
                    break;
                }
            },
            Err(mpsc::RecvTimeoutError::Timeout) => {}
            Err(mpsc::RecvTimeoutError::Disconnected) => break,
        }

        if let Some(sk) = &sink {
            let empty = sk.empty();
            let paused = sk.is_paused();
            let pos = sk.get_pos().as_millis() as u64;
            if let Ok(mut s) = shared.lock() {
                s.playing = !paused && !empty;
                s.ended = empty && current_path.is_some();
                s.position_ms = pos;
                if current_dur_ms > 0 {
                    s.duration_ms = current_dur_ms;
                }
            }
        }
    }
}
