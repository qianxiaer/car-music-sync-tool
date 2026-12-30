use std::env;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::RwLock;

pub const APP_DIR_NAME: &str = "CarMusicManager";
pub const DEFAULT_USB_SUBFOLDER: &str = "CarMusic";

static PREVIEW_CACHE_DIR: RwLock<String> = RwLock::new(String::new());

pub fn default_remote_dir() -> String {
    let val = env::var("CAR_MUSIC_REMOTE_DIR").unwrap_or_default();
    let trimmed = val.trim().to_string();
    if trimmed.is_empty() {
        "/www/wwwroot/music".to_string()
    } else {
        trimmed
    }
}

/// 获取程序运行根目录（可执行文件所在目录）
pub fn get_app_dir() -> PathBuf {
    if let Ok(exe) = env::current_exe() {
        if let Some(parent) = exe.parent() {
            return parent.to_path_buf();
        }
    }
    env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

/// 检测是否处于绿色便携模式（同目录存在 portable.flag 或 config.json）
pub fn is_portable_mode() -> bool {
    let app_dir = get_app_dir();
    app_dir.join("portable.flag").is_file() || app_dir.join("config.json").is_file()
}

/// 检查目录是否可创建且具备真实读写权限
pub fn ensure_writable_dir(path: &Path) -> Result<(), String> {
    let raw = path.to_string_lossy();
    if raw.trim().is_empty() {
        return Err("目录路径为空".to_string());
    }
    fs::create_dir_all(path).map_err(|e| format!("{e}"))?;
    if !path.is_dir() {
        return Err(format!("路径不是有效文件夹: {}", path.display()));
    }
    let probe_name = format!(
        ".write_probe_{}_{}.tmp",
        std::process::id(),
        &uuid::Uuid::new_v4().simple().to_string()[..8]
    );
    let probe_path = path.join(probe_name);
    let write_res = (|| -> std::io::Result<()> {
        let mut f = OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(true)
            .open(&probe_path)?;
        f.write_all(b"ok")?;
        Ok(())
    })();
    if probe_path.exists() {
        let _ = fs::remove_file(&probe_path);
    }
    write_res.map_err(|e| format!("{e}"))
}

fn appdata_dir_candidate() -> PathBuf {
    if let Ok(appdata) = env::var("APPDATA") {
        let t = appdata.trim();
        if !t.is_empty() {
            return PathBuf::from(t).join(APP_DIR_NAME);
        }
    }
    if let Some(cfg_dir) = dirs::config_dir() {
        return cfg_dir.join(APP_DIR_NAME);
    }
    dirs::home_dir()
        .unwrap_or_else(env::temp_dir)
        .join(format!(".{APP_DIR_NAME}"))
}

/// 获取应用配置、黑名单、缓存与日志存放目录
pub fn get_data_dir() -> PathBuf {
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Ok(env_dir) = env::var("CAR_MUSIC_DATA_DIR") {
        let t = env_dir.trim();
        if !t.is_empty() {
            candidates.push(PathBuf::from(t));
        }
    }

    let app_dir = get_app_dir();
    if app_dir.join("config.json").is_file() {
        candidates.push(app_dir);
    } else if app_dir.join("portable.flag").is_file() {
        candidates.push(app_dir.join("data"));
    }

    candidates.push(appdata_dir_candidate());
    candidates.push(env::temp_dir().join(APP_DIR_NAME));

    for cand in &candidates {
        if ensure_writable_dir(cand).is_ok() {
            return cand.clone();
        }
    }
    let fallback = candidates.pop().unwrap_or_else(|| env::temp_dir().join(APP_DIR_NAME));
    let _ = fs::create_dir_all(&fallback);
    fallback
}

/// 获取当前机器可用的默认本地曲库目录
pub fn get_default_library_dir() -> PathBuf {
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Ok(env_lib) = env::var("CAR_MUSIC_LIBRARY_DIR") {
        let t = env_lib.trim();
        if !t.is_empty() {
            candidates.push(PathBuf::from(t));
        }
    }

    let app_dir = get_app_dir();
    let app_music = app_dir.join("music");
    if is_portable_mode() || app_music.is_dir() {
        candidates.push(app_music);
    }

    if let Some(audio_dir) = dirs::audio_dir() {
        candidates.push(audio_dir.join("MP3"));
    } else if let Some(home) = dirs::home_dir() {
        candidates.push(home.join("Music").join("MP3"));
    }

    candidates.push(get_data_dir().join("library"));

    for cand in &candidates {
        if ensure_writable_dir(cand).is_ok() {
            return cand.clone();
        }
    }
    candidates.pop().unwrap_or_else(|| get_data_dir().join("library"))
}

fn norm_path_str(p: &Path) -> String {
    let abs = if p.is_absolute() {
        p.to_path_buf()
    } else {
        env::current_dir().unwrap_or_default().join(p)
    };
    let s = abs.to_string_lossy().to_string();
    #[cfg(windows)]
    {
        s.to_lowercase()
    }
    #[cfg(not(windows))]
    {
        s
    }
}

/// 解析最终生效的曲库目录，并在配置路径无效或无写入权限时自动回退
pub fn resolve_library_dir(configured_dir: &str) -> (PathBuf, bool, String) {
    if let Ok(env_lib) = env::var("CAR_MUSIC_LIBRARY_DIR") {
        let t = env_lib.trim();
        if !t.is_empty() {
            let env_path = PathBuf::from(t);
            if ensure_writable_dir(&env_path).is_ok() {
                let changed = if configured_dir.trim().is_empty() {
                    true
                } else {
                    norm_path_str(&env_path) != norm_path_str(Path::new(configured_dir.trim()))
                };
                return (
                    env_path.clone(),
                    changed,
                    format!("已使用环境变量 CAR_MUSIC_LIBRARY_DIR: {}", env_path.display()),
                );
            }
        }
    }

    let cfg_trim = configured_dir.trim();
    if !cfg_trim.is_empty() {
        let cfg_path = PathBuf::from(cfg_trim);
        match ensure_writable_dir(&cfg_path) {
            Ok(()) => return (cfg_path, false, String::new()),
            Err(err) => {
                let fallback = get_default_library_dir();
                return (
                    fallback.clone(),
                    true,
                    format!(
                        "原曲库目录不可写（{} : {}），已自动切换至: {}",
                        cfg_trim,
                        err,
                        fallback.display()
                    ),
                );
            }
        }
    }

    let fallback = get_default_library_dir();
    let msg = format!("未配置曲库目录，已自动设置为: {}", fallback.display());
    (fallback, true, msg)
}

pub fn set_preview_cache_dir(path: &str) {
    if let Ok(mut guard) = PREVIEW_CACHE_DIR.write() {
        *guard = path.trim().to_string();
    }
}

pub fn get_preview_cache_dir(custom_dir: &str) -> PathBuf {
    let runtime_dir = PREVIEW_CACHE_DIR
        .read()
        .map(|g| g.clone())
        .unwrap_or_default();
    let env_cache = env::var("CAR_MUSIC_CACHE_DIR").unwrap_or_default();

    let raw_candidates = [
        custom_dir.trim().to_string(),
        runtime_dir,
        env_cache.trim().to_string(),
        env::temp_dir()
            .join("CarMusicManagerPreview")
            .to_string_lossy()
            .to_string(),
        get_data_dir()
            .join("preview_cache")
            .to_string_lossy()
            .to_string(),
    ];

    let mut seen: Vec<PathBuf> = Vec::new();
    for raw in raw_candidates {
        if raw.is_empty() {
            continue;
        }
        let pb = PathBuf::from(raw);
        if !seen.contains(&pb) {
            seen.push(pb);
        }
    }

    for cand in &seen {
        if ensure_writable_dir(cand).is_ok() {
            return cand.clone();
        }
    }
    let fallback = seen.pop().unwrap_or_else(|| get_data_dir().join("preview_cache"));
    let _ = fs::create_dir_all(&fallback);
    fallback
}

/// 清洗 U 盘同步子目录名称，剔除非法路径字符并保障非空
pub fn sanitize_subfolder_name(name: Option<&str>) -> String {
    let raw = name.unwrap_or("").trim();
    let mut clean = String::with_capacity(raw.len());
    for ch in raw.chars() {
        if matches!(ch, '\\' | '/' | ':' | '*' | '?' | '"' | '<' | '>' | '|') {
            clean.push('_');
        } else {
            clean.push(ch);
        }
    }
    let trimmed = clean.trim_matches(|c: char| c == ' ' || c == '.').to_string();
    if trimmed.is_empty() {
        DEFAULT_USB_SUBFOLDER.to_string()
    } else {
        trimmed
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_sanitize_subfolder_name() {
        assert_eq!(sanitize_subfolder_name(None), "CarMusic");
        assert_eq!(sanitize_subfolder_name(Some("  ")), "CarMusic");
        assert_eq!(sanitize_subfolder_name(Some("Car:Music/2026*")), "Car_Music_2026_");
        assert_eq!(sanitize_subfolder_name(Some(" ..MyMusic.. ")), "MyMusic");
    }
}
