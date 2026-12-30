use regex::Regex;
use serde_json::Value;
use std::collections::HashMap;
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use super::{http_client, AudioCandidate, OnlineSongItem, UA_DESKTOP};

static SPI_CACHE: OnceLock<Mutex<(String, u64)>> = OnceLock::new();

fn spi_lock() -> &'static Mutex<(String, u64)> {
    SPI_CACHE.get_or_init(|| Mutex::new((String::new(), 0)))
}

async fn get_spi_cookie() -> String {
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs();
    if let Ok(g) = spi_lock().lock() {
        if !g.0.is_empty() && now < g.1 {
            return g.0.clone();
        }
    }
    let ck = match http_client()
        .get("https://api.bilibili.com/x/frontend/finger/spi")
        .header("Referer", "https://www.bilibili.com/")
        .timeout(Duration::from_secs(5))
        .send()
        .await
    {
        Ok(resp) => {
            if let Ok(data) = resp.json::<Value>().await {
                let d = &data["data"];
                let b3 = d["b_3"].as_str().unwrap_or("");
                let b4 = d["b_4"].as_str().unwrap_or("");
                if !b3.is_empty() {
                    format!("buvid3={b3}; buvid4={b4}")
                } else {
                    "buvid3=infoc;".to_string()
                }
            } else {
                "buvid3=infoc;".to_string()
            }
        }
        Err(_) => "buvid3=infoc;".to_string(),
    };
    if let Ok(mut g) = spi_lock().lock() {
        *g = (ck.clone(), now + 3600);
    }
    ck
}

fn parse_duration_str(dur_str: &str) -> u64 {
    let parts: Vec<u64> = dur_str
        .trim()
        .split(':')
        .filter_map(|p| p.parse::<u64>().ok())
        .collect();
    match parts.len() {
        2 => parts[0] * 60 + parts[1],
        3 => parts[0] * 3600 + parts[1] * 60 + parts[2],
        _ => 0,
    }
}

pub async fn search(query: &str, limit: usize) -> Result<Vec<OnlineSongItem>, String> {
    let ck = get_spi_cookie().await;
    let url = format!(
        "https://api.bilibili.com/x/web-interface/search/type?search_type=video&keyword={}&page=1&page_size={}",
        urlencoding::encode(query),
        limit.min(20)
    );
    let data: Value = http_client()
        .get(&url)
        .header("Referer", "https://www.bilibili.com/")
        .header("Cookie", &ck)
        .timeout(Duration::from_secs(7))
        .send()
        .await
        .map_err(|e| format!("{e}"))?
        .json()
        .await
        .map_err(|e| format!("{e}"))?;

    if data["code"].as_i64().unwrap_or(-1) != 0 {
        return Ok(Vec::new());
    }
    let Some(items) = data["data"]["result"].as_array() else {
        return Ok(Vec::new());
    };
    let tag_re = Regex::new(r"<[^>]+>").unwrap();
    let mut results = Vec::new();
    for item in items {
        let bvid = item["bvid"].as_str().unwrap_or("").trim();
        if bvid.is_empty() {
            continue;
        }
        let dur = parse_duration_str(item["duration"].as_str().unwrap_or(""));
        if !(30..=900).contains(&dur) {
            continue;
        }
        let raw_title = item["title"].as_str().unwrap_or("");
        let stripped = tag_re.replace_all(raw_title, "");
        let title = html_escape::decode_html_entities(&stripped).trim().to_string();
        let author = html_escape::decode_html_entities(item["author"].as_str().unwrap_or(""))
            .trim()
            .to_string();
        let artist = if author.is_empty() {
            "B站UP主".to_string()
        } else {
            author
        };
        let mut pic = item["pic"].as_str().unwrap_or("").trim().to_string();
        if pic.starts_with("//") {
            pic = format!("https:{pic}");
        }
        results.push(OnlineSongItem {
            id: bvid.to_string(),
            title,
            artist,
            album: "B站音频".to_string(),
            duration: dur,
            cover_url: pic,
            source: "bili".to_string(),
            quality_label: "高码音频".to_string(),
            ..Default::default()
        });
        if results.len() >= limit {
            break;
        }
    }
    Ok(results)
}

pub async fn resolve_candidates(song: &OnlineSongItem, has_ffmpeg: bool) -> Vec<AudioCandidate> {
    let bvid = song.id.trim();
    if bvid.is_empty() || !has_ffmpeg {
        return Vec::new();
    }
    let ck = get_spi_cookie().await;
    let mut headers = HashMap::new();
    headers.insert("User-Agent".to_string(), UA_DESKTOP.to_string());
    headers.insert("Referer".to_string(), "https://www.bilibili.com/".to_string());
    headers.insert("Cookie".to_string(), ck.clone());

    let view_url = format!(
        "https://api.bilibili.com/x/web-interface/view?bvid={}",
        urlencoding::encode(bvid)
    );
    let Ok(view_resp) = http_client()
        .get(&view_url)
        .header("Referer", "https://www.bilibili.com/")
        .header("Cookie", &ck)
        .timeout(Duration::from_secs(6))
        .send()
        .await
    else {
        return Vec::new();
    };
    let Ok(view_data) = view_resp.json::<Value>().await else {
        return Vec::new();
    };
    let Some(cid) = view_data["data"]["cid"].as_u64() else {
        return Vec::new();
    };

    let play_url = format!(
        "https://api.bilibili.com/x/player/playurl?bvid={}&cid={}&qn=64&fnval=16",
        urlencoding::encode(bvid),
        cid
    );
    let Ok(play_resp) = http_client()
        .get(&play_url)
        .header("Referer", "https://www.bilibili.com/")
        .header("Cookie", &ck)
        .timeout(Duration::from_secs(6))
        .send()
        .await
    else {
        return Vec::new();
    };
    let Ok(play_data) = play_resp.json::<Value>().await else {
        return Vec::new();
    };
    let Some(audios) = play_data["data"]["dash"]["audio"].as_array() else {
        return Vec::new();
    };

    let mut sorted = audios.clone();
    sorted.sort_by(|a, b| {
        let ba = a["bandwidth"].as_u64().unwrap_or(0);
        let bb = b["bandwidth"].as_u64().unwrap_or(0);
        bb.cmp(&ba)
    });

    let mut out = Vec::new();
    for (i, a) in sorted.iter().take(2).enumerate() {
        let u = a["baseUrl"]
            .as_str()
            .or_else(|| a["base_url"].as_str())
            .unwrap_or("")
            .trim();
        if u.is_empty() {
            continue;
        }
        let bw_kbps = (a["bandwidth"].as_u64().unwrap_or(0) / 1000).max(64) as u32;
        out.push(AudioCandidate {
            label: format!("B站音频流{}({}k)", i + 1, bw_kbps),
            url: u.to_string(),
            ext: "m4a".to_string(),
            headers: headers.clone(),
            source: "bili".to_string(),
            bitrate_hint: bw_kbps,
            needs_proxy_cache: true,
        });
    }
    out
}
