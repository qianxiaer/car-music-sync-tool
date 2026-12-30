use serde_json::Value;
use std::collections::HashMap;
use std::time::Duration;

use super::{http_client, AudioCandidate, OnlineSongItem, UA_DESKTOP};

pub async fn search(query: &str, limit: usize) -> Result<Vec<OnlineSongItem>, String> {
    let url = format!(
        "https://music.163.com/api/search/get/web?csrf_token=&hlpretag=&hlposttag=&s={}&type=1&offset=0&total=true&limit={}",
        urlencoding::encode(query),
        limit
    );
    let data: Value = http_client()
        .get(&url)
        .timeout(Duration::from_secs(7))
        .send()
        .await
        .map_err(|e| format!("{e}"))?
        .json()
        .await
        .map_err(|e| format!("{e}"))?;

    let Some(songs) = data["result"]["songs"].as_array() else {
        return Ok(Vec::new());
    };

    let mut results = Vec::new();
    for s in songs {
        let sid = s["id"]
            .as_u64()
            .map(|v| v.to_string())
            .or_else(|| s["id"].as_str().map(|v| v.to_string()))
            .unwrap_or_default();
        if sid.is_empty() {
            continue;
        }
        let title = html_escape::decode_html_entities(s["name"].as_str().unwrap_or(""))
            .trim()
            .to_string();
        let artists: Vec<String> = s["artists"]
            .as_array()
            .map(|arr| {
                arr.iter()
                    .filter_map(|a| a["name"].as_str().map(|n| n.trim().to_string()))
                    .filter(|n| !n.is_empty())
                    .collect()
            })
            .unwrap_or_default();
        let album = html_escape::decode_html_entities(s["album"]["name"].as_str().unwrap_or(""))
            .trim()
            .to_string();
        let duration = s["duration"].as_u64().unwrap_or(0) / 1000;
        let pic = s["album"]["picUrl"].as_str().unwrap_or("").to_string();

        results.push(OnlineSongItem {
            id: sid,
            title,
            artist: artists.join(" / "),
            album,
            duration,
            cover_url: pic,
            source: "163".to_string(),
            quality_label: "标准".to_string(),
            ..Default::default()
        });
    }
    Ok(results)
}

pub fn resolve_candidates(song: &OnlineSongItem) -> Vec<AudioCandidate> {
    let sid = song.id.trim();
    if sid.is_empty() {
        return Vec::new();
    }
    let mut headers = HashMap::new();
    headers.insert("User-Agent".to_string(), UA_DESKTOP.to_string());
    vec![AudioCandidate {
        label: "网易云主线路".to_string(),
        url: format!("https://music.163.com/song/media/outer/url?id={sid}.mp3"),
        ext: "mp3".to_string(),
        headers,
        source: "163".to_string(),
        bitrate_hint: 128,
        needs_proxy_cache: false,
    }]
}
