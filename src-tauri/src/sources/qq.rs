use serde_json::{json, Value};
use std::collections::HashMap;
use std::time::Duration;

use super::{
    get_source_config, http_client, parse_qq_cookie, AudioCandidate, OnlineSongItem, UA_DESKTOP,
};

const API_URL: &str = "https://u.y.qq.com/cgi-bin/musicu.fcg";

pub fn base_headers(cookie_raw: &str) -> HashMap<String, String> {
    let mut h = HashMap::new();
    h.insert("User-Agent".to_string(), UA_DESKTOP.to_string());
    h.insert("Referer".to_string(), "https://y.qq.com/".to_string());
    h.insert("Origin".to_string(), "https://y.qq.com".to_string());
    if !cookie_raw.trim().is_empty() {
        h.insert("Cookie".to_string(), cookie_raw.trim().to_string());
    }
    h
}

#[allow(clippy::too_many_arguments)]
fn build_song_item(
    mid: String,
    media_mid: String,
    title: String,
    artist: String,
    album: String,
    album_mid: String,
    duration: u64,
    size_128: u64,
    size_320: u64,
    size_flac: u64,
    is_vip: bool,
) -> OnlineSongItem {
    let cover_url = if album_mid.is_empty() {
        String::new()
    } else {
        format!("https://y.gtimg.cn/music/photo_new/T002R500x500M000{album_mid}.jpg")
    };
    let quality_label = if size_flac > 0 {
        "无损"
    } else if size_320 > 0 {
        "320k"
    } else {
        "标准"
    }
    .to_string();

    OnlineSongItem {
        id: mid.clone(),
        media_mid: if media_mid.is_empty() { mid } else { media_mid },
        title,
        artist,
        album,
        duration,
        cover_url,
        source: "qq".to_string(),
        is_vip,
        size_128,
        size_320,
        size_flac,
        quality_label,
        ..Default::default()
    }
}

async fn search_desktop(query: &str, limit: usize, cookie_raw: &str) -> Result<Vec<OnlineSongItem>, String> {
    let ck = parse_qq_cookie(cookie_raw);
    let uin = if !ck.numeric_uin.is_empty() {
        ck.numeric_uin.clone()
    } else if !ck.uin.is_empty() {
        ck.uin.clone()
    } else {
        "0".to_string()
    };

    let mut comm = json!({
        "ct": "19",
        "cv": "1859",
        "uin": uin,
    });
    if !ck.login_type.is_empty() {
        comm["tmeLoginType"] = json!(ck.login_type);
    }

    let payload = json!({
        "comm": comm,
        "req": {
            "method": "DoSearchForQQMusicDesktop",
            "module": "music.search.SearchCgiService",
            "param": {
                "grp": 1,
                "num_per_page": limit,
                "page_num": 1,
                "query": query,
                "search_type": 0
            }
        }
    });

    let mut req = http_client()
        .post(API_URL)
        .timeout(Duration::from_secs(7))
        .header("Referer", "https://y.qq.com/")
        .header("Origin", "https://y.qq.com")
        .json(&payload);
    if !ck.raw.is_empty() {
        req = req.header("Cookie", &ck.raw);
    }

    let data: Value = req
        .send()
        .await
        .map_err(|e| format!("{e}"))?
        .json()
        .await
        .map_err(|e| format!("{e}"))?;

    let req_block = &data["req"];
    if req_block["code"].as_i64().unwrap_or(0) != 0 {
        return Ok(Vec::new());
    }
    let Some(songs) = req_block["data"]["body"]["song"]["list"].as_array() else {
        return Ok(Vec::new());
    };

    let mut results = Vec::new();
    for s in songs {
        let mid = s["mid"].as_str().unwrap_or("").trim().to_string();
        if mid.is_empty() {
            continue;
        }
        let raw_title = s["name"].as_str().or_else(|| s["title"].as_str()).unwrap_or("");
        let title = html_escape::decode_html_entities(raw_title).trim().to_string();
        let singers: Vec<String> = s["singer"]
            .as_array()
            .map(|arr| {
                arr.iter()
                    .filter_map(|a| a["name"].as_str().map(|n| n.trim().to_string()))
                    .filter(|n| !n.is_empty())
                    .collect()
            })
            .unwrap_or_default();
        let artist = if singers.is_empty() {
            "未知歌手".to_string()
        } else {
            html_escape::decode_html_entities(&singers.join(" / "))
                .trim()
                .to_string()
        };
        let album = html_escape::decode_html_entities(s["album"]["name"].as_str().unwrap_or(""))
            .trim()
            .to_string();
        let album_mid = s["album"]["mid"].as_str().unwrap_or("").trim().to_string();
        let duration = s["interval"].as_u64().unwrap_or(0);
        let file_info = &s["file"];
        let media_mid = file_info["media_mid"]
            .as_str()
            .unwrap_or(&mid)
            .trim()
            .to_string();
        let pay_info = &s["pay"];
        let is_vip = pay_info["pay_play"].as_i64().unwrap_or(0) != 0
            || pay_info["pay_down"].as_i64().unwrap_or(0) != 0
            || pay_info["pay_month"].as_i64().unwrap_or(0) != 0;

        results.push(build_song_item(
            mid,
            media_mid,
            title,
            artist,
            album,
            album_mid,
            duration,
            file_info["size_128mp3"].as_u64().unwrap_or(0),
            file_info["size_320mp3"].as_u64().unwrap_or(0),
            file_info["size_flac"].as_u64().unwrap_or(0),
            is_vip,
        ));
    }
    Ok(results)
}

