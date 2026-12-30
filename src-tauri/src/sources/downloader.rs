use futures_util::StreamExt;
use reqwest::header::{HeaderMap, HeaderName, HeaderValue};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use std::fs::{self, File};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use crate::id3_meta::{embed_metadata, get_mp3_info};
use crate::library::{
    build_existing_index, first_artist_part, is_song_in_index, load_playlist, normalize_key,
    playlist_lock, sanitize_filename, save_playlist, SongRecord,
};
use crate::paths;

use super::lyrics::{fetch_lrc, fetch_online_cover_bytes};
use super::{
    bilibili, find_ffmpeg, get_source_config, http_client, http_download_client, is_qq_vip_active,
    kuwo, netease, qq, AudioCandidate, OnlineSongItem,
};

const KUWO_VIP_MARKERS: &[&str] = &["588957081.mp3"];

fn map_to_header_map(headers: &HashMap<String, String>) -> HeaderMap {
    let mut hm = HeaderMap::new();
    for (k, v) in headers {
        if let (Ok(hn), Ok(hv)) = (
            HeaderName::from_bytes(k.as_bytes()),
            HeaderValue::from_str(v),
        ) {
            hm.insert(hn, hv);
        }
    }
    hm
}

pub async fn head_check_audio(
    url: &str,
    expected_duration: u64,
    headers: &HashMap<String, String>,
) -> (bool, String) {
    for marker in KUWO_VIP_MARKERS {
        if url.contains(marker) {
            return (false, "平台返回 VIP 提示语音".to_string());
        }
    }

    if let Ok(resp) = http_client()
        .head(url)
        .headers(map_to_header_map(headers))
        .timeout(Duration::from_secs(6))
        .send()
        .await
    {
        let ctype = resp
            .headers()
            .get(reqwest::header::CONTENT_TYPE)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("")
            .to_ascii_lowercase();
        if ctype.contains("text/html") || ctype.contains("application/json") {
            return (false, "音源为 VIP 跳转网页而非音频流".to_string());
        }
        if let Some(clen) = resp.content_length() {
            if expected_duration >= 60 && clen < 350 * 1024 {
                return (
                    false,
                    format!("文件过小({}KB)，疑为 VIP 试听/提示音", clen / 1024),
                );
            }
            if clen < 100 * 1024 {
                return (false, format!("文件过小({}KB)", clen / 1024));
            }
        }
    }
    (true, "ok".to_string())
}

fn title_matches(target_title: &str, cand_title: &str) -> bool {
    let nt = normalize_key(target_title);
    let nc = normalize_key(cand_title);
    !nt.is_empty() && !nc.is_empty() && (nt.contains(&nc) || nc.contains(&nt))
}

fn artist_matches(target_artist: &str, cand_artist: &str) -> bool {
    let na = normalize_key(target_artist);
    let nc = normalize_key(cand_artist);
    if na.is_empty() || nc.is_empty() {
        return true;
    }
    if na.contains(&nc) || nc.contains(&na) {
        return true;
    }
    let ft = first_artist_part(&na);
    let fc = first_artist_part(&nc);
    if ft.is_empty() || fc.is_empty() {
        return true;
    }
    nc.contains(&ft) || na.contains(&fc)
}

