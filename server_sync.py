#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os
import errno
import json
import posixpath
from contextlib import contextmanager
import paramiko
import app_paths


def _validate_cfg(cfg):
    host = (cfg.get("host") or "").strip()
    user = (cfg.get("user") or "").strip()
    password = cfg.get("password") or ""
    remote_dir = (cfg.get("remote_dir") or app_paths.DEFAULT_REMOTE_DIR).strip().rstrip("/")
    try:
        port = int(cfg.get("port") or 22)
    except Exception:
        port = 22
    if not host or not user or not password or not remote_dir:
        raise ValueError("服务器配置不完整，请先填写服务器地址、账号、密码和远端路径。")
    return host, port, user, password, remote_dir


@contextmanager
def open_sftp_session(cfg, timeout=12):
    host, port, user, password, remote_dir = _validate_cfg(cfg)
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    sftp = None
    try:
        client.connect(
            hostname=host,
            port=port,
            username=user,
            password=password,
            timeout=timeout,
            banner_timeout=timeout,
            auth_timeout=timeout,
        )
        sftp = client.open_sftp()
        yield client, sftp, remote_dir
    finally:
        if sftp is not None:
            try:
                sftp.close()
            except Exception:
                pass
        try:
            client.close()
        except Exception:
            pass


def _ensure_remote_dir(sftp, remote_path):
    try:
        sftp.stat(remote_path)
    except IOError:
        parent = posixpath.dirname(remote_path)
        if parent and parent != remote_path:
            _ensure_remote_dir(sftp, parent)
        try:
            sftp.mkdir(remote_path)
            sftp.chmod(remote_path, 0o755)
        except IOError:
            pass


def _sftp_put_atomic(sftp, local_path, remote_path):
    """先上传临时文件再原子重命名，防止车机端读到半截文件，并赋 644 静态访问权限"""
    tmp_remote = remote_path + ".uploading"
    try:
        sftp.put(local_path, tmp_remote)
        try:
            sftp.chmod(tmp_remote, 0o644)
        except Exception:
            pass
        try:
            sftp.posix_rename(tmp_remote, remote_path)
        except Exception:
            try:
                sftp.remove(remote_path)
            except Exception:
                pass
            sftp.rename(tmp_remote, remote_path)
    except Exception:
        try:
            sftp.remove(tmp_remote)
        except Exception:
            pass
        raise


def _sftp_remove_safe(sftp, remote_path):
    """幂等删除远端文件：文件不存在时视为已删除成功"""
    try:
        sftp.remove(remote_path)
        return True
    except IOError as e:
        if getattr(e, "errno", None) == errno.ENOENT:
            return False
        raise


def test_connection(cfg):
    """测试 SSH/SFTP 连接并统计远端曲库概况与剩余磁盘空间"""
    try:
        with open_sftp_session(cfg, timeout=10) as (client, sftp, remote_dir):
            _ensure_remote_dir(sftp, remote_dir)
            _ensure_remote_dir(sftp, posixpath.join(remote_dir, "covers"))
            _ensure_remote_dir(sftp, posixpath.join(remote_dir, "lyrics"))

            mp3s = [f for f in sftp.listdir(remote_dir) if f.lower().endswith(".mp3")]
            covers = [f for f in sftp.listdir(posixpath.join(remote_dir, "covers")) if f.lower().endswith(".jpg")]
            lyrics = [f for f in sftp.listdir(posixpath.join(remote_dir, "lyrics")) if f.lower().endswith(".lrc")]

            disk_info = ""
            try:
                _, stdout, _ = client.exec_command(f"df -h {remote_dir} | tail -n 1")
                line = stdout.read().decode("utf-8", errors="ignore").strip()
                parts = line.split()
                if len(parts) >= 5:
                    disk_info = f" | 磁盘可用 {parts[3]}（已用 {parts[4]}）"
            except Exception:
                pass

            msg = (
                f"连接成功！远端曲库: 音频 {len(mp3s)} 首 / 封面 {len(covers)} 张 / 歌词 {len(lyrics)} 份"
                f"{disk_info}"
            )
            return True, msg
    except Exception as e:
        return False, f"连接失败: {e}"


