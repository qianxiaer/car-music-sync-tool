use chrono::Local;
use rand::seq::SliceRandom;
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use crate::config::atomic_write_json;
use crate::library::{
    build_existing_index, first_artist_part, is_song_in_index, load_playlist, normalize_key,
    SongRecord,
};
use crate::paths;
use crate::sources::downloader::resolve_preview_url;
use crate::sources::{http_client, is_qq_vip_active, kuwo, qq, OnlineSongItem};

const SKIP_TITLE_KEYWORDS: &[&str] = &[
    "伴奏",
    "铃声",
    "dj版",
    "dj 版",
    "纯音乐",
    "片段",
    "试听",
    "karaoke",
    "instrumental",
];

const NETEASE_CHARTS: &[(&str, u64)] = &[
    ("新歌速递", 3779629),
    ("全网飙升", 19723756),
    ("热门精选", 3778678),
];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BlacklistItem {
    pub title: String,
    pub artist: String,
    pub ts: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct DailyPayload {
    pub date: String,
    pub generated_at: u64,
    pub taste_artists: Vec<String>,
    pub songs: Vec<OnlineSongItem>,
}

pub fn get_blacklist_path() -> PathBuf {
    paths::get_data_dir().join("dislike_blacklist.json")
}

pub fn get_daily_cache_path() -> PathBuf {
    paths::get_data_dir().join("daily_cache.json")
}

fn song_pair_key(title: &str, artist: &str) -> (String, String, String) {
    let t = normalize_key(title);
    let a = normalize_key(artist);
    let fa = if a.is_empty() {
        String::new()
    } else {
        first_artist_part(&a)
    };
    (t, a, fa)
}

pub fn load_blacklist() -> Vec<BlacklistItem> {
    let p = get_blacklist_path();
    if let Ok(txt) = fs::read_to_string(p) {
        if let Ok(items) = serde_json::from_str::<Vec<BlacklistItem>>(&txt) {
            return items;
        }
    }
    Vec::new()
}

pub fn save_blacklist(items: &[BlacklistItem]) {
    let _ = atomic_write_json(&get_blacklist_path(), &items);
}

pub fn build_blacklist_keys() -> HashSet<(String, String)> {
    let mut keys = HashSet::new();
    for item in load_blacklist() {
        let (t, a, fa) = song_pair_key(&item.title, &item.artist);
        if !t.is_empty() {
            keys.insert((t.clone(), a));
            if !fa.is_empty() {
                keys.insert((t, fa));
            }
        }
    }
    keys
}

pub fn is_in_blacklist(title: &str, artist: &str, bl_keys: &HashSet<(String, String)>) -> bool {
    let (t, a, fa) = song_pair_key(title, artist);
    if bl_keys.contains(&(t.clone(), a)) {
        return true;
    }
    !fa.is_empty() && bl_keys.contains(&(t, fa))
}

pub fn add_to_blacklist(records: &[(String, String)]) {
    if records.is_empty() {
        return;
    }
    let mut items = load_blacklist();
    let mut existing = build_blacklist_keys();
    let now_ts = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs();
    let mut changed = false;

    for (title_raw, artist_raw) in records {
        let title = title_raw.trim();
        let artist = artist_raw.trim();
        if title.is_empty() || is_in_blacklist(title, artist, &existing) {
            continue;
        }
        let (t, a, fa) = song_pair_key(title, artist);
        existing.insert((t.clone(), a));
        if !fa.is_empty() {
            existing.insert((t, fa));
        }
        items.push(BlacklistItem {
            title: title.to_string(),
            artist: artist.to_string(),
            ts: now_ts,
        });
        changed = true;
    }
    if changed {
        save_blacklist(&items);
    }
}

pub fn remove_from_blacklist(records: &[(String, String)]) {
    if records.is_empty() {
        return;
    }
    let mut remove_keys = HashSet::new();
    for (title, artist) in records {
        let (t, a, fa) = song_pair_key(title, artist);
        if !t.is_empty() {
            remove_keys.insert((t.clone(), a));
            if !fa.is_empty() {
                remove_keys.insert((t, fa));
            }
        }
    }
    if remove_keys.is_empty() {
        return;
    }

    let items = load_blacklist();
    let mut kept = Vec::new();
    let mut changed = false;
    for item in items {
        let (t, a, fa) = song_pair_key(&item.title, &item.artist);
        if remove_keys.contains(&(t.clone(), a)) || (!fa.is_empty() && remove_keys.contains(&(t, fa))) {
            changed = true;
            continue;
        }
        kept.push(item);
    }
    if changed {
        save_blacklist(&kept);
    }
}

pub fn load_daily_cache(allow_stale: bool) -> Option<DailyPayload> {
    let txt = fs::read_to_string(get_daily_cache_path()).ok()?;
    let data = serde_json::from_str::<DailyPayload>(&txt).ok()?;
    let today = Local::now().format("%Y-%m-%d").to_string();
    if !allow_stale && data.date != today {
        return None;
    }
    Some(data)
}

pub fn save_daily_cache(payload: &DailyPayload) {
    let _ = atomic_write_json(&get_daily_cache_path(), payload);
}

pub fn remove_song_from_daily_cache(title: &str, artist: &str) {
    let Some(mut data) = load_daily_cache(true) else {
        return;
    };
    let (t, a, fa) = song_pair_key(title, artist);
    let before = data.songs.len();
    data.songs.retain(|s| {
        let (st, sa, sfa) = song_pair_key(&s.title, &s.artist);
        !((st == t && sa == a) || (!fa.is_empty() && st == t && sfa == fa))
    });
    if data.songs.len() != before {
        save_daily_cache(&data);
    }
}

pub fn analyze_library_taste(songs: &[SongRecord]) -> Vec<String> {
    let mut counts: HashMap<String, usize> = HashMap::new();
    for s in songs {
        let raw_artist = s.artist.trim();
        if raw_artist.is_empty() {
            continue;
        }
        let main_artist = raw_artist
            .split(['/', '&', '_', '、', ',', '，'])
            .next()
            .unwrap_or("")
            .trim();
        if main_artist.is_empty()
            || ["群星", "未知", "网络", "Various"]
                .iter()
                .any(|bad| main_artist.contains(bad))
        {
            continue;
        }
        let w = if s.favorite { 3 } else { 1 };
        *counts.entry(main_artist.to_string()).or_insert(0) += w;
    }
    let mut ranked: Vec<(String, usize)> = counts.into_iter().collect();
    ranked.sort_by(|a, b| b.1.cmp(&a.1));

    let top: Vec<String> = ranked
        .iter()
        .filter(|(_, c)| *c >= 2)
        .take(25)
        .map(|(n, _)| n.clone())
        .collect();
    if top.is_empty() {
        ranked.into_iter().take(10).map(|(n, _)| n).collect()
    } else {
        top
    }
}

fn is_clean_title(title: &str) -> bool {
    let low = title.to_lowercase();
    !SKIP_TITLE_KEYWORDS.iter().any(|k| low.contains(k))
}

async fn fetch_163_chart_candidates(chart_name: &str, playlist_id: u64) -> Vec<OnlineSongItem> {
    let url = format!("https://music.163.com/api/playlist/detail?id={playlist_id}");
    let Ok(resp) = http_client()
        .get(&url)
        .header("Referer", "https://music.163.com/")
        .timeout(Duration::from_secs(7))
        .send()
        .await
    else {
        return Vec::new();
    };
    let Ok(data) = resp.json::<Value>().await else {
        return Vec::new();
    };
    let Some(tracks) = data["result"]["tracks"].as_array() else {
        return Vec::new();
    };
    let mut out = Vec::new();
    for t in tracks {
        let fee = t["fee"].as_i64().unwrap_or(0);
        if fee != 0 && fee != 8 {
            continue;
        }
        let title = html_escape::decode_html_entities(t["name"].as_str().unwrap_or(""))
            .trim()
            .to_string();
        if title.is_empty() || !is_clean_title(&title) {
            continue;
        }
        let dur = t["duration"].as_u64().unwrap_or(0) / 1000;
        if dur < 60 {
            continue;
        }
        let artists: Vec<String> = t["artists"]
            .as_array()
            .map(|arr| {
                arr.iter()
                    .filter_map(|a| a["name"].as_str().map(|s| s.trim().to_string()))
                    .filter(|s| !s.is_empty())
                    .collect()
            })
            .unwrap_or_default();
        if artists.is_empty() {
            continue;
        }
        let sid = t["id"]
            .as_u64()
            .map(|v| v.to_string())
            .or_else(|| t["id"].as_str().map(|s| s.to_string()))
            .unwrap_or_default();
        if sid.is_empty() {
            continue;
        }
        let album = html_escape::decode_html_entities(t["album"]["name"].as_str().unwrap_or(""))
            .trim()
            .to_string();
        let pic = t["album"]["picUrl"].as_str().unwrap_or("").to_string();

        out.push(OnlineSongItem {
            id: sid,
            title,
            artist: artists.join(" / "),
            album,
            duration: dur,
            cover_url: pic,
            source: "163".to_string(),
            quality_label: "标准".to_string(),
            reason: chart_name.to_string(),
            ..Default::default()
        });
    }
    out
}

async fn fetch_163_artist_candidates(artist_name: &str, limit: usize) -> Vec<OnlineSongItem> {
    let url = format!(
        "https://music.163.com/api/search/get/web?csrf_token=&hlpretag=&hlposttag=&s={}&type=1&offset=0&total=true&limit={}",
        urlencoding::encode(artist_name),
        limit
    );
    let Ok(resp) = http_client()
        .get(&url)
        .header("Referer", "https://music.163.com/")
        .timeout(Duration::from_secs(7))
        .send()
        .await
    else {
        return Vec::new();
    };
    let Ok(data) = resp.json::<Value>().await else {
        return Vec::new();
    };
    let Some(songs) = data["result"]["songs"].as_array() else {
        return Vec::new();
    };
    let art_low = artist_name.to_lowercase();
    let mut out = Vec::new();
    for s in songs {
        let fee = s["fee"].as_i64().unwrap_or(0);
        if fee != 0 && fee != 8 {
            continue;
        }
        let title = html_escape::decode_html_entities(s["name"].as_str().unwrap_or(""))
            .trim()
            .to_string();
        if title.is_empty() || !is_clean_title(&title) {
            continue;
        }
        let dur = s["duration"].as_u64().unwrap_or(0) / 1000;
        if dur < 60 {
            continue;
        }
        let artists: Vec<String> = s["artists"]
            .as_array()
            .map(|arr| {
                arr.iter()
                    .filter_map(|a| a["name"].as_str().map(|n| n.trim().to_string()))
                    .filter(|n| !n.is_empty())
                    .collect()
            })
            .unwrap_or_default();
        let artist_str = artists.join(" / ");
        if artist_str.is_empty() || !artist_str.to_lowercase().contains(&art_low) {
            continue;
        }
        let sid = s["id"]
            .as_u64()
            .map(|v| v.to_string())
            .or_else(|| s["id"].as_str().map(|x| x.to_string()))
            .unwrap_or_default();
        if sid.is_empty() {
            continue;
        }
        let album = html_escape::decode_html_entities(s["album"]["name"].as_str().unwrap_or(""))
            .trim()
            .to_string();
        let pic = s["album"]["picUrl"].as_str().unwrap_or("").to_string();
        out.push(OnlineSongItem {
            id: sid,
            title,
            artist: artist_str,
            album,
            duration: dur,
            cover_url: pic,
            source: "163".to_string(),
            quality_label: "标准".to_string(),
            reason: format!("口味匹配 · {artist_name}"),
            ..Default::default()
        });
    }
    out
}

async fn fetch_kuwo_artist_candidates(artist_name: &str, limit: usize) -> Vec<OnlineSongItem> {
    let items = kuwo::search(artist_name, limit).await.unwrap_or_default();
    let art_low = artist_name.to_lowercase();
    let mut out = Vec::new();
    for mut s in items {
        if s.title.is_empty() || !is_clean_title(&s.title) || s.duration < 60 {
            continue;
        }
        if !s.artist.to_lowercase().contains(&art_low) {
            continue;
        }
        s.reason = format!("口味探索 · {artist_name}");
        out.push(s);
    }
    out
}

async fn fetch_qq_artist_candidates(artist_name: &str, limit: usize) -> Vec<OnlineSongItem> {
    let items = qq::search(artist_name, limit).await.unwrap_or_default();
    let art_low = artist_name.to_lowercase();
    let mut out = Vec::new();
    for mut s in items {
        if s.title.is_empty() || !is_clean_title(&s.title) || s.duration < 60 {
            continue;
        }
        if !s.artist.to_lowercase().contains(&art_low) {
            continue;
        }
        s.reason = format!("QQ会员口味 · {artist_name}");
        out.push(s);
    }
    out
}

fn strip_brackets(title: &str) -> String {
    let re = Regex::new(r"[\(（\[【].*?[\)）\]】]").unwrap();
    let stripped = re.replace_all(title, "");
    normalize_key(&stripped)
}

pub async fn generate_daily_recommendations<F>(
    library_dir: &Path,
    target_count: usize,
    mut progress_cb: F,
) -> DailyPayload
where
    F: FnMut(String),
{
    let local_songs = load_playlist(library_dir).songs;
    let (pair_keys, file_keys) = build_existing_index(&local_songs);
    let bl_keys = build_blacklist_keys();

    let mut base_existing_keys = HashSet::new();
    for s in &local_songs {
        let bt = strip_brackets(&s.title);
        let (_, _, fa) = song_pair_key("", &s.artist);
        if !bt.is_empty() && !fa.is_empty() {
            base_existing_keys.insert((bt, fa));
        }
    }
    for item in load_blacklist() {
        let bt = strip_brackets(&item.title);
        let (_, _, fa) = song_pair_key("", &item.artist);
        if !bt.is_empty() && !fa.is_empty() {
            base_existing_keys.insert((bt, fa));
        }
    }

    let top_artists = analyze_library_taste(&local_songs);
    let seed_artists: Vec<String> = {
        let mut rng = rand::thread_rng();
        let mut pool = top_artists;
        pool.shuffle(&mut rng);
        pool.into_iter().take(6).collect()
    };

    let hint = if seed_artists.is_empty() {
        "华语流行".to_string()
    } else {
        seed_artists.iter().take(4).cloned().collect::<Vec<_>>().join("、")
    };
    progress_cb(format!("正在结合你的口味偏好（{hint}）与全网新歌榜拉取候选曲目..."));

    let qq_vip = is_qq_vip_active();
    let mut taste_tasks = Vec::new();
    for art in &seed_artists {
        let a1 = art.clone();
        taste_tasks.push(tokio::spawn(async move { fetch_163_artist_candidates(&a1, 18).await }));
        let a2 = art.clone();
        taste_tasks.push(tokio::spawn(async move { fetch_kuwo_artist_candidates(&a2, 12).await }));
        if qq_vip {
            let a3 = art.clone();
            taste_tasks.push(tokio::spawn(async move { fetch_qq_artist_candidates(&a3, 12).await }));
        }
    }

    let mut chart_tasks = Vec::new();
    for &(cname, pid) in NETEASE_CHARTS {
        chart_tasks.push(tokio::spawn(async move { fetch_163_chart_candidates(cname, pid).await }));
    }

    let mut taste_pool = Vec::new();
    for t in taste_tasks {
        if let Ok(res) = t.await {
            taste_pool.extend(res);
        }
    }
    let mut chart_pool = Vec::new();
    for t in chart_tasks {
        if let Ok(res) = t.await {
            chart_pool.extend(res);
        }
    }

    {
        let mut rng = rand::thread_rng();
        taste_pool.shuffle(&mut rng);
        chart_pool.shuffle(&mut rng);
    }

    let mut seen_candidates = HashSet::new();
    let mut accept = |item: &OnlineSongItem| -> bool {
        if is_song_in_index(&item.title, &item.artist, &pair_keys, Some(&file_keys), None) {
            return false;
        }
        if is_in_blacklist(&item.title, &item.artist, &bl_keys) {
            return false;
        }
        let (tk, ak, fk) = song_pair_key(&item.title, &item.artist);
        let base_t = strip_brackets(&item.title);
        let artist_tag = if fk.is_empty() { ak } else { fk };
        if !base_t.is_empty()
            && !artist_tag.is_empty()
            && base_existing_keys.contains(&(base_t.clone(), artist_tag.clone()))
        {
            return false;
        }
        let dedup_key = (
            if base_t.is_empty() { tk } else { base_t },
            artist_tag,
        );
        seen_candidates.insert(dedup_key)
    };

    let filtered_taste: Vec<OnlineSongItem> = taste_pool.into_iter().filter(|x| accept(x)).collect();
    let filtered_chart: Vec<OnlineSongItem> = chart_pool.into_iter().filter(|x| accept(x)).collect();

    let taste_quota = ((target_count as f64) * 1.4) as usize;
    let chart_quota = target_count;
    let mut picked: Vec<OnlineSongItem> = Vec::new();
    picked.extend(filtered_taste.iter().take(taste_quota).cloned());
    picked.extend(filtered_chart.iter().take(chart_quota).cloned());
    if picked.len() < target_count * 2 {
        picked.extend(filtered_taste.into_iter().skip(taste_quota).take(20));
        picked.extend(filtered_chart.into_iter().skip(chart_quota).take(20));
    }
    {
        let mut rng = rand::thread_rng();
        picked.shuffle(&mut rng);
    }
    picked.truncate(60);

    progress_cb(format!(
        "已筛选出 {} 首未听过候选，正在自动剔除 VIP 限制曲目...",
        picked.len()
    ));

    // 并发 HEAD 校验可完整播放曲目（6 并发）
    let sem = std::sync::Arc::new(tokio::sync::Semaphore::new(6));
    let mut handles = Vec::new();
    for item in picked {
        let permit = sem.clone();
        handles.push(tokio::spawn(async move {
            let _p = permit.acquire().await.ok()?;
            match resolve_preview_url(&item, false, false).await {
                Ok((_url, label)) => {
                    let mut entry = item;
                    entry.preview_source = label;
                    Some(entry)
                }
                Err(_) => None,
            }
        }));
    }

    let mut verified = Vec::new();
    for h in handles {
        if let Ok(Some(entry)) = h.await {
            verified.push(entry);
            if verified.len() % 5 == 0 {
                progress_cb(format!(
                    "已精选验证 {}/{} 首可完整播放歌曲...",
                    verified.len(),
                    target_count
                ));
            }
            if verified.len() >= target_count {
                break;
            }
        }
    }
    verified.truncate(target_count);
    {
        let mut rng = rand::thread_rng();
        verified.shuffle(&mut rng);
    }

    let now_ts = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs();
    let payload = DailyPayload {
        date: Local::now().format("%Y-%m-%d").to_string(),
        generated_at: now_ts,
        taste_artists: seed_artists,
        songs: verified,
    };
    if !payload.songs.is_empty() {
        save_daily_cache(&payload);
    }
    payload
}
