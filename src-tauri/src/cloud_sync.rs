use async_trait::async_trait;
use russh::client::{self, Handle};
use russh::ChannelMsg;
use russh_sftp::client::SftpSession;
use russh_sftp::protocol::{FileAttributes, OpenFlags, StatusCode};
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet, VecDeque};
use std::fs;
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;
use tokio::io::AsyncWriteExt;
use tokio::sync::{Mutex, Notify};

use crate::config::{atomic_write_json, get_pending_cloud_path, ServerConfig};
use crate::library::{load_playlist, DeletedRecord, SongRecord};
use crate::paths;

struct SshClientHandler;

#[async_trait]
impl client::Handler for SshClientHandler {
    type Error = russh::Error;

    async fn check_server_key(
        &mut self,
        _server_public_key: &russh::keys::ssh_key::PublicKey,
    ) -> Result<bool, Self::Error> {
        Ok(true)
    }
}

fn validate_cfg(cfg: &ServerConfig) -> Result<(String, u16, String, String, String), String> {
    let host = cfg.host.trim().to_string();
    let user = cfg.user.trim().to_string();
    let password = cfg.password.clone();
    let raw_dir = if cfg.remote_dir.trim().is_empty() {
        paths::default_remote_dir()
    } else {
        cfg.remote_dir.trim().to_string()
    };
    let remote_dir = raw_dir.trim_end_matches('/').to_string();
    let port = if cfg.port == 0 { 22 } else { cfg.port };

    if host.is_empty() || user.is_empty() || password.is_empty() || remote_dir.is_empty() {
        return Err("服务器配置不完整，请先填写服务器地址、账号、密码和远端路径。".to_string());
    }
    Ok((host, port, user, password, remote_dir))
}

async fn connect_sftp(
    cfg: &ServerConfig,
    timeout_secs: u64,
) -> Result<(Handle<SshClientHandler>, SftpSession, String), String> {
    let (host, port, user, password, remote_dir) = validate_cfg(cfg)?;
    let ssh_cfg = Arc::new(client::Config {
        inactivity_timeout: Some(Duration::from_secs(timeout_secs.max(15))),
        ..Default::default()
    });

    let mut session = tokio::time::timeout(
        Duration::from_secs(timeout_secs),
        client::connect(ssh_cfg, (host.as_str(), port), SshClientHandler),
    )
    .await
    .map_err(|_| format!("连接服务器 {host}:{port} 超时"))?
    .map_err(|e| format!("SSH 连接失败: {e}"))?;

    let auth_ok = tokio::time::timeout(
        Duration::from_secs(timeout_secs),
        session.authenticate_password(user, password),
    )
    .await
    .map_err(|_| "SSH 登录认证超时".to_string())?
    .map_err(|e| format!("SSH 认证失败: {e}"))?;

    if !auth_ok {
        return Err("SSH 用户名或密码错误".to_string());
    }

    let channel = session
        .channel_open_session()
        .await
        .map_err(|e| format!("打开 SSH 会话通道失败: {e}"))?;
    channel
        .request_subsystem(true, "sftp")
        .await
        .map_err(|e| format!("启动 SFTP 子系统失败: {e}"))?;
    let sftp = SftpSession::new(channel.into_stream())
        .await
        .map_err(|e| format!("初始化 SFTP 会话失败: {e}"))?;

    Ok((session, sftp, remote_dir))
}

async fn exec_remote_stdout(session: &Handle<SshClientHandler>, cmd: &str) -> String {
    let Ok(mut channel) = session.channel_open_session().await else {
        return String::new();
    };
    if channel.exec(true, cmd).await.is_err() {
        return String::new();
    }
    let mut out = Vec::new();
    let _ = tokio::time::timeout(Duration::from_secs(5), async {
        while let Some(msg) = channel.wait().await {
            if let ChannelMsg::Data { data } = msg {
                out.extend_from_slice(&data);
            }
        }
    })
    .await;
    String::from_utf8_lossy(&out).trim().to_string()
}

fn posix_join(base: &str, seg: &str) -> String {
    let b = base.trim_end_matches('/');
    let s = seg.trim_start_matches('/');
    format!("{b}/{s}")
}