def upload_song_to_server(cfg, library_dir, song_record, progress_cb=None):
    """
    将新下载的单曲（MP3 + 封面 + 歌词）与最新 playlist.json 原子推送到服务器。
    """
    title = song_record.get("title", "")
    fn = song_record.get("file", "")
    sid = song_record.get("id")
    cov_rel = song_record.get("cover") or f"covers/{sid}.jpg"
    lrc_rel = song_record.get("lyric") or f"lyrics/{sid}.lrc"

    local_mp3 = os.path.join(library_dir, fn)
    local_cov = os.path.join(library_dir, cov_rel.replace("/", os.sep))
    local_lrc = os.path.join(library_dir, lrc_rel.replace("/", os.sep))
    local_pl = os.path.join(library_dir, "playlist.json")

    if not fn or not os.path.exists(local_mp3):
        return False, f"本地音频不存在: {fn}"

    try:
        with open_sftp_session(cfg) as (_client, sftp, remote_dir):
            _ensure_remote_dir(sftp, remote_dir)
            _ensure_remote_dir(sftp, posixpath.join(remote_dir, "covers"))
            _ensure_remote_dir(sftp, posixpath.join(remote_dir, "lyrics"))

            if progress_cb:
                progress_cb(f"☁️ 正在上传《{title}》到服务器...")

            _sftp_put_atomic(sftp, local_mp3, posixpath.join(remote_dir, fn))

            if os.path.exists(local_cov):
                _sftp_put_atomic(
                    sftp, local_cov, posixpath.join(remote_dir, "covers", os.path.basename(local_cov))
                )

            if os.path.exists(local_lrc):
                _sftp_put_atomic(
                    sftp, local_lrc, posixpath.join(remote_dir, "lyrics", os.path.basename(local_lrc))
                )

            if os.path.exists(local_pl):
                _sftp_put_atomic(sftp, local_pl, posixpath.join(remote_dir, "playlist.json"))

        return True, f"《{title}》已同步至服务器"
    except Exception as e:
        return False, f"上传《{title}》至服务器失败: {e}"


def delete_songs_from_server(cfg, library_dir, deleted_records, progress_cb=None):
    """
    将本地删除的歌曲（MP3 + 封面 + 歌词）同步从服务器移除，并原子推送最新 playlist.json。
    """
    if not deleted_records:
        return True, "无需同步删除"

    local_pl = os.path.join(library_dir, "playlist.json")
    removed_mp3 = 0
    errors = []

    try:
        with open_sftp_session(cfg) as (_client, sftp, remote_dir):
            for rec in deleted_records:
                title = rec.get("title", "")
                if progress_cb:
                    progress_cb(f"☁️ 正在从服务器移除《{title}》...")

                fn = rec.get("file", "")
                if fn and rec.get("remove_file", True):
                    try:
                        if _sftp_remove_safe(sftp, posixpath.join(remote_dir, fn)):
                            removed_mp3 += 1
                    except Exception as e:
                        errors.append(f"删音频({fn}): {e}")

                cov_name = rec.get("cover_name", "")
                if cov_name and rec.get("remove_cover", True):
                    try:
                        _sftp_remove_safe(sftp, posixpath.join(remote_dir, "covers", cov_name))
                    except Exception as e:
                        errors.append(f"删封面({cov_name}): {e}")

                lrc_name = rec.get("lyric_name", "")
                if lrc_name and rec.get("remove_lyric", True):
                    try:
                        _sftp_remove_safe(sftp, posixpath.join(remote_dir, "lyrics", lrc_name))
                    except Exception as e:
                        errors.append(f"删歌词({lrc_name}): {e}")

            if os.path.exists(local_pl):
                _sftp_put_atomic(sftp, local_pl, posixpath.join(remote_dir, "playlist.json"))

        if errors:
            return False, f"服务器部分删除异常: {'; '.join(errors[:3])}"
        return True, f"已同步删除服务器 {len(deleted_records)} 首歌曲（清理远端音频 {removed_mp3} 个）并更新清单"
    except Exception as e:
        return False, f"同步删除服务器歌曲失败: {e}"


