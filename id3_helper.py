#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os
import json
from mutagen.mp3 import MP3
from mutagen.id3 import ID3, APIC, USLT, TIT2, TPE1, TALB, ID3NoHeaderError


def get_mp3_info(mp3_path):
    """
    解析 MP3 的真实播放时长（秒）和码率（bps）。
    若文件非合法 MP3（例如下载到 HTML 错误页或文件损坏），返回 (0.0, 0)。
    """
    if not mp3_path or not os.path.exists(mp3_path):
        return 0.0, 0
    try:
        audio = MP3(mp3_path)
        duration = float(getattr(audio.info, "length", 0.0) or 0.0)
        bitrate = int(getattr(audio.info, "bitrate", 0) or 0)
        return duration, bitrate
    except Exception:
        return 0.0, 0


def has_embedded_metadata(mp3_path):
    """
    快速检测 MP3 文件是否已内嵌封面(APIC)与歌词(USLT)。
    返回: (has_cover, has_lyric)
    """
    if not mp3_path or not os.path.exists(mp3_path):
        return False, False
    try:
        tags = ID3(mp3_path)
        keys = tags.keys()
        has_cover = any(k.startswith("APIC") for k in keys)
        has_lyric = any(k.startswith("USLT") for k in keys)
        return has_cover, has_lyric
    except ID3NoHeaderError:
        return False, False
    except Exception:
        return False, False


def embed_metadata(mp3_path, title, artist, album="", cover_bytes=None, lyric_text=""):
    """
    将歌曲元数据、高清专辑封面图、LRC/纯文本歌词直接写入 MP3 文件的 ID3v2.3 标签。
    使用 encoding=1 (UTF-16 with BOM) 与标准空 desc，最大化兼容各类原车车机与安卓车机。
    写入前先清理旧的 APIC / USLT 帧，避免重复嵌套导致 MP3 体积膨胀。
    """
    if not mp3_path or not os.path.exists(mp3_path):
        return False

    try:
        try:
            audio = MP3(mp3_path, ID3=ID3)
        except ID3NoHeaderError:
            audio = MP3(mp3_path)
            audio.add_tags()
        except Exception:
            audio = MP3(mp3_path)
            if audio.tags is None:
                audio.add_tags()

        if audio.tags is None:
            audio.add_tags()

        tags = audio.tags
        # ID3v2.3 标准 Unicode 编码为 1 (UTF-16)，兼容新老车机系统
        if title:
            tags["TIT2"] = TIT2(encoding=1, text=title)
        if artist:
            tags["TPE1"] = TPE1(encoding=1, text=artist)
        if album:
            tags["TALB"] = TALB(encoding=1, text=album)

        if cover_bytes and len(cover_bytes) > 500:
            mime = "image/jpeg"
            if cover_bytes.startswith(b"\x89PNG"):
                mime = "image/png"
            elif cover_bytes.startswith(b"RIFF") and b"WEBP" in cover_bytes[:16]:
                mime = "image/webp"
            tags.delall("APIC")
            tags.add(
                APIC(
                    encoding=1,
                    mime=mime,
                    type=3,  # Front cover
                    desc="",
                    data=cover_bytes,
                )
            )

        if lyric_text and len(lyric_text.strip()) > 10:
            tags.delall("USLT")
            tags.add(
                USLT(
                    encoding=1,
                    lang="chi",
                    desc="",
                    text=lyric_text,
                )
            )

        audio.save(v2_version=3)
        return True
    except Exception as e:
        print(f"Error embedding ID3 tags to {mp3_path}: {e}")
        return False


def batch_embed_library(library_dir, progress_cb=None, cancel_check=None, force=False):
    """
    批量为本地曲库中的所有 MP3 内嵌 covers/ 封面与 lyrics/ 歌词到 ID3v2.3 标签。
    默认跳过已同时具备封面与歌词标签的歌曲以提升速度。
    """
    playlist_path = os.path.join(library_dir, "playlist.json")
    result = {"total": 0, "updated": 0, "skipped": 0, "failed": 0, "cancelled": False}

    if not os.path.exists(playlist_path):
        return result

    try:
        with open(playlist_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        songs = data.get("songs", [])
    except Exception:
        return result

    total = len(songs)
    result["total"] = total
    if total == 0:
        return result

    for idx, s in enumerate(songs, 1):
        if cancel_check and cancel_check():
            result["cancelled"] = True
            break

        filename = s.get("file", "")
        mp3_path = os.path.join(library_dir, filename)
        if not filename or not os.path.exists(mp3_path):
            result["failed"] += 1
            continue

        sid = s.get("id")
        cover_rel = s.get("cover") or f"covers/{sid}.jpg"
        lyric_rel = s.get("lyric") or f"lyrics/{sid}.lrc"
        cover_path = os.path.join(library_dir, cover_rel.replace("/", os.sep))
        lyric_path = os.path.join(library_dir, lyric_rel.replace("/", os.sep))

        has_cov, has_lrc = has_embedded_metadata(mp3_path)
        need_cov = (not has_cov or force) and os.path.exists(cover_path)
        need_lrc = (not has_lrc or force) and os.path.exists(lyric_path)

        if not need_cov and not need_lrc:
            result["skipped"] += 1
            if idx % 25 == 0 or idx == total:
                if progress_cb:
                    progress_cb(
                        f"[{idx}/{total}] 已检查（已有标签跳过 {result['skipped']} 首，已写入 {result['updated']} 首）",
                        int(idx / total * 100),
                    )
            continue

        cover_bytes = None
        if os.path.exists(cover_path):
            try:
                with open(cover_path, "rb") as fc:
                    cover_bytes = fc.read()
            except Exception:
                cover_bytes = None

        lyric_text = ""
        if os.path.exists(lyric_path):
            try:
                with open(lyric_path, "r", encoding="utf-8", errors="ignore") as fl:
                    lyric_text = fl.read()
            except Exception:
                lyric_text = ""

        ok = embed_metadata(
            mp3_path,
            s.get("title", ""),
            s.get("artist", ""),
            s.get("album", ""),
            cover_bytes=cover_bytes,
            lyric_text=lyric_text,
        )
        if ok:
            result["updated"] += 1
        else:
            result["failed"] += 1

        if progress_cb and (idx % 5 == 0 or idx == total):
            title = s.get("title", filename)[:24]
            progress_cb(
                f"[{idx}/{total}] 正在写入 ID3 标签: {title} (成功 {result['updated']} / 跳过 {result['skipped']})",
                int(idx / total * 100),
            )

    return result
