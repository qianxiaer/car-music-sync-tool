use std::fs;
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};

use id3::frame::{Lyrics, Picture, PictureType};
use id3::{Encoding, Frame, Tag, TagLike, Version};
use lofty::file::AudioFile;
use lofty::probe::Probe;
use serde::{Deserialize, Serialize};

use crate::library::load_playlist;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BatchEmbedResult {
    pub total: usize,
    pub updated: usize,
    pub skipped: usize,
    pub failed: usize,
    pub cancelled: bool,
}

/// 解析 MP3 的真实播放时长（秒）和码率（bps），非法文件返回 (0.0, 0)
pub fn get_mp3_info(mp3_path: &Path) -> (f64, u32) {
    if !mp3_path.is_file() {
        return (0.0, 0);
    }
    let Ok(tagged) = Probe::open(mp3_path).and_then(|p| p.read()) else {
        return (0.0, 0);
    };
    let props = tagged.properties();
    let dur = props.duration().as_secs_f64();
    let br_kbps = props.audio_bitrate().or_else(|| props.overall_bitrate()).unwrap_or(0);
    (dur, br_kbps.saturating_mul(1000))
}

/// 快速检测 MP3 是否已内嵌封面 (APIC) 与歌词 (USLT)
pub fn has_embedded_metadata(mp3_path: &Path) -> (bool, bool) {
    if !mp3_path.is_file() {
        return (false, false);
    }
    let Ok(tag) = Tag::read_from_path(mp3_path) else {
        return (false, false);
    };
    let has_cover = tag.pictures().next().is_some();
    let has_lyric = tag.lyrics().next().is_some();
    (has_cover, has_lyric)
}

/// 将元数据、封面与 LRC 歌词写入 MP3 的 ID3v2.3 标签（UTF-16 兼容各类原车车机）
pub fn embed_metadata(
    mp3_path: &Path,
    title: &str,
    artist: &str,
    album: &str,
    cover_bytes: Option<&[u8]>,
    lyric_text: &str,
) -> bool {
    if !mp3_path.is_file() {
        return false;
    }

    let mut tag = match Tag::read_from_path(mp3_path) {
        Ok(t) => t,
        Err(id3::Error {
            kind: id3::ErrorKind::NoTag,
            ..
        }) => Tag::new(),
        Err(_) => Tag::new(),
    };

    if !title.is_empty() {
        tag.set_title(title);
    }
    if !artist.is_empty() {
        tag.set_artist(artist);
    }
    if !album.is_empty() {
        tag.set_album(album);
    }

    if let Some(bytes) = cover_bytes {
        if bytes.len() > 500 {
            let mime = if bytes.starts_with(b"\x89PNG") {
                "image/png"
            } else if bytes.starts_with(b"RIFF") && bytes.get(8..12) == Some(b"WEBP") {
                "image/webp"
            } else {
                "image/jpeg"
            };
            tag.remove_all_pictures();
            tag.add_frame(Frame::with_content(
                "APIC",
                id3::Content::Picture(Picture {
                    mime_type: mime.to_string(),
                    picture_type: PictureType::CoverFront,
                    description: String::new(),
                    data: bytes.to_vec(),
                }),
            ));
        }
    }

    if lyric_text.trim().len() > 10 {
        tag.remove_all_lyrics();
        tag.add_frame(Frame::with_content(
            "USLT",
            id3::Content::Lyrics(Lyrics {
                lang: "chi".to_string(),
                description: String::new(),
                text: lyric_text.to_string(),
            }),
        ));
    }

    // id3 crate 在 Version::Id3v23 下对文本与歌词/封面采用 UTF-16 编码以兼顾车机兼容性
    let _ = Encoding::UTF16;
    tag.write_to_path(mp3_path, Version::Id3v23).is_ok()
}

pub fn batch_embed_library<F>(
    library_dir: &Path,
    force: bool,
    cancel_flag: &AtomicBool,
    mut progress_cb: F,
) -> BatchEmbedResult
where
    F: FnMut(String, u8),
{
    let playlist = load_playlist(library_dir);
    let total = playlist.songs.len();
    let mut res = BatchEmbedResult {
        total,
        updated: 0,
        skipped: 0,
        failed: 0,
        cancelled: false,
    };
    if total == 0 {
        return res;
    }

    for (i, s) in playlist.songs.iter().enumerate() {
        let idx = i + 1;
        if cancel_flag.load(Ordering::Relaxed) {
            res.cancelled = true;
            break;
        }
        let mp3_path = library_dir.join(s.file.replace('/', std::path::MAIN_SEPARATOR_STR));
        if s.file.trim().is_empty() || !mp3_path.is_file() {
            res.failed += 1;
            continue;
        }

        let sid = s.id;
        let cover_rel = if s.cover.trim().is_empty() {
            format!("covers/{sid}.jpg")
        } else {
            s.cover.clone()
        };
        let lyric_rel = if s.lyric.trim().is_empty() {
            format!("lyrics/{sid}.lrc")
        } else {
            s.lyric.clone()
        };
        let cover_path = library_dir.join(cover_rel.replace('/', std::path::MAIN_SEPARATOR_STR));
        let lyric_path = library_dir.join(lyric_rel.replace('/', std::path::MAIN_SEPARATOR_STR));

        let (has_cov, has_lrc) = has_embedded_metadata(&mp3_path);
        let need_cov = (!has_cov || force) && cover_path.is_file();
        let need_lrc = (!has_lrc || force) && lyric_path.is_file();

        if !need_cov && !need_lrc {
            res.skipped += 1;
            if idx % 25 == 0 || idx == total {
                let pct = ((idx * 100) / total).min(100) as u8;
                progress_cb(
                    format!(
                        "[{idx}/{total}] 已检查（已有标签跳过 {} 首，已写入 {} 首）",
                        res.skipped, res.updated
                    ),
                    pct,
                );
            }
            continue;
        }

        let cov_bytes = if cover_path.is_file() {
            fs::read(&cover_path).ok()
        } else {
            None
        };
        let lrc_text = if lyric_path.is_file() {
            fs::read_to_string(&lyric_path).unwrap_or_default()
        } else {
            String::new()
        };

        if embed_metadata(
            &mp3_path,
            &s.title,
            &s.artist,
            &s.album,
            cov_bytes.as_deref(),
            &lrc_text,
        ) {
            res.updated += 1;
        } else {
            res.failed += 1;
        }

        if idx % 5 == 0 || idx == total {
            let short_title: String = s.title.chars().take(24).collect();
            let pct = ((idx * 100) / total).min(100) as u8;
            progress_cb(
                format!(
                    "[{idx}/{total}] 正在写入 ID3 标签: {} (成功 {} / 跳过 {})",
                    short_title, res.updated, res.skipped
                ),
                pct,
            );
        }
    }

    res
}
