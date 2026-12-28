#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os
import re
import json
import time
import uuid
import shutil
import base64
import hashlib
import html
import tempfile
import subprocess
import threading
import concurrent.futures
import urllib.request
import urllib.parse
import app_paths
from id3_helper import embed_metadata, get_mp3_info
import music_sources
from music_sources import (
    SOURCE_LABELS,
    configure_sources,
    get_source_config,
    check_qq_cookie_status,
    is_qq_vip_active,
    set_qq_cookie_valid,
    get_qq_cookie_valid,
    find_ffmpeg,
    QQQrLoginSession,
    WeChatQrLoginSession,
    QQMusicAppQrLoginSession,
)

PLAYLIST_LOCK = threading.RLock()

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
}

# 酷我 VIP 拦截语音提示文件特征（固定返回 181KB 的 588957081.mp3）
KUWO_VIP_PLACEHOLDER_MARKERS = ("588957081.mp3",)


def sanitize_filename(name):
    clean = re.sub(r'[\\/*?:"<>|]', "_", str(name or "")).strip()
    return clean if clean else "unknown"


def normalize_key(text):
    """用于曲库去重匹配的标准化字符串"""
    s = html.unescape(str(text or "")).strip().lower()
    s = re.sub(r"\s+", " ", s)
    return s


def atomic_write_json(filepath, data):
    """原子写入 JSON 文件，防止写入中途崩溃/断电导致 playlist.json 损坏"""
    parent = os.path.dirname(os.path.abspath(filepath))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = filepath + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            try:
                os.fsync(f.fileno())
            except Exception:
                pass
        os.replace(tmp_path, filepath)
    except Exception:
        _cleanup_file_quiet(tmp_path)
        raise


def load_playlist(library_dir):
    """安全加载曲库 playlist.json"""
    playlist_file = os.path.join(library_dir, "playlist.json")
    default_data = {"version": "2.0", "total": 0, "songs": []}
    if not os.path.exists(playlist_file):
        return default_data
    try:
        with open(playlist_file, "r", encoding="utf-8") as pf:
            data = json.load(pf)
            if isinstance(data, dict) and isinstance(data.get("songs"), list):
                return data
    except Exception:
        pass
    return default_data


def build_existing_index(songs):
    """构建已有歌曲索引集合，用于搜索结果标注与下载前去重"""
    pair_keys = set()
    file_keys = set()
    for s in songs:
        t = normalize_key(s.get("title"))
        a = normalize_key(s.get("artist"))
        if t:
            pair_keys.add((t, a))
            # 也收录第一歌手，兼容 "周杰伦 / 杨瑞代" vs "周杰伦"
            first_artist = re.split(r"[/&_、,，]", a)[0].strip()
            if first_artist:
                pair_keys.add((t, first_artist))
        fn = s.get("file", "")
        if fn:
            file_keys.add(fn.lower())
    return pair_keys, file_keys


def is_song_in_index(title, artist, pair_keys, file_keys=None, mp3_filename=None):
    t = normalize_key(title)
    a = normalize_key(artist)
    if (t, a) in pair_keys:
        return True
    first_artist = re.split(r"[/&_、,，]", a)[0].strip()
    if first_artist and (t, first_artist) in pair_keys:
        return True
    if file_keys and mp3_filename and mp3_filename.lower() in file_keys:
        return True
    return False


def find_local_song_match(songs, title, artist):
    """按标准化歌名与歌手在本地曲库中查找匹配歌曲（优先精确匹配，其次第一歌手匹配）"""
    t = normalize_key(title)
    a = normalize_key(artist)
    if not t:
        return None
    first_artist = re.split(r"[/&_、,，]", a)[0].strip()

    first_match = None
    for s in songs or []:
        st = normalize_key(s.get("title"))
        if st != t:
            continue
        sa = normalize_key(s.get("artist"))
        if sa == a:
            return s
        s_first = re.split(r"[/&_、,，]", sa)[0].strip()
        if first_match is None and first_artist and s_first == first_artist:
            first_match = s
    return first_match


def _search_kuwo(query, limit=20):
    return music_sources.SOURCE_REGISTRY["kuwo"].search(query, limit=limit)


def _search_163(query, limit=15):
    return music_sources.SOURCE_REGISTRY["163"].search(query, limit=limit)


def search_songs(keyword, limit=30, sources=None):
    """
    通过插件化多音源并发检索歌曲列表（支持 QQ 会员、酷我、网易云、B 站）。
    若全部音源网络异常则向上抛出异常供 UI 提示。
    """
    return music_sources.search_multi_sources(keyword, limit=limit, sources=sources)


def _resolve_kuwo_url(rid):
    """解析酷我播放直链（优先尝试 320kmp3，再尝试默认 mp3）"""
    return music_sources.SOURCE_REGISTRY["kuwo"].resolve_urls(rid)


def _head_check_audio(url, expected_duration, headers=None):
    """
    发送轻量 HEAD 请求提前过滤明显的 VIP 提示音、试听片段与 HTML 重定向页。
    返回: (is_likely_valid, reason)
    """
    for marker in KUWO_VIP_PLACEHOLDER_MARKERS:
        if marker in url:
            return False, "平台返回 VIP 提示语音"

    try:
        req = urllib.request.Request(url, headers=headers or HEADERS, method="HEAD")
        with urllib.request.urlopen(req, timeout=6) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" in ctype or "application/json" in ctype:
                return False, "音源为 VIP 跳转网页而非音频流"
            clen_str = resp.headers.get("Content-Length")
            if clen_str and clen_str.isdigit():
                clen = int(clen_str)
                # 正常 128kbps 60秒约 960KB；若是长歌但文件小于 350KB，基本是试听或提示音
                if expected_duration >= 60 and clen < 350 * 1024:
                    return False, f"文件过小({clen // 1024}KB)，疑为 VIP 试听/提示音"
                if clen < 100 * 1024:
                    return False, f"文件过小({clen // 1024}KB)"
    except Exception:
        # 部分 CDN 禁止 HEAD 请求，放行给后续 GET + mutagen 时长校验兜底
        pass
    return True, "ok"


def _title_matches(target_title, cand_title):
    nt = normalize_key(target_title)
    nc = normalize_key(cand_title)
    if not nt or not nc:
        return False
    return nt in nc or nc in nt


def _artist_matches(target_artist, cand_artist):
    na = normalize_key(target_artist)
    nc = normalize_key(cand_artist)
    if not na or not nc:
        return True
    if na in nc or nc in na:
        return True
    first_t = normalize_key(re.split(r"[/&_、,，]", str(target_artist or ""))[0])
    first_c = normalize_key(re.split(r"[/&_、,，]", str(cand_artist or ""))[0])
    if not first_t or not first_c:
        return True
    return first_t in nc or first_c in na


