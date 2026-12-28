#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os
import json
import shutil
import psutil
import app_paths

try:
    import win32file
except ImportError:
    win32file = None


def get_removable_drives():
    """
    扫描并获取当前系统挂载的所有磁盘（优先列出 U 盘 / 可移动磁盘）
    """
    drive_list = []
    partitions = psutil.disk_partitions(all=False)
    for p in partitions:
        mount = p.mountpoint
        fstype = p.fstype
        is_removable = False
        dtype_name = "本地磁盘"

        if win32file:
            try:
                dtype = win32file.GetDriveType(mount)
                if dtype == win32file.DRIVE_REMOVABLE:
                    is_removable = True
                    dtype_name = "车载 U 盘 / 可移动磁盘"
                elif dtype == win32file.DRIVE_CDROM:
                    continue
            except Exception:
                pass
        else:
            if "removable" in p.opts:
                is_removable = True
                dtype_name = "可移动磁盘"

        try:
            usage = psutil.disk_usage(mount)
            free_gb = usage.free / (1024 ** 3)
            total_gb = usage.total / (1024 ** 3)
            label = f"{mount} [{dtype_name}] ({fstype}) - 剩余 {free_gb:.1f} GB / 共 {total_gb:.1f} GB"
            drive_list.append(
                {
                    "mount": mount,
                    "fstype": fstype,
                    "is_removable": is_removable,
                    "free_bytes": usage.free,
                    "total_bytes": usage.total,
                    "free_gb": free_gb,
                    "total_gb": total_gb,
                    "label": label,
                    "is_custom": False,
                }
            )
        except Exception:
            pass

    drive_list.sort(key=lambda x: (not x["is_removable"], x["mount"]))
    return drive_list


def _get_free_bytes(path):
    """获取目标路径所在分区的可用字节数"""
    probe = path
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    try:
        return shutil.disk_usage(probe).free
    except Exception:
        return -1