fn posix_dirname(path: &str) -> String {
    match path.rsplit_once('/') {
        Some(("", _)) => "/".to_string(),
        Some((p, _)) => p.to_string(),
        None => String::new(),
    }
}

async fn ensure_remote_dir(sftp: &SftpSession, remote_path: &str) {
    let mut stack = Vec::new();
    let mut cur = remote_path.to_string();
    while !cur.is_empty() && cur != "/" {
        if sftp.metadata(&cur).await.is_ok() {
            break;
        }
        stack.push(cur.clone());
        let parent = posix_dirname(&cur);
        if parent == cur {
            break;
        }
        cur = parent;
    }
    while let Some(dir) = stack.pop() {
        let _ = sftp.create_dir(&dir).await;
        let attrs = FileAttributes {
            permissions: Some(0o755),
            ..Default::default()
        };
        let _ = sftp.set_metadata(&dir, attrs).await;
    }
}

async fn sftp_put_atomic(
    sftp: &SftpSession,
    local_path: &Path,
    remote_path: &str,
) -> Result<(), String> {
    let data = tokio::fs::read(local_path)
        .await
        .map_err(|e| format!("读取本地文件失败({}): {e}", local_path.display()))?;
    let tmp_remote = format!("{remote_path}.uploading");

    let write_res = async {
        let mut f = sftp
            .open_with_flags(
                &tmp_remote,
                OpenFlags::CREATE | OpenFlags::TRUNCATE | OpenFlags::WRITE,
            )
            .await
            .map_err(|e| format!("创建远端临时文件失败: {e}"))?;
        f.write_all(&data)
            .await
            .map_err(|e| format!("写入远端文件失败: {e}"))?;
        f.flush()
            .await
            .map_err(|e| format!("刷新远端文件失败: {e}"))?;
        f.shutdown()
            .await
            .map_err(|e| format!("关闭远端文件句柄失败: {e}"))?;

        let attrs = FileAttributes {
            permissions: Some(0o644),
            ..Default::default()
        };
        let _ = sftp.set_metadata(&tmp_remote, attrs).await;

        if sftp.rename(&tmp_remote, remote_path).await.is_err() {
            let _ = sftp.remove_file(remote_path).await;
            sftp.rename(&tmp_remote, remote_path)
                .await
                .map_err(|e| format!("重命名远端文件失败: {e}"))?;
        }
        Ok::<(), String>(())
    }
    .await;

    if let Err(err) = write_res {
        let _ = sftp.remove_file(&tmp_remote).await;
        return Err(err);
    }
    Ok(())
}

async fn sftp_remove_safe(sftp: &SftpSession, remote_path: &str) -> Result<bool, String> {
    match sftp.remove_file(remote_path).await {
        Ok(()) => Ok(true),
        Err(russh_sftp::client::error::Error::Status(st))
            if st.status_code == StatusCode::NoSuchFile =>
        {
            Ok(false)
        }
        Err(e) => Err(format!("{e}")),
    }
}

pub async fn test_connection(cfg: &ServerConfig) -> (bool, String) {
    let (session, sftp, remote_dir) = match connect_sftp(cfg, 10).await {
        Ok(x) => x,
        Err(e) => return (false, format!("连接失败: {e}")),
    };

    ensure_remote_dir(&sftp, &remote_dir).await;
    let cov_dir = posix_join(&remote_dir, "covers");
    let lrc_dir = posix_join(&remote_dir, "lyrics");
    ensure_remote_dir(&sftp, &cov_dir).await;
    ensure_remote_dir(&sftp, &lrc_dir).await;

    let mp3_cnt = sftp
        .read_dir(&remote_dir)
        .await
        .map(|rd| {
            rd.filter(|e| e.file_name().to_lowercase().ends_with(".mp3"))
                .count()
        })
        .unwrap_or(0);
    let cov_cnt = sftp
        .read_dir(&cov_dir)
        .await
        .map(|rd| {
            rd.filter(|e| e.file_name().to_lowercase().ends_with(".jpg"))
                .count()
        })
        .unwrap_or(0);
    let lrc_cnt = sftp
        .read_dir(&lrc_dir)
        .await
        .map(|rd| {
            rd.filter(|e| e.file_name().to_lowercase().ends_with(".lrc"))
                .count()
        })
        .unwrap_or(0);

    let df_out = exec_remote_stdout(&session, &format!("df -h '{remote_dir}' | tail -n 1")).await;
    let parts: Vec<&str> = df_out.split_whitespace().collect();
    let disk_info = if parts.len() >= 5 {
        format!(" | 磁盘可用 {}（已用 {}）", parts[3], parts[4])
    } else {
        String::new()
    };

    let _ = sftp.close().await;
    let _ = session
        .disconnect(russh::Disconnect::ByApplication, "", "en")
        .await;

    (
        true,
        format!("连接成功！远端曲库: 音频 {mp3_cnt} 首 / 封面 {cov_cnt} 张 / 歌词 {lrc_cnt} 份{disk_info}"),
    )
}

