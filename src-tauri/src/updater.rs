use futures_util::StreamExt;
use regex::Regex;
use reqwest::Client;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::error::Error;
use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use crate::paths;

pub const APP_NAME: &str = "车载音乐管家";
pub const APP_VERSION: &str = concat!("v", env!("CARGO_PKG_VERSION"));
pub const GITHUB_OWNER: &str = "qianxiaer";
pub const GITHUB_REPO: &str = "car-music-sync-tool";

pub fn latest_json_url() -> String {
    format!("https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest/download/latest.json")
}

pub fn releases_api_url() -> String {
    format!("https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest")
}

pub fn releases_page_url() -> String {
    format!("https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases")
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ReleaseAsset {
    pub name: String,
    pub url: String,
    pub sha256: String,
    pub size: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ReleaseInfo {
    pub tag_name: String,
    pub version: String,
    pub published_at: String,
    pub notes: String,
    pub html_url: String,
    pub portable: Option<ReleaseAsset>,
    pub installer: Option<ReleaseAsset>,
    pub source: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UpdateCheckResponse {
    pub current_version: String,
    pub install_mode: String,
    pub has_update: bool,
    pub info: ReleaseInfo,
    pub recommended_asset: Option<ReleaseAsset>,
    pub effective_mode: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UpdateProgressEvent {
    pub downloaded: u64,
    pub total: u64,
    pub speed_bps: f64,
    pub status: String,
}

/// 展开 std::error::Error::source() 链，清晰呈现真实网络/代理/IO 根因
pub fn format_error_chain(err: &(dyn Error + 'static)) -> String {
    let mut parts = Vec::new();
    let mut cur: Option<&dyn Error> = Some(err);
    while let Some(e) = cur {
        let msg = e.to_string().trim().to_string();
        if !msg.is_empty() && !parts.contains(&msg) {
            parts.push(msg);
        }
        cur = e.source();
    }
    if parts.is_empty() {
        "未知错误".to_string()
    } else {
        parts.join(" -> ")
    }
}

pub fn normalize_version_tag(ver_str: &str) -> String {
    let raw = ver_str.trim();
    if raw.is_empty() {
        return String::new();
    }
    if raw.starts_with('v') || raw.starts_with('V') {
        format!("v{}", &raw[1..])
    } else {
        format!("v{raw}")
    }
}

pub fn parse_version(ver_str: &str) -> (u64, u64, u64, u8, String) {
    let re = Regex::new(r"^\s*[vV]?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[-+.]?(.*))?\s*$").unwrap();
    let raw = ver_str.trim();
    let Some(caps) = re.captures(raw) else {
        return (0, 0, 0, 0, raw.to_lowercase());
    };
    let maj = caps.get(1).and_then(|m| m.as_str().parse().ok()).unwrap_or(0);
    let min = caps.get(2).and_then(|m| m.as_str().parse().ok()).unwrap_or(0);
    let pat = caps.get(3).and_then(|m| m.as_str().parse().ok()).unwrap_or(0);
    let tail = caps.get(4).map(|m| m.as_str().trim()).unwrap_or("");
    if let Some(stripped) = tail.strip_prefix('-') {
        (maj, min, pat, 0, stripped.to_lowercase())
    } else if !tail.is_empty() && !tail.starts_with('+') {
        (maj, min, pat, 0, tail.to_lowercase())
    } else {
        (maj, min, pat, 1, String::new())
    }
}

pub fn is_newer_version(remote_ver: &str, local_ver: &str) -> bool {
    parse_version(remote_ver) > parse_version(local_ver)
}

/// 识别运行形态：'installer'（含 .installed 或 uninstall.exe 或不可写目录）或 'portable'
pub fn get_install_mode() -> String {
    let app_dir = paths::get_app_dir();
    if app_dir.join(".installed").is_file() || app_dir.join("uninstall.exe").is_file() {
        return "installer".to_string();
    }
    if paths::ensure_writable_dir(&app_dir).is_err() {
        return "installer".to_string();
    }
    "portable".to_string()
}

pub fn select_asset_for_mode(info: &ReleaseInfo, mode: &str) -> (Option<ReleaseAsset>, String) {
    if mode == "installer" {
        if let Some(a) = &info.installer {
            return (Some(a.clone()), "installer".to_string());
        }
        if let Some(a) = &info.portable {
            return (Some(a.clone()), "portable".to_string());
        }
        return (None, "installer".to_string());
    }
    if let Some(a) = &info.portable {
        return (Some(a.clone()), "portable".to_string());
    }
    if let Some(a) = &info.installer {
        return (Some(a.clone()), "installer".to_string());
    }
    (None, "portable".to_string())
}

fn build_updater_client(timeout_secs: u64) -> Result<Client, String> {
    // reqwest 已在 Cargo.toml 显式启用 rustls-tls + system-proxy + http2
    Client::builder()
        .user_agent(format!("CarMusicManager/{APP_VERSION} (+https://github.com/{GITHUB_OWNER}/{GITHUB_REPO})"))
        .connect_timeout(Duration::from_secs(10))
        .timeout(Duration::from_secs(timeout_secs))
        .build()
        .map_err(|e| format!("初始化 HTTP 客户端失败: {}", format_error_chain(&e)))
}

fn parse_sha256_sums(text: &str) -> HashMap<String, String> {
    let re = Regex::new(r"^([a-fA-F0-9]{64})\s+\*?(.+?)\s*$").unwrap();
    let mut map = HashMap::new();
    for line in text.lines() {
        let t = line.trim();
        if let Some(caps) = re.captures(t) {
            let dig = caps[1].to_lowercase();
            let fname = Path::new(caps[2].trim())
                .file_name()
                .map(|n| n.to_string_lossy().to_string())
                .unwrap_or_default();
            if !fname.is_empty() {
                map.insert(fname, dig);
            }
        }
    }
    map
}

fn parse_latest_json(data: &Value) -> Result<ReleaseInfo, String> {
    let tag = data["tag_name"]
        .as_str()
        .or_else(|| data["version"].as_str())
        .unwrap_or("")
        .trim();
    if tag.is_empty() {
        return Err("latest.json 缺少 tag_name/version 字段".to_string());
    }
    let to_asset = |v: &Value| -> Option<ReleaseAsset> {
        let name = v["name"].as_str()?.trim().to_string();
        let url = v["url"].as_str()?.trim().to_string();
        if name.is_empty() || url.is_empty() {
            return None;
        }
        Some(ReleaseAsset {
            name,
            url,
            sha256: v["sha256"].as_str().unwrap_or("").trim().to_lowercase(),
            size: v["size"].as_u64().unwrap_or(0),
        })
    };

    let portable = to_asset(&data["assets"]["portable"]);
    let installer = to_asset(&data["assets"]["installer"]);
    if portable.is_none() && installer.is_none() {
        return Err("latest.json 未包含可用的 Windows 更新包资产".to_string());
    }

    Ok(ReleaseInfo {
        tag_name: normalize_version_tag(tag),
        version: tag.to_string(),
        published_at: data["published_at"].as_str().unwrap_or("").trim().to_string(),
        notes: data["notes"].as_str().unwrap_or("").trim().to_string(),
        html_url: data["html_url"]
            .as_str()
            .filter(|s| !s.trim().is_empty())
            .unwrap_or(&releases_page_url())
            .to_string(),
        portable,
        installer,
        source: "latest.json".to_string(),
    })
}

async fn parse_github_api_release(client: &Client, data: &Value) -> Result<ReleaseInfo, String> {
    let tag = data["tag_name"].as_str().unwrap_or("").trim();
    if tag.is_empty() {
        return Err("GitHub Releases 尚未发布任何有效标签".to_string());
    }
    let Some(raw_assets) = data["assets"].as_array() else {
        return Err("最新 Release 中未找到资产列表".to_string());
    };

    let mut sums_map = HashMap::new();
    for item in raw_assets {
        let name = item["name"].as_str().unwrap_or("").trim();
        if name.eq_ignore_ascii_case("SHA256SUMS.txt") {
            if let Some(sums_url) = item["browser_download_url"].as_str() {
                if let Ok(resp) = client.get(sums_url).send().await {
                    if let Ok(txt) = resp.text().await {
                        sums_map = parse_sha256_sums(&txt);
                    }
                }
            }
            break;
        }
    }

    let mut portable: Option<ReleaseAsset> = None;
    let mut installer: Option<ReleaseAsset> = None;
    for item in raw_assets {
        let name = item["name"].as_str().unwrap_or("").trim().to_string();
        let url = item["browser_download_url"].as_str().unwrap_or("").trim().to_string();
        if name.is_empty() || url.is_empty() {
            continue;
        }
        let lname = name.to_lowercase();
        let asset = ReleaseAsset {
            sha256: sums_map.get(&name).cloned().unwrap_or_default(),
            size: item["size"].as_u64().unwrap_or(0),
            name,
            url,
        };
        if lname.ends_with("-portable.exe") || (lname.contains("portable") && lname.ends_with(".exe")) {
            portable = Some(asset);
        } else if lname.ends_with("-setup.exe") || lname.ends_with("installer.exe") || lname.ends_with(".msi") {
            installer = Some(asset);
        }
    }

    if portable.is_none() && installer.is_none() {
        for item in raw_assets {
            let name = item["name"].as_str().unwrap_or("").trim().to_string();
            let url = item["browser_download_url"].as_str().unwrap_or("").trim().to_string();
            if name.to_lowercase().ends_with(".exe") && !url.is_empty() {
                portable = Some(ReleaseAsset {
                    sha256: sums_map.get(&name).cloned().unwrap_or_default(),
                    size: item["size"].as_u64().unwrap_or(0),
                    name,
                    url,
                });
                break;
            }
        }
    }

    if portable.is_none() && installer.is_none() {
        return Err("最新 Release 中未找到 Windows .exe 产物".to_string());
    }

    Ok(ReleaseInfo {
        tag_name: normalize_version_tag(tag),
        version: tag.to_string(),
        published_at: data["published_at"].as_str().unwrap_or("").trim().to_string(),
        notes: data["body"].as_str().unwrap_or("").trim().to_string(),
        html_url: data["html_url"]
            .as_str()
            .filter(|s| !s.trim().is_empty())
            .unwrap_or(&releases_page_url())
            .to_string(),
        portable,
        installer,
        source: "github-api".to_string(),
    })
}

pub async fn fetch_latest_release() -> Result<ReleaseInfo, String> {
    let client = build_updater_client(15)?;
    let mut errors = Vec::new();

    match client
        .get(latest_json_url())
        .header("Accept", "application/json,*/*")
        .header("Cache-Control", "no-cache")
        .send()
        .await
    {
        Ok(resp) => match resp.error_for_status() {
            Ok(ok_resp) => match ok_resp.text().await {
                Ok(txt) => {
                    let clean = txt.trim_start_matches('\u{feff}');
                    match serde_json::from_str::<Value>(clean).and_then(|v| {
                        parse_latest_json(&v).map_err(|e| serde_json::Error::io(std::io::Error::other(e)))
                    }) {
                        Ok(info) => return Ok(info),
                        Err(e) => errors.push(format!("latest.json 解析失败: {e}")),
                    }
                }
                Err(e) => errors.push(format!("latest.json 读取失败: {}", format_error_chain(&e))),
            },
            Err(e) => errors.push(format!("latest.json HTTP 错误: {}", format_error_chain(&e))),
        },
        Err(e) => errors.push(format!("latest.json 请求失败: {}", format_error_chain(&e))),
    }

    match client
        .get(releases_api_url())
        .header("Accept", "application/vnd.github+json")
        .send()
        .await
    {
        Ok(resp) => match resp.error_for_status() {
            Ok(ok_resp) => match ok_resp.json::<Value>().await {
                Ok(val) => match parse_github_api_release(&client, &val).await {
                    Ok(info) => return Ok(info),
                    Err(e) => errors.push(format!("GitHub API 解析失败: {e}")),
                },
                Err(e) => errors.push(format!("GitHub API JSON 失败: {}", format_error_chain(&e))),
            },
            Err(e) => errors.push(format!("GitHub API HTTP 错误: {}", format_error_chain(&e))),
        },
        Err(e) => errors.push(format!("GitHub API 请求失败: {}", format_error_chain(&e))),
    }

    Err(errors.join("；"))
}

pub fn compute_sha256(path: &Path) -> Result<String, String> {
    let mut f = File::open(path).map_err(|e| format!("打开文件失败: {e}"))?;
    let mut hasher = Sha256::new();
    let mut buf = vec![0u8; 1024 * 1024];
    loop {
        let n = f.read(&mut buf).map_err(|e| format!("读取文件失败: {e}"))?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(hex::encode(hasher.finalize()))
}

#[cfg(windows)]
pub fn read_pe_file_version(path: &Path) -> Option<(u16, u16, u16, u16)> {
    use std::ffi::c_void;
    use std::os::windows::ffi::OsStrExt;

    #[repr(C)]
    struct VsFixedFileInfo {
        dw_signature: u32,
        dw_struc_version: u32,
        dw_file_version_ms: u32,
        dw_file_version_ls: u32,
        dw_product_version_ms: u32,
        dw_product_version_ls: u32,
        dw_file_flags_mask: u32,
        dw_file_flags: u32,
        dw_file_os: u32,
        dw_file_type: u32,
        dw_file_subtype: u32,
        dw_file_date_ms: u32,
        dw_file_date_ls: u32,
    }

    #[link(name = "version")]
    extern "system" {
        fn GetFileVersionInfoSizeW(lptstrFilename: *const u16, lpdwHandle: *mut u32) -> u32;
        fn GetFileVersionInfoW(
            lptstrFilename: *const u16,
            dwHandle: u32,
            dwLen: u32,
            lpData: *mut c_void,
        ) -> i32;
        fn VerQueryValueW(
            pBlock: *const c_void,
            lpSubBlock: *const u16,
            lplpBuffer: *mut *const c_void,
            puLen: *mut u32,
        ) -> i32;
    }

    if !path.is_file() {
        return None;
    }
    let wpath: Vec<u16> = path.as_os_str().encode_wide().chain(std::iter::once(0)).collect();
    let mut handle: u32 = 0;
    let size = unsafe { GetFileVersionInfoSizeW(wpath.as_ptr(), &mut handle) };
    if size == 0 {
        return None;
    }
    let mut buf = vec![0u8; size as usize];
    let ok = unsafe {
        GetFileVersionInfoW(wpath.as_ptr(), 0, size, buf.as_mut_ptr() as *mut c_void)
    };
    if ok == 0 {
        return None;
    }
    let root_query: [u16; 2] = [b'\\' as u16, 0];
    let mut ptr: *const c_void = std::ptr::null();
    let mut len: u32 = 0;
    let ok_q = unsafe {
        VerQueryValueW(
            buf.as_ptr() as *const c_void,
            root_query.as_ptr(),
            &mut ptr,
            &mut len,
        )
    };
    if ok_q == 0 || ptr.is_null() || (len as usize) < std::mem::size_of::<VsFixedFileInfo>() {
        return None;
    }
    let info = unsafe { &*(ptr as *const VsFixedFileInfo) };
    if info.dw_signature != 0xFEEF04BD {
        return None;
    }
    let maj = ((info.dw_file_version_ms >> 16) & 0xFFFF) as u16;
    let min = (info.dw_file_version_ms & 0xFFFF) as u16;
    let pat = ((info.dw_file_version_ls >> 16) & 0xFFFF) as u16;
    let bld = (info.dw_file_version_ls & 0xFFFF) as u16;
    Some((maj, min, pat, bld))
}

#[cfg(not(windows))]
pub fn read_pe_file_version(_path: &Path) -> Option<(u16, u16, u16, u16)> {
    None
}

pub fn verify_downloaded_asset(
    path: &Path,
    expected_sha256: &str,
    expected_size: u64,
    expected_version: &str,
    min_size: u64,
) -> Result<(), String> {
    if !path.is_file() {
        return Err("下载文件不存在".to_string());
    }
    let actual_size = fs::metadata(path).map(|m| m.len()).unwrap_or(0);
    if min_size > 0 && actual_size < min_size {
        return Err(format!("文件体积异常偏小（{actual_size} 字节）"));
    }
    if expected_size > 0 && actual_size != expected_size {
        return Err(format!(
            "文件大小校验失败：期望 {expected_size} 字节，实际 {actual_size} 字节"
        ));
    }

    {
        let mut f = File::open(path).map_err(|e| format!("读取更新文件失败: {e}"))?;
        let mut magic = [0u8; 2];
        f.read_exact(&mut magic)
            .map_err(|e| format!("读取更新文件头失败: {e}"))?;
        if &magic != b"MZ" {
            return Err("文件不是有效的 Windows 可执行程序（缺少 MZ 头）".to_string());
        }
    }

    let exp_hash = expected_sha256.trim().to_lowercase();
    if !exp_hash.is_empty() {
        let actual_hash = compute_sha256(path)?;
        if actual_hash != exp_hash {
            return Err(format!(
                "SHA256 校验不匹配（期望 {}…，实际 {}…）",
                &exp_hash.chars().take(12).collect::<String>(),
                &actual_hash.chars().take(12).collect::<String>()
            ));
        }
    }

    if !expected_version.trim().is_empty() {
        if let Some(pe_ver) = read_pe_file_version(path) {
            let (emaj, emin, epat, _, _) = parse_version(expected_version);
            if (pe_ver.0 as u64, pe_ver.1 as u64, pe_ver.2 as u64) != (emaj, emin, epat) {
                return Err(format!(
                    "PE 版本校验不匹配：期望 {emaj}.{emin}.{epat}，实际 {}.{}.{}",
                    pe_ver.0, pe_ver.1, pe_ver.2
                ));
            }
        }
    }

    Ok(())
}

pub fn get_update_cache_dir() -> PathBuf {
    let d = paths::get_data_dir().join("updates");
    let _ = fs::create_dir_all(&d);
    d
}

fn safe_filename(name: &str) -> String {
    let base = Path::new(name)
        .file_name()
        .map(|n| n.to_string_lossy().to_string())
        .unwrap_or_default();
    let clean: String = base
        .chars()
        .map(|c| {
            if matches!(c, '\\' | '/' | ':' | '*' | '?' | '"' | '<' | '>' | '|') {
                '_'
            } else {
                c
            }
        })
        .collect();
    if clean.trim().is_empty() {
        "update_package.exe".to_string()
    } else {
        clean
    }
}

pub async fn download_release_asset<F>(
    asset: &ReleaseAsset,
    target_version: &str,
    cancel_flag: &AtomicBool,
    min_size: u64,
    mut progress_cb: F,
) -> Result<PathBuf, String>
where
    F: FnMut(u64, u64, f64, &str),
{
    if asset.url.trim().is_empty() {
        return Err("更新下载地址为空".to_string());
    }
    let tag_dir = if target_version.trim().is_empty() {
        "latest".to_string()
    } else {
        normalize_version_tag(target_version)
    };
    let ver_dir = get_update_cache_dir().join(tag_dir);
    fs::create_dir_all(&ver_dir).map_err(|e| format!("创建更新缓存目录失败: {e}"))?;

    let final_path = ver_dir.join(safe_filename(&asset.name));
    let part_path = PathBuf::from(format!("{}.part", final_path.to_string_lossy()));

    // 已缓存且校验通过时直接复用（重启失败免重下）
    if final_path.is_file() {
        if verify_downloaded_asset(&final_path, &asset.sha256, asset.size, target_version, min_size).is_ok() {
            let sz = fs::metadata(&final_path).map(|m| m.len()).unwrap_or(0);
            progress_cb(sz, asset.size.max(sz), 0.0, "已命中本地已校验更新包");
            return Ok(final_path);
        }
        let _ = fs::remove_file(&final_path);
    }

    if part_path.exists() {
        let _ = fs::remove_file(&part_path);
    }

    let client = build_updater_client(60)?;
    let resp = client
        .get(&asset.url)
        .header("Accept", "application/octet-stream,*/*")
        .send()
        .await
        .map_err(|e| format!("下载请求失败: {}", format_error_chain(&e)))?
        .error_for_status()
        .map_err(|e| format!("下载服务器返回错误: {}", format_error_chain(&e)))?;

    let total = resp.content_length().unwrap_or(asset.size);
    let mut downloaded = 0u64;
    let started = Instant::now();
    let mut last_emit = Instant::now();

    let dl_res = async {
        let mut f = File::create(&part_path).map_err(|e| format!("创建临时下载文件失败: {e}"))?;
        let mut stream = resp.bytes_stream();
        while let Some(chunk_res) = stream.next().await {
            if cancel_flag.load(Ordering::Relaxed) {
                return Err("CANCELLED".to_string());
            }
            let chunk = chunk_res.map_err(|e| format!("读取下载流失败: {}", format_error_chain(&e)))?;
            f.write_all(&chunk).map_err(|e| format!("写入临时文件失败: {e}"))?;
            downloaded = downloaded.saturating_add(chunk.len() as u64);

            if last_emit.elapsed() >= Duration::from_millis(80) || (total > 0 && downloaded >= total) {
                let elapsed = started.elapsed().as_secs_f64().max(0.001);
                progress_cb(downloaded, total, downloaded as f64 / elapsed, "正在下载更新包...");
                last_emit = Instant::now();
            }
        }
        f.flush().map_err(|e| format!("刷新磁盘失败: {e}"))?;
        Ok(())
    }
    .await;

    if let Err(err) = dl_res {
        let _ = fs::remove_file(&part_path);
        return Err(err);
    }

    if cancel_flag.load(Ordering::Relaxed) {
        let _ = fs::remove_file(&part_path);
        return Err("CANCELLED".to_string());
    }

    progress_cb(downloaded, total, 0.0, "正在校验 SHA256 与文件完整性...");
    if let Err(err) = verify_downloaded_asset(&part_path, &asset.sha256, asset.size, target_version, min_size) {
        let _ = fs::remove_file(&part_path);
        return Err(format!("更新包校验未通过：{err}"));
    }

    if fs::rename(&part_path, &final_path).is_err() {
        fs::copy(&part_path, &final_path).map_err(|e| format!("移动已校验更新包失败: {e}"))?;
        let _ = fs::remove_file(&part_path);
    }
    let elapsed = started.elapsed().as_secs_f64().max(0.001);
    let final_sz = fs::metadata(&final_path).map(|m| m.len()).unwrap_or(downloaded);
    progress_cb(
        final_sz,
        asset.size.max(final_sz),
        final_sz as f64 / elapsed,
        "校验通过，准备切换新版本...",
    );
    Ok(final_path)
}

fn spawn_detached_no_window(exe: &Path, args: &[&str], cwd: &Path) -> Result<(), String> {
    let mut cmd = Command::new(exe);
    cmd.args(args).current_dir(cwd);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x08000000;
        const DETACHED_PROCESS: u32 = 0x00000008;
        const CREATE_NEW_PROCESS_GROUP: u32 = 0x00000200;
        cmd.creation_flags(CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP);
    }
    cmd.spawn()
        .map(|_| ())
        .map_err(|e| format!("启动进程失败: {}", format_error_chain(&e)))
}

pub fn apply_portable_update_and_launch_with<F>(
    downloaded_exe: &Path,
    current_exe: &Path,
    current_pid: u32,
    mut launcher: F,
) -> Result<(), String>
where
    F: FnMut(&Path, &[&str], &Path) -> Result<(), String>,
{
    if !downloaded_exe.is_file() {
        return Err("已下载的新版本文件不存在，请重新检查更新。".to_string());
    }
    if !current_exe.is_file() {
        return Err(format!("未找到当前运行程序路径：{}", current_exe.display()));
    }
    let target_dir = current_exe
        .parent()
        .ok_or_else(|| "无法识别当前程序目录".to_string())?;
    paths::ensure_writable_dir(target_dir)
        .map_err(|e| format!("程序所在目录不可写（{}）：{e}", target_dir.display()))?;

    let staged_new = PathBuf::from(format!("{}.new.tmp", current_exe.to_string_lossy()));
    let mut backup_old = PathBuf::from(format!("{}.old", current_exe.to_string_lossy()));
    if backup_old.exists() && fs::remove_file(&backup_old).is_err() {
        let ts = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs();
        backup_old = PathBuf::from(format!("{}.{current_pid}.{ts}.old", current_exe.to_string_lossy()));
    }

    if let Err(e) = fs::copy(downloaded_exe, &staged_new) {
        let _ = fs::remove_file(&staged_new);
        return Err(format!("准备更新文件失败：{e}"));
    }
    let src_sz = fs::metadata(downloaded_exe).map(|m| m.len()).unwrap_or(0);
    let stg_sz = fs::metadata(&staged_new).map(|m| m.len()).unwrap_or(1);
    if src_sz != stg_sz {
        let _ = fs::remove_file(&staged_new);
        return Err("复制新程序到目标目录后文件大小不一致".to_string());
    }

    if let Err(e) = fs::rename(current_exe, &backup_old) {
        let _ = fs::remove_file(&staged_new);
        return Err(format!("备份当前程序失败：{e}"));
    }

    let rollback = |reason: String| -> Result<(), String> {
        if current_exe.exists() {
            let _ = fs::remove_file(current_exe);
        }
        let rb_note = match fs::rename(&backup_old, current_exe) {
            Ok(()) => "已自动回滚至原版本".to_string(),
            Err(re) => format!("回滚失败（备份位于 {}）：{re}", backup_old.display()),
        };
        let _ = fs::remove_file(&staged_new);
        Err(format!("{reason}（{rb_note}）"))
    };

    if let Err(e) = fs::rename(&staged_new, current_exe) {
        return rollback(format!("替换为新版本文件失败：{e}"));
    }

    let pid_str = current_pid.to_string();
    if let Err(e) = launcher(current_exe, &["--wait-pid", &pid_str], target_dir) {
        return rollback(format!("启动新版本失败：{e}"));
    }
    Ok(())
}

pub fn apply_portable_update_and_launch(downloaded_exe: &Path) -> Result<(), String> {
    let cur = std::env::current_exe().map_err(|e| format!("获取当前程序路径失败: {e}"))?;
    apply_portable_update_and_launch_with(
        downloaded_exe,
        &cur,
        std::process::id(),
        spawn_detached_no_window,
    )
}

pub fn apply_installer_update_and_launch(downloaded_installer: &Path) -> Result<(), String> {
    if !downloaded_installer.is_file() {
        return Err("未找到已下载的安装包文件。".to_string());
    }
    let inst_dir = downloaded_installer
        .parent()
        .unwrap_or_else(|| Path::new("."));
    match spawn_detached_no_window(downloaded_installer, &["/S"], inst_dir) {
        Ok(()) => Ok(()),
        Err(err) => {
            #[cfg(windows)]
            {
                if err.contains("740") {
                    use std::os::windows::ffi::OsStrExt;
                    use windows_sys::Win32::UI::Shell::ShellExecuteW;
                    let w_op: Vec<u16> = "runas\0".encode_utf16().collect();
                    let w_file: Vec<u16> = downloaded_installer
                        .as_os_str()
                        .encode_wide()
                        .chain(std::iter::once(0))
                        .collect();
                    let w_args: Vec<u16> = "/S\0".encode_utf16().collect();
                    let w_dir: Vec<u16> = inst_dir
                        .as_os_str()
                        .encode_wide()
                        .chain(std::iter::once(0))
                        .collect();
                    let ret = unsafe {
                        ShellExecuteW(
                            std::ptr::null_mut(),
                            w_op.as_ptr(),
                            w_file.as_ptr(),
                            w_args.as_ptr(),
                            w_dir.as_ptr(),
                            0,
                        )
                    };
                    if (ret as isize) > 32 {
                        return Ok(());
                    }
                    return Err(format!("请求管理员权限启动安装程序失败（返回 {}）。", ret as isize));
                }
            }
            Err(err)
        }
    }
}

pub fn parse_wait_pid_from_args<I, S>(args: I) -> u32
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let mut iter = args.into_iter();
    while let Some(tok) = iter.next() {
        let s = tok.as_ref();
        if s == "--wait-pid" {
            if let Some(nxt) = iter.next() {
                return nxt.as_ref().parse::<u32>().unwrap_or(0);
            }
            return 0;
        }
        if let Some(rhs) = s.strip_prefix("--wait-pid=") {
            return rhs.parse::<u32>().unwrap_or(0);
        }
    }
    0
}

/// 在初始化单实例锁前同步等待旧进程退出，防止新实例被误杀；过滤 0 与自身 PID 防自锁
pub fn wait_for_parent_exit(pid: u32, timeout_secs: f64) -> bool {
    if pid == 0 || pid == std::process::id() {
        return true;
    }
    #[cfg(windows)]
    {
        use windows_sys::Win32::Foundation::{CloseHandle, WAIT_OBJECT_0, WAIT_TIMEOUT};
        use windows_sys::Win32::System::Threading::{OpenProcess, WaitForSingleObject};
        const SYNCHRONIZE: u32 = 0x0010_0000;
        let handle = unsafe { OpenProcess(SYNCHRONIZE, 0, pid) };
        if handle.is_null() {
            return true;
        }
        let ms = (timeout_secs * 1000.0).max(100.0) as u32;
        let res = unsafe { WaitForSingleObject(handle, ms) };
        unsafe { CloseHandle(handle) };
        return res == WAIT_OBJECT_0 || res != WAIT_TIMEOUT;
    }
    #[cfg(not(windows))]
    {
        let _ = timeout_secs;
        true
    }
}

pub fn cleanup_old_update_artifacts(app_dir: &Path, keep_version: &str) {
    if app_dir.is_dir() {
        if let Ok(entries) = fs::read_dir(app_dir) {
            for ent in entries.flatten() {
                let p = ent.path();
                if p.is_file() {
                    let lname = ent.file_name().to_string_lossy().to_lowercase();
                    if lname.contains(".exe.old") || lname.ends_with(".old") || lname.ends_with(".new.tmp") {
                        let _ = fs::remove_file(&p);
                    }
                }
            }
        }
    }
    let cache_root = paths::get_data_dir().join("updates");
    if cache_root.is_dir() {
        let keep_ver = parse_version(keep_version);
        if let Ok(entries) = fs::read_dir(&cache_root) {
            for ent in entries.flatten() {
                let p = ent.path();
                if p.is_dir() {
                    let name = ent.file_name().to_string_lossy().to_string();
                    if parse_version(&name) <= keep_ver {
                        let _ = fs::remove_dir_all(&p);
                    }
                }
            }
        }
    }
}

pub fn cleanup_old_update_artifacts_async() {
    let app_dir = paths::get_app_dir();
    std::thread::Builder::new()
        .name("UpdateCleanupThread".to_string())
        .spawn(move || cleanup_old_update_artifacts(&app_dir, APP_VERSION))
        .ok();
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_version_parse_and_compare() {
        assert!(is_newer_version("v3.0.0", "v2.4.0"));
        assert!(is_newer_version("3.1.0", "v3.0.0"));
        assert!(!is_newer_version("v3.0.0", "v3.0.0"));
        assert!(!is_newer_version("v3.0.0-beta.1", "v3.0.0"));
        assert!(is_newer_version("v3.0.0", "v3.0.0-beta.1"));
    }

    #[test]
    fn test_error_chain() {
        let e = std::io::Error::new(std::io::ErrorKind::TimedOut, "代理连接超时");
        let s = format_error_chain(&e);
        assert!(s.contains("代理连接超时"));
    }

    #[test]
    fn test_wait_pid_and_self_guard() {
        assert_eq!(parse_wait_pid_from_args(["app.exe", "--wait-pid", "1234"]), 1234);
        assert_eq!(parse_wait_pid_from_args(["--wait-pid=5678"]), 5678);
        assert_eq!(parse_wait_pid_from_args(["--wait-pid", "bad"]), 0);
        assert!(wait_for_parent_exit(0, 0.2));
        assert!(wait_for_parent_exit(std::process::id(), 0.2));
        assert!(wait_for_parent_exit(99999999, 0.2));
    }

    #[test]
    fn test_verify_asset_and_pe_reader() {
        let tmp = std::env::temp_dir().join(format!("cmm_upd_test_{}", uuid::Uuid::new_v4().simple()));
        fs::create_dir_all(&tmp).unwrap();
        let pkg = tmp.join("pkg.exe");
        let mut content = b"MZ".to_vec();
        content.extend(vec![0x90u8; 2048]);
        fs::write(&pkg, &content).unwrap();

        let sha = compute_sha256(&pkg).unwrap();
        assert!(verify_downloaded_asset(&pkg, &sha, content.len() as u64, "", 1024).is_ok());
        assert!(verify_downloaded_asset(&pkg, &"0".repeat(64), content.len() as u64, "", 1024).is_err());

        let bad_mz = tmp.join("bad.exe");
        fs::write(&bad_mz, vec![b'X'; 2048]).unwrap();
        assert!(verify_downloaded_asset(&bad_mz, "", 0, "", 1024).is_err());

        #[cfg(windows)]
        {
            let notepad = Path::new(r"C:\Windows\System32\notepad.exe");
            if notepad.is_file() {
                assert!(read_pe_file_version(notepad).is_some());
            }
        }
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn test_portable_apply_and_rollback() {
        let tmp = std::env::temp_dir().join(format!("cmm_swap_test_{}", uuid::Uuid::new_v4().simple()));
        let app_dir = tmp.join("app");
        fs::create_dir_all(&app_dir).unwrap();
        let cur = app_dir.join("app.exe");
        let new_pkg = tmp.join("new.exe");
        fs::write(&cur, b"MZ_OLD_V1").unwrap();
        fs::write(&new_pkg, b"MZ_NEW_V2").unwrap();

        // 1. 拉起失败必须自动回滚
        let err = apply_portable_update_and_launch_with(&new_pkg, &cur, 4321, |_, _, _| {
            Err("模拟拉起失败".to_string())
        })
        .unwrap_err();
        assert!(err.contains("回滚"), "{err}");
        assert_eq!(fs::read(&cur).unwrap(), b"MZ_OLD_V1");

        // 2. 拉起成功并传递 --wait-pid
        let mut captured_args: Vec<String> = Vec::new();
        apply_portable_update_and_launch_with(&new_pkg, &cur, 4321, |_, args, _| {
            captured_args = args.iter().map(|s| s.to_string()).collect();
            Ok(())
        })
        .unwrap();
        assert_eq!(fs::read(&cur).unwrap(), b"MZ_NEW_V2");
        assert_eq!(captured_args, vec!["--wait-pid", "4321"]);

        let _ = fs::remove_dir_all(&tmp);
    }
}
