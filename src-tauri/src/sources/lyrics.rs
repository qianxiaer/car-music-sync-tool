use base64::Engine as _;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashSet;
use std::time::Duration;

use super::{http_client, qq, OnlineSongItem, UA_DESKTOP};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LyricCandidate {
    pub source: String,
    pub source_label: String,
    pub id: String,
    pub title: String,
    pub artist: String,
    pub album: String,
    pub duration: u64,
    pub duration_diff: Option<i64>,
}

pub async fn fetch_qq_cover(title: &str, artist: &str) -> Option<Vec<u8>> {
    let query = format!("{artist} {title}").trim().to_string();
    if query.is_empty() {
        return None;
    }
    let url = format!(
        "https://c.y.qq.com/soso/fcgi-bin/client_search_cp?p=1&n=1&w={}&format=json",
        urlencoding::encode(&query)
    );
    let data: Value = http_client()
        .get(&url)
        .header("Referer", "https://y.qq.com/")
        .timeout(Duration::from_secs(5))
        .send()
        .await
        .ok()?
        .json()
        .await
        .ok()?;
    let albummid = data["data"]["song"]["list"]
        .as_array()?
        .first()?
        .get("albummid")?
        .as_str()?;
    if albummid.is_empty() {
        return None;
    }
    let pic_url = format!("https://y.gtimg.cn/music/photo_new/T002R500x500M000{albummid}.jpg");
    let bytes = http_client()
        .get(&pic_url)
        .timeout(Duration::from_secs(6))
        .send()
        .await
        .ok()?
        .bytes()
        .await
        .ok()?;
    if bytes.len() > 1000 {
        Some(bytes.to_vec())
    } else {
        None
    }
}

pub async fn fetch_online_cover_bytes(song: &OnlineSongItem) -> Option<Vec<u8>> {
    let url = song.cover_url.trim();
    if !url.is_empty() {
        if let Ok(resp) = http_client()
            .get(url)
            .timeout(Duration::from_secs(5))
            .send()
            .await
        {
            if let Ok(bytes) = resp.bytes().await {
                if bytes.len() > 800 {
                    return Some(bytes.to_vec());
                }
            }
        }
    }
    fetch_qq_cover(&song.title, &song.artist).await
}

pub async fn fetch_qq_lrc_by_mid(mid: &str) -> String {
    if mid.trim().is_empty() {
        return String::new();
    }
    let api = format!(
        "https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg?songmid={}&format=json&nobase64=0",
        urlencoding::encode(mid.trim())
    );
    let Ok(resp) = http_client()
        .get(&api)
        .header("Referer", "https://y.qq.com/")
        .timeout(Duration::from_secs(5))
        .send()
        .await
    else {
        return String::new();
    };
    let Ok(data) = resp.json::<Value>().await else {
        return String::new();
    };
    let raw = data["lyric"].as_str().unwrap_or("");
    if raw.is_empty() {
        return String::new();
    }
    let Ok(decoded) = base64::engine::general_purpose::STANDARD.decode(raw.trim()) else {
        return String::new();
    };
    let txt = String::from_utf8_lossy(&decoded).to_string();
    let unescaped = html_escape::decode_html_entities(&txt).to_string();
    if unescaped.trim().len() > 20 {
        unescaped
    } else {
        String::new()
    }
}

pub async fn fetch_163_lrc_by_id(sid: &str) -> String {
    if sid.trim().is_empty() {
        return String::new();
    }
    let url = format!(
        "https://music.163.com/api/song/lyric?id={}&lv=1&kv=1&tv=-1",
        urlencoding::encode(sid.trim())
    );
    let Ok(resp) = http_client()
        .get(&url)
        .header("User-Agent", UA_DESKTOP)
        .timeout(Duration::from_secs(5))
        .send()
        .await
    else {
        return String::new();
    };
    let Ok(data) = resp.json::<Value>().await else {
        return String::new();
    };
    let lrc = data["lrc"]["lyric"].as_str().unwrap_or("");
    if lrc.trim().len() > 20 {
        lrc.to_string()
    } else {
        String::new()
    }
}

