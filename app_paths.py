#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
统一路径与可写性管理模块（纯标准库，无业务模块循环依赖）：
1. 自动适配源码运行与 PyInstaller 打包运行目录
2. 支持环境变量覆写、便携模式（portable.flag / 同目录 config.json）与标准用户目录
3. 提供目录可写性探针校验与自动安全回退，防止跨机部署时权限异常导致崩溃
"""
import os
import re
import sys
import uuid
import tempfile

APP_DIR_NAME = "CarMusicManager"
DEFAULT_REMOTE_DIR = (os.environ.get("CAR_MUSIC_REMOTE_DIR") or "/www/wwwroot/music").strip() or "/www/wwwroot/music"
DEFAULT_USB_SUBFOLDER = "CarMusic"

_PREVIEW_CACHE_DIR = ""


def get_app_dir():
    """获取程序运行根目录（打包态为 exe 所在目录，源码态为代码根目录）"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def is_portable_mode():
    """检测是否处于绿色便携模式（同目录存在 portable.flag 或 config.json）"""
    app_dir = get_app_dir()
    return (
        os.path.isfile(os.path.join(app_dir, "portable.flag"))
        or os.path.isfile(os.path.join(app_dir, "config.json"))
    )


def ensure_writable_dir(path):
    """
    检查目录是否可创建且具备真实读写权限。
    返回: (ok: bool, err_msg: str)
    """
    target = str(path or "").strip()
    if not target:
        return False, "目录路径为空"

    probe_path = ""
    try:
        os.makedirs(target, exist_ok=True)
        if not os.path.isdir(target):
            return False, f"路径不是有效文件夹: {target}"
        probe_name = f".write_probe_{os.getpid()}_{uuid.uuid4().hex[:8]}.tmp"
        probe_path = os.path.join(target, probe_name)
        with open(probe_path, "wb") as f:
            f.write(b"ok")
        return True, ""
    except Exception as e:
        return False, str(e)
    finally:
        if probe_path and os.path.exists(probe_path):
            try:
                os.remove(probe_path)
            except Exception:
                pass


def get_data_dir():
    """
    获取应用配置、黑名单、缓存与日志存放目录：
    1. 环境变量 CAR_MUSIC_DATA_DIR
    2. 便携模式（同目录有 config.json 用 app_dir；有 portable.flag 用 <app_dir>/data）
    3. %APPDATA%\\CarMusicManager（或 ~/.CarMusicManager）
    4. 兜底临时目录
    """
    env_dir = (os.environ.get("CAR_MUSIC_DATA_DIR") or "").strip()
    candidates = []
    if env_dir:
        candidates.append(env_dir)

    app_dir = get_app_dir()
    if os.path.isfile(os.path.join(app_dir, "config.json")):
        candidates.append(app_dir)
    elif os.path.isfile(os.path.join(app_dir, "portable.flag")):
        candidates.append(os.path.join(app_dir, "data"))

    appdata = (os.environ.get("APPDATA") or "").strip()
    if appdata:
        candidates.append(os.path.join(appdata, APP_DIR_NAME))
    else:
        candidates.append(os.path.join(os.path.expanduser("~"), f".{APP_DIR_NAME}"))

    candidates.append(os.path.join(tempfile.gettempdir(), APP_DIR_NAME))

    for cand in candidates:
        ok, _ = ensure_writable_dir(cand)
        if ok:
            return cand

    fallback = candidates[-1]
    try:
        os.makedirs(fallback, exist_ok=True)
    except Exception:
        pass
    return fallback


def get_default_library_dir():
    """
    获取当前机器可用的默认本地曲库目录：
    1. 环境变量 CAR_MUSIC_LIBRARY_DIR
    2. 便携模式或程序同级存在 music 目录时优先 <app_dir>/music
    3. 当前系统用户的 Music/MP3 目录（自动跟随当前用户名）
    4. 兜底 <data_dir>/library
    """
    candidates = []
    env_lib = (os.environ.get("CAR_MUSIC_LIBRARY_DIR") or "").strip()
    if env_lib:
        candidates.append(env_lib)

    app_dir = get_app_dir()
    app_music = os.path.join(app_dir, "music")
    if is_portable_mode() or os.path.isdir(app_music):
        candidates.append(app_music)

    candidates.append(os.path.join(os.path.expanduser("~"), "Music", "MP3"))
    candidates.append(os.path.join(get_data_dir(), "library"))

    for cand in candidates:
        ok, _ = ensure_writable_dir(cand)
        if ok:
            return cand

    return candidates[-1]


def resolve_library_dir(configured_dir):
    """
    解析最终生效的曲库目录，并在配置路径无效或无写入权限时自动回退到本机可写目录。
    返回: (effective_dir: str, changed: bool, reason: str)
    """
    env_lib = (os.environ.get("CAR_MUSIC_LIBRARY_DIR") or "").strip()
    if env_lib:
        ok, err = ensure_writable_dir(env_lib)
        if ok:
            changed = os.path.normcase(os.path.abspath(env_lib)) != os.path.normcase(
                os.path.abspath(str(configured_dir or ""))
            ) if configured_dir else True
            return env_lib, changed, f"已使用环境变量 CAR_MUSIC_LIBRARY_DIR: {env_lib}"

    cfg_dir = str(configured_dir or "").strip()
    if cfg_dir:
        ok, err = ensure_writable_dir(cfg_dir)
        if ok:
            return cfg_dir, False, ""
        fallback = get_default_library_dir()
        return fallback, True, f"原曲库目录不可写（{cfg_dir}: {err}），已自动切换至: {fallback}"

    fallback = get_default_library_dir()
    return fallback, True, f"未配置曲库目录，已自动设置为: {fallback}"


def set_preview_cache_dir(path):
    """设置运行时自定义的试听缓存目录（传空则恢复默认策略）"""
    global _PREVIEW_CACHE_DIR
    _PREVIEW_CACHE_DIR = str(path or "").strip()


def get_preview_cache_dir(custom_dir=""):
    """
    获取试听缓存目录，优先级：
    custom_dir -> 运行时配置 _PREVIEW_CACHE_DIR -> CAR_MUSIC_CACHE_DIR -> 系统临时目录 -> <data_dir>/preview_cache
    """
    candidates = []
    for cand in (
        str(custom_dir or "").strip(),
        _PREVIEW_CACHE_DIR,
        (os.environ.get("CAR_MUSIC_CACHE_DIR") or "").strip(),
        os.path.join(tempfile.gettempdir(), "CarMusicManagerPreview"),
        os.path.join(get_data_dir(), "preview_cache"),
    ):
        if cand and cand not in candidates:
            candidates.append(cand)

    for cand in candidates:
        ok, _ = ensure_writable_dir(cand)
        if ok:
            return cand

    fallback = candidates[-1]
    try:
        os.makedirs(fallback, exist_ok=True)
    except Exception:
        pass
    return fallback


def get_crash_log_path():
    """获取崩溃堆栈日志文件路径"""
    return os.path.join(get_data_dir(), "crash.log")


def sanitize_subfolder_name(name):
    """清洗 U 盘同步子目录名称，剔除非法路径字符并保障非空"""
    raw = str(name or "").strip()
    clean = re.sub(r'[\\/:*?"<>|]', "_", raw).strip(" .")
    return clean if clean else DEFAULT_USB_SUBFOLDER