pub async fn get_audio_candidates_ex(song: &OnlineSongItem) -> Vec<AudioCandidate> {
    let source = if song.source.is_empty() {
        "kuwo"
    } else {
        song.source.as_str()
    };
    let title = song.title.as_str();
    let artist = song.artist.as_str();
    let cfg = get_source_config();
    let quality = cfg.quality.as_str();
    let qq_cookie = cfg.qq_cookie.as_str();
    let qq_vip = is_qq_vip_active();
    let has_ffmpeg = !find_ffmpeg("").is_empty();

    let mut candidates = Vec::new();
    let mut seen_urls = HashSet::new();
    let mut push_all = |items: Vec<AudioCandidate>| {
        for c in items {
            if !c.url.is_empty() && seen_urls.insert(c.url.clone()) {
                candidates.push(c);
            }
        }
    };

    let search_kw = if title.is_empty() {
        String::new()
    } else {
        format!("{title} {artist}").trim().to_string()
    };
    let mut qq_added = false;

    // 1. QQ 会员优先探测
    if matches!(source, "kuwo" | "163") && !title.is_empty() && qq_vip {
        if let Ok(items) = qq::search(&search_kw, 5).await {
            for s in items {
                if title_matches(title, &s.title) && artist_matches(artist, &s.artist) {
                    let mut cands = qq::resolve_candidates(&s, quality, qq_cookie, has_ffmpeg).await;
                    if !cands.is_empty() {
                        for c in &mut cands {
                            c.label.push_str("(会员优先)");
                        }
                        push_all(cands);
                        qq_added = true;
                        break;
                    }
                }
            }
        }
    }

    // 2. 主选音源
    let primary = match source {
        "qq" => qq::resolve_candidates(song, quality, qq_cookie, has_ffmpeg).await,
        "kuwo" => kuwo::resolve_candidates(song).await,
        "163" => netease::resolve_candidates(song),
        "bili" => bilibili::resolve_candidates(song, has_ffmpeg).await,
        _ => Vec::new(),
    };
    push_all(primary);

    // 3. 常规音乐源之间跨源兜底
    if matches!(source, "qq" | "kuwo" | "163") && !title.is_empty() {
        if source != "qq" && qq_vip && !qq_added {
            if let Ok(items) = qq::search(&search_kw, 3).await {
                for s in items {
                    if title_matches(title, &s.title) {
                        let mut cands = qq::resolve_candidates(&s, quality, qq_cookie, has_ffmpeg).await;
                        for c in &mut cands {
                            c.label.push_str("(兜底)");
                        }
                        push_all(cands);
                        break;
                    }
                }
            }
        }
        if source != "kuwo" {
            if let Ok(items) = kuwo::search(&search_kw, 3).await {
                for s in items {
                    if title_matches(title, &s.title) {
                        let mut cands = kuwo::resolve_candidates(&s).await;
                        for c in &mut cands {
                            c.label = "酷我备选线路".to_string();
                        }
                        push_all(cands);
                        break;
                    }
                }
            }
        }
        if source != "163" {
            if let Ok(items) = netease::search(&search_kw, 3).await {
                for s in items {
                    if title_matches(title, &s.title) {
                        let mut cands = netease::resolve_candidates(&s);
                        for c in &mut cands {
                            c.label = "网易云备选线路".to_string();
                        }
                        push_all(cands);
                        break;
                    }
                }
            }
        }
    }

    candidates
}

fn detect_audio_magic(path: &Path) -> &'static str {
    let Ok(mut f) = File::open(path) else {
        return "";
    };
    use std::io::Read;
    let mut head = [0u8; 16];
    let Ok(n) = f.read(&mut head) else {
        return "";
    };
    let h = &head[..n];
    if h.starts_with(b"fLaC") {
        "flac"
    } else if h.len() >= 8 && &h[4..8] == b"ftyp" {
        "m4a"
    } else if h.starts_with(b"OggS") {
        "ogg"
    } else if h.starts_with(b"RIFF") {
        "wav"
    } else {
        ""
    }
}

fn transcode_to_mp3(src_path: &Path, dst_mp3_path: &Path, ffmpeg_bin: &str) -> Result<(), String> {
    let mut cmd = Command::new(ffmpeg_bin);
    cmd.args([
        "-y",
        "-i",
        &src_path.to_string_lossy(),
        "-vn",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "320k",
        "-ar",
        "44100",
        "-ac",
        "2",
        "-f",
        "mp3",
        &dst_mp3_path.to_string_lossy(),
    ]);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x08000000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    let output = cmd.output().map_err(|e| format!("启动 FFmpeg 失败: {e}"))?;
    let sz = fs::metadata(dst_mp3_path).map(|m| m.len()).unwrap_or(0);
    if !output.status.success() || sz < 50 * 1024 {
        let stderr = String::from_utf8_lossy(&output.stderr);
        let tail = stderr
            .lines()
            .last()
            .map(|s| s.trim().to_string())
            .unwrap_or_else(|| format!("exit={}", output.status));
        return Err(format!("FFmpeg 转码失败: {tail}"));
    }
    Ok(())
}

