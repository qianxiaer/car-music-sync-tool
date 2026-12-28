#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
个性化每日推荐引擎（桌面端）：
1. 读取本地曲库高频歌手作为口味画像，混合「同口味探索 + 网易云新歌/飙升/热歌榜」
2. 自动剔除本地曲库已有歌曲 & 已删除/不喜欢黑名单
3. 按网易云 fee in (0, 8) 预筛，并并发 HEAD 校验实际可完整播放源（拦截 VIP 提示音）
4. 支持当日缓存秒开、「换一批」实时重生成、一键拉黑/撤销移出
"""
import os
import re
import json
import time
import html
import random
import urllib.request
import urllib.parse
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

import app_paths
import music_api

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Referer": "https://music.163.com/",
}

SKIP_TITLE_KEYWORDS = ("伴奏", "铃声", "dj版", "dj 版", "纯音乐", "片段", "试听", "karaoke", "instrumental")

NETEASE_CHARTS = [
    ("新歌速递", 3779629),
    ("全网飙升", 19723756),
    ("热门精选", 3778678),
]


def _get_app_data_dir():
    return app_paths.get_data_dir()


def get_blacklist_path():
    return os.path.join(_get_app_data_dir(), "dislike_blacklist.json")


def get_daily_cache_path():
    return os.path.join(_get_app_data_dir(), "daily_cache.json")


def _song_pair_key(title, artist):
    t = music_api.normalize_key(title)
    a = music_api.normalize_key(artist)
    first_a = re.split(r"[/&_、,，]", a)[0].strip() if a else ""
    return t, a, first_a


# ----------------- 黑名单（不再推荐已删/不喜欢歌曲） ----------------- #


def load_blacklist():
    path = get_blacklist_path()
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                return data
    except Exception:
        pass
    return []


def save_blacklist(items):
    try:
        music_api.atomic_write_json(get_blacklist_path(), items)
    except Exception:
        pass


def build_blacklist_keys():
    keys = set()
    for item in load_blacklist():
        t, a, first_a = _song_pair_key(item.get("title"), item.get("artist"))
        if t:
            keys.add((t, a))
            if first_a:
                keys.add((t, first_a))
    return keys


def is_in_blacklist(title, artist, bl_keys):
    t, a, first_a = _song_pair_key(title, artist)
    if (t, a) in bl_keys:
        return True
    if first_a and (t, first_a) in bl_keys:
        return True
    return False


def add_to_blacklist(records):
    """将删除或点不喜欢的歌曲写入永久黑名单"""
    if not records:
        return
    items = load_blacklist()
    existing = build_blacklist_keys()
    changed = False
    for r in records:
        title = (r.get("title") or "").strip()
        artist = (r.get("artist") or "").strip()
        if not title or is_in_blacklist(title, artist, existing):
            continue
        t, a, first_a = _song_pair_key(title, artist)
        existing.add((t, a))
        if first_a:
            existing.add((t, first_a))
        items.append({"title": title, "artist": artist, "ts": int(time.time())})
        changed = True
    if changed:
        save_blacklist(items)


def remove_from_blacklist(records):
    """5 秒撤销恢复删歌时，同步移出黑名单"""
    if not records:
        return
    remove_keys = set()
    for r in records:
        t, a, first_a = _song_pair_key(r.get("title"), r.get("artist"))
        if t:
            remove_keys.add((t, a))
            if first_a:
                remove_keys.add((t, first_a))
    if not remove_keys:
        return

    items = load_blacklist()
    kept = []
    changed = False
    for item in items:
        t, a, first_a = _song_pair_key(item.get("title"), item.get("artist"))
        if (t, a) in remove_keys or (first_a and (t, first_a) in remove_keys):
            changed = True
            continue
        kept.append(item)
    if changed:
        save_blacklist(kept)


# ----------------- 当日缓存管理 ----------------- #


def load_daily_cache(allow_stale=False):
    path = get_daily_cache_path()
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("songs"), list):
            return None
        today = datetime.now().strftime("%Y-%m-%d")
        if not allow_stale and data.get("date") != today:
            return None
        return data
    except Exception:
        return None


def save_daily_cache(payload):
    try:
        music_api.atomic_write_json(get_daily_cache_path(), payload)
    except Exception:
        pass


def remove_song_from_daily_cache(title, artist):
    data = load_daily_cache(allow_stale=True)
    if not data:
        return
    t, a, first_a = _song_pair_key(title, artist)
    before = len(data.get("songs", []))
    filtered = []
    for s in data.get("songs", []):
        st, sa, s_first = _song_pair_key(s.get("title"), s.get("artist"))
        if (st, sa) == (t, a) or (first_a and (st, s_first) == (t, first_a)):
            continue
        filtered.append(s)
    if len(filtered) != before:
        data["songs"] = filtered
        save_daily_cache(data)


# ----------------- 口味画像 & 候选抓取 ----------------- #


def analyze_library_taste(songs):
    """统计本地曲库高频常听歌手，用于个性化推荐"""
    counts = {}
    for s in songs:
        raw_artist = (s.get("artist") or "").strip()
        if not raw_artist:
            continue
        main_artist = re.split(r"[/&_、,，]", raw_artist)[0].strip()
        if not main_artist or any(bad in main_artist for bad in ("群星", "未知", "网络", "Various")):
            continue
        counts[main_artist] = counts.get(main_artist, 0) + (3 if s.get("favorite") else 1)

    ranked = sorted(counts.items(), key=lambda x: x[1], reverse=True)
    top_artists = [name for name, cnt in ranked[:25] if cnt >= 2]
    if not top_artists:
        top_artists = [name for name, _ in ranked[:10]]
    return top_artists


def _is_clean_title(title):
    low = (title or "").lower()
    return not any(k in low for k in SKIP_TITLE_KEYWORDS)


def _fetch_163_chart_candidates(chart_name, playlist_id):
    url = f"https://music.163.com/api/playlist/detail?id={playlist_id}"
    req = urllib.request.Request(url, headers=HEADERS)
    out = []
    with urllib.request.urlopen(req, timeout=6) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        tracks = data.get("result", {}).get("tracks", [])
        for t in tracks:
            fee = t.get("fee", 0)
            # 实测规律：fee=1 为纯 VIP（无法播），fee in (0, 8) 可直接播完整版
            if fee not in (0, 8):
                continue
            title = html.unescape(t.get("name", "")).strip()
            if not title or not _is_clean_title(title):
                continue
            dur = int((t.get("duration", 0) or 0) / 1000)
            if dur < 60:
                continue
            artists = " / ".join(a.get("name", "").strip() for a in t.get("artists", []) if a.get("name"))
            if not artists:
                continue
            album = html.unescape(t.get("album", {}).get("name", "")).strip()
            pic = t.get("album", {}).get("picUrl", "") or ""
            out.append(
                {
                    "id": str(t.get("id")),
                    "title": title,
                    "artist": artists,
                    "album": album,
                    "duration": dur,
                    "cover_url": pic,
                    "source": "163",
                    "reason": chart_name,
                }
            )
    return out


def _fetch_163_artist_candidates(artist_name, limit=18):
    url = (
        "https://music.163.com/api/search/get/web?csrf_token=&hlpretag=&hlposttag="
        f"&s={urllib.parse.quote(artist_name)}&type=1&offset=0&total=true&limit={limit}"
    )
    req = urllib.request.Request(url, headers=HEADERS)
    out = []
    with urllib.request.urlopen(req, timeout=6) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        for s in data.get("result", {}).get("songs", []):
            fee = s.get("fee", 0)
            if fee not in (0, 8):
                continue
            title = html.unescape(s.get("name", "")).strip()
            if not title or not _is_clean_title(title):
                continue
            dur = int((s.get("duration", 0) or 0) / 1000)
            if dur < 60:
                continue
            artists = " / ".join(a.get("name", "").strip() for a in s.get("artists", []) if a.get("name"))
            if not artists:
                continue
            # 确保搜出来的确实与该种子歌手相关
            if artist_name.lower() not in artists.lower():
                continue
            album = html.unescape(s.get("album", {}).get("name", "")).strip()
            pic = s.get("album", {}).get("picUrl", "") or ""
            out.append(
                {
                    "id": str(s.get("id")),
                    "title": title,
                    "artist": artists,
                    "album": album,
                    "duration": dur,
                    "cover_url": pic,
                    "source": "163",
                    "reason": f"口味匹配 · {artist_name}",
                }
            )
    return out


def _fetch_kuwo_artist_candidates(artist_name, limit=15):
    out = []
    try:
        items = music_api._search_kuwo(artist_name, limit=limit)
    except Exception:
        return out
    for s in items:
        title = s.get("title", "")
        artists = s.get("artist", "")
        if not title or not _is_clean_title(title):
            continue
        if int(s.get("duration", 0) or 0) < 60:
            continue
        if artist_name.lower() not in artists.lower():
            continue
        s["reason"] = f"口味探索 · {artist_name}"
        out.append(s)
    return out


def _fetch_qq_artist_candidates(artist_name, limit=15):
    out = []
    try:
        qq_plugin = music_api.music_sources.SOURCE_REGISTRY.get("qq")
        if not qq_plugin:
            return out
        items = qq_plugin.search(artist_name, limit=limit)
    except Exception:
        return out
    for s in items:
        title = s.get("title", "")
        artists = s.get("artist", "")
        if not title or not _is_clean_title(title):
            continue
        if int(s.get("duration", 0) or 0) < 60:
            continue
        if artist_name.lower() not in artists.lower():
            continue
        item_copy = dict(s)
        item_copy["reason"] = f"QQ会员口味 · {artist_name}"
        out.append(item_copy)
    return out


def _strip_brackets(title):
    """去掉 (Live)、（现场版）、(DJ版) 等后缀括号，提取基础歌名用于版本去重"""
    s = re.sub(r"[\(（\[【].*?[\)）\]】]", "", str(title or ""))
    return music_api.normalize_key(s)


def generate_daily_recommendations(library_dir, target_count=25, progress_cb=None):
    """
    生成当日个性化推荐列表（自动避开曲库已有 & 同歌名变体 & 黑名单，并发验证可完整播放）。
    返回: dict {"date", "generated_at", "taste_artists", "songs"}
    """
    playlist_data = music_api.load_playlist(library_dir)
    local_songs = playlist_data.get("songs", [])
    pair_keys, file_keys = music_api.build_existing_index(local_songs)
    bl_keys = build_blacklist_keys()

    # 构建基础歌名索引，防止库里有《一程山路》又推《一程山路 (Live)》
    base_existing_keys = set()
    for s in local_songs:
        bt = _strip_brackets(s.get("title", ""))
        _, _, fa = _song_pair_key("", s.get("artist", ""))
        if bt and fa:
            base_existing_keys.add((bt, fa))
    for item in load_blacklist():
        bt = _strip_brackets(item.get("title", ""))
        _, _, fa = _song_pair_key("", item.get("artist", ""))
        if bt and fa:
            base_existing_keys.add((bt, fa))

    top_artists = analyze_library_taste(local_songs)
    seed_artists = random.sample(top_artists, min(6, len(top_artists))) if top_artists else []

    if progress_cb:
        hint = "、".join(seed_artists[:4]) if seed_artists else "华语流行"
        progress_cb(f"正在结合你的口味偏好（{hint}）与全网新歌榜拉取候选曲目...")

    taste_pool = []
    chart_pool = []

    # 1. 并发抓取「口味种子歌手」与「全网榜单」
    qq_vip = music_api.is_qq_vip_active()
    with ThreadPoolExecutor(max_workers=6) as executor:
        futures = []
        for art in seed_artists:
            futures.append(("taste", executor.submit(_fetch_163_artist_candidates, art, 18)))
            futures.append(("taste", executor.submit(_fetch_kuwo_artist_candidates, art, 12)))
            if qq_vip:
                futures.append(("taste", executor.submit(_fetch_qq_artist_candidates, art, 12)))
        for cname, pid in NETEASE_CHARTS:
            futures.append(("chart", executor.submit(_fetch_163_chart_candidates, cname, pid)))

        for kind, fut in futures:
            try:
                res = fut.result() or []
                if kind == "taste":
                    taste_pool.extend(res)
                else:
                    chart_pool.extend(res)
            except Exception:
                pass

    random.shuffle(taste_pool)
    random.shuffle(chart_pool)

    # 2. 按 60% 口味 + 40% 榜单混合去重筛选候选队列
    seen_candidates = set()
    candidates = []

    def _accept(item):
        title = item.get("title", "")
        artist = item.get("artist", "")
        if music_api.is_song_in_index(title, artist, pair_keys, file_keys):
            return False
        if is_in_blacklist(title, artist, bl_keys):
            return False
        t_k, a_k, first_k = _song_pair_key(title, artist)
        base_t = _strip_brackets(title)
        artist_tag = first_k or a_k
        if base_t and artist_tag and (base_t, artist_tag) in base_existing_keys:
            return False
        dedup_key = (base_t or t_k, artist_tag)
        if dedup_key in seen_candidates:
            return False
        seen_candidates.add(dedup_key)
        return True

    filtered_taste = [c for c in taste_pool if _accept(c)]
    filtered_chart = [c for c in chart_pool if _accept(c)]

    # 交错选取（保证既有熟悉风格也有新鲜热歌），多备一倍候选给并发校验挑选
    taste_quota = int(target_count * 1.4)
    chart_quota = int(target_count * 1.0)
    picked = filtered_taste[:taste_quota] + filtered_chart[:chart_quota]
    # 若某一路不足，另一路自动补位
    if len(picked) < target_count * 2:
        picked.extend(filtered_taste[taste_quota:taste_quota + 20])
        picked.extend(filtered_chart[chart_quota:chart_quota + 20])
    random.shuffle(picked)

    if progress_cb:
        progress_cb(f"已筛选出 {len(picked)} 首未听过候选，正在自动剔除 VIP 限制曲目...")

    # 3. 并发 HEAD 轻量预检确认可完整播放（不持久化短时效直链，播放时再按需缓存）
    verified = []
    batch = picked[:60]
    with ThreadPoolExecutor(max_workers=6) as executor:
        fut_map = {executor.submit(music_api.resolve_preview_url, item, False): item for item in batch}
        for fut in as_completed(fut_map):
            item = fut_map[fut]
            try:
                ok, stream_url, label = fut.result()
                if ok and stream_url:
                    song_entry = dict(item)
                    song_entry["preview_url"] = ""
                    song_entry["preview_source"] = label
                    verified.append(song_entry)
                    if progress_cb and len(verified) % 5 == 0:
                        progress_cb(f"已精选验证 {len(verified)}/{target_count} 首可完整播放歌曲...")
            except Exception:
                pass
            if len(verified) >= target_count:
                break

    verified = verified[:target_count]
    random.shuffle(verified)

    payload = {
        "date": datetime.now().strftime("%Y-%m-%d"),
        "generated_at": int(time.time()),
        "taste_artists": seed_artists,
        "songs": verified,
    }
    if verified:
        save_daily_cache(payload)
    return payload