async fn search_soso(query: &str, limit: usize, cookie_raw: &str) -> Result<Vec<OnlineSongItem>, String> {
    let url = format!(
        "https://c.y.qq.com/soso/fcgi-bin/client_search_cp?p=1&n={}&w={}&format=json",
        limit,
        urlencoding::encode(query)
    );
    let mut req = http_client()
        .get(&url)
        .timeout(Duration::from_secs(7))
        .header("Referer", "https://y.qq.com/")
        .header("Origin", "https://y.qq.com");
    if !cookie_raw.trim().is_empty() {
        req = req.header("Cookie", cookie_raw.trim());
    }
    let data: Value = req
        .send()
        .await
        .map_err(|e| format!("{e}"))?
        .json()
        .await
        .map_err(|e| format!("{e}"))?;

    let Some(songs) = data["data"]["song"]["list"].as_array() else {
        return Ok(Vec::new());
    };

    let mut results = Vec::new();
    for s in songs {
        let mid = s["songmid"].as_str().unwrap_or("").trim().to_string();
        if mid.is_empty() {
            continue;
        }
        let title = html_escape::decode_html_entities(s["songname"].as_str().unwrap_or(""))
            .trim()
            .to_string();
        let singers: Vec<String> = s["singer"]
            .as_array()
            .map(|arr| {
                arr.iter()
                    .filter_map(|a| a["name"].as_str().map(|n| n.trim().to_string()))
                    .filter(|n| !n.is_empty())
                    .collect()
            })
            .unwrap_or_default();
        let artist = if singers.is_empty() {
            "未知歌手".to_string()
        } else {
            html_escape::decode_html_entities(&singers.join(" / "))
                .trim()
                .to_string()
        };
        let album = html_escape::decode_html_entities(s["albumname"].as_str().unwrap_or(""))
            .trim()
            .to_string();
        let album_mid = s["albummid"].as_str().unwrap_or("").trim().to_string();
        let duration = s["interval"].as_u64().unwrap_or(0);
        let media_mid = s["media_mid"]
            .as_str()
            .or_else(|| s["strMediaMid"].as_str())
            .unwrap_or(&mid)
            .trim()
            .to_string();
        let pay_info = &s["pay"];
        let is_vip = pay_info["payplay"].as_i64().unwrap_or(0) != 0
            || pay_info["paydownload"].as_i64().unwrap_or(0) != 0
            || pay_info["paytrackmouth"].as_i64().unwrap_or(0) != 0;

        results.push(build_song_item(
            mid,
            media_mid,
            title,
            artist,
            album,
            album_mid,
            duration,
            s["size128"].as_u64().unwrap_or(0),
            s["size320"].as_u64().unwrap_or(0),
            s["sizeflac"].as_u64().unwrap_or(0),
            is_vip,
        ));
    }
    Ok(results)
}

pub async fn search(query: &str, limit: usize) -> Result<Vec<OnlineSongItem>, String> {
    let cfg = get_source_config();
    let ck = parse_qq_cookie(&cfg.qq_cookie);
    if ck.has_auth {
        if let Ok(res) = search_desktop(query, limit, &ck.raw).await {
            if !res.is_empty() {
                return Ok(res);
            }
        }
    }
    search_soso(query, limit, &ck.raw).await
}