pub async fn upload_song_to_server<F>(
    cfg: &ServerConfig,
    library_dir: &Path,
    song: &SongRecord,
    mut progress_cb: F,
) -> (bool, String)
where
    F: FnMut(String),
{
    let fn_str = song.file.trim();
    let local_mp3 = library_dir.join(fn_str);
    if fn_str.is_empty() || !local_mp3.is_file() {
        return (false, format!("本地音频不存在: {fn_str}"));
    }

    let cov_rel = if song.cover.trim().is_empty() {
        format!("covers/{}.jpg", song.id)
    } else {
        song.cover.clone()
    };
    let lrc_rel = if song.lyric.trim().is_empty() {
        format!("lyrics/{}.lrc", song.id)
    } else {
        song.lyric.clone()
    };
    let local_cov = library_dir.join(cov_rel.replace('/', std::path::MAIN_SEPARATOR_STR));
    let local_lrc = library_dir.join(lrc_rel.replace('/', std::path::MAIN_SEPARATOR_STR));
    let local_pl = library_dir.join("playlist.json");

    let (session, sftp, remote_dir) = match connect_sftp(cfg, 15).await {
        Ok(x) => x,
        Err(e) => return (false, format!("上传《{}》至服务器失败: {e}", song.title)),
    };

    ensure_remote_dir(&sftp, &remote_dir).await;
    let cov_dir = posix_join(&remote_dir, "covers");
    let lrc_dir = posix_join(&remote_dir, "lyrics");
    ensure_remote_dir(&sftp, &cov_dir).await;
    ensure_remote_dir(&sftp, &lrc_dir).await;

    progress_cb(format!("正在上传《{}》到服务器...", song.title));
    let res = async {
        sftp_put_atomic(&sftp, &local_mp3, &posix_join(&remote_dir, fn_str)).await?;
        if local_cov.is_file() {
            if let Some(cname) = local_cov.file_name().map(|n| n.to_string_lossy().to_string()) {
                sftp_put_atomic(&sftp, &local_cov, &posix_join(&cov_dir, &cname)).await?;
            }
        }
        if local_lrc.is_file() {
            if let Some(lname) = local_lrc.file_name().map(|n| n.to_string_lossy().to_string()) {
                sftp_put_atomic(&sftp, &local_lrc, &posix_join(&lrc_dir, &lname)).await?;
            }
        }
        if local_pl.is_file() {
            sftp_put_atomic(&sftp, &local_pl, &posix_join(&remote_dir, "playlist.json")).await?;
        }
        Ok::<(), String>(())
    }
    .await;

    let _ = sftp.close().await;
    let _ = session
        .disconnect(russh::Disconnect::ByApplication, "", "en")
        .await;

    match res {
        Ok(()) => (true, format!("《{}》已同步至服务器", song.title)),
        Err(e) => (false, format!("上传《{}》至服务器失败: {e}", song.title)),
    }
}