def get_audio_candidates_ex(song_item):
    """
    生成按优先级排序的详细候选线路列表（含请求头与封装格式），支持跨源自动兜底。
    """
    source = song_item.get("source", "kuwo")
    title = song_item.get("title", "")
    artist = song_item.get("artist", "")
    cfg = get_source_config()
    quality = cfg.get("quality", "320")
    qq_cookie = cfg.get("qq_cookie", "")
    qq_vip_active = music_sources.is_qq_vip_active()
    has_ffmpeg = bool(find_ffmpeg())

    candidates = []
    seen_urls = set()

    def _append_all(items):
        for c in items:
            u = c.get("url", "")
            if u and u not in seen_urls:
                seen_urls.add(u)
                candidates.append(c)

    search_kw = f"{title} {artist}".strip() if title else ""
    qq_added = False

    # 1. 若已激活有效 QQ 会员，非 QQ 歌曲优先尝试 QQ 音乐高音质（精确匹配歌名+歌手）
    if source in ("kuwo", "163") and title and qq_vip_active:
        try:
            qq_plugin = music_sources.SOURCE_REGISTRY["qq"]
            for s in qq_plugin.search(search_kw, limit=5):
                if _title_matches(title, s.get("title", "")) and _artist_matches(artist, s.get("artist", "")):
                    cands = qq_plugin.resolve_candidates(
                        s, quality=quality, cookie=qq_cookie, has_ffmpeg=has_ffmpeg
                    )
                    if cands:
                        for c in cands:
                            c["label"] = c["label"] + "(会员优先)"
                        _append_all(cands)
                        qq_added = True
                        break
        except Exception:
            pass

    # 2. 主选音源解析
    primary_plugin = music_sources.get_source_plugin(source)
    if primary_plugin:
        _append_all(
            primary_plugin.resolve_candidates(
                song_item, quality=quality, cookie=qq_cookie, has_ffmpeg=has_ffmpeg
            )
        )

    # 3. 常规音乐源之间跨源自动兜底（不向非 B 站条目混入视频源）
    if source in ("qq", "kuwo", "163") and title:
        # 若已激活 QQ 会员且前面未匹配到 QQ 线路，补充一次宽松 QQ 兜底
        if source != "qq" and qq_vip_active and not qq_added:
            try:
                qq_plugin = music_sources.SOURCE_REGISTRY["qq"]
                for s in qq_plugin.search(search_kw, limit=3):
                    if _title_matches(title, s.get("title", "")):
                        cands = qq_plugin.resolve_candidates(
                            s, quality=quality, cookie=qq_cookie, has_ffmpeg=has_ffmpeg
                        )
                        for c in cands:
                            c["label"] = c["label"] + "(兜底)"
                        _append_all(cands)
                        break
            except Exception:
                pass

        if source != "kuwo":
            try:
                kw_plugin = music_sources.SOURCE_REGISTRY["kuwo"]
                for s in kw_plugin.search(search_kw, limit=3):
                    if _title_matches(title, s.get("title", "")):
                        cands = kw_plugin.resolve_candidates(s)
                        for c in cands:
                            c["label"] = "酷我备选线路"
                        _append_all(cands)
                        break
            except Exception:
                pass

        if source != "163":
            try:
                ne_plugin = music_sources.SOURCE_REGISTRY["163"]
                for s in ne_plugin.search(search_kw, limit=3):
                    if _title_matches(title, s.get("title", "")):
                        cands = ne_plugin.resolve_candidates(s)
                        for c in cands:
                            c["label"] = "网易云备选线路"
                        _append_all(cands)
                        break
            except Exception:
                pass

    return candidates


def get_audio_candidates(song_item):
    """向后兼容旧接口：返回 [(label, url), ...]"""
    return [(c["label"], c["url"]) for c in get_audio_candidates_ex(song_item)]


