use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use crate::config::atomic_write_json;
use crate::id3_meta::embed_metadata;

pub static PLAYLIST_LOCK: OnceLock<Mutex<()>> = OnceLock::new();

pub fn playlist_lock() -> &'static Mutex<()> {
    PLAYLIST_LOCK.get_or_init(|| Mutex::new(()))
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct SongRecord {
    pub id: u64,
    pub title: String,
    pub artist: String,
    pub album: String,
    pub duration: u64,
    pub file: String,
    pub cover: String,
    pub lyric: String,
    pub favorite: bool,
    pub favorited_at: Option<u64>,
    #[serde(flatten)]
    pub extra: HashMap<String, Value>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct PlaylistData {
    pub version: String,
    pub total: usize,
    pub songs: Vec<SongRecord>,
    #[serde(flatten)]
    pub extra: HashMap<String, Value>,
}

impl Default for PlaylistData {
    fn default() -> Self {
        Self {
            version: "2.0".to_string(),
            total: 0,
            songs: Vec::new(),
            extra: HashMap::new(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DeletedRecord {
    pub id: u64,
    pub title: String,
    pub artist: String,
    pub file: String,
    pub cover_name: String,
    pub lyric_name: String,
    pub remove_file: bool,
    pub remove_cover: bool,
    pub remove_lyric: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RestorableItem {
    pub orig_index: usize,
    pub song: SongRecord,
    pub moved_mp3: bool,
    pub moved_cov: bool,
    pub moved_lrc: bool,
    pub cover_name: String,
    pub lyric_name: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SoftDeleteBatch {
    pub batch_id: String,
    pub trash_dir: String,
    pub created_at: u64,
    pub items: Vec<RestorableItem>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OrphanScanInfo {
    pub total_songs: usize,
    pub valid_cover_count: usize,
    pub valid_lyric_count: usize,
    pub orphan_covers: Vec<String>,
    pub orphan_lyrics: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LyricEntry {
    pub time_ms: u64,
    pub text: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LibrarySnapshot {
    pub songs: Vec<SongRecord>,
    pub dup_song_ids: Vec<u64>,
    pub dup_group_count: usize,
    pub total_bytes: u64,
    pub orphan_info: OrphanScanInfo,
}

pub fn sanitize_filename(name: &str) -> String {
    let mut out = String::with_capacity(name.len());
    for ch in name.chars() {
        if matches!(ch, '\\' | '/' | '*' | '?' | ':' | '"' | '<' | '>' | '|') {
            out.push('_');
        } else {
            out.push(ch);
        }
    }
    let trimmed = out.trim().to_string();
    if trimmed.is_empty() {
        "unknown".to_string()
    } else {
        trimmed
    }
}

pub fn normalize_key(text: &str) -> String {
    let decoded = html_escape::decode_html_entities(text).to_string();
    let trimmed = decoded.trim().to_lowercase();
    let mut out = String::with_capacity(trimmed.len());
    let mut prev_ws = false;
    for ch in trimmed.chars() {
        if ch.is_whitespace() {
            if !prev_ws {
                out.push(' ');
                prev_ws = true;
            }
        } else {
            out.push(ch);
            prev_ws = false;
        }
    }
    out
}

pub fn first_artist_part(artist_norm: &str) -> String {
    artist_norm
        .split(['/', '&', '_', '、', ',', '，'])
        .next()
        .unwrap_or("")
        .trim()
        .to_string()
}

pub fn load_playlist(library_dir: &Path) -> PlaylistData {
    let pf = library_dir.join("playlist.json");
    if pf.is_file() {
        if let Ok(text) = fs::read_to_string(&pf) {
            if let Ok(data) = serde_json::from_str::<PlaylistData>(&text) {
                return data;
            }
        }
    }
    PlaylistData::default()
}

pub fn save_playlist(library_dir: &Path, mut data: PlaylistData) -> Result<(), String> {
    data.total = data.songs.len();
    atomic_write_json(&library_dir.join("playlist.json"), &data)
}

pub fn build_existing_index(songs: &[SongRecord]) -> (HashSet<(String, String)>, HashSet<String>) {
    let mut pair_keys = HashSet::new();
    let mut file_keys = HashSet::new();
    for s in songs {
        let t = normalize_key(&s.title);
        let a = normalize_key(&s.artist);
        if !t.is_empty() {
            pair_keys.insert((t.clone(), a.clone()));
            let fa = first_artist_part(&a);
            if !fa.is_empty() {
                pair_keys.insert((t, fa));
            }
        }
        if !s.file.is_empty() {
            file_keys.insert(s.file.to_lowercase());
        }
    }
    (pair_keys, file_keys)
}

pub fn is_song_in_index(
    title: &str,
    artist: &str,
    pair_keys: &HashSet<(String, String)>,
    file_keys: Option<&HashSet<String>>,
    mp3_filename: Option<&str>,
) -> bool {
    let t = normalize_key(title);
    let a = normalize_key(artist);
    if pair_keys.contains(&(t.clone(), a.clone())) {
        return true;
    }
    let fa = first_artist_part(&a);
    if !fa.is_empty() && pair_keys.contains(&(t, fa)) {
        return true;
    }
    if let (Some(fkeys), Some(fname)) = (file_keys, mp3_filename) {
        if fkeys.contains(&fname.to_lowercase()) {
            return true;
        }
    }
    false
}

pub fn find_duplicate_song_ids(songs: &[SongRecord]) -> (HashSet<u64>, usize) {
    let mut groups: HashMap<(String, String), Vec<u64>> = HashMap::new();
    for s in songs {
        let t = normalize_key(&s.title);
        if t.is_empty() {
            continue;
        }
        let a = normalize_key(&s.artist);
        groups.entry((t, a)).or_default().push(s.id);
    }
    let mut dup_ids = HashSet::new();
    let mut dup_groups = 0usize;
    for ids in groups.values() {
        if ids.len() >= 2 {
            dup_groups += 1;
            for id in ids {
                dup_ids.insert(*id);
            }
        }
    }
    (dup_ids, dup_groups)
}

pub fn scan_orphan_files(library_dir: &Path) -> OrphanScanInfo {
    let playlist = load_playlist(library_dir);
    let covers_dir = library_dir.join("covers");
    let lyrics_dir = library_dir.join("lyrics");

    let mut ref_covers = HashSet::new();
    let mut ref_lyrics = HashSet::new();
    for s in &playlist.songs {
        let cov_name = Path::new(if s.cover.is_empty() { "" } else { &s.cover })
            .file_name()
            .map(|n| n.to_string_lossy().to_string())
            .unwrap_or_else(|| format!("{}.jpg", s.id));
        let lrc_name = Path::new(if s.lyric.is_empty() { "" } else { &s.lyric })
            .file_name()
            .map(|n| n.to_string_lossy().to_string())
            .unwrap_or_else(|| format!("{}.lrc", s.id));
        ref_covers.insert(cov_name);
        ref_lyrics.insert(lrc_name);
    }

    let list_files = |dir: &Path| -> HashSet<String> {
        let mut set = HashSet::new();
        if let Ok(entries) = fs::read_dir(dir) {
            for ent in entries.flatten() {
                if ent.path().is_file() {
                    if let Some(name) = ent.file_name().to_str() {
                        set.insert(name.to_string());
                    }
                }
            }
        }
        set
    };

    let disk_covers = list_files(&covers_dir);
    let disk_lyrics = list_files(&lyrics_dir);

    let mut orphan_covers: Vec<String> = disk_covers.difference(&ref_covers).cloned().collect();
    orphan_covers.sort();
    let mut orphan_lyrics: Vec<String> = disk_lyrics.difference(&ref_lyrics).cloned().collect();
    orphan_lyrics.sort();

    let valid_cover_count = ref_covers.iter().filter(|c| disk_covers.contains(*c)).count();
    let valid_lyric_count = ref_lyrics.iter().filter(|l| disk_lyrics.contains(*l)).count();

    OrphanScanInfo {
        total_songs: playlist.songs.len(),
        valid_cover_count,
        valid_lyric_count,
        orphan_covers,
        orphan_lyrics,
    }
}

pub fn cleanup_orphan_files(library_dir: &Path) -> (usize, usize) {
    let info = scan_orphan_files(library_dir);
    let covers_dir = library_dir.join("covers");
    let lyrics_dir = library_dir.join("lyrics");
    let mut removed_c = 0;
    for c in info.orphan_covers {
        if fs::remove_file(covers_dir.join(c)).is_ok() {
            removed_c += 1;
        }
    }
    let mut removed_l = 0;
    for l in info.orphan_lyrics {
        if fs::remove_file(lyrics_dir.join(l)).is_ok() {
            removed_l += 1;
        }
    }
    (removed_c, removed_l)
}

pub fn load_library_snapshot(library_dir: &Path) -> LibrarySnapshot {
    let playlist = load_playlist(library_dir);
    let (dup_set, dup_groups) = find_duplicate_song_ids(&playlist.songs);
    let mut dup_song_ids: Vec<u64> = dup_set.into_iter().collect();
    dup_song_ids.sort_unstable();

    let mut total_bytes = 0u64;
    for s in &playlist.songs {
        if !s.file.is_empty() {
            if let Ok(meta) = fs::metadata(library_dir.join(&s.file)) {
                total_bytes = total_bytes.saturating_add(meta.len());
            }
        }
    }
    let orphan_info = scan_orphan_files(library_dir);
    LibrarySnapshot {
        songs: playlist.songs,
        dup_song_ids,
        dup_group_count: dup_groups,
        total_bytes,
        orphan_info,
    }
}

fn move_file_with_retry(src: &Path, dst: &Path, retries: usize, delay_ms: u64) -> Result<(), String> {
    if !src.exists() {
        return Ok(());
    }
    if let Some(parent) = dst.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("{e}"))?;
    }
    let mut last_err = String::new();
    for attempt in 0..retries {
        match fs::rename(src, dst) {
            Ok(()) => return Ok(()),
            Err(e) => {
                // 跨分区降级为 copy + remove
                if fs::copy(src, dst).is_ok() && fs::remove_file(src).is_ok() {
                    return Ok(());
                }
                let _ = fs::remove_file(dst);
                last_err = format!("{e}");
                if attempt + 1 < retries {
                    std::thread::sleep(Duration::from_millis(delay_ms));
                }
            }
        }
    }
    Err(last_err)
}

pub fn soft_delete_songs(
    library_dir: &Path,
    song_ids: &[u64],
) -> (Option<SoftDeleteBatch>, Vec<DeletedRecord>, Vec<String>) {
    let target_ids: HashSet<u64> = song_ids.iter().copied().collect();
    if target_ids.is_empty() {
        return (None, Vec::new(), Vec::new());
    }

    let now_ts = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs();
    let batch_id = format!("{}_{}", now_ts, &uuid::Uuid::new_v4().simple().to_string()[..6]);
    let trash_dir = library_dir.join(".trash").join(&batch_id);

    let _guard = playlist_lock().lock().unwrap();
    let mut playlist = load_playlist(library_dir);

    let mut to_delete: Vec<(usize, SongRecord)> = Vec::new();
    let mut remaining: Vec<SongRecord> = Vec::new();
    for (idx, s) in playlist.songs.iter().enumerate() {
        if target_ids.contains(&s.id) {
            to_delete.push((idx, s.clone()));
        } else {
            remaining.push(s.clone());
        }
    }
    if to_delete.is_empty() {
        return (None, Vec::new(), Vec::new());
    }

    let keep_files: HashSet<String> = remaining.iter().map(|s| s.file.to_lowercase()).collect();
    let keep_covers: HashSet<String> = remaining
        .iter()
        .filter_map(|s| {
            Path::new(&s.cover)
                .file_name()
                .map(|n| n.to_string_lossy().to_lowercase())
        })
        .collect();
    let keep_lyrics: HashSet<String> = remaining
        .iter()
        .filter_map(|s| {
            Path::new(&s.lyric)
                .file_name()
                .map(|n| n.to_string_lossy().to_lowercase())
        })
        .collect();

    let mut errors = Vec::new();
    let mut deleted_records = Vec::new();
    let mut restorable_items = Vec::new();

    for (orig_index, s) in to_delete {
        let remove_file = !s.file.is_empty() && !keep_files.contains(&s.file.to_lowercase());
        let mut moved_mp3 = false;
        if remove_file {
            let mp3_src = library_dir.join(&s.file);
            let mp3_dst = trash_dir.join(&s.file);
            if mp3_src.exists() {
                match move_file_with_retry(&mp3_src, &mp3_dst, 4, 120) {
                    Ok(()) => moved_mp3 = true,
                    Err(e) => {
                        errors.push(format!("音频正被占用，跳过删除({}): {e}", s.file));
                        remaining.push(s);
                        continue;
                    }
                }
            }
        }

        let cov_name = Path::new(if s.cover.is_empty() { "" } else { &s.cover })
            .file_name()
            .map(|n| n.to_string_lossy().to_string())
            .unwrap_or_else(|| format!("{}.jpg", s.id));
        let remove_cover = !cov_name.is_empty() && !keep_covers.contains(&cov_name.to_lowercase());
        let mut moved_cov = false;
        if remove_cover {
            let cov_src = library_dir.join("covers").join(&cov_name);
            let cov_dst = trash_dir.join("covers").join(&cov_name);
            if cov_src.exists() {
                match move_file_with_retry(&cov_src, &cov_dst, 2, 50) {
                    Ok(()) => moved_cov = true,
                    Err(e) => errors.push(format!("移出封面失败({cov_name}): {e}")),
                }
            }
        }

        let lrc_name = Path::new(if s.lyric.is_empty() { "" } else { &s.lyric })
            .file_name()
            .map(|n| n.to_string_lossy().to_string())
            .unwrap_or_else(|| format!("{}.lrc", s.id));
        let remove_lyric = !lrc_name.is_empty() && !keep_lyrics.contains(&lrc_name.to_lowercase());
        let mut moved_lrc = false;
        if remove_lyric {
            let lrc_src = library_dir.join("lyrics").join(&lrc_name);
            let lrc_dst = trash_dir.join("lyrics").join(&lrc_name);
            if lrc_src.exists() {
                match move_file_with_retry(&lrc_src, &lrc_dst, 2, 50) {
                    Ok(()) => moved_lrc = true,
                    Err(e) => errors.push(format!("移出歌词失败({lrc_name}): {e}")),
                }
            }
        }

        deleted_records.push(DeletedRecord {
            id: s.id,
            title: s.title.clone(),
            artist: s.artist.clone(),
            file: s.file.clone(),
            cover_name: cov_name.clone(),
            lyric_name: lrc_name.clone(),
            remove_file,
            remove_cover,
            remove_lyric,
        });
        restorable_items.push(RestorableItem {
            orig_index,
            song: s,
            moved_mp3,
            moved_cov,
            moved_lrc,
            cover_name: cov_name,
            lyric_name: lrc_name,
        });
    }

    if deleted_records.is_empty() {
        return (None, Vec::new(), errors);
    }

    playlist.songs = remaining;
    if let Err(e) = save_playlist(library_dir, playlist) {
        errors.push(format!("更新 playlist.json 失败: {e}"));
    }

    let batch = SoftDeleteBatch {
        batch_id,
        trash_dir: trash_dir.to_string_lossy().to_string(),
        created_at: now_ts,
        items: restorable_items,
    };
    let _ = fs::create_dir_all(&trash_dir);
    let _ = atomic_write_json(&trash_dir.join("batch_meta.json"), &batch);

    (Some(batch), deleted_records, errors)
}

pub fn restore_soft_deleted_batch(
    library_dir: &Path,
    batch: &SoftDeleteBatch,
) -> (usize, Option<SongRecord>) {
    if batch.items.is_empty() {
        return (0, None);
    }
    let trash_dir = PathBuf::from(&batch.trash_dir);
    let mut items = batch.items.clone();
    items.sort_by_key(|x| x.orig_index);

    let mut restored_songs = Vec::new();
    {
        let _guard = playlist_lock().lock().unwrap();
        let mut playlist = load_playlist(library_dir);
        let mut existing_ids: HashSet<u64> = playlist.songs.iter().map(|s| s.id).collect();

        for entry in items {
            if entry.moved_mp3 && !entry.song.file.is_empty() {
                let src = trash_dir.join(&entry.song.file);
                let dst = library_dir.join(&entry.song.file);
                if src.exists() {
                    let _ = move_file_with_retry(&src, &dst, 3, 100);
                }
            }
            if entry.moved_cov && !entry.cover_name.is_empty() {
                let src = trash_dir.join("covers").join(&entry.cover_name);
                let dst = library_dir.join("covers").join(&entry.cover_name);
                if src.exists() {
                    let _ = move_file_with_retry(&src, &dst, 2, 50);
                }
            }
            if entry.moved_lrc && !entry.lyric_name.is_empty() {
                let src = trash_dir.join("lyrics").join(&entry.lyric_name);
                let dst = library_dir.join("lyrics").join(&entry.lyric_name);
                if src.exists() {
                    let _ = move_file_with_retry(&src, &dst, 2, 50);
                }
            }
            if !existing_ids.contains(&entry.song.id) {
                let idx = entry.orig_index.min(playlist.songs.len());
                playlist.songs.insert(idx, entry.song.clone());
                existing_ids.insert(entry.song.id);
                restored_songs.push(entry.song);
            }
        }
        if !restored_songs.is_empty() {
            let _ = save_playlist(library_dir, playlist);
        }
    }

    if trash_dir.exists() {
        let _ = fs::remove_dir_all(&trash_dir);
    }

    let first = restored_songs.first().cloned();
    (restored_songs.len(), first)
}

pub fn cleanup_old_trash(library_dir: &Path, max_age_days: u64) -> usize {
    let trash_root = library_dir.join(".trash");
    if !trash_root.is_dir() {
        return 0;
    }
    let cutoff = SystemTime::now()
        .checked_sub(Duration::from_secs(max_age_days.saturating_mul(86400)))
        .unwrap_or(UNIX_EPOCH);
    let mut removed = 0usize;
    if let Ok(entries) = fs::read_dir(&trash_root) {
        for ent in entries.flatten() {
            let p = ent.path();
            if p.is_dir() {
                if let Ok(meta) = fs::metadata(&p) {
                    if let Ok(modified) = meta.modified() {
                        if modified < cutoff && fs::remove_dir_all(&p).is_ok() {
                            removed += 1;
                        }
                    }
                }
            }
        }
    }
    removed
}

pub fn set_songs_favorite(
    library_dir: &Path,
    song_ids: &[u64],
    is_favorite: bool,
) -> (Vec<SongRecord>, usize) {
    let target_ids: HashSet<u64> = song_ids.iter().copied().collect();
    if target_ids.is_empty() {
        return (Vec::new(), 0);
    }
    let now_ts = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs();

    let _guard = playlist_lock().lock().unwrap();
    let mut playlist = load_playlist(library_dir);
    let mut dirty = false;
    let mut changed = Vec::new();
    let mut total_fav = 0usize;

    for s in &mut playlist.songs {
        if target_ids.contains(&s.id) {
            if is_favorite {
                if !s.favorite || s.favorited_at.is_none() {
                    s.favorite = true;
                    if s.favorited_at.is_none() {
                        s.favorited_at = Some(now_ts);
                    }
                    dirty = true;
                    changed.push(s.clone());
                }
            } else if s.favorite || s.favorited_at.is_some() {
                s.favorite = false;
                s.favorited_at = None;
                dirty = true;
                changed.push(s.clone());
            }
        }
        if s.favorite {
            total_fav += 1;
        }
    }

    if dirty {
        let _ = save_playlist(library_dir, playlist);
    }
    (changed, total_fav)
}

static LRC_LINE_RE: std::sync::OnceLock<Regex> = std::sync::OnceLock::new();

fn lrc_regex() -> &'static Regex {
    LRC_LINE_RE.get_or_init(|| Regex::new(r"\[(\d+):(\d{1,2})(?:\.(\d{1,3}))?\]").unwrap())
}

pub fn parse_lrc_text(raw: &str) -> Vec<LyricEntry> {
    let re = lrc_regex();
    let mut entries = Vec::new();
    for line in raw.lines() {
        let mut times = Vec::new();
        for caps in re.captures_iter(line) {
            let mins: u64 = caps[1].parse().unwrap_or(0);
            let secs: u64 = caps[2].parse().unwrap_or(0);
            let frac = caps.get(3).map(|m| m.as_str()).unwrap_or("0");
            let ms = match frac.len() {
                1 => frac.parse::<u64>().unwrap_or(0) * 100,
                2 => frac.parse::<u64>().unwrap_or(0) * 10,
                _ => frac.get(..3).unwrap_or(frac).parse::<u64>().unwrap_or(0),
            };
            times.push((mins * 60 + secs) * 1000 + ms);
        }
        if times.is_empty() {
            continue;
        }
        let text = re.replace_all(line, "").trim().to_string();
        if text.is_empty() {
            continue;
        }
        for t in times {
            entries.push(LyricEntry {
                time_ms: t,
                text: text.clone(),
            });
        }
    }
    entries.sort_by_key(|e| e.time_ms);
    entries
}

pub fn parse_lrc_file(path: &Path) -> Vec<LyricEntry> {
    if !path.is_file() {
        return Vec::new();
    }
    let Ok(raw) = fs::read_to_string(path) else {
        return Vec::new();
    };
    parse_lrc_text(&raw)
}

pub fn shift_lrc_timestamps(lrc_text: &str, offset_ms: i64) -> String {
    if lrc_text.is_empty() || offset_ms == 0 {
        return lrc_text.to_string();
    }
    let re = lrc_regex();
    re.replace_all(lrc_text, |caps: &regex::Captures| {
        let mins: i64 = caps[1].parse().unwrap_or(0);
        let secs: i64 = caps[2].parse().unwrap_or(0);
        let frac = caps.get(3).map(|m| m.as_str()).unwrap_or("0");
        let ms: i64 = match frac.len() {
            1 => frac.parse::<i64>().unwrap_or(0) * 100,
            2 => frac.parse::<i64>().unwrap_or(0) * 10,
            _ => frac.get(..3).unwrap_or(frac).parse::<i64>().unwrap_or(0),
        };
        let total_ms = ((mins * 60 + secs) * 1000 + ms + offset_ms).max(0);
        let new_mins = total_ms / 60000;
        let rem = total_ms % 60000;
        let new_secs = rem / 1000;
        let centi = (rem % 1000) / 10;
        format!("[{new_mins:02}:{new_secs:02}.{centi:02}]")
    })
    .to_string()
}

pub fn save_local_song_lyric(
    library_dir: &Path,
    song: &SongRecord,
    lrc_text: &str,
    embed_mp3: bool,
) -> (bool, bool, String) {
    let lrc_rel = if song.lyric.trim().is_empty() {
        format!("lyrics/{}.lrc", song.id)
    } else {
        song.lyric.clone()
    };
    let lrc_path = library_dir.join(lrc_rel.replace('/', std::path::MAIN_SEPARATOR_STR));
    if let Some(parent) = lrc_path.parent() {
        if let Err(e) = fs::create_dir_all(parent) {
            return (false, false, format!("创建歌词目录失败: {e}"));
        }
    }
    let tmp_path = lrc_path.with_extension(format!("{}.tmp", &uuid::Uuid::new_v4().simple().to_string()[..6]));
    if let Err(e) = fs::write(&tmp_path, lrc_text.as_bytes()) {
        return (false, false, format!("写入 LRC 临时文件失败: {e}"));
    }
    if let Err(e) = fs::rename(&tmp_path, &lrc_path) {
        if fs::copy(&tmp_path, &lrc_path).is_err() {
            let _ = fs::remove_file(&tmp_path);
            return (false, false, format!("替换 LRC 文件失败: {e}"));
        }
        let _ = fs::remove_file(&tmp_path);
    }

    if !embed_mp3 {
        return (true, false, String::new());
    }
    if song.file.trim().is_empty() {
        return (true, false, "未找到对应 MP3 文件，已仅更新 .lrc 文件".to_string());
    }
    let mp3_path = library_dir.join(song.file.replace('/', std::path::MAIN_SEPARATOR_STR));
    if !mp3_path.is_file() {
        return (true, false, "未找到对应 MP3 文件，已仅更新 .lrc 文件".to_string());
    }

    let ok = embed_metadata(&mp3_path, &song.title, &song.artist, &song.album, None, lrc_text);
    if ok {
        (true, true, String::new())
    } else {
        (true, false, "MP3 文件当前可能正在播放或不支持写入 ID3 标签".to_string())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::env;

    #[test]
    fn test_lrc_parse_and_shift() {
        let raw = "[ti:Test]\n[00:10.50]第一句\n[00:20.00][01:05.25]副歌";
        let entries = parse_lrc_text(raw);
        assert_eq!(entries.len(), 3);
        assert_eq!(entries[0].time_ms, 10500);
        assert_eq!(entries[1].time_ms, 20000);
        assert_eq!(entries[2].time_ms, 65250);

        let shifted = shift_lrc_timestamps("[00:01.00]A\n[00:10.50]B", -2000);
        assert!(shifted.contains("[00:00.00]A"));
        assert!(shifted.contains("[00:08.50]B"));
    }

    #[test]
    fn test_duplicates_and_orphan_scan() {
        let tmp = env::temp_dir().join(format!("cmm_lib_test_{}", uuid::Uuid::new_v4().simple()));
        fs::create_dir_all(tmp.join("covers")).unwrap();
        fs::create_dir_all(tmp.join("lyrics")).unwrap();

        let songs = vec![
            SongRecord {
                id: 1,
                title: "稻香".to_string(),
                artist: "周杰伦".to_string(),
                file: "a.mp3".to_string(),
                cover: "covers/1.jpg".to_string(),
                lyric: "lyrics/1.lrc".to_string(),
                ..Default::default()
            },
            SongRecord {
                id: 2,
                title: " 稻香 ".to_string(),
                artist: "周杰伦".to_string(),
                file: "b.mp3".to_string(),
                cover: "covers/2.jpg".to_string(),
                lyric: "lyrics/2.lrc".to_string(),
                ..Default::default()
            },
        ];
        save_playlist(
            &tmp,
            PlaylistData {
                songs: songs.clone(),
                ..Default::default()
            },
        )
        .unwrap();
        fs::write(tmp.join("covers/1.jpg"), b"img").unwrap();
        fs::write(tmp.join("covers/999.jpg"), b"orphan").unwrap();
        fs::write(tmp.join("lyrics/1.lrc"), b"lrc").unwrap();
        fs::write(tmp.join("lyrics/888.lrc"), b"orphan").unwrap();

        let (dups, groups) = find_duplicate_song_ids(&songs);
        assert_eq!(groups, 1);
        assert_eq!(dups.len(), 2);

        let scan = scan_orphan_files(&tmp);
        assert_eq!(scan.orphan_covers, vec!["999.jpg".to_string()]);
        assert_eq!(scan.orphan_lyrics, vec!["888.lrc".to_string()]);

        let (rc, rl) = cleanup_orphan_files(&tmp);
        assert_eq!((rc, rl), (1, 1));
        let _ = fs::remove_dir_all(&tmp);
    }
}