pub async fn delete_songs_from_server<F>(
    cfg: &ServerConfig,
    library_dir: &Path,
    records: &[DeletedRecord],
    mut progress_cb: F,
) -> (bool, String)
where
    F: FnMut(String),
{
    if records.is_empty() {
        return (true, "无需同步删除".to_string());
    }
    let local_pl = library_dir.join("playlist.json");
    let (session, sftp, remote_dir) = match connect_sftp(cfg, 15).await {
        Ok(x) => x,
        Err(e) => return (false, format!("同步删除服务器歌曲失败: {e}")),
    };

    let mut removed_mp3 = 0usize;
    let mut errors = Vec::new();
    for rec in records {
        progress_cb(format!("正在从服务器移除《{}》...", rec.title));
        if !rec.file.is_empty() && rec.remove_file {
            match sftp_remove_safe(&sftp, &posix_join(&remote_dir, &rec.file)).await {
                Ok(true) => removed_mp3 += 1,
                Ok(false) => {}
                Err(e) => errors.push(format!("删音频({}): {e}", rec.file)),
            }
        }
        if !rec.cover_name.is_empty() && rec.remove_cover {
            if let Err(e) =
                sftp_remove_safe(&sftp, &posix_join(&posix_join(&remote_dir, "covers"), &rec.cover_name)).await
            {
                errors.push(format!("删封面({}): {e}", rec.cover_name));
            }
        }
        if !rec.lyric_name.is_empty() && rec.remove_lyric {
            if let Err(e) =
                sftp_remove_safe(&sftp, &posix_join(&posix_join(&remote_dir, "lyrics"), &rec.lyric_name)).await
            {
                errors.push(format!("删歌词({}): {e}", rec.lyric_name));
            }
        }
    }

    if local_pl.is_file() {
        if let Err(e) = sftp_put_atomic(&sftp, &local_pl, &posix_join(&remote_dir, "playlist.json")).await {
            errors.push(format!("更新 playlist.json: {e}"));
        }
    }

    let _ = sftp.close().await;
    let _ = session
        .disconnect(russh::Disconnect::ByApplication, "", "en")
        .await;

    if !errors.is_empty() {
        let preview = errors.into_iter().take(3).collect::<Vec<_>>().join("; ");
        return (false, format!("服务器部分删除异常: {preview}"));
    }
    (
        true,
        format!(
            "已同步删除服务器 {} 首歌曲（清理远端音频 {} 个）并更新清单",
            records.len(),
            removed_mp3
        ),
    )
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct MirrorStats {
    pub uploaded_mp3: usize,
    pub uploaded_cov: usize,
    pub uploaded_lrc: usize,
    pub deleted_mp3: usize,
    pub deleted_meta: usize,
    pub errors: usize,
}

pub async fn mirror_sync_to_server<F>(
    cfg: &ServerConfig,
    library_dir: &Path,
    delete_remote_extra: bool,
    cancel_flag: &AtomicBool,
    mut progress_cb: F,
) -> (bool, String, MirrorStats)
where
    F: FnMut(String, u8),
{
    let mut stats = MirrorStats::default();
    let pl_path = library_dir.join("playlist.json");
    if !pl_path.is_file() {
        return (
            false,
            "本地曲库缺少 playlist.json，无法对齐同步。".to_string(),
            stats,
        );
    }
    let playlist = load_playlist(library_dir);

    let mut local_mp3_map: HashMap<String, u64> = HashMap::new();
    let mut local_cov_set: HashSet<String> = HashSet::new();
    let mut local_lrc_set: HashSet<String> = HashSet::new();
    for s in &playlist.songs {
        if !s.file.is_empty() {
            if let Ok(meta) = fs::metadata(library_dir.join(&s.file)) {
                local_mp3_map.insert(s.file.clone(), meta.len());
            }
        }
        let cov_name = Path::new(if s.cover.is_empty() { "" } else { &s.cover })
            .file_name()
            .map(|n| n.to_string_lossy().to_string())
            .unwrap_or_else(|| format!("{}.jpg", s.id));
        if !cov_name.is_empty() && library_dir.join("covers").join(&cov_name).is_file() {
            local_cov_set.insert(cov_name);
        }
        let lrc_name = Path::new(if s.lyric.is_empty() { "" } else { &s.lyric })
            .file_name()
            .map(|n| n.to_string_lossy().to_string())
            .unwrap_or_else(|| format!("{}.lrc", s.id));
        if !lrc_name.is_empty() && library_dir.join("lyrics").join(&lrc_name).is_file() {
            local_lrc_set.insert(lrc_name);
        }
    }

    progress_cb("正在连接服务器并扫描现有文件列表...".to_string(), 2);
    let (session, sftp, remote_dir) = match connect_sftp(cfg, 20).await {
        Ok(x) => x,
        Err(e) => return (false, format!("服务器镜像同步异常: {e}"), stats),
    };

    ensure_remote_dir(&sftp, &remote_dir).await;
    let remote_cov_dir = posix_join(&remote_dir, "covers");
    let remote_lrc_dir = posix_join(&remote_dir, "lyrics");
    ensure_remote_dir(&sftp, &remote_cov_dir).await;
    ensure_remote_dir(&sftp, &remote_lrc_dir).await;

    let mut remote_mp3_sizes: HashMap<String, u64> = HashMap::new();
    if let Ok(rd) = sftp.read_dir(&remote_dir).await {
        for ent in rd {
            let name = ent.file_name();
            if name.to_lowercase().ends_with(".mp3") {
                remote_mp3_sizes.insert(name, ent.metadata().size.unwrap_or(0));
            }
        }
    }
    let remote_covs: HashSet<String> = sftp
        .read_dir(&remote_cov_dir)
        .await
        .map(|rd| {
            rd.map(|e| e.file_name())
                .filter(|n| n.to_lowercase().ends_with(".jpg"))
                .collect()
        })
        .unwrap_or_default();
    let remote_lrcs: HashSet<String> = sftp
        .read_dir(&remote_lrc_dir)
        .await
        .map(|rd| {
            rd.map(|e| e.file_name())
                .filter(|n| n.to_lowercase().ends_with(".lrc"))
                .collect()
        })
        .unwrap_or_default();

    let to_upload_mp3: Vec<String> = local_mp3_map
        .iter()
        .filter(|(fn_s, sz)| match remote_mp3_sizes.get(*fn_s) {
            None => true,
            Some(rsz) => rsz.abs_diff(**sz) > 1024,
        })
        .map(|(k, _)| k.clone())
        .collect();
    let mut to_upload_cov: Vec<String> = local_cov_set.difference(&remote_covs).cloned().collect();
    to_upload_cov.sort();
    let mut to_upload_lrc: Vec<String> = local_lrc_set.difference(&remote_lrcs).cloned().collect();
    to_upload_lrc.sort();

    let mut to_delete_mp3: Vec<String> = if delete_remote_extra {
        remote_mp3_sizes
            .keys()
            .filter(|k| !local_mp3_map.contains_key(*k))
            .cloned()
            .collect()
    } else {
        Vec::new()
    };
    to_delete_mp3.sort();
    let mut to_delete_cov: Vec<String> = if delete_remote_extra {
        remote_covs.difference(&local_cov_set).cloned().collect()
    } else {
        Vec::new()
    };
    to_delete_cov.sort();
    let mut to_delete_lrc: Vec<String> = if delete_remote_extra {
        remote_lrcs.difference(&local_lrc_set).cloned().collect()
    } else {
        Vec::new()
    };
    to_delete_lrc.sort();

    let total_ops = (to_upload_mp3.len()
        + to_upload_cov.len()
        + to_upload_lrc.len()
        + to_delete_mp3.len()
        + to_delete_cov.len()
        + to_delete_lrc.len()
        + 1)
    .max(1);
    let mut done_ops = 0usize;

    let pct = |done: usize| -> u8 { ((done * 100) / total_ops).min(99) as u8 };

    progress_cb(
        format!(
            "差异分析完成：需上传音频 {} / 封面 {} / 歌词 {}，需清理远端多余音频 {} / 元数据 {}",
            to_upload_mp3.len(),
            to_upload_cov.len(),
            to_upload_lrc.len(),
            to_delete_mp3.len(),
            to_delete_cov.len() + to_delete_lrc.len()
        ),
        pct(done_ops),
    );

    for fn_s in &to_upload_mp3 {
        if cancel_flag.load(Ordering::Relaxed) {
            let _ = sftp.close().await;
            return (false, "用户取消了服务器镜像同步".to_string(), stats);
        }
        let short: String = fn_s.chars().take(38).collect();
        progress_cb(format!("正在上传音频: {short}..."), pct(done_ops));
        match sftp_put_atomic(&sftp, &library_dir.join(fn_s), &posix_join(&remote_dir, fn_s)).await {
            Ok(()) => stats.uploaded_mp3 += 1,
            Err(e) => {
                stats.errors += 1;
                progress_cb(format!("  上传失败({fn_s}): {e}"), pct(done_ops));
            }
        }
        done_ops += 1;
    }

    for c in &to_upload_cov {
        if cancel_flag.load(Ordering::Relaxed) {
            let _ = sftp.close().await;
            return (false, "用户取消了服务器镜像同步".to_string(), stats);
        }
        match sftp_put_atomic(
            &sftp,
            &library_dir.join("covers").join(c),
            &posix_join(&remote_cov_dir, c),
        )
        .await
        {
            Ok(()) => stats.uploaded_cov += 1,
            Err(_) => stats.errors += 1,
        }
        done_ops += 1;
        if done_ops % 15 == 0 {
            progress_cb(
                format!("正在补传封面 ({}/{})...", stats.uploaded_cov, to_upload_cov.len()),
                pct(done_ops),
            );
        }
    }

    for l in &to_upload_lrc {
        if cancel_flag.load(Ordering::Relaxed) {
            let _ = sftp.close().await;
            return (false, "用户取消了服务器镜像同步".to_string(), stats);
        }
        match sftp_put_atomic(
            &sftp,
            &library_dir.join("lyrics").join(l),
            &posix_join(&remote_lrc_dir, l),
        )
        .await
        {
            Ok(()) => stats.uploaded_lrc += 1,
            Err(_) => stats.errors += 1,
        }
        done_ops += 1;
        if done_ops % 15 == 0 {
            progress_cb(
                format!("正在补传歌词 ({}/{})...", stats.uploaded_lrc, to_upload_lrc.len()),
                pct(done_ops),
            );
        }
    }

    for fn_s in &to_delete_mp3 {
        if cancel_flag.load(Ordering::Relaxed) {
            let _ = sftp.close().await;
            return (false, "用户取消了服务器镜像同步".to_string(), stats);
        }
        let short: String = fn_s.chars().take(38).collect();
        progress_cb(format!("正在清理服务器多余音频: {short}..."), pct(done_ops));
        match sftp_remove_safe(&sftp, &posix_join(&remote_dir, fn_s)).await {
            Ok(_) => stats.deleted_mp3 += 1,
            Err(e) => {
                stats.errors += 1;
                progress_cb(format!("  删除失败({fn_s}): {e}"), pct(done_ops));
            }
        }
        done_ops += 1;
    }

    for c in &to_delete_cov {
        if cancel_flag.load(Ordering::Relaxed) {
            let _ = sftp.close().await;
            return (false, "用户取消了服务器镜像同步".to_string(), stats);
        }
        if sftp_remove_safe(&sftp, &posix_join(&remote_cov_dir, c)).await.is_ok() {
            stats.deleted_meta += 1;
        } else {
            stats.errors += 1;
        }
        done_ops += 1;
    }

    for l in &to_delete_lrc {
        if cancel_flag.load(Ordering::Relaxed) {
            let _ = sftp.close().await;
            return (false, "用户取消了服务器镜像同步".to_string(), stats);
        }
        if sftp_remove_safe(&sftp, &posix_join(&remote_lrc_dir, l)).await.is_ok() {
            stats.deleted_meta += 1;
        } else {
            stats.errors += 1;
        }
        done_ops += 1;
    }

    progress_cb("正在原子更新服务器 playlist.json...".to_string(), pct(done_ops));
    if let Err(e) = sftp_put_atomic(&sftp, &pl_path, &posix_join(&remote_dir, "playlist.json")).await {
        stats.errors += 1;
        progress_cb(format!("更新 playlist.json 失败: {e}"), pct(done_ops));
    }

    let _ = sftp.close().await;
    let _ = session
        .disconnect(russh::Disconnect::ByApplication, "", "en")
        .await;

    let extra_err = if stats.errors > 0 {
        format!("（失败 {} 项）", stats.errors)
    } else {
        String::new()
    };
    let summary = format!(
        "服务器对齐完成！上传音频 {} 首 / 封面 {} 张 / 歌词 {} 份，清理远端多余音频 {} 首 / 冗余元数据 {} 份{extra_err}",
        stats.uploaded_mp3,
        stats.uploaded_cov,
        stats.uploaded_lrc,
        stats.deleted_mp3,
        stats.deleted_meta
    );
    progress_cb(summary.clone(), 100);
    (stats.errors == 0, summary, stats)
}

// ----------------- 持久化云端同步队列 ----------------- //

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "op", rename_all = "lowercase")]
pub enum CloudTaskKind {
    Upload {
        library_dir: String,
        song_record: SongRecord,
    },
    Delete {
        library_dir: String,
        records: Vec<DeletedRecord>,
    },
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PersistedCloudTask {
    pub task_id: String,
    #[serde(flatten)]
    pub kind: CloudTaskKind,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CloudStatusEvent {
    pub text: String,
    pub color: String,
    pub pending_count: usize,
    pub failed_count: usize,
}

pub struct CloudQueueManager {
    queue: Mutex<VecDeque<PersistedCloudTask>>,
    failed: Mutex<Vec<PersistedCloudTask>>,
    active: AtomicBool,
    notify: Notify,
}

impl CloudQueueManager {
    pub fn new() -> Self {
        Self {
            queue: Mutex::new(VecDeque::new()),
            failed: Mutex::new(Vec::new()),
            active: AtomicBool::new(false),
            notify: Notify::new(),
        }
    }

    async fn persist_locked(&self, q: &VecDeque<PersistedCloudTask>, f: &[PersistedCloudTask]) {
        let mut all: Vec<PersistedCloudTask> = f.to_vec();
        all.extend(q.iter().cloned());
        let _ = atomic_write_json(&get_pending_cloud_path(), &all);
    }

    pub async fn load_persisted(&self) -> usize {
        let path = get_pending_cloud_path();
        if !path.is_file() {
            return 0;
        }
        let Ok(txt) = fs::read_to_string(&path) else {
            return 0;
        };
        let Ok(items) = serde_json::from_str::<Vec<PersistedCloudTask>>(&txt) else {
            return 0;
        };
        let cnt = items.len();
        if cnt > 0 {
            let mut q = self.queue.lock().await;
            for item in items {
                q.push_back(item);
            }
            self.notify.notify_one();
        }
        cnt
    }

    pub async fn enqueue(&self, kind: CloudTaskKind) {
        let task = PersistedCloudTask {
            task_id: uuid::Uuid::new_v4().simple().to_string(),
            kind,
        };
        {
            let mut q = self.queue.lock().await;
            let f = self.failed.lock().await;
            q.push_back(task);
            self.persist_locked(&q, &f).await;
        }
        self.notify.notify_one();
    }

    pub async fn retry_failed(&self) -> usize {
        let count = {
            let mut q = self.queue.lock().await;
            let mut f = self.failed.lock().await;
            let n = f.len();
            for item in f.drain(..) {
                q.push_back(item);
            }
            self.persist_locked(&q, &f).await;
            n
        };
        if count > 0 {
            self.notify.notify_one();
        }
        count
    }

    pub async fn clear_failed(&self) {
        let q = self.queue.lock().await;
        let mut f = self.failed.lock().await;
        f.clear();
        self.persist_locked(&q, &f).await;
    }

    pub async fn reset_all(&self) {
        let mut q = self.queue.lock().await;
        let mut f = self.failed.lock().await;
        q.clear();
        f.clear();
        self.persist_locked(&q, &f).await;
    }

    pub async fn counts(&self) -> (usize, usize, bool) {
        let q = self.queue.lock().await;
        let f = self.failed.lock().await;
        (q.len(), f.len(), self.active.load(Ordering::Relaxed))
    }

    pub async fn pop_next(&self) -> Option<PersistedCloudTask> {
        let mut q = self.queue.lock().await;
        q.pop_front()
    }

    pub async fn mark_done(&self, _task_id: &str) {
        let q = self.queue.lock().await;
        let f = self.failed.lock().await;
        self.persist_locked(&q, &f).await;
    }

    pub async fn mark_failed(&self, task: PersistedCloudTask) {
        let q = self.queue.lock().await;
        let mut f = self.failed.lock().await;
        f.push(task);
        self.persist_locked(&q, &f).await;
    }

    pub async fn wait_notify(&self) {
        self.notify.notified().await;
    }

    pub fn set_active(&self, val: bool) {
        self.active.store(val, Ordering::Relaxed);
    }
}