async fn download_and_verify_mp3(
    url: &str,
    tmp_path: &Path,
    expected_duration: u64,
    headers: &HashMap<String, String>,
    ext: &str,
) -> (bool, f64, String) {
    let raw_path = if ext == "mp3" {
        tmp_path.to_path_buf()
    } else {
        PathBuf::from(format!("{}.raw.{ext}", tmp_path.to_string_lossy()))
    };

    let client = http_download_client();
    let dl_res = async {
        let resp = client
            .get(url)
            .headers(map_to_header_map(headers))
            .send()
            .await
            .map_err(|e| format!("网络下载异常: {e}"))?;
        let ctype = resp
            .headers()
            .get(reqwest::header::CONTENT_TYPE)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("")
            .to_ascii_lowercase();
        if ctype.contains("text/html") {
            return Err("返回网页内容而非音频文件".to_string());
        }
        let mut f = File::create(&raw_path).map_err(|e| format!("创建临时文件失败: {e}"))?;
        let mut stream = resp.bytes_stream();
        while let Some(chunk_res) = stream.next().await {
            let chunk = chunk_res.map_err(|e| format!("下载流中断: {e}"))?;
            f.write_all(&chunk).map_err(|e| format!("写入音频失败: {e}"))?;
        }
        f.flush().map_err(|e| format!("刷新磁盘失败: {e}"))?;
        Ok::<(), String>(())
    }
    .await;

    if let Err(err) = dl_res {
        let _ = fs::remove_file(&raw_path);
        let _ = fs::remove_file(tmp_path);
        return (false, 0.0, err);
    }

    let raw_sz = fs::metadata(&raw_path).map(|m| m.len()).unwrap_or(0);
    if raw_sz < 100 * 1024 {
        let _ = fs::remove_file(&raw_path);
        let _ = fs::remove_file(tmp_path);
        return (false, 0.0, "音频文件过小或下载不完整".to_string());
    }

    let magic_fmt = detect_audio_magic(&raw_path);
    let need_transcode = !magic_fmt.is_empty() || ext != "mp3";
    let mut transcoded = false;
    if need_transcode {
        let ffmpeg_bin = find_ffmpeg("");
        if ffmpeg_bin.is_empty() {
            let _ = fs::remove_file(&raw_path);
            let _ = fs::remove_file(tmp_path);
            return (
                false,
                0.0,
                format!(
                    "获取到 {} 高音质流，但未检测到 FFmpeg 无法转 MP3",
                    if magic_fmt.is_empty() { ext } else { magic_fmt }
                ),
            );
        }
        let src_clone = raw_path.clone();
        let dst_clone = tmp_path.to_path_buf();
        let trans_res = tokio::task::spawn_blocking(move || transcode_to_mp3(&src_clone, &dst_clone, &ffmpeg_bin))
            .await
            .unwrap_or_else(|e| Err(format!("转码任务异常: {e}")));
        if raw_path != tmp_path {
            let _ = fs::remove_file(&raw_path);
        }
        if let Err(err) = trans_res {
            let _ = fs::remove_file(tmp_path);
            return (false, 0.0, err);
        }
        transcoded = true;
    }

    let tmp_clone = tmp_path.to_path_buf();
    let (real_dur, bitrate) = tokio::task::spawn_blocking(move || get_mp3_info(&tmp_clone))
        .await
        .unwrap_or((0.0, 0));

    if real_dur <= 1.0 {
        let _ = fs::remove_file(tmp_path);
        return (false, 0.0, "非合法 MP3 音频流".to_string());
    }

    if expected_duration >= 60 && real_dur < (expected_duration as f64 * 0.55).max(35.0) {
        let _ = fs::remove_file(tmp_path);
        return (
            false,
            real_dur,
            format!(
                "实际时长仅 {}s（标称 {}s），判定为 VIP 试听/拦截片段",
                real_dur as u64, expected_duration
            ),
        );
    }

    let note = if transcoded {
        let tag = if magic_fmt.is_empty() { ext } else { magic_fmt };
        format!("{}→320k MP3", tag.to_uppercase())
    } else {
        format!("{}kbps", bitrate / 1000)
    };
    (
        true,
        real_dur,
        format!("验证通过 ({}s, {note})", real_dur as u64),
    )
}

fn truncate_chars(s: &str, max_chars: usize) -> String {
    s.chars().take(max_chars).collect()
}