pub async fn request_vkey(
    songmid: &str,
    filenames: &[String],
    cookie_str: &str,
) -> Result<Vec<(String, String)>, String> {
    let ck = parse_qq_cookie(cookie_str);
    let uin = if !ck.numeric_uin.is_empty() {
        ck.numeric_uin.clone()
    } else if !ck.uin.is_empty() {
        ck.uin.clone()
    } else {
        "0".to_string()
    };

    let mut comm = json!({
        "uin": uin,
        "format": "json",
        "ct": 24,
        "cv": 0
    });
    if !ck.key.is_empty() {
        comm["authst"] = json!(ck.key);
    }
    if !ck.login_type.is_empty() {
        comm["tmeLoginType"] = json!(ck.login_type);
    }

    let n = filenames.len();
    let songmids = vec![songmid; n];
    let songtypes = vec![0; n];

    let payload = json!({
        "comm": comm,
        "req_0": {
            "module": "vkey.GetVkeyServer",
            "method": "CgiGetVkey",
            "param": {
                "guid": "1429839143",
                "songmid": songmids,
                "songtype": songtypes,
                "uin": uin,
                "loginflag": 1,
                "platform": "20",
                "filename": filenames
            }
        }
    });

    let mut req = http_client()
        .post(API_URL)
        .timeout(Duration::from_secs(7))
        .header("Referer", "https://y.qq.com/")
        .header("Origin", "https://y.qq.com")
        .json(&payload);
    if !ck.raw.is_empty() {
        req = req.header("Cookie", &ck.raw);
    }

    let data: Value = req
        .send()
        .await
        .map_err(|e| format!("{e}"))?
        .json()
        .await
        .map_err(|e| format!("{e}"))?;

    let req0 = &data["req_0"];
    if req0["code"].as_i64().unwrap_or(0) != 0 {
        return Ok(Vec::new());
    }
    let vdata = &req0["data"];
    let sips: Vec<String> = vdata["sip"]
        .as_array()
        .map(|arr| {
            arr.iter()
                .filter_map(|v| v.as_str())
                .filter(|s| s.starts_with("http"))
                .map(|s| s.to_string())
                .collect()
        })
        .unwrap_or_default();

    let mut sip = sips
        .iter()
        .find(|s| s.starts_with("https://"))
        .or_else(|| sips.first())
        .cloned()
        .unwrap_or_else(|| "https://isure.stream.qqmusic.qq.com/".to_string());
    if !sip.ends_with('/') {
        sip.push('/');
    }

    let mut resolved = Vec::new();
    if let Some(list) = vdata["midurlinfo"].as_array() {
        for item in list {
            let purl = item["purl"].as_str().unwrap_or("").trim();
            let fname = item["filename"].as_str().unwrap_or("").trim();
            if !purl.is_empty() {
                resolved.push((
                    fname.to_string(),
                    format!("{}{}", sip, purl.trim_start_matches('/')),
                ));
            }
        }
    }
    Ok(resolved)
}

pub async fn resolve_candidates(
    song: &OnlineSongItem,
    quality: &str,
    cookie: &str,
    has_ffmpeg: bool,
) -> Vec<AudioCandidate> {
    let mid = song.id.trim();
    if mid.is_empty() {
        return Vec::new();
    }
    let media_mid = if song.media_mid.trim().is_empty() {
        mid
    } else {
        song.media_mid.trim()
    };

    let mut tiers: Vec<(&str, &str, &str, u32)> = Vec::new();
    if quality == "flac" && has_ffmpeg {
        if song.size_flac > 0 || song.size_128 == 0 {
            tiers.push(("F000", "flac", "QQ无损转320k", 900));
        }
        if song.size_320 > 0 || song.size_128 == 0 {
            tiers.push(("M800", "mp3", "QQ·320k", 320));
        }
        if song.size_128 > 0 || tiers.is_empty() {
            tiers.push(("M500", "mp3", "QQ·128k", 128));
        }
    } else if quality == "320" || quality == "flac" {
        if song.size_320 > 0 || song.size_128 == 0 {
            tiers.push(("M800", "mp3", "QQ·320k", 320));
        }
        if song.size_128 > 0 || tiers.is_empty() {
            tiers.push(("M500", "mp3", "QQ·128k", 128));
        }
    } else {
        tiers.push(("M500", "mp3", "QQ·128k", 128));
    }

    if tiers.is_empty() {
        tiers = vec![
            ("M800", "mp3", "QQ·320k", 320),
            ("M500", "mp3", "QQ·128k", 128),
        ];
    }

    let filenames: Vec<String> = tiers
        .iter()
        .map(|(prefix, ext, _, _)| format!("{prefix}{media_mid}.{ext}"))
        .collect();
    let mut meta_by_fname: HashMap<String, (&str, &str, u32)> = HashMap::new();
    for (prefix, ext, tag, br) in &tiers {
        meta_by_fname.insert(format!("{prefix}{media_mid}.{ext}"), (*ext, *tag, *br));
    }

    let mut pairs = request_vkey(mid, &filenames, cookie).await.unwrap_or_default();
    if pairs.is_empty() && filenames.len() > 1 {
        for fn_item in &filenames {
            if let Ok(sub) = request_vkey(mid, std::slice::from_ref(fn_item), cookie).await {
                pairs.extend(sub);
            }
        }
    }

    let dl_headers = base_headers(cookie);
    let mut out = Vec::new();
    for (fname, url) in pairs {
        let (ext, tag, br) = meta_by_fname
            .get(&fname)
            .copied()
            .unwrap_or(("mp3", "QQ线路", 128));
        out.push(AudioCandidate {
            label: tag.to_string(),
            url,
            ext: ext.to_string(),
            headers: dl_headers.clone(),
            source: "qq".to_string(),
            bitrate_hint: br,
            needs_proxy_cache: true,
        });
    }
    out
}
