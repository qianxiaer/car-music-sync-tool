use serde::{Deserialize, Serialize};
use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::UNIX_EPOCH;

use crate::library::load_playlist;
use crate::paths;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DriveInfo {
    pub mount: String,
    pub fstype: String,
    pub is_removable: bool,
    pub free_bytes: u64,
    pub total_bytes: u64,
    pub free_gb: f64,
    pub total_gb: f64,
    pub label: String,
    pub is_custom: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CopyFileEntry {
    pub name: String,
    pub size: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct UsbDiffInfo {
    pub actual_target: String,
    pub mp3_to_copy: Vec<CopyFileEntry>,
    pub covers_to_copy: Vec<CopyFileEntry>,
    pub lyrics_to_copy: Vec<CopyFileEntry>,
    pub need_playlist: bool,
    pub total_bytes: u64,
    pub free_bytes: i64,
    pub space_enough: bool,
}

#[cfg(windows)]
fn wide_z(s: &str) -> Vec<u16> {
    use std::os::windows::ffi::OsStrExt;
    std::ffi::OsStr::new(s)
        .encode_wide()
        .chain(std::iter::once(0))
        .collect()
}

#[cfg(windows)]
pub fn get_removable_drives() -> Vec<DriveInfo> {
    use windows_sys::Win32::Storage::FileSystem::{
        GetDiskFreeSpaceExW, GetDriveTypeW, GetLogicalDrives, GetVolumeInformationW,
    };
    const DRIVE_REMOVABLE: u32 = 2;
    const DRIVE_CDROM: u32 = 5;

    let mask = unsafe { GetLogicalDrives() };
    let mut list = Vec::new();
    for i in 0..26u32 {
        if (mask & (1 << i)) == 0 {
            continue;
        }
        let letter = (b'A' + i as u8) as char;
        let mount = format!("{letter}:\\");
        let w_mount = wide_z(&mount);

        let dtype = unsafe { GetDriveTypeW(w_mount.as_ptr()) };
        if dtype == DRIVE_CDROM {
            continue;
        }
        let is_removable = dtype == DRIVE_REMOVABLE;
        let dtype_name = if is_removable {
            "车载 U 盘 / 可移动磁盘"
        } else {
            "本地磁盘"
        };

        let mut fs_buf = [0u16; 64];
        let mut fstype = String::from("UNKNOWN");
        let ok_vol = unsafe {
            GetVolumeInformationW(
                w_mount.as_ptr(),
                std::ptr::null_mut(),
                0,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                fs_buf.as_mut_ptr(),
                fs_buf.len() as u32,
            )
        };
        if ok_vol != 0 {
            let end = fs_buf.iter().position(|&c| c == 0).unwrap_or(fs_buf.len());
            let s = String::from_utf16_lossy(&fs_buf[..end]).trim().to_string();
            if !s.is_empty() {
                fstype = s;
            }
        }

        let mut free_avail: u64 = 0;
        let mut total_bytes: u64 = 0;
        let mut total_free: u64 = 0;
        let ok_space = unsafe {
            GetDiskFreeSpaceExW(
                w_mount.as_ptr(),
                &mut free_avail,
                &mut total_bytes,
                &mut total_free,
            )
        };
        if ok_space == 0 || total_bytes == 0 {
            continue;
        }
        let free_gb = free_avail as f64 / (1024.0 * 1024.0 * 1024.0);
        let total_gb = total_bytes as f64 / (1024.0 * 1024.0 * 1024.0);
        let label = format!(
            "{mount} [{dtype_name}] ({fstype}) - 剩余 {free_gb:.1} GB / 共 {total_gb:.1} GB"
        );
        list.push(DriveInfo {
            mount,
            fstype,
            is_removable,
            free_bytes: free_avail,
            total_bytes,
            free_gb,
            total_gb,
            label,
            is_custom: false,
        });
    }

    list.sort_by(|a, b| {
        b.is_removable
            .cmp(&a.is_removable)
            .then_with(|| a.mount.cmp(&b.mount))
    });
    list
}

#[cfg(not(windows))]
pub fn get_removable_drives() -> Vec<DriveInfo> {
    Vec::new()
}

pub fn get_free_bytes(path: &Path) -> i64 {
    #[cfg(windows)]
    {
        use windows_sys::Win32::Storage::FileSystem::GetDiskFreeSpaceExW;
        let mut probe = path.to_path_buf();
        while !probe.exists() {
            let Some(p) = probe.parent() else { break };
            if p == probe {
                break;
            }
            probe = p.to_path_buf();
        }
        let w = wide_z(&probe.to_string_lossy());
        let mut free_avail: u64 = 0;
        let mut total: u64 = 0;
        let mut free_tot: u64 = 0;
        let ok = unsafe {
            GetDiskFreeSpaceExW(w.as_ptr(), &mut free_avail, &mut total, &mut free_tot)
        };
        if ok != 0 {
            return free_avail as i64;
        }
    }
    -1
}

fn collect_valid_library_files(source_dir: &Path) -> (Vec<String>, Vec<String>, Vec<String>) {
    let pl_path = source_dir.join("playlist.json");
    if pl_path.is_file() {
        let pl = load_playlist(source_dir);
        let mut mp3s = Vec::new();
        let mut covers = Vec::new();
        let mut lyrics = Vec::new();
        let mut seen_m = HashSet::new();
        let mut seen_c = HashSet::new();
        let mut seen_l = HashSet::new();

        for s in pl.songs {
            if !s.file.is_empty()
                && seen_m.insert(s.file.clone())
                && source_dir.join(&s.file).is_file()
            {
                mp3s.push(s.file);
            }
            let cov_name = Path::new(if s.cover.is_empty() { "" } else { &s.cover })
                .file_name()
                .map(|n| n.to_string_lossy().to_string())
                .unwrap_or_else(|| format!("{}.jpg", s.id));
            if !cov_name.is_empty()
                && seen_c.insert(cov_name.clone())
                && source_dir.join("covers").join(&cov_name).is_file()
            {
                covers.push(cov_name);
            }
            let lrc_name = Path::new(if s.lyric.is_empty() { "" } else { &s.lyric })
                .file_name()
                .map(|n| n.to_string_lossy().to_string())
                .unwrap_or_else(|| format!("{}.lrc", s.id));
            if !lrc_name.is_empty()
                && seen_l.insert(lrc_name.clone())
                && source_dir.join("lyrics").join(&lrc_name).is_file()
            {
                lyrics.push(lrc_name);
            }
        }
        return (mp3s, covers, lyrics);
    }

    let list_ext = |dir: &Path, ext: &str| -> Vec<String> {
        let mut out = Vec::new();
        if let Ok(entries) = fs::read_dir(dir) {
            for ent in entries.flatten() {
                if ent.path().is_file() {
                    let name = ent.file_name().to_string_lossy().to_string();
                    if name.to_lowercase().ends_with(ext) {
                        out.push(name);
                    }
                }
            }
        }
        out
    };

    (
        list_ext(source_dir, ".mp3"),
        list_ext(&source_dir.join("covers"), ".jpg"),
        list_ext(&source_dir.join("lyrics"), ".lrc"),
    )
}

fn dir_file_set(dir: &Path) -> HashSet<String> {
    let mut set = HashSet::new();
    if let Ok(entries) = fs::read_dir(dir) {
        for ent in entries.flatten() {
            set.insert(ent.file_name().to_string_lossy().to_string());
        }
    }
    set
}

pub fn scan_sync_diff(
    source_dir: &Path,
    target_dir: &Path,
    use_subfolder: bool,
    subfolder_name: Option<&str>,
) -> UsbDiffInfo {
    let sub_name = paths::sanitize_subfolder_name(subfolder_name);
    let actual_target = if use_subfolder {
        target_dir.join(sub_name)
    } else {
        target_dir.to_path_buf()
    };
    let free_bytes = get_free_bytes(target_dir);
    let mut info = UsbDiffInfo {
        actual_target: actual_target.to_string_lossy().to_string(),
        free_bytes,
        space_enough: true,
        ..Default::default()
    };
    if !source_dir.is_dir() {
        return info;
    }

    let (src_mp3s, src_covers, src_lyrics) = collect_valid_library_files(source_dir);
    let dst_files = dir_file_set(&actual_target);

    for f in src_mp3s {
        let src_p = source_dir.join(&f);
        let Ok(src_sz) = fs::metadata(&src_p).map(|m| m.len()) else {
            continue;
        };
        let need = if !dst_files.contains(&f) {
            true
        } else {
            let dst_sz = fs::metadata(actual_target.join(&f)).map(|m| m.len()).unwrap_or(0);
            src_sz.abs_diff(dst_sz) > 512
        };
        if need {
            info.total_bytes = info.total_bytes.saturating_add(src_sz);
            info.mp3_to_copy.push(CopyFileEntry { name: f, size: src_sz });
        }
    }

    let src_cov_dir = source_dir.join("covers");
    let dst_cov_set = dir_file_set(&actual_target.join("covers"));
    for c in src_covers {
        if !dst_cov_set.contains(&c) {
            let sz = fs::metadata(src_cov_dir.join(&c)).map(|m| m.len()).unwrap_or(0);
            info.total_bytes = info.total_bytes.saturating_add(sz);
            info.covers_to_copy.push(CopyFileEntry { name: c, size: sz });
        }
    }

    let src_lrc_dir = source_dir.join("lyrics");
    let dst_lrc_set = dir_file_set(&actual_target.join("lyrics"));
    for l in src_lyrics {
        if !dst_lrc_set.contains(&l) {
            let sz = fs::metadata(src_lrc_dir.join(&l)).map(|m| m.len()).unwrap_or(0);
            info.total_bytes = info.total_bytes.saturating_add(sz);
            info.lyrics_to_copy.push(CopyFileEntry { name: l, size: sz });
        }
    }

    let src_pl = source_dir.join("playlist.json");
    let dst_pl = actual_target.join("playlist.json");
    if src_pl.is_file() {
        let need = if !dst_pl.is_file() {
            true
        } else {
            let sm = fs::metadata(&src_pl).ok();
            let dm = fs::metadata(&dst_pl).ok();
            match (sm, dm) {
                (Some(s), Some(d)) => {
                    let s_mt = s.modified().unwrap_or(UNIX_EPOCH);
                    let d_mt = d.modified().unwrap_or(UNIX_EPOCH);
                    s.len() != d.len()
                        || s_mt
                            .duration_since(d_mt)
                            .map(|diff| diff.as_secs() > 1)
                            .unwrap_or(false)
                }
                _ => true,
            }
        };
        if need {
            info.need_playlist = true;
            if let Ok(m) = fs::metadata(&src_pl) {
                info.total_bytes = info.total_bytes.saturating_add(m.len());
            }
        }
    }

    let safety_margin: i64 = 10 * 1024 * 1024;
    info.space_enough = free_bytes < 0 || free_bytes >= (info.total_bytes as i64).saturating_add(safety_margin);
    info
}

fn copy_atomic(src: &Path, dst: &Path) -> Result<(), String> {
    let tmp = PathBuf::from(format!("{}.tmp", dst.to_string_lossy()));
    let res = fs::copy(src, &tmp).and_then(|_| fs::rename(&tmp, dst));
    if let Err(e) = res {
        let _ = fs::remove_file(&tmp);
        return Err(format!("{e}"));
    }
    Ok(())
}

pub fn sync_to_usb<F>(
    source_dir: &Path,
    target_dir: &Path,
    diff: &UsbDiffInfo,
    cancel_flag: &AtomicBool,
    mut progress_cb: F,
) -> (bool, String)
where
    F: FnMut(String, u8),
{
    let actual_target = PathBuf::from(&diff.actual_target);
    let free_bytes = get_free_bytes(target_dir);
    if free_bytes >= 0
        && diff.total_bytes > 0
        && free_bytes < (diff.total_bytes as i64).saturating_add(5 * 1024 * 1024)
    {
        let need_gb = diff.total_bytes as f64 / (1024.0 * 1024.0 * 1024.0);
        let avail_gb = free_bytes as f64 / (1024.0 * 1024.0 * 1024.0);
        return (
            false,
            format!("目标磁盘空间不足！需要约 {need_gb:.2} GB，当前仅剩 {avail_gb:.2} GB。"),
        );
    }

    let dst_covers = actual_target.join("covers");
    let dst_lyrics = actual_target.join("lyrics");
    if let Err(e) = fs::create_dir_all(&actual_target)
        .and_then(|_| fs::create_dir_all(&dst_covers))
        .and_then(|_| fs::create_dir_all(&dst_lyrics))
    {
        return (false, format!("无法在目标路径创建目录: {e}"));
    }

    let total_items = diff.mp3_to_copy.len()
        + diff.covers_to_copy.len()
        + diff.lyrics_to_copy.len()
        + if diff.need_playlist { 1 } else { 0 };
    if total_items == 0 {
        progress_cb("U 盘已是最新状态，无需拷贝。".to_string(), 100);
        return (true, "已是最新状态".to_string());
    }

    let mut copied_items = 0usize;
    let mut copied_bytes = 0u64;
    let denom_bytes = diff.total_bytes.max(1);
    let mut errors = Vec::new();

    let calc_pct = |cb: u64, ci: usize| -> u8 {
        if diff.total_bytes > 0 {
            ((cb * 100) / denom_bytes).min(99) as u8
        } else {
            ((ci * 100) / total_items.max(1)).min(99) as u8
        }
    };

    for item in &diff.mp3_to_copy {
        if cancel_flag.load(Ordering::Relaxed) {
            return (
                false,
                format!("用户取消同步（已成功拷贝 {copied_items}/{total_items} 个文件）"),
            );
        }
        let short: String = item.name.chars().take(36).collect();
        progress_cb(
            format!("[{}/{}] 正在同步音频: {short}...", copied_items + 1, total_items),
            calc_pct(copied_bytes, copied_items),
        );
        if let Err(e) = copy_atomic(&source_dir.join(&item.name), &actual_target.join(&item.name)) {
            errors.push(format!("音频 {}: {e}", item.name));
        }
        copied_items += 1;
        copied_bytes = copied_bytes.saturating_add(item.size);
    }

    let src_cov_dir = source_dir.join("covers");
    for item in &diff.covers_to_copy {
        if cancel_flag.load(Ordering::Relaxed) {
            return (
                false,
                format!("用户取消同步（已成功拷贝 {copied_items}/{total_items} 个文件）"),
            );
        }
        if let Err(e) = fs::copy(src_cov_dir.join(&item.name), dst_covers.join(&item.name)) {
            errors.push(format!("封面 {}: {e}", item.name));
        }
        copied_items += 1;
        copied_bytes = copied_bytes.saturating_add(item.size);
        if copied_items % 25 == 0 {
            progress_cb(
                format!("[{copied_items}/{total_items}] 正在同步专辑封面..."),
                calc_pct(copied_bytes, copied_items),
            );
        }
    }

    let src_lrc_dir = source_dir.join("lyrics");
    for item in &diff.lyrics_to_copy {
        if cancel_flag.load(Ordering::Relaxed) {
            return (
                false,
                format!("用户取消同步（已成功拷贝 {copied_items}/{total_items} 个文件）"),
            );
        }
        if let Err(e) = fs::copy(src_lrc_dir.join(&item.name), dst_lyrics.join(&item.name)) {
            errors.push(format!("歌词 {}: {e}", item.name));
        }
        copied_items += 1;
        copied_bytes = copied_bytes.saturating_add(item.size);
        if copied_items % 25 == 0 {
            progress_cb(
                format!("[{copied_items}/{total_items}] 正在同步时间戳歌词..."),
                calc_pct(copied_bytes, copied_items),
            );
        }
    }

    let src_pl = source_dir.join("playlist.json");
    if diff.need_playlist && src_pl.is_file() {
        if let Err(e) = copy_atomic(&src_pl, &actual_target.join("playlist.json")) {
            errors.push(format!("播放清单 playlist.json: {e}"));
        }
    }

    if !errors.is_empty() {
        let preview = errors.iter().take(5).cloned().collect::<Vec<_>>().join("\n");
        let more = if errors.len() > 5 {
            format!("\n... 另有 {} 项错误", errors.len() - 5)
        } else {
            String::new()
        };
        progress_cb(format!("同步结束，但有 {} 个文件失败！", errors.len()), 100);
        return (
            false,
            format!("部分文件拷贝失败（共 {} 项）：\n{preview}{more}", errors.len()),
        );
    }

    progress_cb(
        format!("U 盘同步全部完成！目标路径: {}", actual_target.display()),
        100,
    );
    (
        true,
        format!("同步成功！共更新 {total_items} 个文件至 {}", actual_target.display()),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::library::{save_playlist, PlaylistData, SongRecord};

    #[test]
    fn test_usb_diff_and_sync() {
        let root = std::env::temp_dir().join(format!("cmm_usb_test_{}", uuid::Uuid::new_v4().simple()));
        let src = root.join("src");
        let usb = root.join("usb");
        fs::create_dir_all(src.join("covers")).unwrap();
        fs::create_dir_all(src.join("lyrics")).unwrap();
        fs::create_dir_all(&usb).unwrap();

        fs::write(src.join("song1.mp3"), b"MP3_BYTES_12345").unwrap();
        fs::write(src.join("covers/1.jpg"), b"COV1").unwrap();
        fs::write(src.join("lyrics/1.lrc"), b"[00:01.00]Hi").unwrap();
        save_playlist(
            &src,
            PlaylistData {
                songs: vec![SongRecord {
                    id: 1,
                    title: "S1".into(),
                    artist: "A1".into(),
                    file: "song1.mp3".into(),
                    cover: "covers/1.jpg".into(),
                    lyric: "lyrics/1.lrc".into(),
                    ..Default::default()
                }],
                ..Default::default()
            },
        )
        .unwrap();

        let diff = scan_sync_diff(&src, &usb, true, Some("CarMusic"));
        assert_eq!(diff.mp3_to_copy.len(), 1);
        assert_eq!(diff.covers_to_copy.len(), 1);
        assert_eq!(diff.lyrics_to_copy.len(), 1);
        assert!(diff.need_playlist);

        let cancel = AtomicBool::new(false);
        let (ok, msg) = sync_to_usb(&src, &usb, &diff, &cancel, |_, _| {});
        assert!(ok, "{msg}");
        assert!(usb.join("CarMusic/song1.mp3").is_file());
        assert!(usb.join("CarMusic/playlist.json").is_file());

        let diff2 = scan_sync_diff(&src, &usb, true, Some("CarMusic"));
        assert_eq!(diff2.mp3_to_copy.len(), 0);
        assert_eq!(diff2.covers_to_copy.len(), 0);
        assert_eq!(diff2.lyrics_to_copy.len(), 0);

        let _ = fs::remove_dir_all(&root);
    }
}