pub async fn download_song<F>(
    song: &OnlineSongItem,
    library_dir: &Path,
    skip_duplicate: bool,
    mut progress_cb: F,
) -> Result<(String, SongRecord), String>
where
    F: FnMut(String),
{
    paths::ensure_writable_dir(library_dir)
        .map_err(|e| format!("曲库目录不可写（{}）: {e}", library_dir.display()))?;

    let covers_dir = library_dir.join("covers");
    let lyrics_dir = library_dir.join("lyrics");
    fs::create_dir_all(&covers_dir).map_err(|e| format!("创建封面目录失败: {e}"))?;
    fs::create_dir_all(&lyrics_dir).map_err(|e| format!("创建歌词目录失败: {e}"))?;

    let title = song.title.trim();
    let artist = song.artist.trim();
    let album = song.album.trim();
    let expected_duration = song.duration;

    let mut safe_artist = sanitize_filename(artist);
    if safe_artist.chars().count() > 40 {
        safe_artist = format!("{}等", truncate_chars(&safe_artist, 40));
    }
    let mut safe_title = sanitize_filename(title);
    if safe_title.chars().count() > 50 {
        safe_title = truncate_chars(&safe_title, 50);
    }
    let mp3_filename = format!("{safe_artist} - {safe_title}.mp3");
    let mp3_path = library_dir.join(&mp3_filename);

    if skip_duplicate {
        let _guard = playlist_lock().lock().unwrap();
        let existing = load_playlist(library_dir).songs;
        let (pair_keys, file_keys) = build_existing_index(&existing);
        if is_song_in_index(title, artist, &pair_keys, Some(&file_keys), Some(&mp3_filename)) {
            return Err("本地曲库已存在该歌曲，已自动跳过（避免重复）".to_string());
        }
    }

    progress_cb(format!("正在解析《{title}》可用高清音源..."));
    let candidates = get_audio_candidates_ex(song).await;
    if candidates.is_empty() {
        return Err("未能获取到有效的音频下载链接".to_string());
    }

    let tmp_mp3 = PathBuf::from(format!("{}.part", mp3_path.to_string_lossy()));
    let mut audio_ok = false;
    let mut real_duration = expected_duration as f64;
    let mut fail_reasons = Vec::new();

    for cand in candidates {
        let (likely_ok, head_reason) =
            head_check_audio(&cand.url, expected_duration, &cand.headers).await;
        if !likely_ok {
            fail_reasons.push(format!("{}: {}", cand.label, head_reason));
            progress_cb(format!("  ↳ 跳过 {}（{}），尝试备选源...", cand.label, head_reason));
            continue;
        }
        progress_cb(format!("  ↳ 正在通过 [{}] 下载并校验音频完整性...", cand.label));
        let (ok, dur, verify_msg) = download_and_verify_mp3(
            &cand.url,
            &tmp_mp3,
            expected_duration,
            &cand.headers,
            &cand.ext,
        )
        .await;
        if ok {
            audio_ok = true;
            real_duration = dur;
            progress_cb(format!("  ↳ [{}] {}", cand.label, verify_msg));
            break;
        } else {
            fail_reasons.push(format!("{}: {}", cand.label, verify_msg));
            progress_cb(format!("  ↳ [{}] 未通过校验（{}），切换下一线路...", cand.label, verify_msg));
        }
    }

    if !audio_ok {
        let _ = fs::remove_file(&tmp_mp3);
        let summary = if fail_reasons.is_empty() {
            "所有公开音源均不可用".to_string()
        } else {
            fail_reasons.into_iter().take(2).collect::<Vec<_>>().join("；")
        };
        return Err(format!("受平台 VIP 限制或音源失效，已自动拦截（{summary}）"));
    }

    progress_cb("正在下载高清专辑封面...".to_string());
    let mut cover_bytes = fetch_online_cover_bytes(song).await;
    if cover_bytes.as_ref().map(|b| b.len()).unwrap_or(0) <= 500 {
        let fallback_cov = covers_dir.join("1.jpg");
        if fallback_cov.is_file() {
            cover_bytes = fs::read(&fallback_cov).ok();
        }
    }

    let final_dur_hint = if real_duration > 0.0 {
        real_duration.round() as u64
    } else {
        expected_duration
    };
    let lrc_text = if !song.custom_lrc.trim().is_empty() {
        progress_cb("使用已替换的自定义 LRC 歌词...".to_string());
        song.custom_lrc.clone()
    } else {
        progress_cb("正在匹配时间戳 LRC 歌词...".to_string());
        fetch_lrc(title, artist, Some(song), final_dur_hint).await
    };

    if let Err(e) = fs::rename(&tmp_mp3, &mp3_path) {
        if fs::copy(&tmp_mp3, &mp3_path).is_err() {
            let _ = fs::remove_file(&tmp_mp3);
            return Err(format!("保存音频文件失败: {e}"));
        }
        let _ = fs::remove_file(&tmp_mp3);
    }

    progress_cb("正在向 MP3 内嵌 ID3v2.3 封面与歌词标签...".to_string());
    let mp3_clone = mp3_path.clone();
    let t_str = title.to_string();
    let a_str = artist.to_string();
    let al_str = album.to_string();
    let cov_clone = cover_bytes.clone();
    let lrc_clone = lrc_text.clone();
    let _ = tokio::task::spawn_blocking(move || {
        embed_metadata(
            &mp3_clone,
            &t_str,
            &a_str,
            &al_str,
            cov_clone.as_deref(),
            &lrc_clone,
        )
    })
    .await;

    let new_record = {
        let _guard = playlist_lock().lock().unwrap();
        let mut playlist = load_playlist(library_dir);
        let max_id = playlist.songs.iter().map(|s| s.id).max().unwrap_or(0);
        let new_id = max_id + 1;

        if let Some(cov) = &cover_bytes {
            if cov.len() > 500 {
                let _ = fs::write(covers_dir.join(format!("{new_id}.jpg")), cov);
            }
        }
        let _ = fs::write(lyrics_dir.join(format!("{new_id}.lrc")), lrc_text.as_bytes());

        let rec = SongRecord {
            id: new_id,
            title: title.to_string(),
            artist: artist.to_string(),
            album: album.to_string(),
            duration: final_dur_hint,
            file: mp3_filename.clone(),
            cover: format!("covers/{new_id}.jpg"),
            lyric: format!("lyrics/{new_id}.lrc"),
            ..Default::default()
        };
        playlist.songs.push(rec.clone());
        save_playlist(library_dir, playlist)?;
        rec
    };

    progress_cb(format!("《{title}》下载与 ID3 固化完成！"));
    Ok((mp3_filename, new_record))
}

