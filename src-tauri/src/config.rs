use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashMap;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};

use crate::paths;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct ServerConfig {
    pub host: String,
    pub port: u16,
    pub user: String,
    pub password: String,
    pub remote_dir: String,
    pub auto_upload: bool,
    pub auto_delete: bool,
    #[serde(flatten)]
    pub extra: HashMap<String, Value>,
}

impl Default for ServerConfig {
    fn default() -> Self {
        Self {
            host: String::new(),
            port: 22,
            user: "root".to_string(),
            password: String::new(),
            remote_dir: paths::default_remote_dir(),
            auto_upload: true,
            auto_delete: true,
            extra: HashMap::new(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct SourcesConfig {
    pub enabled: Vec<String>,
    pub qq_cookie: String,
    pub quality: String,
    pub ffmpeg_path: String,
    #[serde(flatten)]
    pub extra: HashMap<String, Value>,
}

impl Default for SourcesConfig {
    fn default() -> Self {
        Self {
            enabled: vec!["qq".to_string(), "kuwo".to_string(), "163".to_string()],
            qq_cookie: String::new(),
            quality: "320".to_string(),
            ffmpeg_path: String::new(),
            extra: HashMap::new(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct AppConfig {
    pub library_dir: String,
    pub preview_cache_dir: String,
    pub usb_use_subfolder: bool,
    pub usb_subfolder_name: String,
    pub player_volume: u8,
    pub player_mode: String,
    pub fast_delete: bool,
    pub skip_favorites_in_library: bool,
    pub show_lyric_drawer: bool,
    pub show_taskbar_player: bool,
    pub auto_check_update: bool,
    pub last_song_id: Option<u64>,
    pub last_song_file: String,
    pub window_geometry: Option<Vec<i32>>,
    pub window_maximized: bool,
    pub server: ServerConfig,
    pub sources: SourcesConfig,
    #[serde(flatten)]
    pub extra: HashMap<String, Value>,
}

impl Default for AppConfig {
    fn default() -> Self {
        Self {
            library_dir: paths::get_default_library_dir().to_string_lossy().to_string(),
            preview_cache_dir: String::new(),
            usb_use_subfolder: true,
            usb_subfolder_name: paths::DEFAULT_USB_SUBFOLDER.to_string(),
            player_volume: 70,
            player_mode: "shuffle".to_string(),
            fast_delete: false,
            skip_favorites_in_library: true,
            show_lyric_drawer: true,
            show_taskbar_player: true,
            auto_check_update: true,
            last_song_id: None,
            last_song_file: String::new(),
            window_geometry: None,
            window_maximized: false,
            server: ServerConfig::default(),
            sources: SourcesConfig::default(),
            extra: HashMap::new(),
        }
    }
}

pub fn get_config_path() -> PathBuf {
    paths::get_data_dir().join("config.json")
}

pub fn get_pending_cloud_path() -> PathBuf {
    paths::get_data_dir().join("pending_cloud_tasks.json")
}

/// 原子写入 JSON 文件（写入 .tmp + fsync + replace），防止崩溃写坏配置或清单
pub fn atomic_write_json<T: Serialize>(path: &Path, data: &T) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        if !parent.as_os_str().is_empty() {
            fs::create_dir_all(parent).map_err(|e| format!("创建目录失败: {e}"))?;
        }
    }
    let tmp_name = format!(
        "{}.{}.tmp",
        path.file_name()
            .map(|n| n.to_string_lossy().to_string())
            .unwrap_or_else(|| "data.json".to_string()),
        &uuid::Uuid::new_v4().simple().to_string()[..6]
    );
    let tmp_path = path.with_file_name(tmp_name);
    let payload = serde_json::to_string_pretty(data).map_err(|e| format!("JSON 序列化失败: {e}"))?;

    let res = (|| -> std::io::Result<()> {
        let mut f = OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(true)
            .open(&tmp_path)?;
        f.write_all(payload.as_bytes())?;
        f.flush()?;
        let _ = f.sync_all();
        Ok(())
    })();

    if let Err(e) = res {
        let _ = fs::remove_file(&tmp_path);
        return Err(format!("写入临时文件失败: {e}"));
    }

    if let Err(e) = fs::rename(&tmp_path, path) {
        // Windows 兼容：若目标存在且 rename 报错，先覆盖拷贝或替换
        if let Err(e2) = fs::copy(&tmp_path, path).map(|_| ()) {
            let _ = fs::remove_file(&tmp_path);
            return Err(format!("原子替换文件失败: {e}; 兜底覆盖失败: {e2}"));
        }
        let _ = fs::remove_file(&tmp_path);
    }
    Ok(())
}

pub fn load_config() -> AppConfig {
    let cfg_path = get_config_path();
    if cfg_path.is_file() {
        if let Ok(text) = fs::read_to_string(&cfg_path) {
            if let Ok(mut parsed) = serde_json::from_str::<AppConfig>(&text) {
                if parsed.server.remote_dir.trim().is_empty() {
                    parsed.server.remote_dir = paths::default_remote_dir();
                }
                if parsed.sources.enabled.is_empty() {
                    parsed.sources.enabled =
                        vec!["qq".to_string(), "kuwo".to_string(), "163".to_string()];
                }
                return parsed;
            }
        }
    }
    AppConfig::default()
}

pub fn save_config(cfg: &AppConfig) -> Result<(), String> {
    atomic_write_json(&get_config_path(), cfg)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::env;

    #[test]
    fn test_config_roundtrip_preserves_unknown_fields() {
        let tmp = env::temp_dir().join(format!("cmm_cfg_test_{}", uuid::Uuid::new_v4().simple()));
        fs::create_dir_all(&tmp).unwrap();
        let path = tmp.join("config.json");
        let raw = r#"{
            "library_dir": "D:\\Music",
            "player_volume": 85,
            "legacy_custom_flag": "keep_me",
            "server": {
                "host": "1.2.3.4",
                "port": 2222,
                "user": "ubuntu",
                "custom_srv": true
            }
        }"#;
        fs::write(&path, raw).unwrap();
        let cfg: AppConfig = serde_json::from_str(&fs::read_to_string(&path).unwrap()).unwrap();
        assert_eq!(cfg.library_dir, "D:\\Music");
        assert_eq!(cfg.player_volume, 85);
        assert_eq!(cfg.server.port, 2222);
        assert!(cfg.auto_check_update);
        assert_eq!(
            cfg.extra.get("legacy_custom_flag").and_then(|v| v.as_str()),
            Some("keep_me")
        );

        let out_path = tmp.join("out.json");
        atomic_write_json(&out_path, &cfg).unwrap();
        let reloaded: AppConfig =
            serde_json::from_str(&fs::read_to_string(&out_path).unwrap()).unwrap();
        assert_eq!(
            reloaded.extra.get("legacy_custom_flag").and_then(|v| v.as_str()),
            Some("keep_me")
        );
        let _ = fs::remove_dir_all(&tmp);
    }
}
