pub mod bilibili;
pub mod downloader;
pub mod kuwo;
pub mod lyrics;
pub mod netease;
pub mod qq;
pub mod qr_login;

use reqwest::Client;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::env;
use std::path::PathBuf;
use std::sync::{OnceLock, RwLock};
use std::time::Duration;

use crate::config::SourcesConfig;
use crate::paths;

pub const UA_DESKTOP: &str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36";

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct OnlineSongItem {
    pub id: String,
    pub media_mid: String,
    pub title: String,
    pub artist: String,
    pub album: String,
    pub duration: u64,
    pub cover_url: String,
    pub source: String,
    pub is_vip: bool,
    pub size_128: u64,
    pub size_320: u64,
    pub size_flac: u64,
    pub quality_label: String,
    pub reason: String,
    pub preview_source: String,
    pub custom_lrc: String,
    pub local_cache_path: String,
    pub in_library: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AudioCandidate {
    pub label: String,
    pub url: String,
    pub ext: String,
    pub headers: HashMap<String, String>,
    pub source: String,
    pub bitrate_hint: u32,
    pub needs_proxy_cache: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ParsedQqCookie {
    pub raw: String,
    pub kv: HashMap<String, String>,
    pub uin: String,
    pub numeric_uin: String,
    pub key: String,
    pub login_type: String,
    pub has_auth: bool,
    pub masked_uin: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct QqCookieStatusDetail {
    pub uin: String,
    pub vip: bool,
    pub mp3_320: bool,
    pub flac: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct QqCookieCheckResult {
    pub ok: bool,
    pub message: String,
    pub detail: QqCookieStatusDetail,
}

static SOURCE_CONFIG: OnceLock<RwLock<SourcesConfig>> = OnceLock::new();
static QQ_COOKIE_VALID: OnceLock<RwLock<Option<bool>>> = OnceLock::new();
static HTTP_CLIENT: OnceLock<Client> = OnceLock::new();

pub fn http_client() -> &'static Client {
    HTTP_CLIENT.get_or_init(|| {
        Client::builder()
            .user_agent(UA_DESKTOP)
            .timeout(Duration::from_secs(12))
            .connect_timeout(Duration::from_secs(8))
            .build()
            .unwrap_or_else(|_| Client::new())
    })
}

pub fn http_download_client() -> Client {
    Client::builder()
        .user_agent(UA_DESKTOP)
        .timeout(Duration::from_secs(40))
        .connect_timeout(Duration::from_secs(10))
        .build()
        .unwrap_or_else(|_| http_client().clone())
}

fn cfg_lock() -> &'static RwLock<SourcesConfig> {
    SOURCE_CONFIG.get_or_init(|| RwLock::new(SourcesConfig::default()))
}

fn valid_lock() -> &'static RwLock<Option<bool>> {
    QQ_COOKIE_VALID.get_or_init(|| RwLock::new(None))
}

pub fn set_qq_cookie_valid(val: Option<bool>) {
    if let Ok(mut g) = valid_lock().write() {
        *g = val;
    }
}

pub fn get_qq_cookie_valid() -> Option<bool> {
    valid_lock().read().map(|g| *g).unwrap_or(None)
}

pub fn is_qq_vip_active() -> bool {
    let cfg = get_source_config();
    let valid = get_qq_cookie_valid();
    if cfg.qq_cookie.trim().is_empty() || valid == Some(false) {
        return false;
    }
    parse_qq_cookie(&cfg.qq_cookie).has_auth
}

pub fn configure_sources(cfg: &SourcesConfig) -> SourcesConfig {
    let mut merged = SourcesConfig::default();
    let valid_keys = ["qq", "kuwo", "163", "bili"];
    let filtered: Vec<String> = cfg
        .enabled
        .iter()
        .filter(|k| valid_keys.contains(&k.as_str()))
        .cloned()
        .collect();
    if !filtered.is_empty() {
        merged.enabled = filtered;
    }
    merged.qq_cookie = cfg.qq_cookie.trim().to_string();
    let q = cfg.quality.trim().to_lowercase();
    if matches!(q.as_str(), "128" | "320" | "flac") {
        merged.quality = q;
    }
    merged.ffmpeg_path = cfg.ffmpeg_path.trim().to_string();

    if let Ok(mut guard) = cfg_lock().write() {
        let old_ck = guard.qq_cookie.clone();
        *guard = merged.clone();
        if merged.qq_cookie != old_ck {
            set_qq_cookie_valid(None);
        }
    }
    merged
}

pub fn get_source_config() -> SourcesConfig {
    cfg_lock()
        .read()
        .map(|g| g.clone())
        .unwrap_or_else(|_| SourcesConfig::default())
}

pub fn source_label(key: &str) -> &'static str {
    match key {
        "qq" => "QQ音乐",
        "kuwo" => "酷我",
        "163" => "网易云",
        "bili" => "B站",
        _ => "未知",
    }
}

