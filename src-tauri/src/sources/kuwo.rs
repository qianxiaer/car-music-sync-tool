use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::time::Duration;

use super::{http_client, AudioCandidate, OnlineSongItem, UA_DESKTOP};

pub async fn search(query: &str, limit: usize) -> Result<Vec<OnlineSongItem>, String> {
    let url = format!(
        "http://search.kuwo.cn/r.s?client=kt&all={}&pn=0&rn={}&vipver=1&ft=music&encoding=utf8&rformat=json&mobi=1",
        urlencoding::encode(query),
        limit
    );
    let text = http_client()
        .get(&url)
        .timeout(Duration::from_secs(7))
        .send()
        .await
        .map_err(|e| format!("{e}"))?
        .text()
        .await
        .map_err(|e| format!("{e}"))?;

    let data: Value = serde_json::from_str(&text).map_err(|e| format!("{e}"))?;
    let Some(abslist) = data["abslist"].as_array() else {
        return Ok(Vec::new());
    };

    let mut results = Vec::new();
    for item in abslist {
        let rid = item["DC_TARGETID"].as_str().unwrap_or("").trim();
        if rid.is_empty() {
            continue;
        }
        let songname = html_escape::decode_html_entities(item["SONGNAME"].as_str().unwrap_or(""))
            .trim()
            .to_string();
        let artist = html_escape::decode_html_entities(item["ARTIST"].as_str().unwrap_or(""))
            .replace('&', " / ")
            .trim()
            .to_string();
        let album = html_escape::decode_html_entities(item["ALBUM"].as_str().unwrap_or(""))
            .trim()
            .to_string();
        let duration = item["DURATION"]
            .as_str()
            .and_then(|s| s.parse::<u64>().ok())
            .or_else(|| item["DURATION"].as_u64())
            .unwrap_or(0);
        let raw_pic = item["web_albumpic_short"]
            .as_str()
            .filter(|s| !s.is_empty())
            .or_else(|| item["albumpic"].as_str())
            .unwrap_or("");
        let cover_url = if raw_pic.is_empty() || raw_pic.starts_with("http") {
            raw_pic.to_string()
        } else {
            format!("http://img1.kuwo.cn/star/albumcover/{raw_pic}")
        };

        results.push(OnlineSongItem {
            id: rid.to_string(),
            title: songname,
            artist,
            album,
            duration,
            cover_url,
            source: "kuwo".to_string(),
            quality_label: "320k".to_string(),
            ..Default::default()
        });
    }
    Ok(results)
}

pub async fn resolve_urls(rid: &str) -> Vec<String> {
    let apis = [
        format!(
            "http://antiserver.kuwo.cn/anti.s?type=convert_url&rid={rid}&format=mp3&br=320kmp3&response=url"
        ),
        format!("http://antiserver.kuwo.cn/anti.s?type=convert_url&rid={rid}&format=mp3&response=url"),
    ];
    let mut seen = HashSet::new();
    let mut urls = Vec::new();
    for api in apis {
        if let Ok(resp) = http_client().get(&api).timeout(Duration::from_secs(5)).send().await {
            if let Ok(txt) = resp.text().await {
                let u = txt.trim().to_string();
                if u.starts_with("http") && seen.insert(u.clone()) {
                    urls.push(u);
                }
            }
        }
    }
    urls
}

pub async fn resolve_candidates(song: &OnlineSongItem) -> Vec<AudioCandidate> {
    let rid = song.id.trim();
    if rid.is_empty() {
        return Vec::new();
    }
    let mut headers = HashMap::new();
    headers.insert("User-Agent".to_string(), UA_DESKTOP.to_string());

    resolve_urls(rid)
        .await
        .into_iter()
        .enumerate()
        .map(|(i, url)| {
            let idx = i + 1;
            AudioCandidate {
                label: format!("酷我线路{idx}"),
                url,
                ext: "mp3".to_string(),
                headers: headers.clone(),
                source: "kuwo".to_string(),
                bitrate_hint: if idx == 1 { 320 } else { 128 },
                needs_proxy_cache: false,
            }
        })
        .collect()
}