def fetch_qq_cover(title, artist):
    """备选封面：从 QQ 音乐公开搜索获取 500x500 专辑封面"""
    try:
        query = f"{artist} {title}".strip()
        url = f"https://c.y.qq.com/soso/fcgi-bin/client_search_cp?p=1&n=1&w={urllib.parse.quote(query)}&format=json"
        req = urllib.request.Request(url, headers={"User-Agent": HEADERS["User-Agent"], "Referer": "https://y.qq.com/"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            songs = data.get("data", {}).get("song", {}).get("list", [])
            if songs:
                albummid = songs[0].get("albummid")
                if albummid:
                    pic_url = f"https://y.gtimg.cn/music/photo_new/T002R500x500M000{albummid}.jpg"
                    c_req = urllib.request.Request(pic_url, headers=HEADERS)
                    with urllib.request.urlopen(c_req, timeout=6) as c_resp:
                        raw = c_resp.read()
                        if len(raw) > 1000:
                            return raw
    except Exception:
        pass
    return None


def _fetch_qq_lrc_by_mid(mid):
    """按 QQ 音乐 songmid 拉取并解码 LRC 歌词文本"""
    if not mid:
        return ""
    try:
        lrc_api = f"https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg?songmid={urllib.parse.quote(str(mid))}&format=json&nobase64=0"
        lrc_req = urllib.request.Request(
            lrc_api, headers={"User-Agent": HEADERS["User-Agent"], "Referer": "https://y.qq.com/"}
        )
        with urllib.request.urlopen(lrc_req, timeout=5) as lrc_resp:
            lrc_data = json.loads(lrc_resp.read().decode("utf-8", errors="ignore"))
            raw = lrc_data.get("lyric", "")
            if raw:
                lrc_str = base64.b64decode(raw).decode("utf-8", errors="ignore")
                lrc_str = html.unescape(lrc_str)
                if len(lrc_str.strip()) > 20:
                    return lrc_str
    except Exception:
        pass
    return ""


def _fetch_163_lrc_by_id(sid):
    """按网易云歌曲 ID 拉取 LRC 歌词文本"""
    if not sid:
        return ""
    try:
        lrc_163 = f"https://music.163.com/api/song/lyric?id={urllib.parse.quote(str(sid))}&lv=1&kv=1&tv=-1"
        req_l = urllib.request.Request(lrc_163, headers=HEADERS)
        with urllib.request.urlopen(req_l, timeout=5) as r_l:
            d_l = json.loads(r_l.read().decode("utf-8", errors="ignore"))
            lrc_str = d_l.get("lrc", {}).get("lyric", "")
            if lrc_str and len(lrc_str.strip()) > 20:
                return lrc_str
    except Exception:
        pass
    return ""


_LRC_TS_RE = re.compile(r"\[(\d+):(\d{1,2})(?:\.(\d{1,3}))?\]")


def shift_lrc_timestamps(lrc_text, offset_ms):
    """
    将 LRC 文本中所有时间戳整体平移 offset_ms（正值延后、负值提前），
    兼容单行多时间标签，负时间归零截断为 [00:00.00]，保留 [ti:] 等元信息行。
    """
    if not lrc_text:
        return ""
    delta = int(offset_ms or 0)
    if delta == 0:
        return str(lrc_text)

    def _repl(m):
        mins = int(m.group(1))
        secs = int(m.group(2))
        frac = m.group(3) or "0"
        if len(frac) == 1:
            ms = int(frac) * 100
        elif len(frac) == 2:
            ms = int(frac) * 10
        else:
            ms = int(frac[:3])
        total_ms = (mins * 60 + secs) * 1000 + ms + delta
        if total_ms < 0:
            total_ms = 0
        new_mins = total_ms // 60000
        rem_ms = total_ms % 60000
        new_secs = rem_ms // 1000
        centi = (rem_ms % 1000) // 10
        return f"[{new_mins:02d}:{new_secs:02d}.{centi:02d}]"

    return _LRC_TS_RE.sub(_repl, str(lrc_text))


def search_lyric_candidates(keyword, target_duration=0, limit=16):
    """
    并发从 QQ 音乐与网易云搜索候选歌词条目；
    若传入 target_duration（秒），优先按音频时长贴合度排序并标注 duration_diff。
    """
    kw = (keyword or "").strip()
    if not kw:
        return []

    target_dur = int(target_duration or 0)

    def _search_one(src_key):
        try:
            plugin = music_sources.SOURCE_REGISTRY.get(src_key)
            if plugin:
                return plugin.search(kw, limit=8) or []
        except Exception:
            pass
        return []

    qq_raw, ne_raw = [], []
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f_qq = pool.submit(_search_one, "qq")
        f_163 = pool.submit(_search_one, "163")
        try:
            qq_raw = f_qq.result(timeout=7)
        except Exception:
            qq_raw = []
        try:
            ne_raw = f_163.result(timeout=7)
        except Exception:
            ne_raw = []

    def _norm(item, src_key, rank_idx):
        sid = str(item.get("id") or "").strip()
        if not sid:
            return None
        dur = int(item.get("duration") or 0)
        diff = (dur - target_dur) if (target_dur > 0 and dur > 0) else None
        return {
            "source": src_key,
            "source_label": "QQ音乐" if src_key == "qq" else "网易云",
            "id": sid,
            "title": (item.get("title") or "").strip(),
            "artist": (item.get("artist") or "").strip(),
            "album": (item.get("album") or "").strip(),
            "duration": dur,
            "duration_diff": diff,
            "_rank": rank_idx,
        }

    candidates = []
    seen = set()
    # 无明确时长参考时，按 QQ / 网易云交错保留原始匹配顺位
    max_len = max(len(qq_raw), len(ne_raw))
    for i in range(max_len):
        if i < len(qq_raw):
            c = _norm(qq_raw[i], "qq", i)
            if c and (c["source"], c["id"]) not in seen:
                seen.add((c["source"], c["id"]))
                candidates.append(c)
        if i < len(ne_raw):
            c = _norm(ne_raw[i], "163", i)
            if c and (c["source"], c["id"]) not in seen:
                seen.add((c["source"], c["id"]))
                candidates.append(c)

    if target_dur > 0:
        candidates.sort(
            key=lambda c: (
                0 if c["duration_diff"] is not None else 1,
                abs(c["duration_diff"]) if c["duration_diff"] is not None else 9999,
                c["_rank"],
                0 if c["source"] == "qq" else 1,
            )
        )

    for c in candidates:
        c.pop("_rank", None)
    return candidates[: int(limit or 16)]


def fetch_lrc_by_candidate(candidate):
    """根据选定的候选条目拉取完整 LRC 歌词文本"""
    if not candidate:
        return ""
    src = candidate.get("source")
    sid = candidate.get("id")
    if src == "qq":
        return _fetch_qq_lrc_by_mid(sid)
    if src == "163":
        return _fetch_163_lrc_by_id(sid)
    return ""


def fetch_lrc(title, artist, song_item=None, target_duration=0):
    """
    获取标准带时间戳的 LRC 歌词：
    1. 若歌曲条目附带 custom_lrc（用户试听替换过），直接沿用；
    2. 优先按同源精确 ID 拉取（避免网易云音频强拉 QQ 第一条产生偏移）；
    3. 跨源检索并优先选择音频时长最贴近的候选。
    """
    if song_item and song_item.get("custom_lrc"):
        custom = str(song_item.get("custom_lrc")).strip()
        if custom:
            return song_item.get("custom_lrc")

    target_dur = int(target_duration or (song_item.get("duration") if song_item else 0) or 0)

    # 1. 同源直拉优先
    if song_item:
        src = song_item.get("source")
        sid = song_item.get("id")
        if src == "qq" and sid:
            lrc_str = _fetch_qq_lrc_by_mid(sid)
            if lrc_str:
                return lrc_str
        elif src == "163" and sid:
            lrc_str = _fetch_163_lrc_by_id(sid)
            if lrc_str:
                return lrc_str

    # 2. 跨源候选检索，按时长贴合度排序并依次尝试前 4 条
    query = f"{title} {artist}".strip()
    if query:
        try:
            cands = search_lyric_candidates(query, target_duration=target_dur, limit=8)
            for cand in cands[:4]:
                lrc_str = fetch_lrc_by_candidate(cand)
                if lrc_str:
                    return lrc_str
        except Exception:
            pass

    return f"[ti:{title}]\n[ar:{artist}]\n[00:00.00]{title} - {artist}\n[00:05.00]纯音乐 / 暂无歌词\n"


def save_local_song_lyric(library_dir, song, lrc_text, embed_mp3=True):
    """
    原子写入本地曲库歌曲的 .lrc 文件，并可选将新歌词重嵌进对应 MP3 的 ID3v2.3 USLT 标签
    （保留现有封面 APIC 与其他标签）。返回 (lrc_ok, mp3_ok, err_msg)。
    """
    if not library_dir or not song:
        return False, False, "曲库目录或歌曲信息无效"
    sid = song.get("id")
    lrc_rel = song.get("lyric") or f"lyrics/{sid}.lrc"
    lrc_path = os.path.join(library_dir, lrc_rel.replace("/", os.sep))
    lrc_dir = os.path.dirname(lrc_path)

    lrc_ok = False
    mp3_ok = False
    err_msg = ""

    try:
        os.makedirs(lrc_dir, exist_ok=True)
        tmp_path = f"{lrc_path}.{uuid.uuid4().hex[:6]}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(str(lrc_text or ""))
        os.replace(tmp_path, lrc_path)
        lrc_ok = True
    except Exception as e:
        return False, False, f"写入 LRC 文件失败: {e}"

    if not embed_mp3:
        return True, False, ""

    mp3_rel = song.get("file", "")
    mp3_path = os.path.join(library_dir, mp3_rel.replace("/", os.sep)) if mp3_rel else ""
    if not mp3_path or not os.path.exists(mp3_path):
        return True, False, "未找到对应 MP3 文件，已仅更新 .lrc 文件"

    try:
        mp3_ok = bool(
            embed_metadata(
                mp3_path,
                song.get("title", ""),
                song.get("artist", ""),
                song.get("album", ""),
                cover_bytes=None,
                lyric_text=str(lrc_text or ""),
            )
        )
        if not mp3_ok:
            err_msg = "MP3 文件当前被占用或不支持写入 ID3 标签"
    except Exception as e:
        mp3_ok = False
        err_msg = f"写入 MP3 ID3 标签失败: {e}"

    return lrc_ok, mp3_ok, err_msg


def _detect_audio_magic(file_path):
    """根据文件头魔数识别非 MP3 封装格式"""
    try:
        with open(file_path, "rb") as f:
            head = f.read(16)
        if head.startswith(b"fLaC"):
            return "flac"
        if len(head) >= 8 and head[4:8] == b"ftyp":
            return "m4a"
        if head.startswith(b"OggS"):
            return "ogg"
        if head.startswith(b"RIFF"):
            return "wav"
    except Exception:
        pass
    return ""


def _transcode_to_mp3(src_path, dst_mp3_path, ffmpeg_bin):
    """使用 FFmpeg 将无损 FLAC / M4A 等高音质音频流转码为车机通用 320kbps MP3"""
    cmd = [
        ffmpeg_bin,
        "-y",
        "-i",
        src_path,
        "-vn",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "320k",
        "-ar",
        "44100",
        "-ac",
        "2",
        "-f",
        "mp3",
        dst_mp3_path,
    ]
    kwargs = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "timeout": 90}
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    proc = subprocess.run(cmd, **kwargs)
    if proc.returncode != 0 or not os.path.exists(dst_mp3_path) or os.path.getsize(dst_mp3_path) < 50 * 1024:
        err = (proc.stderr or b"").decode("utf-8", errors="ignore").strip().splitlines()
        tail = err[-1] if err else f"exit={proc.returncode}"
        raise RuntimeError(f"FFmpeg 转码失败: {tail}")


def _cleanup_file_quiet(path):
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except Exception:
            pass


def _download_and_verify_mp3(url, tmp_path, expected_duration, headers=None, ext="mp3"):
    """下载到临时文件（必要时经 FFmpeg 转为 320k MP3）并用 mutagen 校验真实音频合法性与时长"""
    raw_path = tmp_path if ext == "mp3" else f"{tmp_path}.raw.{ext}"
    try:
        req = urllib.request.Request(url, headers=headers or HEADERS)
        with urllib.request.urlopen(req, timeout=35) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" in ctype:
                return False, 0.0, "返回网页内容而非音频文件"
            with open(raw_path, "wb") as f_mp3:
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    f_mp3.write(chunk)
    except Exception as e:
        _cleanup_file_quiet(raw_path)
        _cleanup_file_quiet(tmp_path)
        return False, 0.0, f"网络下载异常: {e}"

    if not os.path.exists(raw_path) or os.path.getsize(raw_path) < 100 * 1024:
        _cleanup_file_quiet(raw_path)
        _cleanup_file_quiet(tmp_path)
        return False, 0.0, "音频文件过小或下载不完整"

    magic_fmt = _detect_audio_magic(raw_path)
    transcoded = False
    need_transcode = bool(magic_fmt) or (ext != "mp3")

    if need_transcode:
        ffmpeg_bin = find_ffmpeg()
        if not ffmpeg_bin:
            _cleanup_file_quiet(raw_path)
            _cleanup_file_quiet(tmp_path)
            return False, 0.0, f"获取到 {magic_fmt or ext} 高音质流，但未检测到 FFmpeg 无法转 MP3"
        try:
            _transcode_to_mp3(raw_path, tmp_path, ffmpeg_bin)
            transcoded = True
        except Exception as e:
            _cleanup_file_quiet(raw_path)
            _cleanup_file_quiet(tmp_path)
            return False, 0.0, str(e)
        finally:
            if raw_path != tmp_path:
                _cleanup_file_quiet(raw_path)

    real_dur, bitrate = get_mp3_info(tmp_path)
    if real_dur <= 1.0:
        _cleanup_file_quiet(tmp_path)
        return False, 0.0, "非合法 MP3 音频流"

    # 关键校验：拦截试听片段 / VIP 拦截语音（如 10 秒提示音或 30 秒试听）
    if expected_duration >= 60 and real_dur < max(35.0, expected_duration * 0.55):
        _cleanup_file_quiet(tmp_path)
        return (
            False,
            real_dur,
            f"实际时长仅 {int(real_dur)}s（标称 {expected_duration}s），判定为 VIP 试听/拦截片段",
        )

    note = f"{magic_fmt.upper() if magic_fmt else ext.upper()}→320k MP3" if transcoded else f"{bitrate // 1000}kbps"
    return True, real_dur, f"验证通过 ({int(real_dur)}s, {note})"


def download_song(song_item, library_dir, progress_cb=None, skip_duplicate=True, return_record=False):
    """
    下载单曲完整流水线：
    1. 本地曲库去重检测
    2. 多线路获取音频 + HEAD 预检 + mutagen 真实时长防试听校验
    3. 下载高清专辑封面存入 covers/{id}.jpg（支持 QQ 封面备选）
    4. 获取带时间戳 LRC 歌词存入 lyrics/{id}.lrc（QQ + 网易云双源）
    5. 将封面与歌词双重注入 MP3 ID3v2.3 标签
    6. 原子写入更新 playlist.json（带线程锁）
    """
    def _ret(ok, msg, rec=None):
        return (ok, msg, rec) if return_record else (ok, msg)

    ok_dir, dir_err = app_paths.ensure_writable_dir(library_dir)
    if not ok_dir:
        return _ret(False, f"曲库目录不可写（{library_dir}）: {dir_err}")

    covers_dir = os.path.join(library_dir, "covers")
    lyrics_dir = os.path.join(library_dir, "lyrics")
    playlist_file = os.path.join(library_dir, "playlist.json")
    try:
        os.makedirs(covers_dir, exist_ok=True)
        os.makedirs(lyrics_dir, exist_ok=True)
    except Exception as e:
        return _ret(False, f"创建曲库子目录失败（{library_dir}）: {e}")

    title = song_item["title"]
    artist = song_item["artist"]
    album = song_item.get("album", "")
    expected_duration = int(song_item.get("duration", 0) or 0)

    safe_artist = sanitize_filename(artist)
    safe_title = sanitize_filename(title)
    if len(safe_artist) > 40:
        safe_artist = safe_artist[:40] + "等"
    if len(safe_title) > 50:
        safe_title = safe_title[:50]

    mp3_filename = f"{safe_artist} - {safe_title}.mp3"
    mp3_path = os.path.join(library_dir, mp3_filename)

    # 0. 去重校验
    if skip_duplicate:
        with PLAYLIST_LOCK:
            existing_songs = load_playlist(library_dir).get("songs", [])
            pair_keys, file_keys = build_existing_index(existing_songs)
            if is_song_in_index(title, artist, pair_keys, file_keys, mp3_filename):
                return _ret(False, "本地曲库已存在该歌曲，已自动跳过（避免重复）")

    # 1. 多源解析与防试听下载
    if progress_cb:
        progress_cb(f"正在解析《{title}》可用高清音源...")
    candidates = get_audio_candidates_ex(song_item)
    if not candidates:
        return _ret(False, "未能获取到有效的音频下载链接")

    tmp_mp3 = mp3_path + ".part"
    audio_ok = False
    real_duration = float(expected_duration)
    fail_reasons = []

    for cand in candidates:
        label = cand["label"]
        audio_url = cand["url"]
        req_headers = cand.get("headers") or HEADERS
        ext = cand.get("ext", "mp3")

        likely_ok, head_reason = _head_check_audio(audio_url, expected_duration, headers=req_headers)
        if not likely_ok:
            fail_reasons.append(f"{label}: {head_reason}")
            if progress_cb:
                progress_cb(f"  ↳ 跳过 {label}（{head_reason}），尝试备选源...")
            continue

        if progress_cb:
            progress_cb(f"  ↳ 正在通过 [{label}] 下载并校验音频完整性...")
        ok, dur, verify_msg = _download_and_verify_mp3(
            audio_url, tmp_mp3, expected_duration, headers=req_headers, ext=ext
        )
        if ok:
            audio_ok = True
            real_duration = dur
            if progress_cb:
                progress_cb(f"  ↳ [{label}] {verify_msg}")
            break
        else:
            fail_reasons.append(f"{label}: {verify_msg}")
            if progress_cb:
                progress_cb(f"  ↳ [{label}] 未通过校验（{verify_msg}），切换下一线路...")

    if not audio_ok:
        if os.path.exists(tmp_mp3):
            try:
                os.remove(tmp_mp3)
            except Exception:
                pass
        summary_reason = "；".join(fail_reasons[:2]) if fail_reasons else "所有公开音源均不可用"
        return _ret(False, f"受平台 VIP 限制或音源失效，已自动拦截（{summary_reason}）")

    # 2. 先准备封面与歌词（不持有清单锁）
    if progress_cb:
        progress_cb("正在下载高清专辑封面...")
    cover_bytes = None
    cover_url = song_item.get("cover_url")
    if cover_url:
        try:
            c_req = urllib.request.Request(cover_url, headers=HEADERS)
            with urllib.request.urlopen(c_req, timeout=6) as c_resp:
                raw = c_resp.read()
                if len(raw) > 500:
                    cover_bytes = raw
        except Exception:
            pass

    if not cover_bytes:
        cover_bytes = fetch_qq_cover(title, artist)

    if not cover_bytes or len(cover_bytes) <= 500:
        fallback_cover = os.path.join(covers_dir, "1.jpg")
        if os.path.exists(fallback_cover):
            try:
                with open(fallback_cover, "rb") as fc:
                    cover_bytes = fc.read()
            except Exception:
                pass

    final_dur_hint = int(round(real_duration)) if real_duration > 0 else expected_duration
    if song_item and song_item.get("custom_lrc"):
        if progress_cb:
            progress_cb("使用已替换的自定义 LRC 歌词...")
        lrc_text = str(song_item.get("custom_lrc"))
    else:
        if progress_cb:
            progress_cb("正在匹配时间戳 LRC 歌词...")
        lrc_text = fetch_lrc(title, artist, song_item=song_item, target_duration=final_dur_hint)

    # 3. 落正式文件 + 写入 ID3v2.3 标签
    try:
        os.replace(tmp_mp3, mp3_path)
    except Exception as e:
        _cleanup_file_quiet(tmp_mp3)
        return _ret(False, f"保存音频文件失败: {e}")
    if progress_cb:
        progress_cb("正在向 MP3 内嵌 ID3v2.3 封面与歌词标签...")
    embed_metadata(mp3_path, title, artist, album, cover_bytes, lrc_text)

    # 4. 加锁分配 ID、落盘封面歌词并原子更新 playlist.json（避免与并发删歌冲突）
    final_duration = int(round(real_duration)) if real_duration > 0 else expected_duration
    with PLAYLIST_LOCK:
        playlist_data = load_playlist(library_dir)
        existing_songs = playlist_data.get("songs", [])
        max_id = max([int(s.get("id", 0)) for s in existing_songs], default=0)
        new_id = max_id + 1

        cover_dest = os.path.join(covers_dir, f"{new_id}.jpg")
        if cover_bytes and len(cover_bytes) > 500:
            try:
                with open(cover_dest, "wb") as f_cov:
                    f_cov.write(cover_bytes)
            except Exception:
                pass

        lyric_dest = os.path.join(lyrics_dir, f"{new_id}.lrc")
        try:
            with open(lyric_dest, "w", encoding="utf-8") as f_lrc:
                f_lrc.write(lrc_text)
        except Exception:
            pass

        new_record = {
            "id": new_id,
            "title": title,
            "artist": artist,
            "album": album,
            "duration": final_duration,
            "file": mp3_filename,
            "cover": f"covers/{new_id}.jpg",
            "lyric": f"lyrics/{new_id}.lrc",
        }
        existing_songs.append(new_record)
        playlist_data["songs"] = existing_songs
        playlist_data["total"] = len(existing_songs)

        try:
            atomic_write_json(playlist_file, playlist_data)
        except Exception as e:
            return _ret(False, f"写入曲库索引失败: {e}")

    if progress_cb:
        progress_cb(f"《{title}》下载与 ID3 固化完成！")
    return _ret(True, mp3_filename, new_record)


# ----------------- 曲库维护工具函数 ----------------- #


def scan_orphan_files(library_dir):
    """
    对比 playlist.json 中有效歌曲与磁盘 covers/、lyrics/ 文件，
    统计有效完整数和未被引用的孤立冗余文件列表。
    """
    playlist_data = load_playlist(library_dir)
    songs = playlist_data.get("songs", [])

    covers_dir = os.path.join(library_dir, "covers")
    lyrics_dir = os.path.join(library_dir, "lyrics")

    ref_covers = set()
    ref_lyrics = set()
    for s in songs:
        sid = s.get("id")
        cov_rel = s.get("cover") or f"covers/{sid}.jpg"
        lrc_rel = s.get("lyric") or f"lyrics/{sid}.lrc"
        ref_covers.add(os.path.basename(cov_rel))
        ref_lyrics.add(os.path.basename(lrc_rel))

    disk_covers = set(os.listdir(covers_dir)) if os.path.exists(covers_dir) else set()
    disk_lyrics = set(os.listdir(lyrics_dir)) if os.path.exists(lyrics_dir) else set()

    orphan_covers = sorted(c for c in (disk_covers - ref_covers) if os.path.isfile(os.path.join(covers_dir, c)))
    orphan_lyrics = sorted(l for l in (disk_lyrics - ref_lyrics) if os.path.isfile(os.path.join(lyrics_dir, l)))

    valid_cover_count = sum(1 for c in ref_covers if c in disk_covers)
    valid_lyric_count = sum(1 for l in ref_lyrics if l in disk_lyrics)

    return {
        "total_songs": len(songs),
        "valid_cover_count": valid_cover_count,
        "valid_lyric_count": valid_lyric_count,
        "orphan_covers": orphan_covers,
        "orphan_lyrics": orphan_lyrics,
    }


def cleanup_orphan_files(library_dir):
    """
    安全清理未在 playlist.json 中引用的孤立封面与歌词文件。
    返回: (removed_covers, removed_lyrics)
    """
    info = scan_orphan_files(library_dir)
    covers_dir = os.path.join(library_dir, "covers")
    lyrics_dir = os.path.join(library_dir, "lyrics")

    removed_covers = 0
    for c in info["orphan_covers"]:
        try:
            os.remove(os.path.join(covers_dir, c))
            removed_covers += 1
        except Exception:
            pass

    removed_lyrics = 0
    for l in info["orphan_lyrics"]:
        try:
            os.remove(os.path.join(lyrics_dir, l))
            removed_lyrics += 1
        except Exception:
            pass

    return removed_covers, removed_lyrics


def _remove_file_with_retry(path, retries=4, delay=0.12):
    """Windows 下释放播放器文件句柄后可能有短暂延迟，重试删除避免 WinError 32"""
    if not os.path.exists(path):
        return True, ""
    last_err = ""
    for attempt in range(retries):
        try:
            os.remove(path)
            return True, ""
        except PermissionError as e:
            last_err = str(e)
            if attempt < retries - 1:
                time.sleep(delay)
        except Exception as e:
            return False, str(e)
    return False, last_err


def delete_songs_from_library(library_dir, song_ids, return_details=False):
    """
    从曲库删除指定 ID 的歌曲，并联动清理其 MP3、封面、歌词及原子更新 playlist.json（带线程锁）。
    若某个 MP3 因文件占用无法删除，保留其在 playlist.json 中且不上报给云端删除，保证本地与云端一致。
    """
    target_ids = set(song_ids)
    if not target_ids:
        return ([], []) if return_details else (0, [])

    playlist_file = os.path.join(library_dir, "playlist.json")

    with PLAYLIST_LOCK:
        playlist_data = load_playlist(library_dir)
        songs = playlist_data.get("songs", [])

        to_delete = []
        remaining = []
        for s in songs:
            if s.get("id") in target_ids:
                to_delete.append(s)
            else:
                remaining.append(s)

        if not to_delete:
            return ([], []) if return_details else (0, [])

        # 保护机制：若剩余歌曲中存在复用同一文件的情况则不删该文件
        keep_files = {s.get("file", "").lower() for s in remaining}
        keep_covers = {os.path.basename(s.get("cover", "")).lower() for s in remaining}
        keep_lyrics = {os.path.basename(s.get("lyric", "")).lower() for s in remaining}

        errors = []
        deleted_records = []

        for s in to_delete:
            fn = s.get("file", "")
            remove_file = bool(fn and fn.lower() not in keep_files)
            if remove_file:
                mp3_p = os.path.join(library_dir, fn)
                ok_rm, err_rm = _remove_file_with_retry(mp3_p)
                if not ok_rm:
                    errors.append(f"音频正被占用，跳过删除({fn}): {err_rm}")
                    # 音频删不掉则回滚保留该条记录，避免本地/服务器状态分裂
                    remaining.append(s)
                    continue

            sid = s.get("id")
            cov_name = os.path.basename(s.get("cover") or f"covers/{sid}.jpg")
            remove_cover = bool(cov_name and cov_name.lower() not in keep_covers)
            if remove_cover:
                cov_p = os.path.join(library_dir, "covers", cov_name)
                ok_c, err_c = _remove_file_with_retry(cov_p, retries=2, delay=0.05)
                if not ok_c:
                    errors.append(f"删除封面失败({cov_name}): {err_c}")

            lrc_name = os.path.basename(s.get("lyric") or f"lyrics/{sid}.lrc")
            remove_lyric = bool(lrc_name and lrc_name.lower() not in keep_lyrics)
            if remove_lyric:
                lrc_p = os.path.join(library_dir, "lyrics", lrc_name)
                ok_l, err_l = _remove_file_with_retry(lrc_p, retries=2, delay=0.05)
                if not ok_l:
                    errors.append(f"删除歌词失败({lrc_name}): {err_l}")

            deleted_records.append(
                {
                    "id": sid,
                    "title": s.get("title", ""),
                    "artist": s.get("artist", ""),
                    "file": fn,
                    "cover_name": cov_name,
                    "lyric_name": lrc_name,
                    "remove_file": remove_file,
                    "remove_cover": remove_cover,
                    "remove_lyric": remove_lyric,
                }
            )

        if deleted_records:
            playlist_data["songs"] = remaining
            playlist_data["total"] = len(remaining)
            atomic_write_json(playlist_file, playlist_data)

    return (deleted_records, errors) if return_details else (len(deleted_records), errors)


def fetch_online_cover_bytes(song_item):
    """获取在线歌曲封面字节流（优先使用条目自带 cover_url，失败用 QQ 公开接口兜底）"""
    cover_url = (song_item.get("cover_url") or "").strip()
    if cover_url:
        try:
            req = urllib.request.Request(cover_url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read()
                if len(raw) > 800:
                    return raw
        except Exception:
            pass
    return fetch_qq_cover(song_item.get("title", ""), song_item.get("artist", ""))


def _cache_preview_stream(url, headers, ext="m4a", expected_duration=0, cache_key="", force_refresh=False):
    """将在线试听/推荐流完整原子下载到本地缓存，校验完整度后供播放器稳定播放"""
    cache_dir = app_paths.get_preview_cache_dir()
    os.makedirs(cache_dir, exist_ok=True)
    # 清理超出 40 个的历史试听缓存（跳过正在写入的 .part 文件）
    try:
        files = sorted(
            [
                os.path.join(cache_dir, fn)
                for fn in os.listdir(cache_dir)
                if not fn.endswith(".part") and os.path.isfile(os.path.join(cache_dir, fn))
            ],
            key=lambda p: os.path.getmtime(p),
            reverse=True,
        )
        for old_p in files[40:]:
            _cleanup_file_quiet(old_p)
    except Exception:
        pass

    min_bytes = 250 * 1024 if expected_duration >= 60 else 80 * 1024
    safe_ext = re.sub(r"[^a-zA-Z0-9]", "", str(ext or "mp3")) or "mp3"
    if cache_key:
        digest = hashlib.sha1(str(cache_key).encode("utf-8", errors="ignore")).hexdigest()[:16]
        cache_path = os.path.join(cache_dir, f"preview_{digest}.{safe_ext}")
    else:
        cache_path = os.path.join(cache_dir, f"preview_{uuid.uuid4().hex[:12]}.{safe_ext}")

    # 命中本地有效缓存直接复用（24 小时内）
    if cache_key and not force_refresh and os.path.isfile(cache_path):
        try:
            age = time.time() - os.path.getmtime(cache_path)
            if age < 24 * 3600 and os.path.getsize(cache_path) >= min_bytes:
                os.utime(cache_path, None)
                return True, cache_path, "ok"
        except Exception:
            pass

    last_err = "试听缓存失败"
    for attempt in range(2):
        part_path = f"{cache_path}.{uuid.uuid4().hex[:6]}.part"
        try:
            req = urllib.request.Request(url, headers=headers or HEADERS)
            with urllib.request.urlopen(req, timeout=20) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "text/html" in ctype or "application/json" in ctype:
                    last_err = "音源返回异常页面"
                    break
                clen_str = (resp.headers.get("Content-Length") or "").strip()
                expected_len = int(clen_str) if clen_str.isdigit() else 0
                written = 0
                with open(part_path, "wb") as f_out:
                    while True:
                        chunk = resp.read(64 * 1024)
                        if not chunk:
                            break
                        f_out.write(chunk)
                        written += len(chunk)

            if expected_len > 0 and written < int(expected_len * 0.95):
                _cleanup_file_quiet(part_path)
                last_err = f"音频流下载不完整({written}/{expected_len}B)"
                continue
            if not os.path.exists(part_path) or written < min_bytes:
                _cleanup_file_quiet(part_path)
                last_err = "试听缓存体积过小"
                break

            os.replace(part_path, cache_path)
            return True, cache_path, "ok"
        except Exception as e:
            _cleanup_file_quiet(part_path)
            last_err = f"试听缓存失败: {e}"
            if attempt == 0:
                time.sleep(0.25)
    return False, "", last_err


def resolve_preview_url(song_item, cache_local=True, force_refresh=False):
    """
    为在线搜歌试听或每日推荐解析可播音频：
    - cache_local=True（默认）：将完整音频原子缓存到本地文件后返回文件路径，杜绝流播中途断流；
    - cache_local=False（批量预检模式）：仅做 HEAD 校验并返回直链，不产生大文件下载。
    返回: (ok, path_or_url, label_or_reason)
    """
    expected_duration = int(song_item.get("duration", 0) or 0)
    min_bytes = 250 * 1024 if expected_duration >= 60 else 80 * 1024

    if cache_local and not force_refresh:
        local_cached = str(song_item.get("local_cache_path") or "").strip()
        if local_cached and os.path.isfile(local_cached):
            try:
                if os.path.getsize(local_cached) >= min_bytes:
                    os.utime(local_cached, None)
                    return True, local_cached, song_item.get("preview_source") or "本地缓存"
            except Exception:
                pass

    candidates = get_audio_candidates_ex(song_item)
    if not candidates:
        return False, "", "未能获取到可用试听音源"

    reasons = []
    song_src = song_item.get("source", "")
    song_id = song_item.get("id", "")
    for cand in candidates:
        label = cand["label"]
        audio_url = cand["url"]
        req_headers = cand.get("headers") or HEADERS
        ext = cand.get("ext", "mp3")

        ok, reason = _head_check_audio(audio_url, expected_duration, headers=req_headers)
        if not ok:
            reasons.append(f"{label}: {reason}")
            continue

        if not cache_local:
            return True, audio_url, label

        cache_key = f"{song_src}:{song_id}:{cand.get('source', '')}:{label}"
        c_ok, cache_path, c_msg = _cache_preview_stream(
            audio_url,
            req_headers,
            ext=ext,
            expected_duration=expected_duration,
            cache_key=cache_key,
            force_refresh=force_refresh,
        )
        if c_ok:
            return True, cache_path, label
        reasons.append(f"{label}: {c_msg}")
    return False, "", "；".join(reasons[:2]) if reasons else "该歌曲受 VIP 限制暂不支持试听"


def find_duplicate_song_ids(songs):
    """
    按标准化 (title, artist) 检测重复曲目组。
    返回: (dup_song_ids: set, dup_group_count: int)
    """
    groups = {}
    for s in songs:
        key = (normalize_key(s.get("title")), normalize_key(s.get("artist")))
        if not key[0]:
            continue
        groups.setdefault(key, []).append(s.get("id"))

    dup_ids = set()
    dup_groups = 0
    for ids in groups.values():
        if len(ids) >= 2:
            dup_groups += 1
            dup_ids.update(ids)
    return dup_ids, dup_groups


def _move_file_with_retry(src, dst, retries=4, delay=0.12):
    """Windows 下释放播放器文件句柄后重试移动文件，避免 WinError 32"""
    if not os.path.exists(src):
        return True, ""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    last_err = ""
    for attempt in range(retries):
        try:
            shutil.move(src, dst)
            return True, ""
        except PermissionError as e:
            last_err = str(e)
            if attempt < retries - 1:
                time.sleep(delay)
        except Exception as e:
            return False, str(e)
    return False, last_err


def soft_delete_songs(library_dir, song_ids):
    """
    软删除歌曲：将 MP3 / 封面 / 歌词移入 <library_dir>/.trash/<batch_id>/ 回收站目录，
    并原子更新 playlist.json，支持 5 秒内一键撤销恢复且不误删服务器文件。
    返回: (batch_info, deleted_records, errors)
    """
    target_ids = set(song_ids)
    if not target_ids:
        return None, [], []

    playlist_file = os.path.join(library_dir, "playlist.json")
    batch_id = f"{int(time.time())}_{uuid.uuid4().hex[:6]}"
    trash_dir = os.path.join(library_dir, ".trash", batch_id)

    with PLAYLIST_LOCK:
        playlist_data = load_playlist(library_dir)
        songs = playlist_data.get("songs", [])

        to_delete = []
        remaining = []
        for idx, s in enumerate(songs):
            if s.get("id") in target_ids:
                to_delete.append((idx, s))
            else:
                remaining.append(s)

        if not to_delete:
            return None, [], []

        keep_files = {s.get("file", "").lower() for s in remaining}
        keep_covers = {os.path.basename(s.get("cover", "")).lower() for s in remaining}
        keep_lyrics = {os.path.basename(s.get("lyric", "")).lower() for s in remaining}

        errors = []
        deleted_records = []
        restorable_items = []

        for orig_idx, s in to_delete:
            fn = s.get("file", "")
            remove_file = bool(fn and fn.lower() not in keep_files)
            moved_mp3 = False
            if remove_file:
                mp3_src = os.path.join(library_dir, fn)
                mp3_dst = os.path.join(trash_dir, fn)
                if os.path.exists(mp3_src):
                    ok_mv, err_mv = _move_file_with_retry(mp3_src, mp3_dst)
                    if not ok_mv:
                        errors.append(f"音频正被占用，跳过删除({fn}): {err_mv}")
                        remaining.append(s)
                        continue
                    moved_mp3 = True

            sid = s.get("id")
            cov_name = os.path.basename(s.get("cover") or f"covers/{sid}.jpg")
            remove_cover = bool(cov_name and cov_name.lower() not in keep_covers)
            moved_cov = False
            if remove_cover:
                cov_src = os.path.join(library_dir, "covers", cov_name)
                cov_dst = os.path.join(trash_dir, "covers", cov_name)
                if os.path.exists(cov_src):
                    ok_c, err_c = _move_file_with_retry(cov_src, cov_dst, retries=2, delay=0.05)
                    if ok_c:
                        moved_cov = True
                    else:
                        errors.append(f"移出封面失败({cov_name}): {err_c}")

            lrc_name = os.path.basename(s.get("lyric") or f"lyrics/{sid}.lrc")
            remove_lyric = bool(lrc_name and lrc_name.lower() not in keep_lyrics)
            moved_lrc = False
            if remove_lyric:
                lrc_src = os.path.join(library_dir, "lyrics", lrc_name)
                lrc_dst = os.path.join(trash_dir, "lyrics", lrc_name)
                if os.path.exists(lrc_src):
                    ok_l, err_l = _move_file_with_retry(lrc_src, lrc_dst, retries=2, delay=0.05)
                    if ok_l:
                        moved_lrc = True
                    else:
                        errors.append(f"移出歌词失败({lrc_name}): {err_l}")

            deleted_records.append(
                {
                    "id": sid,
                    "title": s.get("title", ""),
                    "artist": s.get("artist", ""),
                    "file": fn,
                    "cover_name": cov_name,
                    "lyric_name": lrc_name,
                    "remove_file": remove_file,
                    "remove_cover": remove_cover,
                    "remove_lyric": remove_lyric,
                }
            )
            restorable_items.append(
                {
                    "orig_index": orig_idx,
                    "song": s,
                    "moved_mp3": moved_mp3,
                    "moved_cov": moved_cov,
                    "moved_lrc": moved_lrc,
                    "cover_name": cov_name,
                    "lyric_name": lrc_name,
                }
            )

        if deleted_records:
            playlist_data["songs"] = remaining
            playlist_data["total"] = len(remaining)
            atomic_write_json(playlist_file, playlist_data)

            batch_info = {
                "batch_id": batch_id,
                "trash_dir": trash_dir,
                "created_at": time.time(),
                "items": restorable_items,
            }
            try:
                os.makedirs(trash_dir, exist_ok=True)
                atomic_write_json(os.path.join(trash_dir, "batch_meta.json"), batch_info)
            except Exception:
                pass
            return batch_info, deleted_records, errors

    return None, [], errors


def restore_soft_deleted_batch(library_dir, batch_info):
    """将软删除批次原样还原回本地曲库及 playlist.json，返回 (restored_count, first_song)"""
    if not batch_info or not batch_info.get("items"):
        return 0, None

    trash_dir = batch_info.get("trash_dir", "")
    items = sorted(batch_info.get("items", []), key=lambda x: x.get("orig_index", 0))
    playlist_file = os.path.join(library_dir, "playlist.json")
    restored_songs = []

    with PLAYLIST_LOCK:
        playlist_data = load_playlist(library_dir)
        songs = playlist_data.get("songs", [])
        existing_ids = {s.get("id") for s in songs}

        for entry in items:
            s = entry.get("song") or {}
            fn = s.get("file", "")
            if entry.get("moved_mp3") and fn:
                src = os.path.join(trash_dir, fn)
                dst = os.path.join(library_dir, fn)
                if os.path.exists(src):
                    _move_file_with_retry(src, dst, retries=3, delay=0.1)

            cov_name = entry.get("cover_name", "")
            if entry.get("moved_cov") and cov_name:
                src_c = os.path.join(trash_dir, "covers", cov_name)
                dst_c = os.path.join(library_dir, "covers", cov_name)
                if os.path.exists(src_c):
                    _move_file_with_retry(src_c, dst_c, retries=2, delay=0.05)

            lrc_name = entry.get("lyric_name", "")
            if entry.get("moved_lrc") and lrc_name:
                src_l = os.path.join(trash_dir, "lyrics", lrc_name)
                dst_l = os.path.join(library_dir, "lyrics", lrc_name)
                if os.path.exists(src_l):
                    _move_file_with_retry(src_l, dst_l, retries=2, delay=0.05)

            if s.get("id") not in existing_ids:
                idx = max(0, min(len(songs), int(entry.get("orig_index", len(songs)))))
                songs.insert(idx, s)
                existing_ids.add(s.get("id"))
                restored_songs.append(s)

        if restored_songs:
            playlist_data["songs"] = songs
            playlist_data["total"] = len(songs)
            atomic_write_json(playlist_file, playlist_data)

    if trash_dir and os.path.exists(trash_dir):
        shutil.rmtree(trash_dir, ignore_errors=True)

    return len(restored_songs), (restored_songs[0] if restored_songs else None)


def cleanup_old_trash(library_dir, max_age_days=3):
    """启动时自动清理超过 3 天的本地软回收站历史文件，避免长期占用磁盘"""
    trash_root = os.path.join(library_dir, ".trash")
    if not os.path.isdir(trash_root):
        return 0
    cutoff = time.time() - max_age_days * 86400
    removed = 0
    try:
        for name in os.listdir(trash_root):
            p = os.path.join(trash_root, name)
            if os.path.isdir(p):
                try:
                    if os.path.getmtime(p) < cutoff:
                        shutil.rmtree(p, ignore_errors=True)
                        removed += 1
                except Exception:
                    pass
    except Exception:
        pass
    return removed


def set_songs_favorite(library_dir, song_ids, is_favorite=True):
    """
    批量设置或取消本地曲库歌曲的「我喜欢」收藏状态，原子更新 playlist.json（带线程锁）。
    返回: (changed_songs: list[dict], total_favorites_count: int)
    """
    target_ids = set(song_ids or [])
    if not target_ids:
        return [], 0

    playlist_file = os.path.join(library_dir, "playlist.json")
    now_ts = int(time.time())
    changed_songs = []
    total_favorites = 0

    with PLAYLIST_LOCK:
        playlist_data = load_playlist(library_dir)
        songs = playlist_data.get("songs", [])
        dirty = False

        for s in songs:
            if s.get("id") in target_ids:
                was_fav = bool(s.get("favorite"))
                if is_favorite:
                    if not was_fav or not s.get("favorited_at"):
                        s["favorite"] = True
                        if not was_fav or not s.get("favorited_at"):
                            s["favorited_at"] = now_ts
                        dirty = True
                        changed_songs.append(dict(s))
                else:
                    if was_fav or "favorite" in s or "favorited_at" in s:
                        s["favorite"] = False
                        s.pop("favorited_at", None)
                        dirty = True
                        changed_songs.append(dict(s))
            if s.get("favorite"):
                total_favorites += 1

        if dirty:
            atomic_write_json(playlist_file, playlist_data)

    return changed_songs, total_favorites