pub async fn search_lyric_candidates(
    keyword: &str,
    target_duration: u64,
    limit: usize,
) -> Vec<LyricCandidate> {
    let kw = keyword.trim();
    if kw.is_empty() {
        return Vec::new();
    }

    let q1 = kw.to_string();
    let q2 = kw.to_string();
    let (qq_res, ne_res) = tokio::join!(
        tokio::spawn(async move { qq::search(&q1, 8).await.unwrap_or_default() }),
        tokio::spawn(async move { netease_search(&q2, 8).await.unwrap_or_default() }),
    );
    let qq_raw = qq_res.unwrap_or_default();
    let ne_raw = ne_res.unwrap_or_default();

    let norm = |item: &OnlineSongItem, src: &str, rank: usize| -> Option<(LyricCandidate, usize)> {
        let sid = item.id.trim();
        if sid.is_empty() {
            return None;
        }
        let diff = if target_duration > 0 && item.duration > 0 {
            Some(item.duration as i64 - target_duration as i64)
        } else {
            None
        };
        Some((
            LyricCandidate {
                source: src.to_string(),
                source_label: if src == "qq" {
                    "QQ音乐".to_string()
                } else {
                    "网易云".to_string()
                },
                id: sid.to_string(),
                title: item.title.trim().to_string(),
                artist: item.artist.trim().to_string(),
                album: item.album.trim().to_string(),
                duration: item.duration,
                duration_diff: diff,
            },
            rank,
        ))
    };

    let mut ranked: Vec<(LyricCandidate, usize)> = Vec::new();
    let mut seen: HashSet<(String, String)> = HashSet::new();
    let max_len = qq_raw.len().max(ne_raw.len());
    for i in 0..max_len {
        if let Some(item) = qq_raw.get(i) {
            if let Some((cand, rk)) = norm(item, "qq", i) {
                if seen.insert((cand.source.clone(), cand.id.clone())) {
                    ranked.push((cand, rk));
                }
            }
        }
        if let Some(item) = ne_raw.get(i) {
            if let Some((cand, rk)) = norm(item, "163", i) {
                if seen.insert((cand.source.clone(), cand.id.clone())) {
                    ranked.push((cand, rk));
                }
            }
        }
    }

    if target_duration > 0 {
        ranked.sort_by_key(|(c, rk)| {
            (
                if c.duration_diff.is_some() { 0 } else { 1 },
                c.duration_diff.map(|d| d.abs()).unwrap_or(9999),
                *rk,
                if c.source == "qq" { 0 } else { 1 },
            )
        });
    }

    let mut out: Vec<LyricCandidate> = ranked.into_iter().map(|(c, _)| c).collect();
    out.truncate(limit.max(1));
    out
}

async fn netease_search(query: &str, limit: usize) -> Result<Vec<OnlineSongItem>, String> {
    super::netease::search(query, limit).await
}

pub async fn fetch_lrc_by_candidate(source: &str, id: &str) -> String {
    match source {
        "qq" => fetch_qq_lrc_by_mid(id).await,
        "163" => fetch_163_lrc_by_id(id).await,
        _ => String::new(),
    }
}

pub async fn fetch_lrc(
    title: &str,
    artist: &str,
    song_item: Option<&OnlineSongItem>,
    target_duration: u64,
) -> String {
    if let Some(item) = song_item {
        if !item.custom_lrc.trim().is_empty() {
            return item.custom_lrc.clone();
        }
    }

    let dur = if target_duration > 0 {
        target_duration
    } else {
        song_item.map(|s| s.duration).unwrap_or(0)
    };

    if let Some(item) = song_item {
        if item.source == "qq" && !item.id.is_empty() {
            let lrc = fetch_qq_lrc_by_mid(&item.id).await;
            if !lrc.is_empty() {
                return lrc;
            }
        } else if item.source == "163" && !item.id.is_empty() {
            let lrc = fetch_163_lrc_by_id(&item.id).await;
            if !lrc.is_empty() {
                return lrc;
            }
        }
    }

    let query = format!("{title} {artist}").trim().to_string();
    if !query.is_empty() {
        let cands = search_lyric_candidates(&query, dur, 8).await;
        for cand in cands.into_iter().take(4) {
            let lrc = fetch_lrc_by_candidate(&cand.source, &cand.id).await;
            if !lrc.is_empty() {
                return lrc;
            }
        }
    }

    format!(
        "[ti:{title}]\n[ar:{artist}]\n[00:00.00]{title} - {artist}\n[00:05.00]纯音乐 / 暂无歌词\n"
    )
}