async fn cache_preview_stream(
    url: &str,
    headers: &HashMap<String, String>,
    ext: &str,
    expected_duration: u64,
    cache_key: &str,
    force_refresh: bool,
) -> Result<PathBuf, String> {
    let cache_dir = paths::get_preview_cache_dir("");
    let _ = fs::create_dir_all(&cache_dir);

    // 清理超过 40 个的历史试听缓存
    if let Ok(entries) = fs::read_dir(&cache_dir) {
        let mut files: Vec<(SystemTime, PathBuf)> = entries
            .flatten()
            .filter_map(|ent| {
                let p = ent.path();
                if p.is_file() && !p.to_string_lossy().ends_with(".part") {
                    let mt = fs::metadata(&p).and_then(|m| m.modified()).unwrap_or(UNIX_EPOCH);
                    Some((mt, p))
                } else {
                    None
                }
            })
            .collect();
        files.sort_by(|a, b| b.0.cmp(&a.0));
        for (_, old_p) in files.into_iter().skip(40) {
            let _ = fs::remove_file(old_p);
        }
    }

    let min_bytes = if expected_duration >= 60 { 250 * 1024 } else { 80 * 1024 };
    let safe_ext: String = ext
        .chars()
        .filter(|c| c.is_ascii_alphanumeric())
        .collect();
    let safe_ext = if safe_ext.is_empty() {
        "mp3".to_string()
    } else {
        safe_ext
    };

    let cache_path = if !cache_key.is_empty() {
        let mut h = Sha256::new();
        h.update(cache_key.as_bytes());
        let dig = hex::encode(h.finalize());
        cache_dir.join(format!("preview_{}.{safe_ext}", &dig[..16]))
    } else {
        cache_dir.join(format!(
            "preview_{}.{safe_ext}",
            &uuid::Uuid::new_v4().simple().to_string()[..12]
        ))
    };

    if !cache_key.is_empty() && !force_refresh && cache_path.is_file() {
        if let Ok(meta) = fs::metadata(&cache_path) {
            let age = SystemTime::now()
                .duration_since(meta.modified().unwrap_or(UNIX_EPOCH))
                .unwrap_or_default();
            if age.as_secs() < 24 * 3600 && meta.len() >= min_bytes {
                return Ok(cache_path);
            }
        }
    }

    let client = http_download_client();
    let mut last_err = "试听缓存失败".to_string();
    for attempt in 0..2 {
        let part_path = PathBuf::from(format!(
            "{}.{}.part",
            cache_path.to_string_lossy(),
            &uuid::Uuid::new_v4().simple().to_string()[..6]
        ));
        let res = async {
            let resp = client
                .get(url)
                .headers(map_to_header_map(headers))
                .timeout(Duration::from_secs(20))
                .send()
                .await
                .map_err(|e| format!("试听缓存失败: {e}"))?;
            let ctype = resp
                .headers()
                .get(reqwest::header::CONTENT_TYPE)
                .and_then(|v| v.to_str().ok())
                .unwrap_or("")
                .to_ascii_lowercase();
            if ctype.contains("text/html") || ctype.contains("application/json") {
                return Err("音源返回异常页面".to_string());
            }
            let expected_len = resp.content_length().unwrap_or(0);
            let mut written = 0u64;
            let mut f = File::create(&part_path).map_err(|e| format!("创建试听缓存失败: {e}"))?;
            let mut stream = resp.bytes_stream();
            while let Some(chunk_res) = stream.next().await {
                let chunk = chunk_res.map_err(|e| format!("试听流读取失败: {e}"))?;
                f.write_all(&chunk).map_err(|e| format!("试听流落盘失败: {e}"))?;
                written += chunk.len() as u64;
            }
            f.flush().map_err(|e| format!("{e}"))?;
            if expected_len > 0 && written < (expected_len as f64 * 0.95) as u64 {
                return Err(format!("音频流下载不完整({written}/{expected_len}B)"));
            }
            if written < min_bytes {
                return Err("试听缓存体积过小".to_string());
            }
            Ok(())
        }
        .await;

        match res {
            Ok(()) => {
                if fs::rename(&part_path, &cache_path).is_err() {
                    let _ = fs::copy(&part_path, &cache_path);
                    let _ = fs::remove_file(&part_path);
                }
                return Ok(cache_path);
            }
            Err(err) => {
                let _ = fs::remove_file(&part_path);
                last_err = err;
                if attempt == 0 {
                    tokio::time::sleep(Duration::from_millis(250)).await;
                }
            }
        }
    }
    Err(last_err)
}

