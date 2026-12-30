#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
车载音乐管家自更新核心模块（纯标准库 + Windows ctypes）：
1. 基于 GitHub Releases（latest.json 资产优先，REST API 兜底）检查新版本
2. 自动继承 Windows 系统代理，展开完整异常原因链，不屏蔽网络根因
3. 校验下载产物完整性（字节大小 + MZ 头 + SHA256 + Windows PE VS_FIXEDFILEINFO）
4. 支持便携单文件替换/失败自动回滚、NSIS 安装包静默覆盖升级
5. 使用纯净子进程环境无黑框拉起新进程，并在启动期同步等待旧进程退出防止单实例锁误杀
"""
import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional

import app_paths

APP_NAME = "车载音乐管家"
APP_SLUG = "car-music-sync-tool"
APP_VERSION = "v2.4.0"

GITHUB_OWNER = "qianxiaer"
GITHUB_REPO = "car-music-sync-tool"
LATEST_JSON_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest/download/latest.json"
RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases"

_SEMVER_RE = re.compile(r"^\s*[vV]?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[-+.]?(.*))?\s*$")


class UpdateCancelledError(Exception):
    """用户主动取消更新下载"""


@dataclass
class ReleaseAsset:
    name: str
    url: str
    sha256: str = ""
    size: int = 0


@dataclass
class ReleaseInfo:
    tag_name: str
    version: str
    published_at: str = ""
    notes: str = ""
    html_url: str = RELEASES_PAGE_URL
    portable: Optional[ReleaseAsset] = None
    installer: Optional[ReleaseAsset] = None
    source: str = "latest.json"


def parse_version(ver_str: str) -> tuple[int, int, int, int, str]:
    """
    将版本号规范化为可比较元组：(major, minor, patch, is_stable, pre_tag)
    兼容两段式（如 v2.3 -> (2, 3, 0, 1, '')）与三段式（v2.4.0 -> (2, 4, 0, 1, '')）。
    """
    raw = str(ver_str or "").strip()
    m = _SEMVER_RE.match(raw)
    if not m:
        return (0, 0, 0, 0, raw.lower())
    major = int(m.group(1))
    minor = int(m.group(2) or 0)
    patch = int(m.group(3) or 0)
    tail = (m.group(4) or "").strip()
    if tail.startswith("-"):
        pre = tail[1:].lower()
        is_stable = 0
    elif tail and not tail.startswith("+"):
        pre = tail.lower()
        is_stable = 0
    else:
        pre = ""
        is_stable = 1
    return (major, minor, patch, is_stable, pre)


def normalize_version_tag(ver_str: str) -> str:
    raw = str(ver_str or "").strip()
    if not raw:
        return ""
    return raw if raw.lower().startswith("v") else f"v{raw}"


def is_newer_version(remote_ver: str, local_ver: str = APP_VERSION) -> bool:
    return parse_version(remote_ver) > parse_version(local_ver)


def format_error_chain(exc: BaseException) -> str:
    """递归展开异常链（含 URLError.reason / __cause__ / __context__）"""
    if exc is None:
        return ""
    parts = []
    seen = set()
    cur: Optional[BaseException] = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        text = str(cur).strip() or type(cur).__name__
        if text not in parts:
            parts.append(text)
        reason = getattr(cur, "reason", None)
        if isinstance(reason, BaseException) and id(reason) not in seen:
            cur = reason
            continue
        if reason is not None and not isinstance(reason, BaseException):
            r_txt = str(reason).strip()
            if r_txt and r_txt not in parts:
                parts.append(r_txt)
        nxt = cur.__cause__ if cur.__cause__ is not None else cur.__context__
        cur = nxt
    return " -> ".join(parts)


def get_install_mode() -> str:
    """
    识别当前运行形态：
    - 'source': 源码运行
    - 'installer': NSIS 安装版（存在 .installed 标记，或程序目录无写权限）
    - 'portable': 绿色单文件便携版
    """
    if not getattr(sys, "frozen", False):
        return "source"
    app_dir = app_paths.get_app_dir()
    if os.path.isfile(os.path.join(app_dir, ".installed")):
        return "installer"
    writable, _ = app_paths.ensure_writable_dir(app_dir)
    if not writable:
        return "installer"
    return "portable"


def select_asset_for_mode(info: ReleaseInfo, mode: str) -> tuple[Optional[ReleaseAsset], str]:
    """根据当前运行模式匹配最优资产；缺少目标产物时自动回退至另一可用产物"""
    if info is None:
        return None, mode
    if mode == "installer":
        if info.installer is not None:
            return info.installer, "installer"
        if info.portable is not None:
            return info.portable, "portable"
        return None, "installer"
    if info.portable is not None:
        return info.portable, "portable"
    if info.installer is not None:
        return info.installer, "installer"
    return None, "portable"


def _build_opener():
    # urllib 默认 ProxyHandler() 在 Windows 下会自动读取系统注册表代理配置
    return urllib.request.build_opener(urllib.request.ProxyHandler())


def _http_get_bytes(url: str, timeout: int = 15, accept: str = "application/json") -> bytes:
    opener = _build_opener()
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"CarMusicManager/{APP_VERSION} (+https://github.com/{GITHUB_OWNER}/{GITHUB_REPO})",
            "Accept": accept,
            "Cache-Control": "no-cache",
        },
    )
    with opener.open(req, timeout=timeout) as resp:
        return resp.read()


def _parse_sha256_sums(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.match(r"^([a-fA-F0-9]{64})\s+\*?(.+?)\s*$", line)
        if m:
            digest = m.group(1).lower()
            fname = os.path.basename(m.group(2).strip())
            result[fname] = digest
    return result


def _parse_latest_json_payload(data: dict) -> ReleaseInfo:
    if not isinstance(data, dict):
        raise ValueError("latest.json 格式无效：根节点不是对象")
    tag = str(data.get("tag_name") or data.get("version") or "").strip()
    if not tag:
        raise ValueError("latest.json 缺少 tag_name/version 字段")
    assets = data.get("assets") or {}

    def _to_asset(item):
        if not isinstance(item, dict):
            return None
        url = str(item.get("url") or "").strip()
        name = str(item.get("name") or "").strip()
        if not url or not name:
            return None
        return ReleaseAsset(
            name=name,
            url=url,
            sha256=str(item.get("sha256") or "").strip().lower(),
            size=int(item.get("size") or 0),
        )

    portable = _to_asset(assets.get("portable"))
    installer = _to_asset(assets.get("installer"))
    if portable is None and installer is None:
        raise ValueError("latest.json 未包含可用的 Windows 安装包或便携版资产")

    return ReleaseInfo(
        tag_name=normalize_version_tag(tag),
        version=tag,
        published_at=str(data.get("published_at") or "").strip(),
        notes=str(data.get("notes") or "").strip(),
        html_url=str(data.get("html_url") or RELEASES_PAGE_URL).strip() or RELEASES_PAGE_URL,
        portable=portable,
        installer=installer,
        source="latest.json",
    )


def _parse_github_api_payload(data: dict, timeout: int = 15) -> ReleaseInfo:
    if not isinstance(data, dict):
        raise ValueError("GitHub Releases API 响应无效")
    tag = str(data.get("tag_name") or "").strip()
    if not tag:
        raise ValueError("GitHub Releases 尚未发布任何有效标签")

    raw_assets = data.get("assets") or []
    sums_map: dict[str, str] = {}
    for item in raw_assets:
        if str(item.get("name") or "").strip().lower() == "sha256sums.txt":
            sums_url = str(item.get("browser_download_url") or "").strip()
            if sums_url:
                try:
                    raw_sums = _http_get_bytes(sums_url, timeout=timeout, accept="text/plain,*/*").decode(
                        "utf-8", errors="replace"
                    )
                    sums_map = _parse_sha256_sums(raw_sums)
                except Exception:
                    sums_map = {}
            break

    portable: Optional[ReleaseAsset] = None
    installer: Optional[ReleaseAsset] = None
    for item in raw_assets:
        name = str(item.get("name") or "").strip()
        dl_url = str(item.get("browser_download_url") or "").strip()
        if not name or not dl_url:
            continue
        lname = name.lower()
        asset = ReleaseAsset(
            name=name,
            url=dl_url,
            sha256=sums_map.get(name, ""),
            size=int(item.get("size") or 0),
        )
        if lname.endswith("-portable.exe") or ("portable" in lname and lname.endswith(".exe")):
            portable = asset
        elif lname.endswith("-setup.exe") or lname.endswith("installer.exe") or lname.endswith(".msi"):
            installer = asset

    if portable is None and installer is None:
        for item in raw_assets:
            name = str(item.get("name") or "").strip()
            dl_url = str(item.get("browser_download_url") or "").strip()
            if name.lower().endswith(".exe") and dl_url:
                portable = ReleaseAsset(
                    name=name,
                    url=dl_url,
                    sha256=sums_map.get(name, ""),
                    size=int(item.get("size") or 0),
                )
                break

    if portable is None and installer is None:
        raise ValueError("最新 Release 中未找到 Windows .exe 产物")

    return ReleaseInfo(
        tag_name=normalize_version_tag(tag),
        version=tag,
        published_at=str(data.get("published_at") or "").strip(),
        notes=str(data.get("body") or "").strip(),
        html_url=str(data.get("html_url") or RELEASES_PAGE_URL).strip() or RELEASES_PAGE_URL,
        portable=portable,
        installer=installer,
        source="github-api",
    )


def fetch_latest_release(timeout: int = 15) -> ReleaseInfo:
    """获取最新版本元信息：优先走 Release 资产 latest.json，失败时回退 GitHub REST API"""
    errors: list[str] = []
    try:
        raw = _http_get_bytes(LATEST_JSON_URL, timeout=timeout, accept="application/json,*/*")
        data = json.loads(raw.decode("utf-8-sig"))
        return _parse_latest_json_payload(data)
    except Exception as exc:
        errors.append(f"latest.json 失败: {format_error_chain(exc)}")

    try:
        raw = _http_get_bytes(RELEASES_API_URL, timeout=timeout, accept="application/vnd.github+json")
        data = json.loads(raw.decode("utf-8"))
        return _parse_github_api_payload(data, timeout=timeout)
    except Exception as exc:
        errors.append(f"GitHub API 失败: {format_error_chain(exc)}")

    raise RuntimeError("；".join(errors))


def compute_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


class _VS_FIXEDFILEINFO(ctypes.Structure):
    _fields_ = [
        ("dwSignature", ctypes.c_uint32),
        ("dwStrucVersion", ctypes.c_uint32),
        ("dwFileVersionMS", ctypes.c_uint32),
        ("dwFileVersionLS", ctypes.c_uint32),
        ("dwProductVersionMS", ctypes.c_uint32),
        ("dwProductVersionLS", ctypes.c_uint32),
        ("dwFileFlagsMask", ctypes.c_uint32),
        ("dwFileFlags", ctypes.c_uint32),
        ("dwFileOS", ctypes.c_uint32),
        ("dwFileType", ctypes.c_uint32),
        ("dwFileSubtype", ctypes.c_uint32),
        ("dwFileDateMS", ctypes.c_uint32),
        ("dwFileDateLS", ctypes.c_uint32),
    ]


def read_pe_file_version(path: str) -> Optional[tuple[int, int, int, int]]:
    """读取 Windows PE 资源中的 VS_FIXEDFILEINFO 文件版本号 (major, minor, patch, build)"""
    if sys.platform != "win32" or not os.path.isfile(path):
        return None
    try:
        ver_dll = ctypes.windll.version
        ver_dll.GetFileVersionInfoSizeW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint32)]
        ver_dll.GetFileVersionInfoSizeW.restype = ctypes.c_uint32
        ver_dll.GetFileVersionInfoW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        ver_dll.GetFileVersionInfoW.restype = ctypes.c_bool
        ver_dll.VerQueryValueW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        ver_dll.VerQueryValueW.restype = ctypes.c_bool

        dummy = ctypes.c_uint32(0)
        size = ver_dll.GetFileVersionInfoSizeW(path, ctypes.byref(dummy))
        if not size:
            return None

        buf = ctypes.create_string_buffer(size)
        if not ver_dll.GetFileVersionInfoW(path, 0, size, buf):
            return None

        ptr = ctypes.c_void_p()
        length = ctypes.c_uint32(0)
        if not ver_dll.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)):
            return None
        if not ptr.value or length.value < ctypes.sizeof(_VS_FIXEDFILEINFO):
            return None

        info = _VS_FIXEDFILEINFO.from_address(ptr.value)
        if info.dwSignature != 0xFEEF04BD:
            return None

        major = (info.dwFileVersionMS >> 16) & 0xFFFF
        minor = info.dwFileVersionMS & 0xFFFF
        patch = (info.dwFileVersionLS >> 16) & 0xFFFF
        build = info.dwFileVersionLS & 0xFFFF
        return (major, minor, patch, build)
    except Exception:
        return None


def verify_downloaded_asset(
    path: str,
    expected_sha256: str = "",
    expected_size: int = 0,
    expected_version: str = "",
    min_size: int = 1024 * 1024,
) -> tuple[bool, str]:
    """校验已下载更新包：文件存在、最小体积、MZ 签名、精确大小、SHA256 与 PE 版本号"""
    if not path or not os.path.isfile(path):
        return False, "下载文件不存在"

    actual_size = os.path.getsize(path)
    if min_size > 0 and actual_size < min_size:
        return False, f"文件体积异常偏小（{actual_size} 字节）"
    if expected_size > 0 and actual_size != expected_size:
        return False, f"文件大小校验失败：期望 {expected_size} 字节，实际 {actual_size} 字节"

    try:
        with open(path, "rb") as f:
            magic = f.read(2)
        if magic != b"MZ":
            return False, "文件不是有效的 Windows 可执行程序（缺少 MZ 头）"
    except Exception as exc:
        return False, f"读取更新文件失败: {format_error_chain(exc)}"

    exp_hash = str(expected_sha256 or "").strip().lower()
    if exp_hash:
        actual_hash = compute_sha256(path)
        if actual_hash != exp_hash:
            return False, f"SHA256 校验不匹配（期望 {exp_hash[:12]}…，实际 {actual_hash[:12]}…）"

    exp_ver = str(expected_version or "").strip()
    if exp_ver:
        pe_ver = read_pe_file_version(path)
        if pe_ver is not None:
            emaj, emin, epatch, _, _ = parse_version(exp_ver)
            if pe_ver[:3] != (emaj, emin, epatch):
                return (
                    False,
                    f"PE 版本校验不匹配：期望 {emaj}.{emin}.{epatch}，实际 {pe_ver[0]}.{pe_ver[1]}.{pe_ver[2]}",
                )

    return True, "ok"


def get_update_cache_dir() -> str:
    d = os.path.join(app_paths.get_data_dir(), "updates")
    os.makedirs(d, exist_ok=True)
    return d


def _safe_filename(name: str) -> str:
    clean = re.sub(r'[\\/:*?"<>|]+', "_", os.path.basename(str(name or "").strip()))
    return clean or "update_package.exe"


def download_release_asset(
    asset: ReleaseAsset,
    target_version: str = "",
    progress_cb: Optional[Callable[[int, int, float], None]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
    timeout: int = 30,
    min_size: int = 1024 * 1024,
) -> str:
    """
    下载更新包到缓存目录并完成完整性校验；若已缓存且校验通过则直接复用（重启失败免重下）。
    """
    if asset is None or not asset.url:
        raise ValueError("更新下载地址为空")

    ver_dir = os.path.join(get_update_cache_dir(), normalize_version_tag(target_version or "latest"))
    os.makedirs(ver_dir, exist_ok=True)
    final_path = os.path.join(ver_dir, _safe_filename(asset.name))
    part_path = final_path + ".part"

    if os.path.isfile(final_path):
        ok, _ = verify_downloaded_asset(
            final_path,
            expected_sha256=asset.sha256,
            expected_size=asset.size,
            expected_version=target_version,
            min_size=min_size,
        )
        if ok:
            sz = os.path.getsize(final_path)
            if progress_cb:
                progress_cb(sz, asset.size or sz, 0.0)
            return final_path
        try:
            os.remove(final_path)
        except Exception:
            pass

    if os.path.exists(part_path):
        try:
            os.remove(part_path)
        except Exception:
            pass

    opener = _build_opener()
    req = urllib.request.Request(
        asset.url,
        headers={
            "User-Agent": f"CarMusicManager/{APP_VERSION} (+https://github.com/{GITHUB_OWNER}/{GITHUB_REPO})",
            "Accept": "application/octet-stream,*/*",
        },
    )

    downloaded = 0
    started = time.monotonic()
    last_emit = started

    try:
        with opener.open(req, timeout=timeout) as resp:
            header_len = resp.headers.get("Content-Length")
            total = int(header_len) if (header_len and str(header_len).isdigit()) else int(asset.size or 0)
            with open(part_path, "wb") as fp:
                while True:
                    if is_cancelled and is_cancelled():
                        raise UpdateCancelledError("用户取消下载")
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    fp.write(chunk)
                    downloaded += len(chunk)
                    now = time.monotonic()
                    if progress_cb and (now - last_emit >= 0.08 or (total > 0 and downloaded >= total)):
                        elapsed = max(0.001, now - started)
                        progress_cb(downloaded, total, downloaded / elapsed)
                        last_emit = now

        if is_cancelled and is_cancelled():
            raise UpdateCancelledError("用户取消下载")

        ok, reason = verify_downloaded_asset(
            part_path,
            expected_sha256=asset.sha256,
            expected_size=asset.size,
            expected_version=target_version,
            min_size=min_size,
        )
        if not ok:
            raise RuntimeError(f"更新包校验未通过：{reason}")

        os.replace(part_path, final_path)
        if progress_cb:
            elapsed = max(0.001, time.monotonic() - started)
            final_sz = os.path.getsize(final_path)
            progress_cb(final_sz, asset.size or final_sz, final_sz / elapsed)
        return final_path
    except Exception:
        if os.path.exists(part_path):
            try:
                os.remove(part_path)
            except Exception:
                pass
        raise


def build_clean_subprocess_env() -> dict[str, str]:
    """清理父进程 PyInstaller _MEIPASS 及 Qt 插件环境变量，防止新进程读到已失效的临时解包目录"""
    env = dict(os.environ)
    for key in (
        "_MEIPASS2",
        "_PYI_ARCHIVE_FILE",
        "_PYI_APPLICATION_HOME_DIR",
        "_PYI_PARENT_PROCESS_LEVEL",
        "QT_PLUGIN_PATH",
        "QT_QPA_PLATFORM_PLUGIN_PATH",
        "QML2_IMPORT_PATH",
        "TCL_LIBRARY",
        "TK_LIBRARY",
    ):
        env.pop(key, None)

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass and "PATH" in env:
        norm_mei = os.path.normcase(os.path.abspath(meipass))
        kept = []
        for entry in env["PATH"].split(os.pathsep):
            if not entry:
                continue
            norm_e = os.path.normcase(os.path.abspath(entry))
            if norm_e == norm_mei or norm_e.startswith(norm_mei + os.sep):
                continue
            kept.append(entry)
        env["PATH"] = os.pathsep.join(kept)
    return env


def _spawn_detached_no_window(cmd: list[str], cwd: str = "") -> subprocess.Popen:
    kwargs: dict = {
        "env": build_clean_subprocess_env(),
        "close_fds": True,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if cwd:
        kwargs["cwd"] = cwd
    if sys.platform == "win32":
        create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        detached_process = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        kwargs["creationflags"] = create_no_window | detached_process | new_group
    return subprocess.Popen(cmd, **kwargs)


def apply_portable_update_and_launch(
    downloaded_exe: str,
    current_exe: Optional[str] = None,
    current_pid: Optional[int] = None,
    launch_fn: Optional[Callable[[list[str], str], object]] = None,
) -> tuple[bool, str]:
    """
    便携版原地替换并拉起新版本：
    1. 同目录暂存新文件 -> 2. 旧 exe 改名为 .old -> 3. 原子切入新 exe -> 4. 无黑框携带 --wait-pid 启动
    任意步骤失败均立即回滚恢复原 exe，且保留缓存包支持免重下重试。
    """
    target_exe = os.path.abspath(current_exe or sys.executable)
    target_dir = os.path.dirname(target_exe)
    pid = int(current_pid if current_pid is not None else os.getpid())
    launcher = launch_fn or _spawn_detached_no_window

    if not os.path.isfile(downloaded_exe):
        return False, "已下载的新版本文件不存在，请重新检查更新。"
    if not os.path.isfile(target_exe):
        return False, f"未找到当前运行程序路径：{target_exe}"

    writable, err = app_paths.ensure_writable_dir(target_dir)
    if not writable:
        return False, f"程序所在目录不可写（{target_dir}）：{err}"

    staged_new = target_exe + ".new.tmp"
    backup_old = target_exe + ".old"
    if os.path.exists(backup_old):
        try:
            os.remove(backup_old)
        except Exception:
            backup_old = f"{target_exe}.{pid}.{int(time.time())}.old"

    try:
        shutil.copyfile(downloaded_exe, staged_new)
        if os.path.getsize(staged_new) != os.path.getsize(downloaded_exe):
            raise IOError("复制新程序到目标目录后文件大小不一致")
    except Exception as exc:
        if os.path.exists(staged_new):
            try:
                os.remove(staged_new)
            except Exception:
                pass
        return False, f"准备更新文件失败：{format_error_chain(exc)}"

    moved_old = False
    replaced_new = False
    try:
        os.replace(target_exe, backup_old)
        moved_old = True
        os.replace(staged_new, target_exe)
        replaced_new = True
        launcher([target_exe, "--wait-pid", str(pid)], target_dir)
        return True, ""
    except Exception as exc:
        rollback_notes = []
        if moved_old and os.path.exists(backup_old):
            try:
                if replaced_new and os.path.exists(target_exe):
                    try:
                        os.remove(target_exe)
                    except Exception:
                        pass
                os.replace(backup_old, target_exe)
                rollback_notes.append("已自动回滚至原版本")
            except Exception as rb_exc:
                rollback_notes.append(f"回滚失败（备份位于 {backup_old}）：{format_error_chain(rb_exc)}")
        if os.path.exists(staged_new):
            try:
                os.remove(staged_new)
            except Exception:
                pass
        suffix = f"（{'；'.join(rollback_notes)}）" if rollback_notes else ""
        return False, f"替换或启动新版本失败：{format_error_chain(exc)}{suffix}"


def apply_installer_update_and_launch(
    downloaded_installer: str,
    current_pid: Optional[int] = None,
) -> tuple[bool, str]:
    """静默启动 NSIS 安装包，等待当前进程退出后覆盖升级并重启新版"""
    if not os.path.isfile(downloaded_installer):
        return False, "未找到已下载的安装包文件。"
    pid = int(current_pid if current_pid is not None else os.getpid())
    inst_dir = os.path.dirname(os.path.abspath(downloaded_installer))
    args = ["/S", f"/WAITPID={pid}", "/LAUNCH"]

    try:
        _spawn_detached_no_window([downloaded_installer] + args, cwd=inst_dir)
        return True, ""
    except OSError as exc:
        # ERROR_ELEVATION_REQUIRED = 740
        if sys.platform == "win32" and getattr(exc, "winerror", None) == 740:
            try:
                ret = ctypes.windll.shell32.ShellExecuteW(
                    None,
                    "runas",
                    downloaded_installer,
                    " ".join(args),
                    inst_dir,
                    0,
                )
                if int(ret) > 32:
                    return True, ""
                return False, f"请求管理员权限启动安装程序失败（ShellExecute 返回 {ret}）。"
            except Exception as uac_exc:
                return False, f"提权启动安装程序失败：{format_error_chain(uac_exc)}"
        return False, f"启动安装程序失败：{format_error_chain(exc)}"
    except Exception as exc:
        return False, f"启动安装程序失败：{format_error_chain(exc)}"


def parse_wait_pid_from_argv(argv: Optional[list[str]] = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    for idx, token in enumerate(args):
        if token == "--wait-pid" and idx + 1 < len(args):
            try:
                return int(args[idx + 1])
            except ValueError:
                return 0
        if token.startswith("--wait-pid="):
            try:
                return int(token.split("=", 1)[1])
            except ValueError:
                return 0
    return 0


def wait_for_parent_exit(pid: int, timeout_sec: float = 15.0) -> bool:
    """在单实例检测前同步等待旧进程退出，防止新进程被单实例锁误杀"""
    try:
        pid_val = int(pid or 0)
    except (TypeError, ValueError):
        return True
    if pid_val <= 0 or pid_val == os.getpid():
        return True

    if sys.platform == "win32":
        SYNCHRONIZE = 0x00100000
        WAIT_OBJECT_0 = 0x00000000
        WAIT_TIMEOUT = 0x00000102
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_bool

        handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid_val)
        if not handle:
            return True
        try:
            ms = max(100, int(timeout_sec * 1000))
            res = kernel32.WaitForSingleObject(handle, ms)
            return res == WAIT_OBJECT_0 or res != WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)

    deadline = time.monotonic() + max(0.1, float(timeout_sec))
    while time.monotonic() < deadline:
        try:
            os.kill(pid_val, 0)
        except OSError:
            return True
        time.sleep(0.1)
    return False


def cleanup_old_update_artifacts(app_dir: Optional[str] = None, keep_version: str = APP_VERSION):
    """清理上一次更新遗留的 .old / .new.tmp 及旧版本更新包缓存"""
    target_dir = app_dir or app_paths.get_app_dir()
    if os.path.isdir(target_dir):
        try:
            for name in os.listdir(target_dir):
                lname = name.lower()
                if ".exe.old" in lname or lname.endswith(".old") or lname.endswith(".new.tmp"):
                    p = os.path.join(target_dir, name)
                    if os.path.isfile(p):
                        try:
                            os.remove(p)
                        except Exception:
                            pass
        except Exception:
            pass

    cache_root = os.path.join(app_paths.get_data_dir(), "updates")
    if os.path.isdir(cache_root):
        keep_ver = parse_version(keep_version)
        try:
            for name in os.listdir(cache_root):
                sub = os.path.join(cache_root, name)
                if not os.path.isdir(sub):
                    continue
                if parse_version(name) <= keep_ver:
                    try:
                        shutil.rmtree(sub, ignore_errors=True)
                    except Exception:
                        pass
        except Exception:
            pass


def cleanup_old_update_artifacts_async(app_dir: Optional[str] = None, keep_version: str = APP_VERSION):
    t = threading.Thread(
        target=cleanup_old_update_artifacts,
        args=(app_dir, keep_version),
        name="UpdateCleanupThread",
        daemon=True,
    )
    t.start()
    return t