pub fn parse_qq_cookie(cookie_str: &str) -> ParsedQqCookie {
    let mut raw = cookie_str.trim().to_string();
    if raw.to_ascii_lowercase().starts_with("cookie:") {
        raw = raw[7..].trim().to_string();
    }
    raw = raw.replace(['\r', '\n'], "; ").trim().to_string();

    let mut kv: HashMap<String, String> = HashMap::new();
    for part in raw.split(';') {
        let p = part.trim();
        if let Some((k, v)) = p.split_once('=') {
            let kt = k.trim();
            let vt = v.trim();
            if !kt.is_empty() && !vt.is_empty() {
                kv.insert(kt.to_string(), vt.to_string());
            }
        }
    }

    let uin_keys = [
        "uin",
        "qqmusic_uin",
        "musicid",
        "str_musicid",
        "o_cookie",
        "p_uin",
        "music_uin",
        "wxuin",
        "euin",
        "wxopenid",
        "psrf_qqopenid",
    ];
    let mut uin = String::new();
    let mut numeric_uin = String::new();

    for ukey in uin_keys {
        let Some(val) = kv.get(ukey) else { continue };
        let mut norm = val.trim().to_string();
        if (norm.starts_with('o') || norm.starts_with('O'))
            && norm.len() > 1
            && norm[1..].chars().all(|c| c.is_ascii_digit())
        {
            let stripped = norm[1..].trim_start_matches('0');
            norm = if stripped.is_empty() {
                "0".to_string()
            } else {
                stripped.to_string()
            };
        }
        if norm.is_empty() || norm == "0" {
            continue;
        }
        if uin.is_empty() {
            uin = norm.clone();
        }
        if numeric_uin.is_empty() && norm.chars().all(|c| c.is_ascii_digit()) {
            numeric_uin = norm;
        }
        if !uin.is_empty() && !numeric_uin.is_empty() {
            break;
        }
    }

    let mut key = String::new();
    for kname in ["qqmusic_key", "qm_keyst", "musickey", "p_skey", "authst"] {
        if let Some(val) = kv.get(kname) {
            if !val.trim().is_empty() {
                key = val.trim().to_string();
                break;
            }
        }
    }

    let login_type = kv.get("tmeLoginType").cloned().unwrap_or_default();
    let disp_uin = if !numeric_uin.is_empty() {
        &numeric_uin
    } else {
        &uin
    };
    let masked_uin = if disp_uin.is_empty() {
        String::new()
    } else {
        let chars: Vec<char> = disp_uin.chars().collect();
        if chars.len() > 4 {
            let head: String = chars[..2].iter().collect();
            let tail: String = chars[chars.len() - 2..].iter().collect();
            format!("{head}{}{tail}", "*".repeat(chars.len() - 4))
        } else {
            format!("{}{}", chars[0], "*".repeat(chars.len().saturating_sub(1)))
        }
    };

    ParsedQqCookie {
        raw,
        kv,
        has_auth: !key.is_empty() && (!uin.is_empty() || !numeric_uin.is_empty()),
        uin,
        numeric_uin,
        key,
        login_type,
        masked_uin,
    }
}

pub fn find_ffmpeg(custom_path: &str) -> String {
    let cfg_path = get_source_config().ffmpeg_path;
    let mut candidates: Vec<PathBuf> = Vec::new();
    let mut add_cand = |raw: &str| {
        let t = raw.trim();
        if t.is_empty() {
            return;
        }
        let pb = PathBuf::from(t);
        if pb.is_dir() {
            for sub in [PathBuf::from("ffmpeg.exe"), PathBuf::from("bin").join("ffmpeg.exe")] {
                let fp = pb.join(sub);
                if !candidates.contains(&fp) {
                    candidates.push(fp);
                }
            }
        } else if !candidates.contains(&pb) {
            candidates.push(pb);
        }
    };

    add_cand(custom_path);
    add_cand(&cfg_path);
    if let Ok(env_p) = env::var("FFMPEG_PATH") {
        add_cand(&env_p);
    }

    let app_dir = paths::get_app_dir();
    add_cand(&app_dir.join("ffmpeg.exe").to_string_lossy());
    add_cand(&app_dir.join("ffmpeg").join("bin").join("ffmpeg.exe").to_string_lossy());
    add_cand(&app_dir.join("bin").join("ffmpeg.exe").to_string_lossy());

    if let Ok(path_var) = env::var("PATH") {
        for seg in env::split_paths(&path_var) {
            let exe = seg.join("ffmpeg.exe");
            add_cand(&exe.to_string_lossy());
        }
    }

    if let Ok(local) = env::var("LOCALAPPDATA") {
        add_cand(
            &PathBuf::from(local)
                .join("Microsoft")
                .join("WinGet")
                .join("Links")
                .join("ffmpeg.exe")
                .to_string_lossy(),
        );
    }
    for env_k in ["ProgramFiles", "ProgramFiles(x86)"] {
        if let Ok(pf) = env::var(env_k) {
            add_cand(
                &PathBuf::from(pf)
                    .join("ffmpeg")
                    .join("bin")
                    .join("ffmpeg.exe")
                    .to_string_lossy(),
            );
        }
    }
    let sys_drive = env::var("SystemDrive").unwrap_or_else(|_| "C:".to_string());
    add_cand(&format!("{sys_drive}\\ffmpeg\\bin\\ffmpeg.exe"));

    for c in candidates {
        if c.is_file() {
            return c.to_string_lossy().to_string();
        }
    }
    String::new()
}