pub async fn resolve_preview_url(
    song: &OnlineSongItem,
    cache_local: bool,
    force_refresh: bool,
) -> Result<(String, String), String> {
    let min_bytes = if song.duration >= 60 { 250 * 1024 } else { 80 * 1024 };
    if cache_local && !force_refresh && !song.local_cache_path.trim().is_empty() {
        let lp = Path::new(song.local_cache_path.trim());
        if lp.is_file() {
            if let Ok(meta) = fs::metadata(lp) {
                if meta.len() >= min_bytes {
                    let label = if song.preview_source.is_empty() {
                        "本地缓存".to_string()
                    } else {
                        song.preview_source.clone()
                    };
                    return Ok((lp.to_string_lossy().to_string(), label));
                }
            }
        }
    }

    let candidates = get_audio_candidates_ex(song).await;
    if candidates.is_empty() {
        return Err("未能获取到可用试听音源".to_string());
    }

    let mut reasons = Vec::new();
    for cand in candidates {
        let (ok, reason) = head_check_audio(&cand.url, song.duration, &cand.headers).await;
        if !ok {
            reasons.push(format!("{}: {reason}", cand.label));
            continue;
        }
        if !cache_local {
            return Ok((cand.url, cand.label));
        }
        let cache_key = format!("{}:{}:{}:{}", song.source, song.id, cand.source, cand.label);
        match cache_preview_stream(
            &cand.url,
            &cand.headers,
            &cand.ext,
            song.duration,
            &cache_key,
            force_refresh,
        )
        .await
        {
            Ok(path) => return Ok((path.to_string_lossy().to_string(), cand.label)),
            Err(err) => reasons.push(format!("{}: {err}", cand.label)),
        }
    }
    if reasons.is_empty() {
        Err("该歌曲受 VIP 限制暂不支持试听".to_string())
    } else {
        Err(reasons.into_iter().take(2).collect::<Vec<_>>().join("；"))
    }
}