def _collect_valid_library_files(source_dir):
    """
    优先基于 playlist.json 收集有效歌曲、对应封面与对应歌词清单，
    避免把未被引用的冗余孤立文件同步到 U 盘。
    """
    playlist_path = os.path.join(source_dir, "playlist.json")
    if os.path.exists(playlist_path):
        try:
            with open(playlist_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            songs = data.get("songs", [])
            mp3s = []
            covers = []
            lyrics = []
            seen_mp3 = set()
            seen_cov = set()
            seen_lrc = set()

            for s in songs:
                fn = s.get("file", "")
                if fn and fn not in seen_mp3 and os.path.exists(os.path.join(source_dir, fn)):
                    seen_mp3.add(fn)
                    mp3s.append(fn)

                sid = s.get("id")
                cov_name = os.path.basename(s.get("cover") or f"covers/{sid}.jpg")
                if cov_name and cov_name not in seen_cov and os.path.exists(os.path.join(source_dir, "covers", cov_name)):
                    seen_cov.add(cov_name)
                    covers.append(cov_name)

                lrc_name = os.path.basename(s.get("lyric") or f"lyrics/{sid}.lrc")
                if lrc_name and lrc_name not in seen_lrc and os.path.exists(os.path.join(source_dir, "lyrics", lrc_name)):
                    seen_lrc.add(lrc_name)
                    lyrics.append(lrc_name)

            return mp3s, covers, lyrics
        except Exception:
            pass

    # 无 playlist.json 时兜底扫目录
    mp3s = [f for f in os.listdir(source_dir) if f.lower().endswith(".mp3")]
    covers_dir = os.path.join(source_dir, "covers")
    lyrics_dir = os.path.join(source_dir, "lyrics")
    covers = [c for c in os.listdir(covers_dir) if c.lower().endswith(".jpg")] if os.path.exists(covers_dir) else []
    lyrics = [l for l in os.listdir(lyrics_dir) if l.lower().endswith(".lrc")] if os.path.exists(lyrics_dir) else []
    return mp3s, covers, lyrics


def scan_sync_diff(source_dir, target_dir, use_subfolder=False, subfolder_name=None):
    """
    增量比对源曲库目录与目标 U 盘目录，找出新增或大小有变化的 MP3、有效封面、有效歌词。
    同时计算精确字节数与目标磁盘空间充足度。
    """
    sub_name = app_paths.sanitize_subfolder_name(subfolder_name)
    actual_target = os.path.join(target_dir, sub_name) if use_subfolder else target_dir
    empty_res = {
        "actual_target": actual_target,
        "mp3_to_copy": [],
        "covers_to_copy": [],
        "lyrics_to_copy": [],
        "need_playlist": False,
        "total_bytes": 0,
        "free_bytes": _get_free_bytes(target_dir),
        "space_enough": True,
    }
    if not source_dir or not os.path.exists(source_dir):
        return empty_res

    src_mp3s, src_covers, src_lyrics = _collect_valid_library_files(source_dir)
    dst_files = set(os.listdir(actual_target)) if os.path.exists(actual_target) else set()

    mp3_to_copy = []
    total_bytes = 0
    for f in src_mp3s:
        src_path = os.path.join(source_dir, f)
        dst_path = os.path.join(actual_target, f)
        try:
            src_size = os.path.getsize(src_path)
        except Exception:
            continue

        if f not in dst_files:
            mp3_to_copy.append((f, src_size))
            total_bytes += src_size
        else:
            # 大小差异超过 512 字节（如补写 ID3 封面歌词后）也触发增量更新
            try:
                dst_size = os.path.getsize(dst_path)
                if abs(src_size - dst_size) > 512:
                    mp3_to_copy.append((f, src_size))
                    total_bytes += src_size
            except Exception:
                mp3_to_copy.append((f, src_size))
                total_bytes += src_size

    # 2. 扫描 covers 差异（仅有效封面）
    src_covers_dir = os.path.join(source_dir, "covers")
    dst_covers_dir = os.path.join(actual_target, "covers")
    covers_to_copy = []
    if src_covers:
        dst_covers = set(os.listdir(dst_covers_dir)) if os.path.exists(dst_covers_dir) else set()
        for c in src_covers:
            if c not in dst_covers:
                c_size = os.path.getsize(os.path.join(src_covers_dir, c))
                covers_to_copy.append((c, c_size))
                total_bytes += c_size

    # 3. 扫描 lyrics 差异（仅有效歌词）
    src_lyrics_dir = os.path.join(source_dir, "lyrics")
    dst_lyrics_dir = os.path.join(actual_target, "lyrics")
    lyrics_to_copy = []
    if src_lyrics:
        dst_lyrics = set(os.listdir(dst_lyrics_dir)) if os.path.exists(dst_lyrics_dir) else set()
        for l in src_lyrics:
            if l not in dst_lyrics:
                l_size = os.path.getsize(os.path.join(src_lyrics_dir, l))
                lyrics_to_copy.append((l, l_size))
                total_bytes += l_size

    # 4. 检查 playlist.json
    need_playlist = False
    src_pl = os.path.join(source_dir, "playlist.json")
    dst_pl = os.path.join(actual_target, "playlist.json")
    if os.path.exists(src_pl):
        if not os.path.exists(dst_pl):
            need_playlist = True
        else:
            try:
                if (
                    os.path.getsize(src_pl) != os.path.getsize(dst_pl)
                    or os.path.getmtime(src_pl) > os.path.getmtime(dst_pl) + 1
                ):
                    need_playlist = True
            except Exception:
                need_playlist = True
        if need_playlist:
            try:
                total_bytes += os.path.getsize(src_pl)
            except Exception:
                pass

    free_bytes = _get_free_bytes(target_dir)
    # 预留 10 MB 磁盘缓冲空间
    safety_margin = 10 * 1024 * 1024
    space_enough = True if free_bytes < 0 else (free_bytes >= total_bytes + safety_margin)

    return {
        "actual_target": actual_target,
        "mp3_to_copy": mp3_to_copy,
        "covers_to_copy": covers_to_copy,
        "lyrics_to_copy": lyrics_to_copy,
        "need_playlist": need_playlist,
        "total_bytes": total_bytes,
        "free_bytes": free_bytes,
        "space_enough": space_enough,
    }


def _copy_atomic(src, dst):
    """通过临时文件拷贝再原子替换，避免中途取消/断电导致 U 盘残留半截损坏音频"""
    tmp = dst + ".tmp"
    try:
        shutil.copyfile(src, tmp)
        os.replace(tmp, dst)
    except Exception:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass
        raise


def sync_to_usb(source_dir, target_dir, diff_info, progress_cb=None, cancel_check=None):
    """
    执行向 U 盘的增量拷贝制作（带空间前置校验、按字节线性进度、完整错误汇总与中途取消保护）。
    """
    actual_target = diff_info.get("actual_target") or target_dir

    total_bytes = int(diff_info.get("total_bytes", 0) or 0)
    free_bytes = _get_free_bytes(target_dir)
    if free_bytes >= 0 and total_bytes > 0 and free_bytes < total_bytes + 5 * 1024 * 1024:
        need_gb = total_bytes / (1024 ** 3)
        avail_gb = free_bytes / (1024 ** 3)
        return False, f"目标磁盘空间不足！需要约 {need_gb:.2f} GB，当前仅剩 {avail_gb:.2f} GB。"

    try:
        os.makedirs(actual_target, exist_ok=True)
        dst_covers_dir = os.path.join(actual_target, "covers")
        dst_lyrics_dir = os.path.join(actual_target, "lyrics")
        os.makedirs(dst_covers_dir, exist_ok=True)
        os.makedirs(dst_lyrics_dir, exist_ok=True)
    except Exception as e:
        return False, f"无法在目标路径创建目录: {e}"

    mp3s = diff_info.get("mp3_to_copy", [])
    covers = diff_info.get("covers_to_copy", [])
    lyrics = diff_info.get("lyrics_to_copy", [])
    need_playlist = bool(diff_info.get("need_playlist"))

    total_items = len(mp3s) + len(covers) + len(lyrics) + (1 if need_playlist else 0)
    if total_items == 0:
        if progress_cb:
            progress_cb("U 盘已是最新状态，无需拷贝。", 100)
        return True, "已是最新状态"

    copied_items = 0
    copied_bytes = 0
    denom_bytes = max(total_bytes, 1)
    errors = []

    def calc_pct():
        if total_bytes > 0:
            return min(99, int(copied_bytes / denom_bytes * 100))
        return min(99, int(copied_items / max(total_items, 1) * 100))

    # 1. 复制 MP3（原子写入）
    for item in mp3s:
        if cancel_check and cancel_check():
            return False, f"用户取消同步（已成功拷贝 {copied_items}/{total_items} 个文件）"
        f, fsize = item if isinstance(item, tuple) else (item, 0)
        src = os.path.join(source_dir, f)
        dst = os.path.join(actual_target, f)
        if progress_cb:
            progress_cb(
                f"[{copied_items + 1}/{total_items}] 正在同步音频: {f[:36]}...",
                calc_pct(),
            )
        try:
            _copy_atomic(src, dst)
        except Exception as e:
            errors.append(f"音频 {f}: {e}")
        copied_items += 1
        copied_bytes += fsize

    # 2. 复制有效 Covers
    src_covers_dir = os.path.join(source_dir, "covers")
    for item in covers:
        if cancel_check and cancel_check():
            return False, f"用户取消同步（已成功拷贝 {copied_items}/{total_items} 个文件）"
        c, csize = item if isinstance(item, tuple) else (item, 0)
        try:
            shutil.copyfile(os.path.join(src_covers_dir, c), os.path.join(dst_covers_dir, c))
        except Exception as e:
            errors.append(f"封面 {c}: {e}")
        copied_items += 1
        copied_bytes += csize
        if copied_items % 25 == 0 and progress_cb:
            progress_cb(f"[{copied_items}/{total_items}] 正在同步专辑封面...", calc_pct())

    # 3. 复制有效 Lyrics
    src_lyrics_dir = os.path.join(source_dir, "lyrics")
    for item in lyrics:
        if cancel_check and cancel_check():
            return False, f"用户取消同步（已成功拷贝 {copied_items}/{total_items} 个文件）"
        l, lsize = item if isinstance(item, tuple) else (item, 0)
        try:
            shutil.copyfile(os.path.join(src_lyrics_dir, l), os.path.join(dst_lyrics_dir, l))
        except Exception as e:
            errors.append(f"歌词 {l}: {e}")
        copied_items += 1
        copied_bytes += lsize
        if copied_items % 25 == 0 and progress_cb:
            progress_cb(f"[{copied_items}/{total_items}] 正在同步时间戳歌词...", calc_pct())

    # 4. 复制 playlist.json
    src_pl = os.path.join(source_dir, "playlist.json")
    dst_pl = os.path.join(actual_target, "playlist.json")
    if need_playlist and os.path.exists(src_pl):
        try:
            _copy_atomic(src_pl, dst_pl)
        except Exception as e:
            errors.append(f"播放清单 playlist.json: {e}")

    if errors:
        preview = "\n".join(errors[:5])
        more = f"\n... 另有 {len(errors) - 5} 项错误" if len(errors) > 5 else ""
        if progress_cb:
            progress_cb(f"同步结束，但有 {len(errors)} 个文件失败！", 100)
        return False, f"部分文件拷贝失败（共 {len(errors)} 项）：\n{preview}{more}"

    if progress_cb:
        progress_cb(f"U 盘同步全部完成！目标路径: {actual_target}", 100)
    return True, f"同步成功！共更新 {total_items} 个文件至 {actual_target}"