pub async fn check_qq_cookie_status(cookie_str: &str) -> QqCookieCheckResult {
    let raw_in = cookie_str.trim();
    let is_current_cfg = raw_in == get_source_config().qq_cookie.trim();
    let sync_valid = |val: bool| {
        if is_current_cfg {
            set_qq_cookie_valid(Some(val));
        }
    };

    let info = parse_qq_cookie(cookie_str);
    if !info.has_auth {
        sync_valid(false);
        return QqCookieCheckResult {
            ok: false,
            message: "未检测到有效的 uin 或 qm_keyst / qqmusic_key，请从 y.qq.com 复制完整 Cookie。".to_string(),
            detail: QqCookieStatusDetail {
                uin: info.masked_uin,
                vip: false,
                mp3_320: false,
                flac: false,
            },
        };
    }

    let test_mid = "0039MnYb0qxYhV";
    let test_media = "003Qui1q2u1Zho";
    let mut pairs = match qq::request_vkey(
        test_mid,
        &[format!("M800{test_media}.mp3"), format!("F000{test_media}.flac")],
        &info.raw,
    )
    .await
    {
        Ok(p) => p,
        Err(e) => {
            return QqCookieCheckResult {
                ok: false,
                message: format!("连接 QQ 音乐校验服务失败：{e}"),
                detail: QqCookieStatusDetail {
                    uin: info.masked_uin,
                    vip: false,
                    mp3_320: false,
                    flac: false,
                },
            };
        }
    };

    if pairs.is_empty() {
        if let Ok(p) = qq::request_vkey(test_mid, &[format!("M800{test_media}.mp3")], &info.raw).await {
            pairs = p;
        }
        if pairs.is_empty() {
            if let Ok(p) = qq::request_vkey(test_mid, &[format!("F000{test_media}.flac")], &info.raw).await {
                pairs = p;
            }
        }
    }

    let mut has_320 = false;
    let mut has_flac = false;
    let mut first_url = String::new();
    for (fname, url) in &pairs {
        if first_url.is_empty() {
            first_url = url.clone();
        }
        if fname.starts_with("M800") {
            has_320 = true;
        } else if fname.starts_with("F000") {
            has_flac = true;
        }
    }

    if first_url.is_empty() {
        let extra_tip = if !info.key.starts_with("Q_H_L_") && !info.key.starts_with("W_X_") {
            "检测到当前可能是临时扫码凭据（非长期 Q_H_L_/W_X_ 密钥），"
        } else {
            ""
        };
        sync_valid(false);
        return QqCookieCheckResult {
            ok: false,
            message: format!(
                "账号 {} {}Cookie 已过期或无绿钻/VIP 听歌权限，请重新扫码或切换「手机 QQ / 微信扫码」。",
                info.masked_uin, extra_tip
            ),
            detail: QqCookieStatusDetail {
                uin: info.masked_uin,
                vip: false,
                mp3_320: false,
                flac: false,
            },
        };
    }

    // 轻量 HEAD 二次核验
    if let Ok(resp) = http_client()
        .head(&first_url)
        .header("Referer", "https://y.qq.com/")
        .header("Origin", "https://y.qq.com")
        .header("Cookie", &info.raw)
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
            sync_valid(false);
            return QqCookieCheckResult {
                ok: false,
                message: format!("账号 {} 校验返回异常页面，Cookie 可能已失效。", info.masked_uin),
                detail: QqCookieStatusDetail {
                    uin: info.masked_uin,
                    vip: false,
                    mp3_320: false,
                    flac: false,
                },
            };
        }
        if let Some(clen) = resp.content_length() {
            if clen < 1_000_000 {
                sync_valid(false);
                return QqCookieCheckResult {
                    ok: false,
                    message: format!(
                        "账号 {} 仅返回试听片段（{}KB），请确认绿钻/超级会员有效。",
                        info.masked_uin,
                        clen / 1024
                    ),
                    detail: QqCookieStatusDetail {
                        uin: info.masked_uin,
                        vip: false,
                        mp3_320: false,
                        flac: false,
                    },
                };
            }
        }
    }

    let mut unlocked = Vec::new();
    if has_320 {
        unlocked.push("320k MP3");
    }
    if has_flac {
        unlocked.push("无损 FLAC");
    }
    let unlock_txt = if unlocked.is_empty() {
        "标准音质".to_string()
    } else {
        unlocked.join(" / ")
    };
    sync_valid(true);
    QqCookieCheckResult {
        ok: true,
        message: format!("QQ 音乐会员登录有效（账号 {} · 已解锁 {}）", info.masked_uin, unlock_txt),
        detail: QqCookieStatusDetail {
            uin: info.masked_uin,
            vip: true,
            mp3_320: has_320,
            flac: has_flac,
        },
    }
}