def mirror_sync_to_server(cfg, library_dir, delete_remote_extra=True, progress_cb=None, cancel_check=None):
    """
    以本地 playlist.json 有效曲库为准，与服务器进行一键全量差量对齐：
    - 补传本地新增或大小变化的 MP3、封面、歌词
    - 可选删除服务器上已不存在于本地曲库的多余 MP3、封面、歌词（如离线时删过的歌）
    - 原子更新远端 playlist.json
    """
    pl_path = os.path.join(library_dir, "playlist.json")
    if not os.path.exists(pl_path):
        return False, "本地曲库缺少 playlist.json，无法对齐同步。", {}

    with open(pl_path, "r", encoding="utf-8") as f:
        pl_data = json.load(f)
    songs = pl_data.get("songs", [])

    local_mp3_map = {}
    local_cov_set = set()
    local_lrc_set = set()
    for s in songs:
        fn = s.get("file", "")
        mp3_p = os.path.join(library_dir, fn)
        if fn and os.path.exists(mp3_p):
            local_mp3_map[fn] = os.path.getsize(mp3_p)
        sid = s.get("id")
        cov_name = os.path.basename(s.get("cover") or f"covers/{sid}.jpg")
        if cov_name and os.path.exists(os.path.join(library_dir, "covers", cov_name)):
            local_cov_set.add(cov_name)
        lrc_name = os.path.basename(s.get("lyric") or f"lyrics/{sid}.lrc")
        if lrc_name and os.path.exists(os.path.join(library_dir, "lyrics", lrc_name)):
            local_lrc_set.add(lrc_name)

    stats = {"uploaded_mp3": 0, "uploaded_cov": 0, "uploaded_lrc": 0, "deleted_mp3": 0, "deleted_meta": 0, "errors": 0}

    try:
        with open_sftp_session(cfg) as (_client, sftp, remote_dir):
            if progress_cb:
                progress_cb("正在扫描服务器现有文件列表...", 2)
            _ensure_remote_dir(sftp, remote_dir)
            remote_cov_dir = posixpath.join(remote_dir, "covers")
            remote_lrc_dir = posixpath.join(remote_dir, "lyrics")
            _ensure_remote_dir(sftp, remote_cov_dir)
            _ensure_remote_dir(sftp, remote_lrc_dir)

            remote_mp3_sizes = {}
            for attr in sftp.listdir_attr(remote_dir):
                if attr.filename.lower().endswith(".mp3"):
                    remote_mp3_sizes[attr.filename] = attr.st_size

            remote_covs = {f for f in sftp.listdir(remote_cov_dir) if f.lower().endswith(".jpg")}
            remote_lrcs = {f for f in sftp.listdir(remote_lrc_dir) if f.lower().endswith(".lrc")}

            to_upload_mp3 = [
                fn for fn, sz in local_mp3_map.items()
                if fn not in remote_mp3_sizes or abs(remote_mp3_sizes[fn] - sz) > 1024
            ]
            to_upload_cov = sorted(local_cov_set - remote_covs)
            to_upload_lrc = sorted(local_lrc_set - remote_lrcs)

            to_delete_mp3 = sorted(set(remote_mp3_sizes.keys()) - set(local_mp3_map.keys())) if delete_remote_extra else []
            to_delete_cov = sorted(remote_covs - local_cov_set) if delete_remote_extra else []
            to_delete_lrc = sorted(remote_lrcs - local_lrc_set) if delete_remote_extra else []

            total_ops = (
                len(to_upload_mp3) + len(to_upload_cov) + len(to_upload_lrc)
                + len(to_delete_mp3) + len(to_delete_cov) + len(to_delete_lrc) + 1
            )
            done_ops = 0

            def emit(msg):
                if progress_cb:
                    pct = min(99, int(done_ops / max(total_ops, 1) * 100))
                    progress_cb(msg, pct)

            emit(
                f"差异分析完成：需上传音频 {len(to_upload_mp3)} / 封面 {len(to_upload_cov)} / 歌词 {len(to_upload_lrc)}，"
                f"需清理远端多余音频 {len(to_delete_mp3)} / 元数据 {len(to_delete_cov) + len(to_delete_lrc)}"
            )

            # 1. 上传缺失/更新的 MP3
            for fn in to_upload_mp3:
                if cancel_check and cancel_check():
                    return False, "用户取消了服务器镜像同步", stats
                emit(f"⬆️ 正在上传音频: {fn[:38]}...")
                try:
                    _sftp_put_atomic(sftp, os.path.join(library_dir, fn), posixpath.join(remote_dir, fn))
                    stats["uploaded_mp3"] += 1
                except Exception as e:
                    stats["errors"] += 1
                    emit(f"  ✗ 上传失败({fn}): {e}")
                done_ops += 1

            # 2. 上传缺失封面
            for c in to_upload_cov:
                if cancel_check and cancel_check():
                    return False, "用户取消了服务器镜像同步", stats
                try:
                    _sftp_put_atomic(sftp, os.path.join(library_dir, "covers", c), posixpath.join(remote_cov_dir, c))
                    stats["uploaded_cov"] += 1
                except Exception:
                    stats["errors"] += 1
                done_ops += 1
                if done_ops % 15 == 0:
                    emit(f"⬆️ 正在补传封面 ({stats['uploaded_cov']}/{len(to_upload_cov)})...")

            # 3. 上传缺失歌词
            for l in to_upload_lrc:
                if cancel_check and cancel_check():
                    return False, "用户取消了服务器镜像同步", stats
                try:
                    _sftp_put_atomic(sftp, os.path.join(library_dir, "lyrics", l), posixpath.join(remote_lrc_dir, l))
                    stats["uploaded_lrc"] += 1
                except Exception:
                    stats["errors"] += 1
                done_ops += 1
                if done_ops % 15 == 0:
                    emit(f"⬆️ 正在补传歌词 ({stats['uploaded_lrc']}/{len(to_upload_lrc)})...")

            # 4. 清理远端多余文件
            for fn in to_delete_mp3:
                if cancel_check and cancel_check():
                    return False, "用户取消了服务器镜像同步", stats
                emit(f"🗑️ 正在清理服务器多余音频: {fn[:38]}...")
                try:
                    _sftp_remove_safe(sftp, posixpath.join(remote_dir, fn))
                    stats["deleted_mp3"] += 1
                except Exception as e:
                    stats["errors"] += 1
                    emit(f"  ✗ 删除失败({fn}): {e}")
                done_ops += 1

            for c in to_delete_cov:
                if cancel_check and cancel_check():
                    return False, "用户取消了服务器镜像同步", stats
                try:
                    _sftp_remove_safe(sftp, posixpath.join(remote_cov_dir, c))
                    stats["deleted_meta"] += 1
                except Exception:
                    stats["errors"] += 1
                done_ops += 1

            for l in to_delete_lrc:
                if cancel_check and cancel_check():
                    return False, "用户取消了服务器镜像同步", stats
                try:
                    _sftp_remove_safe(sftp, posixpath.join(remote_lrc_dir, l))
                    stats["deleted_meta"] += 1
                except Exception:
                    stats["errors"] += 1
                done_ops += 1

            # 5. 推送最新 playlist.json
            emit("📄 正在原子更新服务器 playlist.json...")
            _sftp_put_atomic(sftp, pl_path, posixpath.join(remote_dir, "playlist.json"))
            done_ops += 1

        summary = (
            f"服务器对齐完成！上传音频 {stats['uploaded_mp3']} 首 / 封面 {stats['uploaded_cov']} 张 / 歌词 {stats['uploaded_lrc']} 份，"
            f"清理远端多余音频 {stats['deleted_mp3']} 首 / 冗余元数据 {stats['deleted_meta']} 份"
            + (f"（失败 {stats['errors']} 项）" if stats["errors"] else "")
        )
        if progress_cb:
            progress_cb(summary, 100)
        return stats["errors"] == 0, summary, stats
    except Exception as e:
        return False, f"服务器镜像同步异常: {e}", stats
