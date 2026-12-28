#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
插件化多音源层（借鉴 musicdl BaseMusicClient + SongInfo 架构，纯标准库实现）：
- QQ 音乐主力源（支持填入个人绿钻/VIP Cookie 解锁 320k MP3 与无损 FLAC）
- 酷我音乐源
- 网易云音乐源
- B 站公开音频源（补充翻唱、Live 与冷门曲目）
"""
import os
import re
import sys
import ssl
import json
import time
import uuid
import html
import base64
import shutil
import socket
import struct
import threading
import http.cookiejar
import urllib.error
import urllib.request
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

import app_paths

UA_DESKTOP = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

SOURCE_LABELS = {
    "qq": "QQ音乐",
    "kuwo": "酷我",
    "163": "网易云",
    "bili": "B站",
}

DEFAULT_SOURCE_CONFIG = {
    "enabled": ["qq", "kuwo", "163"],
    "qq_cookie": "",
    "quality": "320",  # "128" | "320" | "flac"
    "ffmpeg_path": "",
}

_CONFIG_LOCK = threading.RLock()
_SOURCE_CONFIG = dict(DEFAULT_SOURCE_CONFIG)
_QQ_COOKIE_VALID = None  # None=未联网验证, True=有效, False=已过期/无效


def set_qq_cookie_valid(is_valid):
    """线程安全地设置当前 QQ Cookie 的运行时有效性标记"""
    global _QQ_COOKIE_VALID
    with _CONFIG_LOCK:
        _QQ_COOKIE_VALID = None if is_valid is None else bool(is_valid)


def get_qq_cookie_valid():
    """获取当前 QQ Cookie 的运行时有效性标记（None/True/False）"""
    with _CONFIG_LOCK:
        return _QQ_COOKIE_VALID


def is_qq_vip_active():
    """判断当前是否具备可用 QQ 会员配置（已配置 auth 且未在运行时验证失败）"""
    with _CONFIG_LOCK:
        ck = _SOURCE_CONFIG.get("qq_cookie", "")
        valid = _QQ_COOKIE_VALID
    if not ck or valid is False:
        return False
    return bool(parse_qq_cookie(ck).get("has_auth"))


def configure_sources(cfg):
    """线程安全地更新运行时音源与会员配置"""
    global _SOURCE_CONFIG, _QQ_COOKIE_VALID
    with _CONFIG_LOCK:
        old_cookie = str(_SOURCE_CONFIG.get("qq_cookie", "") or "").strip()
        merged = dict(DEFAULT_SOURCE_CONFIG)
        if isinstance(cfg, dict):
            enabled = cfg.get("enabled")
            if isinstance(enabled, list):
                valid = [k for k in enabled if k in SOURCE_LABELS]
                merged["enabled"] = valid if valid else list(DEFAULT_SOURCE_CONFIG["enabled"])
            if "qq_cookie" in cfg:
                merged["qq_cookie"] = str(cfg.get("qq_cookie") or "").strip()
            q = str(cfg.get("quality") or "320").strip().lower()
            if q in ("128", "320", "flac"):
                merged["quality"] = q
            if "ffmpeg_path" in cfg:
                merged["ffmpeg_path"] = str(cfg.get("ffmpeg_path") or "").strip()
        _SOURCE_CONFIG = merged
        if merged.get("qq_cookie", "") != old_cookie:
            _QQ_COOKIE_VALID = None
    return get_source_config()


def get_source_config():
    """获取当前运行时音源配置副本"""
    with _CONFIG_LOCK:
        return {
            "enabled": list(_SOURCE_CONFIG.get("enabled", [])),
            "qq_cookie": _SOURCE_CONFIG.get("qq_cookie", ""),
            "quality": _SOURCE_CONFIG.get("quality", "320"),
            "ffmpeg_path": _SOURCE_CONFIG.get("ffmpeg_path", ""),
        }


def find_ffmpeg(custom_path=""):
    """探测本机可用的 ffmpeg 可执行文件路径，不存在则返回空字符串"""
    cfg_path = get_source_config().get("ffmpeg_path", "")
    candidates = []

    def _add_candidate(raw):
        p = str(raw or "").strip()
        if not p:
            return
        if os.path.isdir(p):
            for sub in ("ffmpeg.exe", os.path.join("bin", "ffmpeg.exe")):
                fp = os.path.join(p, sub)
                if fp not in candidates:
                    candidates.append(fp)
        elif p not in candidates:
            candidates.append(p)

    # 1. 手动配置与环境变量
    _add_candidate(custom_path)
    _add_candidate(cfg_path)
    _add_candidate(os.environ.get("FFMPEG_PATH", ""))

    # 2. PyInstaller 打包内置目录 & 程序同级目录（便携部署）
    meipass = getattr(sys, "_MEIPASS", "") if getattr(sys, "frozen", False) else ""
    if meipass:
        _add_candidate(os.path.join(meipass, "ffmpeg.exe"))
        _add_candidate(os.path.join(meipass, "bin", "ffmpeg.exe"))

    app_dir = app_paths.get_app_dir()
    _add_candidate(os.path.join(app_dir, "ffmpeg.exe"))
    _add_candidate(os.path.join(app_dir, "ffmpeg", "bin", "ffmpeg.exe"))
    _add_candidate(os.path.join(app_dir, "bin", "ffmpeg.exe"))

    # 3. 系统 PATH
    which_p = shutil.which("ffmpeg")
    if which_p:
        _add_candidate(which_p)

    # 4. 常见系统安装位置（WinGet / Program Files / 系统根目录）
    local_app = os.environ.get("LOCALAPPDATA", "")
    prog_files = os.environ.get("ProgramFiles", "")
    prog_files_x86 = os.environ.get("ProgramFiles(x86)", "")
    if local_app:
        _add_candidate(os.path.join(local_app, "Microsoft", "WinGet", "Links", "ffmpeg.exe"))
    if prog_files:
        _add_candidate(os.path.join(prog_files, "ffmpeg", "bin", "ffmpeg.exe"))
    if prog_files_x86:
        _add_candidate(os.path.join(prog_files_x86, "ffmpeg", "bin", "ffmpeg.exe"))
    _add_candidate(os.path.join(os.environ.get("SystemDrive", "C:") + os.sep, "ffmpeg", "bin", "ffmpeg.exe"))

    for cand in candidates:
        if cand and os.path.isfile(cand):
            return cand
    return ""


def parse_qq_cookie(cookie_str):
    """
    解析从浏览器复制的 QQ 音乐 Cookie 字符串，提取 uin 与密钥。
    兼容带 "Cookie:" 前缀、多行空白以及 o0123456 格式的 uin。
    """
    raw = str(cookie_str or "").strip()
    if raw.lower().startswith("cookie:"):
        raw = raw[7:].strip()
    raw = re.sub(r"[\r\n]+", "; ", raw).strip()

    kv = {}
    if raw:
        for part in raw.split(";"):
            part = part.strip()
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            k = k.strip()
            v = v.strip()
            if k and v:
                kv[k] = v

    uin = ""
    numeric_uin = ""
    uin_keys = (
        "uin",
        "qqmusic_uin",
        "musicid",
        "str_musicid",
        "o_cookie",
        "p_uin",
        "music_uin",
        "wxuin",
        "euin",
        "wxopenid",
        "psrf_qqopenid",
    )
    for ukey in uin_keys:
        val = kv.get(ukey, "").strip()
        if not val:
            continue
        norm = val
        if norm.startswith(("o", "O")) and norm[1:].isdigit():
            norm = norm[1:].lstrip("0") or "0"
        if not norm or norm == "0":
            continue
        if not uin:
            uin = norm
        if not numeric_uin and norm.isdigit():
            numeric_uin = norm
        if uin and numeric_uin:
            break

    key = ""
    for kname in ("qqmusic_key", "qm_keyst", "musickey", "p_skey", "authst"):
        val = kv.get(kname, "").strip()
        if val:
            key = val
            break

    login_type = kv.get("tmeLoginType", "").strip()
    disp_uin = numeric_uin or uin
    masked_uin = ""
    if disp_uin:
        if len(disp_uin) > 4:
            masked_uin = disp_uin[:2] + "*" * (len(disp_uin) - 4) + disp_uin[-2:]
        else:
            masked_uin = disp_uin[0] + "*" * max(0, len(disp_uin) - 1)

    return {
        "raw": raw,
        "kv": kv,
        "uin": uin,
        "numeric_uin": numeric_uin,
        "key": key,
        "login_type": login_type,
        "has_auth": bool(key and (uin or numeric_uin)),
        "masked_uin": masked_uin,
    }


def _http_get_json(url, headers=None, timeout=6):
    req = urllib.request.Request(url, headers=headers or {"User-Agent": UA_DESKTOP})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def _http_post_json(url, payload, headers=None, timeout=6):
    hdrs = {"User-Agent": UA_DESKTOP, "Content-Type": "application/json"}
    if headers:
        hdrs.update(headers)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=hdrs, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


class BaseMusicSource:
    """音源适配器基类"""

    key = ""
    label = ""

    def search(self, query, limit=15):
        raise NotImplementedError

    def resolve_candidates(self, song_item, quality="320", cookie="", has_ffmpeg=False):
        raise NotImplementedError


class QQMusicSource(BaseMusicSource):
    """QQ 音乐音源（支持携带个人会员 Cookie 获取 320k MP3 与无损 FLAC）"""

    key = "qq"
    label = "QQ音乐"
    API_URL = "https://u.y.qq.com/cgi-bin/musicu.fcg"

    def _base_headers(self, cookie_raw=""):
        hdrs = {
            "User-Agent": UA_DESKTOP,
            "Referer": "https://y.qq.com/",
            "Origin": "https://y.qq.com",
        }
        if cookie_raw:
            hdrs["Cookie"] = cookie_raw
        return hdrs

    @staticmethod
    def _build_song_item(
        mid, media_mid, title, artist, album, album_mid, duration, size_128, size_320, size_flac, is_vip
    ):
        pic = (
            f"https://y.gtimg.cn/music/photo_new/T002R500x500M000{album_mid}.jpg"
            if album_mid
            else ""
        )
        if size_flac > 0:
            q_label = "无损"
        elif size_320 > 0:
            q_label = "320k"
        else:
            q_label = "标准"
        return {
            "id": mid,
            "media_mid": media_mid or mid,
            "title": title,
            "artist": artist,
            "album": album,
            "duration": duration,
            "cover_url": pic,
            "source": "qq",
            "is_vip": is_vip,
            "size_128": size_128,
            "size_320": size_320,
            "size_flac": size_flac,
            "quality_label": q_label,
        }

    def _search_desktop(self, query, limit, ck):
        uin = ck.get("numeric_uin") or ck.get("uin") or "0"
        comm = {"ct": "19", "cv": "1859", "uin": uin}
        if ck.get("login_type"):
            comm["tmeLoginType"] = ck["login_type"]
        payload = {
            "comm": comm,
            "req": {
                "method": "DoSearchForQQMusicDesktop",
                "module": "music.search.SearchCgiService",
                "param": {
                    "grp": 1,
                    "num_per_page": int(limit),
                    "page_num": 1,
                    "query": query,
                    "search_type": 0,
                },
            },
        }
        data = _http_post_json(self.API_URL, payload, headers=self._base_headers(ck["raw"]), timeout=6)
        req_block = data.get("req", {})
        if req_block.get("code", 0) != 0:
            return []
        songs = req_block.get("data", {}).get("body", {}).get("song", {}).get("list", [])
        results = []
        for s in songs:
            mid = (s.get("mid") or "").strip()
            if not mid:
                continue
            title = html.unescape(s.get("name") or s.get("title") or "").strip()
            singers = [a.get("name", "").strip() for a in (s.get("singer") or []) if a.get("name")]
            artist = html.unescape(" / ".join(singers)).strip() or "未知歌手"
            album_obj = s.get("album") or {}
            album = html.unescape(album_obj.get("name") or "").strip()
            album_mid = (album_obj.get("mid") or "").strip()
            try:
                duration = int(s.get("interval", 0) or 0)
            except (TypeError, ValueError):
                duration = 0
            file_info = s.get("file") or {}
            pay_info = s.get("pay") or {}
            is_vip = bool(pay_info.get("pay_play") or pay_info.get("pay_down") or pay_info.get("pay_month"))
            results.append(
                self._build_song_item(
                    mid=mid,
                    media_mid=(file_info.get("media_mid") or mid).strip(),
                    title=title,
                    artist=artist,
                    album=album,
                    album_mid=album_mid,
                    duration=duration,
                    size_128=int(file_info.get("size_128mp3", 0) or 0),
                    size_320=int(file_info.get("size_320mp3", 0) or 0),
                    size_flac=int(file_info.get("size_flac", 0) or 0),
                    is_vip=is_vip,
                )
            )
        return results

    def _search_soso(self, query, limit, ck):
        url = (
            f"https://c.y.qq.com/soso/fcgi-bin/client_search_cp"
            f"?p=1&n={int(limit)}&w={urllib.parse.quote(query)}&format=json"
        )
        data = _http_get_json(url, headers=self._base_headers(ck["raw"]), timeout=6)
        songs = data.get("data", {}).get("song", {}).get("list", [])
        results = []
        for s in songs:
            mid = (s.get("songmid") or "").strip()
            if not mid:
                continue
            title = html.unescape(s.get("songname") or "").strip()
            singers = [a.get("name", "").strip() for a in (s.get("singer") or []) if a.get("name")]
            artist = html.unescape(" / ".join(singers)).strip() or "未知歌手"
            album = html.unescape(s.get("albumname") or "").strip()
            album_mid = (s.get("albummid") or "").strip()
            try:
                duration = int(s.get("interval", 0) or 0)
            except (TypeError, ValueError):
                duration = 0
            pay_info = s.get("pay") or {}
            is_vip = bool(pay_info.get("payplay") or pay_info.get("paydownload") or pay_info.get("paytrackmouth"))
            results.append(
                self._build_song_item(
                    mid=mid,
                    media_mid=(s.get("media_mid") or s.get("strMediaMid") or mid).strip(),
                    title=title,
                    artist=artist,
                    album=album,
                    album_mid=album_mid,
                    duration=duration,
                    size_128=int(s.get("size128", 0) or 0),
                    size_320=int(s.get("size320", 0) or 0),
                    size_flac=int(s.get("sizeflac", 0) or 0),
                    is_vip=is_vip,
                )
            )
        return results

    def search(self, query, limit=15):
        cfg = get_source_config()
        ck = parse_qq_cookie(cfg.get("qq_cookie", ""))
        if ck["has_auth"]:
            try:
                res = self._search_desktop(query, limit, ck)
                if res:
                    return res
            except Exception:
                pass
        return self._search_soso(query, limit, ck)

    def _request_vkey(self, songmid, filenames, cookie_str=""):
        """向 QQ 音乐 vkey 服务批量解析直链，返回 [(filename, url), ...]"""
        ck = parse_qq_cookie(cookie_str)
        uin = ck.get("numeric_uin") or ck.get("uin") or "0"
        comm = {"uin": uin, "format": "json", "ct": 24, "cv": 0}
        if ck["key"]:
            comm["authst"] = ck["key"]
        if ck.get("login_type"):
            comm["tmeLoginType"] = ck["login_type"]

        n = len(filenames)
        payload = {
            "comm": comm,
            "req_0": {
                "module": "vkey.GetVkeyServer",
                "method": "CgiGetVkey",
                "param": {
                    "guid": "1429839143",
                    "songmid": [songmid] * n,
                    "songtype": [0] * n,
                    "uin": uin,
                    "loginflag": 1,
                    "platform": "20",
                    "filename": filenames,
                },
            },
        }
        data = _http_post_json(self.API_URL, payload, headers=self._base_headers(ck["raw"]), timeout=6)
        req0 = data.get("req_0", {})
        if req0.get("code", 0) != 0:
            return []
        vdata = req0.get("data", {})
        sips = [s for s in (vdata.get("sip") or []) if isinstance(s, str) and s.startswith("http")]
        if not sips:
            sips = ["https://isure.stream.qqmusic.qq.com/"]
        # 优先 https 域名，其次首个有效 sip
        https_sips = [s for s in sips if s.startswith("https://")]
        sip = https_sips[0] if https_sips else sips[0]
        if not sip.endswith("/"):
            sip += "/"

        resolved = []
        for item in vdata.get("midurlinfo") or []:
            purl = (item.get("purl") or "").strip()
            fname = (item.get("filename") or "").strip()
            if purl:
                resolved.append((fname, sip + purl.lstrip("/")))
        return resolved

    def resolve_candidates(self, song_item, quality="320", cookie="", has_ffmpeg=False):
        mid = str(song_item.get("id") or "").strip()
        media_mid = str(song_item.get("media_mid") or mid).strip()
        if not mid:
            return []

        size_128 = song_item.get("size_128")
        size_320 = song_item.get("size_320")
        size_flac = song_item.get("size_flac")

        # 构建音质阶梯：[(prefix, ext, tag, bitrate_hint)]
        tiers = []
        if quality == "flac" and has_ffmpeg:
            if size_flac is None or size_flac > 0:
                tiers.append(("F000", "flac", "QQ无损转320k", 900))
            if size_320 is None or size_320 > 0:
                tiers.append(("M800", "mp3", "QQ·320k", 320))
            if size_128 is None or size_128 > 0:
                tiers.append(("M500", "mp3", "QQ·128k", 128))
        elif quality in ("320", "flac"):
            if size_320 is None or size_320 > 0:
                tiers.append(("M800", "mp3", "QQ·320k", 320))
            if size_128 is None or size_128 > 0:
                tiers.append(("M500", "mp3", "QQ·128k", 128))
        else:
            tiers.append(("M500", "mp3", "QQ·128k", 128))

        if not tiers:
            tiers = [("M800", "mp3", "QQ·320k", 320), ("M500", "mp3", "QQ·128k", 128)]

        filenames = [f"{prefix}{media_mid}.{ext}" for prefix, ext, _tag, _br in tiers]
        meta_by_fname = {
            f"{prefix}{media_mid}.{ext}": (ext, tag, br) for prefix, ext, tag, br in tiers
        }

        pairs = self._request_vkey(mid, filenames, cookie_str=cookie)
        # 若服务端拒绝批量查询导致全部为空，回退逐个请求兜底
        if not pairs and len(filenames) > 1:
            for fn in filenames:
                sub_pairs = self._request_vkey(mid, [fn], cookie_str=cookie)
                if sub_pairs:
                    pairs.extend(sub_pairs)

        ck = parse_qq_cookie(cookie)
        dl_headers = self._base_headers(ck["raw"])
        candidates = []
        for fname, url in pairs:
            ext, tag, br = meta_by_fname.get(fname, ("mp3", "QQ线路", 128))
            candidates.append(
                {
                    "label": tag,
                    "url": url,
                    "ext": ext,
                    "headers": dl_headers,
                    "source": "qq",
                    "bitrate_hint": br,
                    "needs_proxy_cache": True,
                }
            )
        return candidates


class KuwoMusicSource(BaseMusicSource):
    """酷我音乐公开音源"""

    key = "kuwo"
    label = "酷我"

    def search(self, query, limit=20):
        url = (
            f"http://search.kuwo.cn/r.s?client=kt&all={urllib.parse.quote(query)}"
            f"&pn=0&rn={int(limit)}&vipver=1&ft=music&encoding=utf8&rformat=json&mobi=1"
        )
        data = _http_get_json(url, headers={"User-Agent": UA_DESKTOP}, timeout=6)
        results = []
        for item in data.get("abslist", []):
            rid = item.get("DC_TARGETID")
            if not rid:
                continue
            songname = html.unescape(item.get("SONGNAME", "")).strip()
            artist = html.unescape(item.get("ARTIST", "")).replace("&", " / ").strip()
            album = html.unescape(item.get("ALBUM", "")).strip()
            try:
                duration = int(item.get("DURATION", 0))
            except (TypeError, ValueError):
                duration = 0
            pic = item.get("web_albumpic_short") or item.get("albumpic") or ""
            if pic and not pic.startswith("http"):
                pic = f"http://img1.kuwo.cn/star/albumcover/{pic}"
            results.append(
                {
                    "id": str(rid),
                    "title": songname,
                    "artist": artist,
                    "album": album,
                    "duration": duration,
                    "cover_url": pic,
                    "source": "kuwo",
                    "quality_label": "320k",
                }
            )
        return results

    def resolve_urls(self, rid):
        apis = [
            f"http://antiserver.kuwo.cn/anti.s?type=convert_url&rid={rid}&format=mp3&br=320kmp3&response=url",
            f"http://antiserver.kuwo.cn/anti.s?type=convert_url&rid={rid}&format=mp3&response=url",
        ]
        seen = set()
        urls = []
        for api in apis:
            try:
                req = urllib.request.Request(api, headers={"User-Agent": UA_DESKTOP})
                with urllib.request.urlopen(req, timeout=5) as resp:
                    u = resp.read().decode("utf-8", errors="ignore").strip()
                    if u.startswith("http") and u not in seen:
                        seen.add(u)
                        urls.append(u)
            except Exception:
                continue
        return urls

    def resolve_candidates(self, song_item, quality="320", cookie="", has_ffmpeg=False):
        rid = str(song_item.get("id") or "").strip()
        if not rid:
            return []
        out = []
        for idx, u in enumerate(self.resolve_urls(rid), 1):
            out.append(
                {
                    "label": f"酷我线路{idx}",
                    "url": u,
                    "ext": "mp3",
                    "headers": {"User-Agent": UA_DESKTOP},
                    "source": "kuwo",
                    "bitrate_hint": 320 if idx == 1 else 128,
                    "needs_proxy_cache": False,
                }
            )
        return out


class NeteaseMusicSource(BaseMusicSource):
    """网易云音乐公开音源"""

    key = "163"
    label = "网易云"

    def search(self, query, limit=15):
        url_163 = (
            "https://music.163.com/api/search/get/web?csrf_token=&hlpretag=&hlposttag="
            f"&s={urllib.parse.quote(query)}&type=1&offset=0&total=true&limit={int(limit)}"
        )
        data_163 = _http_get_json(url_163, headers={"User-Agent": UA_DESKTOP}, timeout=6)
        results = []
        for s in data_163.get("result", {}).get("songs", []):
            title = html.unescape(s.get("name", "")).strip()
            artists = " / ".join(a.get("name", "").strip() for a in s.get("artists", []) if a.get("name"))
            album = html.unescape(s.get("album", {}).get("name", "")).strip()
            duration = int((s.get("duration", 0) or 0) / 1000)
            pic = s.get("album", {}).get("picUrl", "") or ""
            results.append(
                {
                    "id": str(s.get("id")),
                    "title": title,
                    "artist": artists,
                    "album": album,
                    "duration": duration,
                    "cover_url": pic,
                    "source": "163",
                    "quality_label": "标准",
                }
            )
        return results

    def resolve_candidates(self, song_item, quality="320", cookie="", has_ffmpeg=False):
        sid = str(song_item.get("id") or "").strip()
        if not sid:
            return []
        return [
            {
                "label": "网易云主线路",
                "url": f"https://music.163.com/song/media/outer/url?id={sid}.mp3",
                "ext": "mp3",
                "headers": {"User-Agent": UA_DESKTOP},
                "source": "163",
                "bitrate_hint": 128,
                "needs_proxy_cache": False,
            }
        ]


class BiliMusicSource(BaseMusicSource):
    """B 站公开音频源（补充 Live、翻唱与平台稀缺曲目，自动转 320k MP3）"""

    key = "bili"
    label = "B站"

    _spi_lock = threading.Lock()
    _spi_cookie = ""
    _spi_expire = 0.0

    @classmethod
    def _get_spi_cookie(cls):
        now = time.time()
        with cls._spi_lock:
            if cls._spi_cookie and now < cls._spi_expire:
                return cls._spi_cookie
        try:
            data = _http_get_json(
                "https://api.bilibili.com/x/frontend/finger/spi",
                headers={"User-Agent": UA_DESKTOP, "Referer": "https://www.bilibili.com/"},
                timeout=5,
            )
            d = data.get("data") or {}
            b3 = d.get("b_3", "")
            b4 = d.get("b_4", "")
            ck = f"buvid3={b3}; buvid4={b4}" if b3 else "buvid3=infoc;"
        except Exception:
            ck = "buvid3=infoc;"
        with cls._spi_lock:
            cls._spi_cookie = ck
            cls._spi_expire = now + 3600
        return ck

    @staticmethod
    def _parse_duration_str(dur_str):
        parts = [p for p in str(dur_str or "").strip().split(":") if p.isdigit()]
        if len(parts) == 2:
            return int(parts[0]) * 60 + int(parts[1])
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
        return 0

    def search(self, query, limit=12):
        ck = self._get_spi_cookie()
        url = (
            "https://api.bilibili.com/x/web-interface/search/type?search_type=video"
            f"&keyword={urllib.parse.quote(query)}&page=1&page_size={int(min(limit, 20))}"
        )
        headers = {"User-Agent": UA_DESKTOP, "Referer": "https://www.bilibili.com/", "Cookie": ck}
        data = _http_get_json(url, headers=headers, timeout=6)
        if data.get("code", -1) != 0:
            return []
        results = []
        for item in data.get("data", {}).get("result", []) or []:
            bvid = (item.get("bvid") or "").strip()
            if not bvid:
                continue
            dur = self._parse_duration_str(item.get("duration"))
            if dur < 30 or dur > 900:
                continue
            raw_title = re.sub(r"<[^>]+>", "", str(item.get("title") or ""))
            title = html.unescape(raw_title).strip()
            author = html.unescape(str(item.get("author") or "")).strip() or "B站UP主"
            pic = str(item.get("pic") or "").strip()
            if pic.startswith("//"):
                pic = "https:" + pic
            results.append(
                {
                    "id": bvid,
                    "title": title,
                    "artist": author,
                    "album": "B站音频",
                    "duration": dur,
                    "cover_url": pic,
                    "source": "bili",
                    "quality_label": "高码音频",
                }
            )
            if len(results) >= limit:
                break
        return results

    def resolve_candidates(self, song_item, quality="320", cookie="", has_ffmpeg=False):
        bvid = str(song_item.get("id") or "").strip()
        if not bvid or not has_ffmpeg:
            return []
        ck = self._get_spi_cookie()
        headers = {"User-Agent": UA_DESKTOP, "Referer": "https://www.bilibili.com/", "Cookie": ck}
        try:
            view = _http_get_json(
                f"https://api.bilibili.com/x/web-interface/view?bvid={urllib.parse.quote(bvid)}",
                headers=headers,
                timeout=6,
            )
            cid = view.get("data", {}).get("cid")
            if not cid:
                return []
            play = _http_get_json(
                f"https://api.bilibili.com/x/player/playurl?bvid={urllib.parse.quote(bvid)}&cid={cid}&qn=64&fnval=16",
                headers=headers,
                timeout=6,
            )
            audios = play.get("data", {}).get("dash", {}).get("audio") or []
            audios_sorted = sorted(audios, key=lambda x: int(x.get("bandwidth", 0) or 0), reverse=True)
            candidates = []
            for idx, a in enumerate(audios_sorted[:2], 1):
                u = (a.get("baseUrl") or a.get("base_url") or "").strip()
                if not u:
                    continue
                bw_kbps = max(64, int((a.get("bandwidth", 0) or 0) / 1000))
                candidates.append(
                    {
                        "label": f"B站音频流{idx}({bw_kbps}k)",
                        "url": u,
                        "ext": "m4a",
                        "headers": headers,
                        "source": "bili",
                        "bitrate_hint": bw_kbps,
                        "needs_proxy_cache": True,
                    }
                )
            return candidates
        except Exception:
            return []


SOURCE_REGISTRY = {
    "qq": QQMusicSource(),
    "kuwo": KuwoMusicSource(),
    "163": NeteaseMusicSource(),
    "bili": BiliMusicSource(),
}


def get_source_plugin(key):
    return SOURCE_REGISTRY.get(key)


def check_qq_cookie_status(cookie_str):
    """
    真实联网验证 QQ 音乐 Cookie 是否有效及已解锁音质（M800 320k / F000 无损）。
    返回: (ok: bool, message: str, detail: dict)
    """
    raw_in = str(cookie_str or "").strip()
    is_current_cfg = raw_in == get_source_config().get("qq_cookie", "").strip()

    def _sync_valid(val):
        if is_current_cfg:
            set_qq_cookie_valid(val)

    info = parse_qq_cookie(cookie_str)
    if not info["has_auth"]:
        _sync_valid(False)
        return (
            False,
            "未检测到有效的 uin 或 qm_keyst / qqmusic_key，请从 y.qq.com 复制完整 Cookie。",
            {"uin": info.get("masked_uin", ""), "vip": False, "mp3_320": False, "flac": False},
        )

    qq_src = SOURCE_REGISTRY["qq"]
    # 使用代表性 VIP 曲目探测会员高音质授权
    test_mid = "0039MnYb0qxYhV"
    test_media = "003Qui1q2u1Zho"
    try:
        pairs = qq_src._request_vkey(
            test_mid,
            [f"M800{test_media}.mp3", f"F000{test_media}.flac"],
            cookie_str=info["raw"],
        )
        if not pairs:
            # 退一步单条探测
            pairs = qq_src._request_vkey(test_mid, [f"M800{test_media}.mp3"], cookie_str=info["raw"])
            if not pairs:
                pairs = qq_src._request_vkey(test_mid, [f"F000{test_media}.flac"], cookie_str=info["raw"])
    except Exception as e:
        return (
            False,
            f"连接 QQ 音乐校验服务失败：{e}",
            {"uin": info["masked_uin"], "vip": False, "mp3_320": False, "flac": False},
        )

    has_320 = False
    has_flac = False
    first_url = ""
    for fname, url in pairs:
        if not first_url:
            first_url = url
        if fname.startswith("M800"):
            has_320 = True
        elif fname.startswith("F000"):
            has_flac = True

    if not first_url:
        extra_tip = ""
        if not info["key"].startswith(("Q_H_L_", "W_X_")):
            extra_tip = "检测到当前可能是临时扫码凭据（非长期 Q_H_L_/W_X_ 密钥），"
        _sync_valid(False)
        return (
            False,
            f"账号 {info['masked_uin']} {extra_tip}Cookie 已过期或无绿钻/VIP 听歌权限，请重新扫码或切换「手机 QQ / 微信扫码」。",
            {"uin": info["masked_uin"], "vip": False, "mp3_320": False, "flac": False},
        )

    # 轻量 HEAD 二次核验链接真实可下载且非试听/拦截页
    try:
        req = urllib.request.Request(first_url, headers=qq_src._base_headers(info["raw"]), method="HEAD")
        with urllib.request.urlopen(req, timeout=6) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" in ctype or "application/json" in ctype:
                _sync_valid(False)
                return (
                    False,
                    f"账号 {info['masked_uin']} 校验返回异常页面，Cookie 可能已失效。",
                    {"uin": info["masked_uin"], "vip": False, "mp3_320": False, "flac": False},
                )
            clen_str = resp.headers.get("Content-Length")
            if clen_str and clen_str.isdigit() and int(clen_str) < 1_000_000:
                _sync_valid(False)
                return (
                    False,
                    f"账号 {info['masked_uin']} 仅返回试听片段（{int(clen_str) // 1024}KB），请确认绿钻/超级会员有效。",
                    {"uin": info["masked_uin"], "vip": False, "mp3_320": False, "flac": False},
                )
    except Exception:
        # 部分节点禁止 HEAD，只要 vkey 成功签发非空 purl 仍视为有效
        pass

    unlocked = []
    if has_320:
        unlocked.append("320k MP3")
    if has_flac:
        unlocked.append("无损 FLAC")
    unlock_txt = " / ".join(unlocked) if unlocked else "标准音质"
    _sync_valid(True)
    return (
        True,
        f"QQ 音乐会员登录有效（账号 {info['masked_uin']} · 已解锁 {unlock_txt}）",
        {"uin": info["masked_uin"], "vip": True, "mp3_320": has_320, "flac": has_flac},
    )


def search_multi_sources(keyword, limit=30, sources=None):
    """
    并发查询启用的多音源插件，各源独立超时隔离并按优先级聚合。
    若全部音源失败则抛出 RuntimeError。
    """
    if not keyword or not str(keyword).strip():
        return []

    query = str(keyword).strip()
    cfg = get_source_config()
    target_keys = [k for k in (sources or cfg.get("enabled") or ["qq", "kuwo", "163"]) if k in SOURCE_REGISTRY]
    if not target_keys:
        target_keys = ["qq", "kuwo", "163"]

    has_qq_auth = parse_qq_cookie(cfg.get("qq_cookie", ""))["has_auth"]
    # 已配置 QQ 会员时优先把 QQ 音乐置前展示
    if has_qq_auth and "qq" in target_keys:
        target_keys = ["qq"] + [k for k in target_keys if k != "qq"]

    per_limit = max(8, min(20, int(limit * 0.6))) if len(target_keys) > 1 else limit
    per_source_results = {}
    errors = []

    def _run_one(src_key):
        plugin = SOURCE_REGISTRY[src_key]
        return plugin.search(query, limit=per_limit)

    with ThreadPoolExecutor(max_workers=min(4, len(target_keys))) as pool:
        fut_map = {pool.submit(_run_one, k): k for k in target_keys}
        for fut in as_completed(fut_map):
            k = fut_map[fut]
            try:
                per_source_results[k] = fut.result() or []
            except Exception as e:
                per_source_results[k] = []
                errors.append(f"{SOURCE_LABELS.get(k, k)}源异常: {e}")

    # 分层交织聚合：先确保主源前排高匹配条目可见，再交叉展示其他音源结果
    merged = []
    primary_key = target_keys[0]
    primary_list = per_source_results.get(primary_key, [])
    if has_qq_auth and primary_key == "qq" and primary_list:
        head_take = min(len(primary_list), max(6, limit // 3))
        merged.extend(primary_list[:head_take])
        per_source_results[primary_key] = primary_list[head_take:]

    idx = 0
    while len(merged) < limit:
        added_any = False
        for k in target_keys:
            lst = per_source_results.get(k, [])
            if idx < len(lst):
                merged.append(lst[idx])
                added_any = True
                if len(merged) >= limit:
                    break
        if not added_any:
            break
        idx += 1

    if not merged and errors:
        raise RuntimeError("；".join(errors))

    return merged[:limit]


def _hash33(text, seed=0):
    """计算腾讯 ptlogin ptqrtoken (seed=0) 与 OAuth g_tk (seed=5381)"""
    e = int(seed)
    for ch in str(text or ""):
        e += (e << 5) + ord(ch)
    return 2147483647 & e


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """阻止自动跟随 301/302 重定向，直接返回响应以便截获 Location 中的 OAuth code"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class QQQrLoginSession:
    """QQ 音乐官方网页扫码登录会话（纯标准库实现）"""

    XLOGIN_URL = (
        "https://xui.ptlogin2.qq.com/cgi-bin/xlogin"
        "?appid=716027609&daid=383&style=33&login_text=%E7%99%BB%E5%BD%95"
        "&hide_title_bar=1&hide_border=1&target=self"
        "&s_url=https%3A%2F%2Fgraph.qq.com%2Foauth2.0%2Flogin_jump"
        "&pt_3rd_aid=100497308"
        "&pt_feedback_link=https%3A%2F%2Fsupport.qq.com%2Fproducts%2F77942"
    )
    QR_SHOW_URL = (
        "https://ssl.ptlogin2.qq.com/ptqrshow"
        "?appid=716027609&e=2&l=M&s=3&d=72&v=4&t={rand_ts}&daid=383&pt_3rd_aid=100497308"
    )
    AUTHORIZE_URL = "https://graph.qq.com/oauth2.0/authorize"
    REDIRECT_URI = "https://y.qq.com/portal/wx_redirect.html?login_type=1&surl=https://y.qq.com/"
    MUSICU_URL = "https://u.y.qq.com/cgi-bin/musicu.fcg"

    def __init__(self):
        self._cj = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._cj))
        self._noredirect_opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self._cj),
            _NoRedirectHandler(),
        )
        self._pt_login_sig = ""
        self._qrsig = ""

    def _cookie_value(self, name, domain_suffix=""):
        for c in self._cj:
            if c.name == name and (not domain_suffix or domain_suffix in (c.domain or "")):
                return c.value
        return ""

    def fetch_qr(self):
        """初始化扫码会话并拉取官方 PNG 二维码字节流"""
        self._cj.clear()
        req1 = urllib.request.Request(
            self.XLOGIN_URL,
            headers={"User-Agent": UA_DESKTOP, "Referer": "https://y.qq.com/"},
        )
        with self._opener.open(req1, timeout=8) as r1:
            r1.read()

        self._pt_login_sig = self._cookie_value("pt_login_sig")
        qr_url = self.QR_SHOW_URL.format(rand_ts=f"{time.time():.6f}")
        req2 = urllib.request.Request(
            qr_url,
            headers={"User-Agent": UA_DESKTOP, "Referer": "https://xui.ptlogin2.qq.com/"},
        )
        with self._opener.open(req2, timeout=8) as r2:
            png_bytes = r2.read()

        self._qrsig = self._cookie_value("qrsig")
        if not png_bytes.startswith(b"\x89PNG") or not self._qrsig:
            raise RuntimeError("未能获取到有效的 QQ 登录二维码或 qrsig 会话")
        return png_bytes

    def poll(self):
        """
        轮询二维码状态。
        返回: (status_kind, message, extra_dict)
        status_kind in ("waiting", "scanned", "expired", "confirmed", "error")
        """
        if not self._qrsig:
            return ("error", "扫码会话未初始化，请刷新二维码", {})

        tok = _hash33(self._qrsig, 0)
        action_ms = int(time.time() * 1000)
        poll_url = (
            "https://ssl.ptlogin2.qq.com/ptqrlogin"
            f"?u1={urllib.parse.quote('https://graph.qq.com/oauth2.0/login_jump', safe='')}"
            f"&ptqrtoken={tok}&ptredirect=0&h=1&t=1&g=1&from_ui=1&ptlang=2052"
            f"&action=0-0-{action_ms}&js_ver=20102616&js_type=1"
            f"&login_sig={urllib.parse.quote(self._pt_login_sig, safe='')}"
            "&pt_uistyle=40&aid=716027609&daid=383&pt_3rd_aid=100497308&"
        )
        req = urllib.request.Request(
            poll_url,
            headers={"User-Agent": UA_DESKTOP, "Referer": "https://xui.ptlogin2.qq.com/"},
        )
        with self._opener.open(req, timeout=8) as resp:
            txt = resp.read().decode("utf-8", errors="ignore").strip()

        m = re.search(
            r"ptuiCB\(\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*\)",
            txt,
        )
        if not m:
            return ("error", f"扫码状态解析异常：{txt[:120]}", {})

        code, _sub, jump_url, _st, msg, nickname = m.groups()
        if code == "66":
            return ("waiting", "请使用手机 QQ 扫描二维码", {})
        if code == "67":
            return ("scanned", "已扫码，请在手机 QQ 上点击确认登录", {})
        if code == "65":
            return ("expired", "二维码已过期，请点击刷新二维码", {})
        if code == "0":
            return (
                "confirmed",
                "扫码确认成功，正在换取 QQ 音乐会员登录态...",
                {"sig_url": jump_url, "nickname": nickname},
            )
        return ("error", msg or f"扫码状态异常 ({code})", {})

    def exchange_cookie(self, sig_url, nickname=""):
        """
        用扫码确认后的 sig_url 完成 check_sig -> OAuth authorize -> QQLogin 换取 Cookie。
        返回: (ok: bool, cookie_or_err: str, detail: dict)
        """
        if not sig_url:
            return (False, "缺少扫码确认回调地址", {})

        # Step A: 访问 check_sig 写入 graph.qq.com 域凭证
        try:
            req_sig = urllib.request.Request(
                sig_url,
                headers={"User-Agent": UA_DESKTOP, "Referer": "https://xui.ptlogin2.qq.com/"},
            )
            with self._opener.open(req_sig, timeout=8) as r_sig:
                r_sig.read()
        except Exception as e:
            return (False, f"校验扫码票据失败：{e}", {})

        # Step B: 取 p_skey / skey 计算 g_tk
        p_skey = self._cookie_value("p_skey", "graph.qq.com") or self._cookie_value("p_skey") or self._cookie_value("skey")
        if not p_skey:
            return (False, "未能获取 QQ 互联会话凭证 (p_skey)", {})
        g_tk = _hash33(p_skey, 5381)

        # Step C: 请求 OAuth 2.0 授权并截获 302 Location 中的 code
        form_data = urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": "100497308",
                "redirect_uri": self.REDIRECT_URI,
                "scope": "get_user_info,get_app_friends",
                "state": "state",
                "switch": "",
                "from_ptlogin": "1",
                "src": "1",
                "update_auth": "1",
                "openapi": "1010_1030",
                "g_tk": str(g_tk),
                "auth_time": str(int(time.time() * 1000)),
                "ui": str(uuid.uuid4()).upper(),
            }
        ).encode("utf-8")
        req_auth = urllib.request.Request(
            self.AUTHORIZE_URL,
            data=form_data,
            headers={
                "User-Agent": UA_DESKTOP,
                "Origin": "https://graph.qq.com",
                "Referer": "https://graph.qq.com/oauth2.0/show?which=Login&display=pc&response_type=code&client_id=100497308",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            method="POST",
        )

        location = ""
        body_text = ""
        http_status = 0
        try:
            with self._noredirect_opener.open(req_auth, timeout=8) as r_auth:
                http_status = getattr(r_auth, "status", 200)
                location = r_auth.headers.get("Location", "") or ""
                body_text = r_auth.read().decode("utf-8", errors="ignore")
        except urllib.error.HTTPError as he:
            http_status = he.code
            location = he.headers.get("Location", "") or ""
            try:
                body_text = he.read().decode("utf-8", errors="ignore")
            except Exception:
                body_text = ""
        except Exception as e:
            return (False, f"请求 QQ 互联授权失败：{e}", {})

        code_match = re.search(r"[?&]code=([A-Za-z0-9_-]+)", location or body_text)
        if not code_match:
            return (
                False,
                f"未获取到 OAuth 授权码 (HTTP {http_status})，请改用手动复制 Cookie 兜底",
                {},
            )
        oauth_code = code_match.group(1)

        # Step D: 用授权码向 QQ 音乐换取 musicid & musickey
        payload = {
            "comm": {"g_tk": 5381, "platform": "yqq", "ct": 24, "cv": 0},
            "req": {
                "module": "QQConnectLogin.LoginServer",
                "method": "QQLogin",
                "param": {"code": oauth_code},
            },
        }
        try:
            req_login = urllib.request.Request(
                self.MUSICU_URL,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={
                    "User-Agent": UA_DESKTOP,
                    "Referer": "https://y.qq.com/",
                    "Origin": "https://y.qq.com",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with self._opener.open(req_login, timeout=8) as r_login:
                login_data = json.loads(r_login.read().decode("utf-8", errors="ignore"))
        except Exception as e:
            return (False, f"换取 QQ 音乐登录态失败：{e}", {})

        req_block = login_data.get("req") or {}
        d = req_block.get("data") or {}
        if req_block.get("code", 0) != 0 and not d:
            return (False, f"QQ 音乐登录接口返回异常 (code={req_block.get('code')})", {})

        musicid = str(
            d.get("musicid")
            or d.get("str_musicid")
            or d.get("uin")
            or self._cookie_value("uin", "qq.com").lstrip("oO0")
            or ""
        ).strip()
        musickey = str(
            d.get("musickey")
            or d.get("qm_keyst")
            or d.get("qqmusic_key")
            or self._cookie_value("qqmusic_key", "qq.com")
            or self._cookie_value("qm_keyst", "qq.com")
            or ""
        ).strip()
        if not musicid or not musickey:
            return (
                False,
                "QQ 登录接口未返回完整 musicid/musickey，请检查账号或改用手动复制 Cookie",
                {},
            )

        parts = [
            f"uin={musicid}",
            f"qqmusic_key={musickey}",
            f"qm_keyst={musickey}",
            "tmeLoginType=2",
        ]
        for field, ck_name in (
            ("encryptUin", "euin"),
            ("openid", "psrf_qqopenid"),
            ("unionid", "psrf_qqunionid"),
            ("refresh_key", "psrf_qqrefresh_token"),
        ):
            val = str(d.get(field) or "").strip()
            if val:
                parts.append(f"{ck_name}={val}")

        cookie_str = "; ".join(parts)
        final_nick = str(d.get("nick") or nickname or "").strip()
        return (True, cookie_str, {"uin": musicid, "nickname": final_nick})


class WeChatQrLoginSession:
    """QQ 音乐官方微信扫码登录会话（适用于微信账号绿钻/会员）"""

    WX_APPID = "wx48db31d50e334801"
    QRCONNECT_URL = (
        "https://open.weixin.qq.com/connect/qrconnect"
        "?appid=wx48db31d50e334801"
        "&redirect_uri=https%3A%2F%2Fy.qq.com%2Fportal%2Fwx_redirect.html%3Flogin_type%3D2%26surl%3Dhttps%3A%2F%2Fy.qq.com%2F"
        "&response_type=code&scope=snsapi_login&state=STATE"
    )
    MUSICU_URL = "https://u.y.qq.com/cgi-bin/musicu.fcg"

    def __init__(self):
        self._cj = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._cj))
        self._uuid = ""
        self._last_code = ""

    def _cookie_value(self, name, domain_suffix=""):
        for c in self._cj:
            if c.name == name and (not domain_suffix or domain_suffix in (c.domain or "")):
                return c.value
        return ""

    def fetch_qr(self):
        """请求微信开放平台获取 QQ 音乐登录二维码图片字节流"""
        self._cj.clear()
        self._uuid = ""
        self._last_code = ""
        req1 = urllib.request.Request(
            self.QRCONNECT_URL,
            headers={"User-Agent": UA_DESKTOP, "Referer": "https://y.qq.com/"},
        )
        with self._opener.open(req1, timeout=8) as r1:
            html_txt = r1.read().decode("utf-8", errors="ignore")

        m = re.search(r"/connect/qrcode/([A-Za-z0-9_-]+)", html_txt)
        if not m:
            raise RuntimeError("未能从微信开放平台获取到登录二维码 UUID")
        self._uuid = m.group(1)

        img_url = f"https://open.weixin.qq.com/connect/qrcode/{self._uuid}"
        req2 = urllib.request.Request(
            img_url,
            headers={"User-Agent": UA_DESKTOP, "Referer": "https://open.weixin.qq.com/"},
        )
        with self._opener.open(req2, timeout=8) as r2:
            img_bytes = r2.read()

        if not img_bytes or len(img_bytes) < 1000:
            raise RuntimeError("未能获取到有效的微信登录二维码图片")
        return img_bytes

    def poll(self):
        """
        长轮询微信扫码状态（单次短超时 3.5s，便于界面即时响应取消/切换）。
        返回: (status_kind, message, extra_dict)
        """
        if not self._uuid:
            return ("error", "微信扫码会话未初始化，请刷新二维码", {})

        last_part = f"&last={self._last_code}" if self._last_code else ""
        lp_url = (
            f"https://lp.open.weixin.qq.com/connect/l/qrconnect"
            f"?uuid={self._uuid}{last_part}&_={int(time.time() * 1000)}"
        )
        req = urllib.request.Request(
            lp_url,
            headers={"User-Agent": UA_DESKTOP, "Referer": "https://open.weixin.qq.com/"},
        )
        try:
            with self._opener.open(req, timeout=3.5) as resp:
                txt = resp.read().decode("utf-8", errors="ignore")
        except TimeoutError:
            kind = "scanned" if self._last_code == "404" else "waiting"
            msg = "已扫码，请在手机微信上点击确认登录" if kind == "scanned" else "请使用手机微信扫描二维码"
            return (kind, msg, {})
        except urllib.error.URLError as ue:
            if isinstance(ue.reason, TimeoutError) or "timed out" in str(ue.reason).lower():
                kind = "scanned" if self._last_code == "404" else "waiting"
                msg = "已扫码，请在手机微信上点击确认登录" if kind == "scanned" else "请使用手机微信扫描二维码"
                return (kind, msg, {})
            raise

        m_err = re.search(r"window\.wx_errcode\s*=\s*(\d+)", txt)
        m_code = re.search(r"window\.wx_code\s*=\s*'([^']*)'", txt)
        errcode = m_err.group(1) if m_err else ""
        wx_code = m_code.group(1) if m_code else ""

        if errcode == "408":
            return ("waiting", "请使用手机微信扫描二维码", {})
        if errcode == "404":
            self._last_code = "404"
            return ("scanned", "已扫码，请在手机微信上点击确认登录", {})
        if errcode == "402":
            return ("expired", "二维码已过期，请点击刷新二维码", {})
        if errcode == "403":
            return ("error", "已取消微信授权，请点击刷新重试", {})
        if errcode == "405" and wx_code:
            return ("confirmed", "微信确认成功，正在换取 QQ 音乐会员登录态...", {"wx_code": wx_code})
        return ("error", f"微信扫码状态异常 ({errcode or txt[:60]})", {})

    def exchange_cookie(self, wx_code):
        """将微信授权 wx_code 换取 QQ 音乐会员登录 Cookie"""
        if not wx_code:
            return (False, "缺少微信授权码 (wx_code)", {})

        payload = {
            "comm": {"tmeLoginType": "1", "ct": 24, "cv": 0, "platform": "yqq"},
            "req": {
                "module": "music.login.LoginServer",
                "method": "Login",
                "param": {"code": wx_code, "strAppid": self.WX_APPID},
            },
        }
        try:
            req = urllib.request.Request(
                self.MUSICU_URL,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={
                    "User-Agent": UA_DESKTOP,
                    "Referer": "https://y.qq.com/",
                    "Origin": "https://y.qq.com",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with self._opener.open(req, timeout=8) as resp:
                login_data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        except Exception as e:
            return (False, f"换取 QQ 音乐微信登录态失败：{e}", {})

        req_block = login_data.get("req") or {}
        d = req_block.get("data") or {}
        if req_block.get("code", 0) != 0 and not d:
            return (False, f"QQ 音乐微信登录返回异常 (code={req_block.get('code')})", {})

        musicid = str(
            d.get("musicid")
            or d.get("str_musicid")
            or d.get("uin")
            or self._cookie_value("wxuin", "qq.com")
            or self._cookie_value("uin", "qq.com").lstrip("oO0")
            or ""
        ).strip()
        musickey = str(
            d.get("musickey")
            or d.get("qm_keyst")
            or d.get("qqmusic_key")
            or self._cookie_value("qqmusic_key", "qq.com")
            or self._cookie_value("qm_keyst", "qq.com")
            or ""
        ).strip()
        if not musicid or not musickey:
            return (False, "微信登录未返回完整 musicid/musickey，请重试或改用手动复制 Cookie", {})

        parts = [
            f"uin={musicid}",
            f"wxuin={musicid}",
            f"qqmusic_key={musickey}",
            f"qm_keyst={musickey}",
            "tmeLoginType=1",
        ]
        for field, ck_name in (
            ("encryptUin", "euin"),
            ("openid", "wxopenid"),
            ("unionid", "wxunionid"),
            ("refresh_key", "wxrefresh_token"),
        ):
            val = str(d.get(field) or "").strip()
            if val:
                parts.append(f"{ck_name}={val}")

        cookie_str = "; ".join(parts)
        final_nick = str(d.get("nick") or "").strip()
        return (True, cookie_str, {"uin": musicid, "nickname": final_nick})


def _mqtt_encode_varint(x):
    out = bytearray()
    while True:
        b = x % 128
        x //= 128
        if x > 0:
            b |= 0x80
        out.append(b)
        if x == 0:
            break
    return bytes(out)


def _mqtt_decode_varint(buf, offset):
    val = 0
    mult = 1
    while offset < len(buf):
        b = buf[offset]
        offset += 1
        val += (b & 0x7F) * mult
        if not (b & 0x80):
            return val, offset
        mult *= 128
        if mult > 128 ** 4:
            raise ValueError("Malformed MQTT varint")
    raise EOFError("Truncated MQTT varint")


def _mqtt_encode_str(s):
    b = str(s or "").encode("utf-8")
    return struct.pack("!H", len(b)) + b


def _mqtt_encode_user_prop(k, v):
    return bytes([0x26]) + _mqtt_encode_str(k) + _mqtt_encode_str(v)


def _ws_send_frame(sock, opcode, data=b""):
    mask = os.urandom(4)
    header = bytearray([0x80 | (opcode & 0x0F)])
    n = len(data)
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", n))
    header.extend(mask)
    masked = bytes(data[i] ^ mask[i % 4] for i in range(n))
    sock.sendall(bytes(header) + masked)


def _ws_recv_frame(sock):
    def read_exact(n):
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise EOFError("WebSocket closed")
            buf.extend(chunk)
        return bytes(buf)

    b1, b2 = read_exact(2)
    opcode = b1 & 0x0F
    has_mask = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", read_exact(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", read_exact(8))[0]
    mask = read_exact(4) if has_mask else None
    payload = read_exact(length)
    if mask:
        payload = bytes(payload[i] ^ mask[i % 4] for i in range(length))
    return opcode, payload


def _mqtt_parse_publish(pkt):
    """解析 MQTT 5.0 PUBLISH 数据包，返回 (topic, user_props, payload_bytes)"""
    if not pkt or (pkt[0] & 0xF0) != 0x30:
        return ("", {}, b"")
    qos = (pkt[0] >> 1) & 0x03
    _rem_len, pos = _mqtt_decode_varint(pkt, 1)

    topic_len = struct.unpack("!H", pkt[pos : pos + 2])[0]
    pos += 2
    topic = pkt[pos : pos + topic_len].decode("utf-8", errors="ignore")
    pos += topic_len

    if qos > 0:
        pos += 2  # packet_id

    props_len, pos = _mqtt_decode_varint(pkt, pos)
    props_end = min(len(pkt), pos + props_len)
    user_props = {}

    one_byte_ids = {0x01, 0x17, 0x19, 0x24, 0x25, 0x28, 0x29, 0x2A}
    two_byte_ids = {0x13, 0x21, 0x22, 0x23}
    four_byte_ids = {0x02, 0x11, 0x18, 0x27}
    str_or_bin_ids = {0x03, 0x08, 0x09, 0x12, 0x15, 0x16, 0x1A, 0x1C, 0x1F}

    while pos < props_end:
        pid, pos = _mqtt_decode_varint(pkt, pos)
        if pid == 0x26:
            kl = struct.unpack("!H", pkt[pos : pos + 2])[0]
            pos += 2
            k = pkt[pos : pos + kl].decode("utf-8", errors="ignore")
            pos += kl
            vl = struct.unpack("!H", pkt[pos : pos + 2])[0]
            pos += 2
            v = pkt[pos : pos + vl].decode("utf-8", errors="ignore")
            pos += vl
            user_props[k] = v
        elif pid in one_byte_ids:
            pos += 1
        elif pid in two_byte_ids:
            pos += 2
        elif pid in four_byte_ids:
            pos += 4
        elif pid == 0x0B:
            _sub_id, pos = _mqtt_decode_varint(pkt, pos)
        elif pid in str_or_bin_ids:
            slen = struct.unpack("!H", pkt[pos : pos + 2])[0]
            pos += 2 + slen
        else:
            break

    return (topic, user_props, pkt[props_end:])


class QQMusicAppQrLoginSession:
    """QQ 音乐官方 App 扫码登录会话（CreateQRCode + MQTT 5.0 over WebSocket 实时推送）"""

    MUSICU_URL = "https://u.y.qq.com/cgi-bin/musicu.fcg"
    WS_HOST = "mu.y.qq.com"
    WS_PORT = 443
    WS_PATH = "/ws/handshake"

    def __init__(self):
        self._sock = None
        self._sock_lock = threading.Lock()
        self._qrcode_id = ""
        self._expire_at = 0.0
        self._last_ping = 0.0

    def close(self):
        with self._sock_lock:
            s = self._sock
            self._sock = None
        if s is not None:
            try:
                _ws_send_frame(s, 0x08, b"")
            except Exception:
                pass
            try:
                s.close()
            except Exception:
                pass

    def _connect_mqtt_ws(self, qrcode_id):
        ctx = ssl.create_default_context()
        last_code = -1

        for attempt in range(10):
            tls_sock = None
            try:
                raw_sock = socket.create_connection((self.WS_HOST, self.WS_PORT), timeout=8)
                tls_sock = ctx.wrap_socket(raw_sock, server_hostname=self.WS_HOST)
                tls_sock.settimeout(8)

                ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
                handshake = (
                    f"GET {self.WS_PATH} HTTP/1.1\r\n"
                    f"Host: {self.WS_HOST}\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Key: {ws_key}\r\n"
                    "Sec-WebSocket-Version: 13\r\n"
                    "Sec-WebSocket-Protocol: mqtt\r\n"
                    "Origin: https://y.qq.com\r\n\r\n"
                )
                tls_sock.sendall(handshake.encode("ascii"))

                hdr = b""
                while b"\r\n\r\n" not in hdr:
                    chunk = tls_sock.recv(1024)
                    if not chunk:
                        raise RuntimeError("QQ 音乐推送通道握手失败")
                    hdr += chunk
                status_line = hdr.split(b"\r\n", 1)[0].decode("utf-8", errors="ignore")
                if "101" not in status_line:
                    raise RuntimeError(f"WebSocket 握手异常: {status_line}")

                # MQTT 5.0 CONNECT
                conn_props = (
                    bytes([0x15]) + _mqtt_encode_str("pass")
                    + _mqtt_encode_user_prop("tmeAppID", "qqmusic")
                    + _mqtt_encode_user_prop("business", "management")
                    + _mqtt_encode_user_prop("hashTag", qrcode_id)
                    + _mqtt_encode_user_prop("clientTag", "management.user")
                    + _mqtt_encode_user_prop("userID", qrcode_id)
                )
                conn_vh = (
                    _mqtt_encode_str("MQTT")
                    + bytes([5, 0x02])
                    + struct.pack("!H", 45)
                    + _mqtt_encode_varint(len(conn_props))
                    + conn_props
                )
                conn_pay = _mqtt_encode_str("")
                pkt_conn = bytes([0x10]) + _mqtt_encode_varint(len(conn_vh) + len(conn_pay)) + conn_vh + conn_pay
                _ws_send_frame(tls_sock, 0x02, pkt_conn)

                _op, connack = _ws_recv_frame(tls_sock)
                code = connack[3] if len(connack) > 3 else -1
                if len(connack) >= 4 and (connack[0] & 0xF0) == 0x20 and code == 0x00:
                    # MQTT 5.0 SUBSCRIBE management.qrcode_login/<qrcode_id>
                    topic = f"management.qrcode_login/{qrcode_id}"
                    sub_props = (
                        _mqtt_encode_user_prop("authorization", "tmelogin")
                        + _mqtt_encode_user_prop("pubsub", "unicast")
                    )
                    sub_vh = struct.pack("!H", 1) + _mqtt_encode_varint(len(sub_props)) + sub_props
                    sub_pay = _mqtt_encode_str(topic) + bytes([0x00])
                    pkt_sub = bytes([0x82]) + _mqtt_encode_varint(len(sub_vh) + len(sub_pay)) + sub_vh + sub_pay
                    _ws_send_frame(tls_sock, 0x02, pkt_sub)

                    _op2, suback = _ws_recv_frame(tls_sock)
                    if len(suback) < 5 or (suback[0] & 0xF0) != 0x90 or suback[-1] != 0x00:
                        raise RuntimeError("订阅 QQ 音乐扫码结果通道失败")

                    tls_sock.settimeout(1.0)
                    return tls_sock

                last_code = code
                try:
                    tls_sock.close()
                except Exception:
                    pass
                # 156 (Use another server) / 157 (Server moved) 时重连切换后端节点
                if code in (156, 157) and attempt < 9:
                    time.sleep(0.08)
                    continue
                raise RuntimeError(f"MQTT 握手被拒绝 (code={code})")
            except Exception:
                if tls_sock is not None:
                    try:
                        tls_sock.close()
                    except Exception:
                        pass
                raise

        raise RuntimeError(f"MQTT 节点路由重试后仍失败 (code={last_code})")

    def fetch_qr(self):
        """生成 QQ 音乐 App 扫码二维码并连接实时推送通道"""
        self.close()
        payload = {
            "comm": {"ct": 23, "cv": 0},
            "req_0": {
                "module": "music.login.LoginServer",
                "method": "CreateQRCode",
                "param": {"tmeAppID": "qqmusic", "ct": 11, "cv": 14090008},
            },
        }
        data = _http_post_json(
            self.MUSICU_URL,
            payload,
            headers={"User-Agent": UA_DESKTOP, "Referer": "https://y.qq.com/", "Origin": "https://y.qq.com"},
            timeout=8,
        )
        req0 = data.get("req_0") or {}
        qdata = req0.get("data") or {}
        qrcode_id = (qdata.get("qrcodeID") or "").strip()
        qr_b64 = (qdata.get("qrcode") or "").strip()
        if "," in qr_b64:
            qr_b64 = qr_b64.split(",", 1)[1]
        if not qrcode_id or not qr_b64:
            raise RuntimeError("未能从 QQ 音乐服务端获取到登录二维码")

        png_bytes = base64.b64decode(qr_b64)
        if not png_bytes.startswith(b"\x89PNG"):
            raise RuntimeError("QQ 音乐返回的二维码图像格式异常")

        sock = self._connect_mqtt_ws(qrcode_id)
        with self._sock_lock:
            self._sock = sock
        self._qrcode_id = qrcode_id
        expires_in = int(qdata.get("expiresIn") or 300)
        self._expire_at = time.time() + max(60, min(expires_in, 600))
        self._last_ping = time.time()
        return png_bytes

    def _exchange_temp_cookies(self, raw_kv):
        """将扫码推送的临时凭据（如 expiresIn=300）换取正式长期 musickey"""
        temp_key = (
            raw_kv.get("qqmusic_key")
            or raw_kv.get("qm_keyst")
            or raw_kv.get("musickey")
            or ""
        ).strip()
        uin_str = (
            raw_kv.get("qqmusic_uin")
            or raw_kv.get("uin")
            or raw_kv.get("musicid")
            or raw_kv.get("str_musicid")
            or ""
        ).strip()
        qrcode_id = (raw_kv.get("qrcode_id") or self._qrcode_id or "").strip()
        login_type = str(raw_kv.get("tmeLoginType") or "2").strip()
        try:
            expires_in = int(raw_kv.get("qqmusic_key_expiresIn") or 0)
        except (TypeError, ValueError):
            expires_in = 0

        # 若已是长期正式密钥（Q_H_L_ / W_X_ 且非短临时票据），直接复用
        if temp_key.startswith(("Q_H_L_", "W_X_")) and (expires_in == 0 or expires_in > 600):
            cookie_str = "; ".join(f"{k}={v}" for k, v in raw_kv.items())
            return (True, cookie_str, {"nickname": ""})

        cj = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
        num_uin = int(uin_str) if uin_str.isdigit() else 0

        attempts = [
            (
                {
                    "tmeAppID": "qqmusic",
                    "tmeLoginType": 6,
                    "ct": 11,
                    "cv": 14090008,
                    "v": 14090008,
                },
                {
                    "musicid": num_uin,
                    "qrCodeID": qrcode_id,
                    "token": temp_key,
                },
            ),
            (
                {
                    "tmeAppID": "qqmusic",
                    "tmeLoginType": 6,
                    "ct": 19,
                    "cv": 1900,
                },
                {
                    "musicid": num_uin,
                    "qrCodeID": qrcode_id,
                    "token": temp_key,
                },
            ),
        ]

        last_code = -1
        last_err = ""
        for comm, param in attempts:
            payload = {
                "comm": comm,
                "req": {
                    "module": "music.login.LoginServer",
                    "method": "Login",
                    "param": param,
                },
            }
            try:
                req = urllib.request.Request(
                    self.MUSICU_URL,
                    data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    headers={
                        "User-Agent": UA_DESKTOP,
                        "Referer": "https://y.qq.com/",
                        "Origin": "https://y.qq.com",
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                with opener.open(req, timeout=8) as resp:
                    res = json.loads(resp.read().decode("utf-8", errors="ignore"))
            except Exception as e:
                last_err = str(e)
                continue

            req_blk = res.get("req") or {}
            last_code = req_blk.get("code", -1)
            d = req_blk.get("data") or {}
            last_err = str(d.get("errMsg") or d.get("errtip") or "")

            jar_kv = {c.name: c.value for c in cj if "qq.com" in (c.domain or "") and c.value}
            new_uin = str(
                d.get("musicid")
                or d.get("str_musicid")
                or d.get("uin")
                or jar_kv.get("uin")
                or jar_kv.get("qqmusic_uin")
                or uin_str
            ).strip()
            new_key = str(
                d.get("musickey")
                or d.get("qm_keyst")
                or d.get("qqmusic_key")
                or jar_kv.get("qqmusic_key")
                or jar_kv.get("qm_keyst")
                or ""
            ).strip()

            if req_blk.get("code", -1) == 0 and new_key and (
                new_key != temp_key or new_key.startswith(("Q_H_L_", "W_X_"))
            ):
                out_kv = {
                    k: v
                    for k, v in raw_kv.items()
                    if k not in ("qqmusic_key_expiresIn", "qqmusic_key_at", "qrcode_id")
                }
                final_lt = str(d.get("loginType") or login_type or "2").strip()
                out_kv["uin"] = new_uin
                out_kv["qqmusic_uin"] = new_uin
                out_kv["qqmusic_key"] = new_key
                out_kv["qm_keyst"] = new_key
                out_kv["tmeLoginType"] = final_lt
                for field, ck_name in (
                    ("encryptUin", "euin"),
                    ("openid", "psrf_qqopenid"),
                    ("unionid", "psrf_qqunionid"),
                    ("refresh_key", "psrf_qqrefresh_token"),
                ):
                    val = str(d.get(field) or "").strip()
                    if val:
                        out_kv[ck_name] = val
                final_cookie = "; ".join(f"{k}={v}" for k, v in out_kv.items() if v)
                nick = str(d.get("nick") or "").strip()
                return (True, final_cookie, {"nickname": nick})

        err_suffix = f", {last_err}" if last_err else ""
        return (
            False,
            f"临时扫码凭据换取正式登录态失败 (code={last_code}{err_suffix})，请点击刷新二维码重扫",
            {},
        )

    def poll(self):
        """等待并返回扫码推送事件"""
        with self._sock_lock:
            sock = self._sock
        if sock is None:
            return ("error", "扫码连接已关闭，请点击刷新二维码", {})

        if time.time() >= self._expire_at:
            self.close()
            return ("expired", "二维码已过期，请点击刷新二维码", {})

        if time.time() - self._last_ping >= 25:
            try:
                _ws_send_frame(sock, 0x02, b"\xc0\x00")
                self._last_ping = time.time()
            except Exception:
                self.close()
                return ("expired", "扫码连接已断开，请点击刷新二维码", {})

        try:
            op, payload = _ws_recv_frame(sock)
        except TimeoutError:
            return ("waiting", "", {})
        except EOFError:
            self.close()
            return ("expired", "扫码连接已断开，请点击刷新二维码", {})
        except OSError as oe:
            # 主动 close() 或 socket 超时
            if self._sock is None:
                return ("waiting", "", {})
            if "timed out" in str(oe).lower():
                return ("waiting", "", {})
            self.close()
            return ("expired", "扫码连接已断开，请点击刷新二维码", {})

        if op == 0x08:
            self.close()
            return ("expired", "扫码连接已关闭，请点击刷新二维码", {})
        if op == 0x09:
            try:
                _ws_send_frame(sock, 0x0A, payload)
            except Exception:
                pass
            return ("waiting", "", {})

        if payload and (payload[0] & 0xF0) == 0x30:
            _topic, user_props, msg_bytes = _mqtt_parse_publish(payload)
            ev_type = (user_props.get("type") or "").strip()
            body = {}
            if msg_bytes:
                try:
                    body = json.loads(msg_bytes.decode("utf-8", errors="ignore"))
                except Exception:
                    body = {}

            if ev_type == "scanned":
                if isinstance(body.get("expiresIn"), (int, float)) and body["expiresIn"] > 0:
                    self._expire_at = time.time() + body["expiresIn"]
                app_name = str(body.get("appName") or "QQ音乐").strip()
                return ("scanned", f"已使用 {app_name} 扫码，请在手机上点击确认登录", {})

            if ev_type == "cookies":
                cookies_dict = body.get("cookies") or {}
                raw_kv = {}
                for k, v in cookies_dict.items():
                    val = v.get("value") if isinstance(v, dict) else v
                    if val is not None and str(val).strip() != "":
                        raw_kv[str(k).strip()] = str(val).strip()

                # 自动补齐标准 uin / qqmusic_key / qm_keyst 别名
                if "uin" not in raw_kv:
                    for alias in ("qqmusic_uin", "musicid", "str_musicid", "wxuin", "p_uin", "o_cookie"):
                        if raw_kv.get(alias):
                            raw_kv["uin"] = raw_kv[alias]
                            break
                key_val = (
                    raw_kv.get("qqmusic_key")
                    or raw_kv.get("qm_keyst")
                    or raw_kv.get("musickey")
                    or ""
                )
                if key_val:
                    raw_kv.setdefault("qqmusic_key", key_val)
                    raw_kv.setdefault("qm_keyst", key_val)

                cookie_str = "; ".join(f"{k}={v}" for k, v in raw_kv.items())
                parsed = parse_qq_cookie(cookie_str)
                self.close()
                if not parsed["has_auth"]:
                    keys_hint = ", ".join(sorted(cookies_dict.keys())[:10]) or "无"
                    return ("error", f"扫码返回字段未识别 ({keys_hint})，请刷新重试", {})
                ok_ex, res_or_err, ex_detail = self._exchange_temp_cookies(raw_kv)
                if not ok_ex:
                    return ("error", res_or_err, {})
                return (
                    "confirmed",
                    "QQ 音乐扫码登录成功，正在校验会员权限...",
                    {"cookie_str": res_or_err, "nickname": ex_detail.get("nickname", "")},
                )

            if ev_type == "canceled":
                return ("error", "你已在手机上取消登录，请重新扫码或刷新", {})

            if ev_type == "loginFailed":
                self.close()
                return ("error", "扫码登录失败，请点击刷新二维码重试", {})

        return ("waiting", "", {})