pub async fn search_multi_sources(
    keyword: &str,
    limit: usize,
    sources_override: Option<Vec<String>>,
) -> Result<Vec<OnlineSongItem>, String> {
    let query = keyword.trim();
    if query.is_empty() {
        return Ok(Vec::new());
    }
    let cfg = get_source_config();
    let valid = ["qq", "kuwo", "163", "bili"];
    let mut target_keys: Vec<String> = sources_override
        .unwrap_or_else(|| cfg.enabled.clone())
        .into_iter()
        .filter(|k| valid.contains(&k.as_str()))
        .collect();
    if target_keys.is_empty() {
        target_keys = vec!["qq".into(), "kuwo".into(), "163".into()];
    }

    let has_qq_auth = parse_qq_cookie(&cfg.qq_cookie).has_auth;
    if has_qq_auth && target_keys.iter().any(|k| k == "qq") {
        let mut reordered = vec!["qq".to_string()];
        reordered.extend(target_keys.into_iter().filter(|k| k != "qq"));
        target_keys = reordered;
    }

    let per_limit = if target_keys.len() > 1 {
        ((limit as f64 * 0.6) as usize).clamp(8, 20)
    } else {
        limit
    };

    let mut handles = Vec::new();
    for k in &target_keys {
        let key = k.clone();
        let q = query.to_string();
        handles.push(tokio::spawn(async move {
            let res = match key.as_str() {
                "qq" => qq::search(&q, per_limit).await,
                "kuwo" => kuwo::search(&q, per_limit).await,
                "163" => netease::search(&q, per_limit).await,
                "bili" => bilibili::search(&q, per_limit).await,
                _ => Ok(Vec::new()),
            };
            (key, res)
        }));
    }

    let mut per_source: HashMap<String, Vec<OnlineSongItem>> = HashMap::new();
    let mut errors = Vec::new();
    for h in handles {
        if let Ok((key, res)) = h.await {
            match res {
                Ok(items) => {
                    per_source.insert(key, items);
                }
                Err(e) => {
                    per_source.insert(key.clone(), Vec::new());
                    errors.push(format!("{}源异常: {}", source_label(&key), e));
                }
            }
        }
    }

    let mut merged: Vec<OnlineSongItem> = Vec::new();
    let primary_key = target_keys[0].clone();
    if has_qq_auth && primary_key == "qq" {
        if let Some(plist) = per_source.get_mut("qq") {
            if !plist.is_empty() {
                let take = plist.len().min((limit / 3).max(6));
                merged.extend(plist.drain(..take));
            }
        }
    }

    let mut idx = 0usize;
    while merged.len() < limit {
        let mut added_any = false;
        for k in &target_keys {
            if let Some(lst) = per_source.get(k) {
                if idx < lst.len() {
                    merged.push(lst[idx].clone());
                    added_any = true;
                    if merged.len() >= limit {
                        break;
                    }
                }
            }
        }
        if !added_any {
            break;
        }
        idx += 1;
    }

    if merged.is_empty() && !errors.is_empty() {
        return Err(errors.join("；"));
    }
    merged.truncate(limit);
    Ok(merged)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_parse_qq_cookie() {
        let ck = "Cookie: uin=o012345678; qm_keyst=Q_H_L_abcdef; tmeLoginType=2";
        let parsed = parse_qq_cookie(ck);
        assert!(parsed.has_auth);
        assert_eq!(parsed.numeric_uin, "12345678");
        assert_eq!(parsed.key, "Q_H_L_abcdef");
        assert_eq!(parsed.login_type, "2");
        assert_eq!(parsed.masked_uin, "12****78");
    }
}
