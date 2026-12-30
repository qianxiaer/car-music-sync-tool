<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { open as openDialog } from "@tauri-apps/plugin-dialog";
import { api, localFileUrl } from "./api/tauri";
import type {
  AppConfig,
  CloudStatusEvent,
  DailyPayload,
  DeletedRecord,
  LibrarySnapshot,
  OnlineSongItem,
  PlayerSnapshot,
  QqCookieCheckResult,
  SoftDeleteBatch,
  SongRecord,
  SourcesConfig,
  UpdateCheckResponse,
} from "./api/types";

import TitleBar from "./components/TitleBar.vue";
import Sidebar, { type PageId } from "./components/Sidebar.vue";
import PlayerBar from "./components/PlayerBar.vue";
import LyricDrawer from "./components/LyricDrawer.vue";
import UpdateDialog from "./components/UpdateDialog.vue";
import SourceConfigDialog from "./components/SourceConfigDialog.vue";
import LyricReplaceDialog from "./components/LyricReplaceDialog.vue";

import LibraryView from "./views/LibraryView.vue";
import FavoritesView from "./views/FavoritesView.vue";
import DailyView from "./views/DailyView.vue";
import SearchView from "./views/SearchView.vue";
import ServerSyncView from "./views/ServerSyncView.vue";
import UsbSyncView from "./views/UsbSyncView.vue";

const activePage = ref<PageId>("library");
const appVersion = ref("v3.0.0");
const installMode = ref("portable");
const libraryDir = ref("");
const ffmpegPath = ref("");
const qqVipActive = ref(false);
const qqCheckResult = ref<QqCookieCheckResult | null>(null);
const config = ref<AppConfig | null>(null);

const librarySnapshot = ref<LibrarySnapshot>({
  songs: [],
  dup_song_ids: [],
  dup_group_count: 0,
  total_bytes: 0,
  orphan_info: {
    total_songs: 0,
    valid_cover_count: 0,
    valid_lyric_count: 0,
    orphan_covers: [],
    orphan_lyrics: [],
  },
});

const playerSnapshot = ref<PlayerSnapshot>({
  current_song: null,
  online_song: null,
  is_preview: false,
  preview_label: "",
  playing: false,
  loading: false,
  position_ms: 0,
  duration_ms: 0,
  volume: 70,
  muted: false,
  play_mode: "shuffle",
  fast_delete: false,
  cover_path: "",
  lrc_entries: [],
  lyric_raw: "",
  lyric_offset_ms: 0,
  lyric_line_index: -1,
  lyric_text: "未在播放",
});

const cloudStatus = ref<CloudStatusEvent>({
  text: "云端未配置",
  color: "#64748b",
  pending_count: 0,
  failed_count: 0,
});
const cloudLogs = ref<string[]>([]);

// 搜索页状态
const searchResults = ref<OnlineSongItem[]>([]);
const searching = ref(false);
const searchError = ref("");
const downloading = ref(false);
const downloadLogs = ref<string[]>([]);

// 每日推荐状态
const dailyPayload = ref<DailyPayload | null>(null);
const dailyLoading = ref(false);
const dailyProgressMsg = ref("");

// ID3 批写状态
const embedRunning = ref(false);
const embedProgress = ref<{ message: string; pct: number } | null>(null);

// 弹窗状态
const updateDialogOpen = ref(false);
const latestUpdateInfo = ref<UpdateCheckResponse | null>(null);
const sourceConfigOpen = ref(false);
const lyricReplaceOpen = ref(false);
const lyricReplaceTarget = ref<{
  songId: number | null;
  onlineId: string | null;
  keyword: string;
  duration: number;
  title: string;
} | null>(null);

// 轻提示 & 删歌确认与 5 秒撤回状态
const toastMsg = ref("");
let toastTimer: number | null = null;
const deleteConfirmPending = ref<{ ids: number[]; label: string } | null>(null);

const pendingUndo = ref<{
  batch: SoftDeleteBatch;
  records: DeletedRecord[];
  willSyncCloud: boolean;
  label: string;
  secondsLeft: number;
} | null>(null);
let undoTimer: number | null = null;

const libraryViewRef = ref<InstanceType<typeof LibraryView> | null>(null);
const searchViewRef = ref<InstanceType<typeof SearchView> | null>(null);

const unlisteners: (() => void)[] = [];

function showToast(msg: string) {
  toastMsg.value = msg;
  if (toastTimer !== null) window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => {
    toastMsg.value = "";
  }, 3200);
}

const favoritesCount = computed(() => librarySnapshot.value.songs.filter((s) => s.favorite).length);
const libraryGb = computed(() => librarySnapshot.value.total_bytes / (1024 * 1024 * 1024));
const windowTitle = computed(() => {
  const s = playerSnapshot.value.current_song;
  if (s) return `车载音乐管家 ${appVersion.value} - 正在播放: ${s.artist} - ${s.title}`;
  return `车载音乐管家 ${appVersion.value}`;
});

async function refreshLibrary() {
  librarySnapshot.value = await api.loadLibrarySnapshot();
}

async function navigate(page: PageId) {
  activePage.value = page;
  if (page === "daily" && !dailyPayload.value && !dailyLoading.value) {
    await refreshDaily(false);
  }
}

async function chooseLibraryDir() {
  const dir = await openDialog({ directory: true, title: "选择本地曲库目录" });
  if (typeof dir === "string") {
    try {
      const updated = await api.chooseLibraryDir(dir);
      libraryDir.value = updated;
      await refreshLibrary();
      showToast(`已切换曲库目录：${updated}`);
    } catch (e) {
      showToast(String(e));
    }
  }
}

async function playLocal(song: SongRecord) {
  try {
    playerSnapshot.value = await api.playerPlayLocal(song.id, true, true, 0);
  } catch (e) {
    showToast(String(e));
  }
}

async function toggleFavoriteSong(song: SongRecord) {
  await api.setSongsFavorite([song.id], !song.favorite);
  await refreshLibrary();
  showToast(!song.favorite ? `已收藏《${song.title}》` : `已取消收藏《${song.title}》`);
}

async function toggleCurrentFavorite() {
  const cur = playerSnapshot.value.current_song;
  if (!cur) return;
  await toggleFavoriteSong(cur);
}

async function requestDeleteSongs(ids: number[], bypassConfirm = false) {
  if (!ids.length) return;
  const targetSongs = librarySnapshot.value.songs.filter((s) => ids.includes(s.id));
  const label =
    targetSongs.length === 1
      ? `《${targetSongs[0].artist} - ${targetSongs[0].title}》`
      : `共 ${ids.length} 首歌曲`;

  if (!bypassConfirm && !playerSnapshot.value.fast_delete) {
    deleteConfirmPending.value = { ids, label };
    return;
  }
  await executeSoftDelete(ids, label);
}

async function confirmPendingDelete() {
  const req = deleteConfirmPending.value;
  deleteConfirmPending.value = null;
  if (req) await executeSoftDelete(req.ids, req.label);
}

async function commitPendingUndo() {
  if (undoTimer !== null) {
    window.clearInterval(undoTimer);
    undoTimer = null;
  }
  const cur = pendingUndo.value;
  pendingUndo.value = null;
  if (cur && cur.willSyncCloud && cur.records.length > 0) {
    await api.commitCloudDelete(cur.records);
  }
}

async function executeSoftDelete(ids: number[], label: string) {
  if (pendingUndo.value) {
    await commitPendingUndo();
  }
  const resp = await api.softDeleteSongs(ids);
  await refreshLibrary();
  if (resp.errors.length > 0) {
    showToast(resp.errors[0]);
  }
  if (resp.batch && resp.deleted_records.length > 0) {
    pendingUndo.value = {
      batch: resp.batch,
      records: resp.deleted_records,
      willSyncCloud: resp.will_sync_cloud,
      label,
      secondsLeft: 5,
    };
    undoTimer = window.setInterval(() => {
      if (!pendingUndo.value) return;
      pendingUndo.value.secondsLeft -= 1;
      if (pendingUndo.value.secondsLeft <= 0) {
        void commitPendingUndo();
      }
    }, 1000);
  }
}

async function undoLastDelete() {
  if (undoTimer !== null) {
    window.clearInterval(undoTimer);
    undoTimer = null;
  }
  const cur = pendingUndo.value;
  pendingUndo.value = null;
  if (!cur) return;
  const res = await api.restoreSoftDelete(cur.batch);
  await refreshLibrary();
  showToast(`已撤销恢复 ${res.restored_count} 首歌曲`);
}

async function cleanupUnfavorited() {
  const unfavIds = librarySnapshot.value.songs.filter((s) => !s.favorite).map((s) => s.id);
  if (!unfavIds.length || favoritesCount.value === 0) return;
  await requestDeleteSongs(unfavIds, false);
}

async function cleanupOrphans() {
  const [rc, rl] = await api.cleanupOrphanFiles();
  await refreshLibrary();
  showToast(`已清理孤立封面 ${rc} 张、歌词 ${rl} 份`);
}

async function previewOnline(song: OnlineSongItem) {
  try {
    playerSnapshot.value = await api.playerPlayOnlinePreview(song, false);
  } catch (e) {
    showToast(`试听失败：${String(e)}`);
  }
}

async function downloadOnline(songs: OnlineSongItem[]) {
  if (!songs.length) return;
  downloading.value = true;
  downloadLogs.value = [];
  try {
    await api.downloadOnlineSongs("main", songs);
  } catch (e) {
    downloading.value = false;
    showToast(String(e));
  }
}

async function searchOnline(keyword: string, sourcesList: string[]) {
  searching.value = true;
  searchError.value = "";
  try {
    searchResults.value = await api.searchOnlineSongs(keyword, sourcesList);
  } catch (e) {
    searchError.value = String(e);
    searchResults.value = [];
  } finally {
    searching.value = false;
  }
}

async function refreshDaily(force: boolean) {
  dailyLoading.value = true;
  dailyProgressMsg.value = force ? "正在重新生成今日推荐..." : "正在加载今日推荐...";
  try {
    dailyPayload.value = await api.generateDailyRecommendations(force);
  } catch (e) {
    showToast(`每日推荐生成失败：${String(e)}`);
  } finally {
    dailyLoading.value = false;
  }
}

async function dislikeDaily(song: OnlineSongItem) {
  await api.dislikeDailySong(song.title, song.artist);
  if (dailyPayload.value) {
    dailyPayload.value = {
      ...dailyPayload.value,
      songs: dailyPayload.value.songs.filter((s) => !(s.source === song.source && s.id === song.id)),
    };
  }
  showToast(`已拉黑《${song.title}》，后续不再推荐`);
}

function openLyricReplaceForSong(song?: SongRecord) {
  if (song) {
    lyricReplaceTarget.value = {
      songId: song.id,
      onlineId: null,
      keyword: `${song.title} ${song.artist}`,
      duration: song.duration,
      title: `${song.artist} - ${song.title}`,
    };
  } else if (playerSnapshot.value.current_song) {
    const cur = playerSnapshot.value.current_song;
    lyricReplaceTarget.value = {
      songId: cur.id,
      onlineId: null,
      keyword: `${cur.title} ${cur.artist}`,
      duration: cur.duration,
      title: `${cur.artist} - ${cur.title}`,
    };
  } else if (playerSnapshot.value.online_song) {
    const onl = playerSnapshot.value.online_song;
    lyricReplaceTarget.value = {
      songId: null,
      onlineId: onl.id,
      keyword: `${onl.title} ${onl.artist}`,
      duration: onl.duration,
      title: `${onl.artist} - ${onl.title}`,
    };
  } else {
    return;
  }
  lyricReplaceOpen.value = true;
}

async function applyReplacedLyric(lrcText: string) {
  const target = lyricReplaceTarget.value;
  lyricReplaceOpen.value = false;
  if (!target) return;
  if (target.songId !== null) {
    const [ok, mp3Ok, msg] = await api.saveSongLyric(target.songId, lrcText, true);
    if (ok) {
      showToast(mp3Ok ? "已保存歌词并同步写入 MP3 ID3 标签" : msg || "已更新本地 LRC 歌词");
    } else {
      showToast(msg || "保存歌词失败");
    }
  } else {
    playerSnapshot.value = await api.playerApplyLiveLyrics(lrcText, true);
    showToast("已应用在线试听歌词");
  }
}

async function saveCurrentLyricOffset() {
  const cur = playerSnapshot.value.current_song;
  if (!cur) return;
  // 通过 shift_lrc 已经反映在当前显示，重新拼接或直接让用户保存偏移后的文本
  const lines = playerSnapshot.value.lrc_entries.map((e) => {
    const m = Math.floor(e.time_ms / 60000);
    const s = Math.floor((e.time_ms % 60000) / 1000);
    const c = Math.floor((e.time_ms % 1000) / 10);
    return `[${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}.${String(c).padStart(2, "0")}]${e.text}`;
  });
  const txt = `[ti:${cur.title}]\n[ar:${cur.artist}]\n` + lines.join("\n") + "\n";
  const [ok, mp3Ok, msg] = await api.saveSongLyric(cur.id, txt, true);
  showToast(ok ? (mp3Ok ? "歌词时间偏移已固化至 LRC 与 MP3" : msg || "已保存偏移至 LRC") : msg);
}

async function toggleLyricDrawer() {
  if (!config.value) return;
  config.value.show_lyric_drawer = !config.value.show_lyric_drawer;
  await api.setShowLyricDrawer(config.value.show_lyric_drawer);
}

async function toggleAutoCheckUpdate(enabled: boolean) {
  if (!config.value) return;
  config.value.auto_check_update = enabled;
  await api.saveAppConfig(config.value);
}

async function updateEnabledSources(enabled: string[]) {
  if (!config.value) return;
  const saved = await api.saveSourceConfig({ ...config.value.sources, enabled });
  config.value.sources = saved;
}

function handleGlobalKeydown(ev: KeyboardEvent) {
  const tag = (ev.target as HTMLElement | null)?.tagName;
  const isTyping = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
  if (ev.ctrlKey && ev.key.toLowerCase() === "f") {
    ev.preventDefault();
    if (activePage.value === "search") searchViewRef.value?.focusSearch();
    else libraryViewRef.value?.focusSearch();
    return;
  }
  if (ev.ctrlKey && ev.key === "Delete") {
    if (playerSnapshot.value.current_song) {
      ev.preventDefault();
      void requestDeleteSongs([playerSnapshot.value.current_song.id], false);
    }
    return;
  }
  if (ev.ctrlKey && ev.key === "ArrowRight") {
    ev.preventDefault();
    void api.playerNext(true);
    return;
  }
  if (ev.ctrlKey && ev.key === "ArrowLeft") {
    ev.preventDefault();
    void api.playerPrevious();
    return;
  }
  if (ev.ctrlKey && ev.key.toLowerCase() === "l") {
    ev.preventDefault();
    void toggleCurrentFavorite();
    return;
  }
  if (!isTyping && ev.code === "Space") {
    ev.preventDefault();
    void api.playerTogglePlayPause();
  }
}

onMounted(async () => {
  window.addEventListener("keydown", handleGlobalKeydown);

  const st = await api.getAppState();
  config.value = st.config;
  appVersion.value = st.version;
  installMode.value = st.install_mode;
  libraryDir.value = st.library_dir;
  ffmpegPath.value = st.ffmpeg_path;
  qqVipActive.value = st.qq_vip_active;
  if (st.fallback_msg) showToast(st.fallback_msg);

  await refreshLibrary();
  playerSnapshot.value = await api.playerGetSnapshot();
  cloudStatus.value = await api.cloudQueueStatus();
  const cachedDaily = await api.loadDailyCache();
  if (cachedDaily) dailyPayload.value = cachedDaily;

  unlisteners.push(
    await api.onEvent<PlayerSnapshot>("player://state", (snap) => {
      playerSnapshot.value = snap;
    }),
    await api.onEvent<CloudStatusEvent>("cloud://status", (cs) => {
      cloudStatus.value = cs;
    }),
    await api.onEvent<string>("cloud://log", (line) => {
      cloudLogs.value = [line, ...cloudLogs.value].slice(0, 120);
    }),
    await api.onEvent<QqCookieCheckResult>("sources://cookie-checked", (res) => {
      qqCheckResult.value = res;
      qqVipActive.value = res.ok;
    }),
    await api.onEvent<{ message: string; pct: number }>("embed://progress", (p) => {
      embedProgress.value = p;
    }),
    await api.onEvent("embed://done", () => {
      embedRunning.value = false;
      showToast("ID3 封面与歌词批量写入完成");
    }),
    await api.onEvent<{ message: string }>("daily://progress", (p) => {
      dailyProgressMsg.value = p.message;
    }),
    await api.onEvent<{
      index: number;
      total: number;
      message: string;
      done: boolean;
      ok: boolean;
    }>("download://progress", (p) => {
      downloadLogs.value = [...downloadLogs.value, p.message].slice(-120);
      if (p.ok) void refreshLibrary();
      if (p.done) {
        downloading.value = false;
        void refreshLibrary();
      }
    }),
    await api.onEvent<UpdateCheckResponse>("update://found", (u) => {
      latestUpdateInfo.value = u;
    }),
    await api.onEvent("app://open-update", () => {
      updateDialogOpen.value = true;
    }),
    await api.onEvent("app://hotkey-delete", () => {
      if (playerSnapshot.value.current_song) {
        void requestDeleteSongs([playerSnapshot.value.current_song.id], true);
      }
    }),
    await api.onEvent("app://hotkey-favorite", () => {
      void toggleCurrentFavorite();
    })
  );
});

onBeforeUnmount(() => {
  window.removeEventListener("keydown", handleGlobalKeydown);
  if (undoTimer !== null) window.clearInterval(undoTimer);
  if (toastTimer !== null) window.clearTimeout(toastTimer);
  for (const fn of unlisteners) fn();
});
</script>

<template>
  <div class="h-screen w-screen flex flex-col bg-[#0d0f14] text-[#e2e8f0] overflow-hidden">
    <TitleBar :title="windowTitle" />

    <div class="flex-1 min-h-0 flex overflow-hidden">
      <Sidebar
        :active-page="activePage"
        :version="appVersion"
        :library-count="librarySnapshot.songs.length"
        :library-gb="libraryGb"
        :favorites-count="favoritesCount"
        :library-dir="libraryDir"
        :cloud-status="cloudStatus"
        :update-info="latestUpdateInfo"
        @navigate="navigate"
        @choose-library="chooseLibraryDir"
        @minimize-tray="api.minimizeToTray()"
        @open-update="updateDialogOpen = true"
      />

      <main class="flex-1 min-w-0 min-h-0 bg-[#0d0f14] overflow-hidden">
        <LibraryView
          v-show="activePage === 'library'"
          ref="libraryViewRef"
          :snapshot="librarySnapshot"
          :library-dir="libraryDir"
          :current-playing-id="playerSnapshot.current_song?.id ?? null"
          :skip-favorites="config?.skip_favorites_in_library ?? true"
          :embed-running="embedRunning"
          :embed-progress="embedProgress"
          @refresh="refreshLibrary"
          @play="playLocal"
          @enqueue-next="(s) => { api.playerEnqueueNext(s.id); showToast(`已将《${s.title}》加入下一首播放`); }"
          @toggle-favorite="toggleFavoriteSong"
          @delete-songs="(ids) => requestDeleteSongs(ids, false)"
          @reveal-file="(s) => api.revealFileInExplorer(`${libraryDir}\\${s.file}`)"
          @replace-lyric="openLyricReplaceForSong"
          @toggle-skip-favorites="async (v) => { if (config) config.skip_favorites_in_library = v; await api.setSkipFavoritesInLibrary(v); }"
          @cleanup-orphans="cleanupOrphans"
          @start-embed="async (f) => { embedRunning = true; await api.startBatchEmbed(f); }"
          @cancel-embed="api.cancelBatchEmbed()"
        />

        <FavoritesView
          v-show="activePage === 'favorites'"
          :snapshot="librarySnapshot"
          :library-dir="libraryDir"
          :current-playing-id="playerSnapshot.current_song?.id ?? null"
          @play="playLocal"
          @unfavorite="toggleFavoriteSong"
          @delete-songs="(ids) => requestDeleteSongs(ids, false)"
          @cleanup-unfavorited="cleanupUnfavorited"
        />

        <DailyView
          v-show="activePage === 'daily'"
          :payload="dailyPayload"
          :loading="dailyLoading"
          :progress-msg="dailyProgressMsg"
          :downloading="downloading"
          :current-online-id="playerSnapshot.online_song?.id ?? null"
          @refresh="refreshDaily"
          @preview="previewOnline"
          @download="downloadOnline"
          @dislike="dislikeDaily"
        />

        <SearchView
          v-show="activePage === 'search'"
          ref="searchViewRef"
          :source-cfg="config?.sources ?? { enabled: ['qq', 'kuwo', '163'], qq_cookie: '', quality: '320', ffmpeg_path: '' }"
          :qq-check-result="qqCheckResult"
          :qq-vip-active="qqVipActive"
          :results="searchResults"
          :searching="searching"
          :search-error="searchError"
          :downloading="downloading"
          :download-logs="downloadLogs"
          :current-online-id="playerSnapshot.online_song?.id ?? null"
          @search="searchOnline"
          @preview="previewOnline"
          @download="downloadOnline"
          @cancel-download="api.cancelOnlineDownload()"
          @open-source-cfg="sourceConfigOpen = true"
          @update-enabled-sources="updateEnabledSources"
        />

        <ServerSyncView
          v-show="activePage === 'server'"
          :server-cfg="config?.server ?? { host: '', port: 22, user: 'root', password: '', remote_dir: '/www/wwwroot/music', auto_upload: true, auto_delete: true }"
          :cloud-status="cloudStatus"
          :cloud-logs="cloudLogs"
          @saved="(srv) => { if (config) config.server = srv; void api.cloudQueueStatus().then((c) => cloudStatus = c); }"
          @append-log="(line) => { cloudLogs = [line, ...cloudLogs].slice(0, 120); }"
        />

        <UsbSyncView
          v-show="activePage === 'usb'"
          :default-use-subfolder="config?.usb_use_subfolder ?? true"
          :default-subfolder-name="config?.usb_subfolder_name ?? 'CarMusic'"
        />
      </main>

      <LyricDrawer
        v-if="config?.show_lyric_drawer ?? true"
        :snapshot="playerSnapshot"
        @seek="(ms) => api.playerSeek(ms)"
        @nudge-offset="(d) => api.playerNudgeLyricOffset(d)"
        @save-lyric-offset="saveCurrentLyricOffset"
        @open-lyric-replace="openLyricReplaceForSong()"
      />
    </div>

    <PlayerBar
      :snapshot="playerSnapshot"
      :lyric-drawer-visible="config?.show_lyric_drawer ?? true"
      :undo-banner="pendingUndo ? { label: pendingUndo.label, secondsLeft: pendingUndo.secondsLeft } : null"
      @toggle-play="api.playerTogglePlayPause()"
      @prev="api.playerPrevious()"
      @next="api.playerNext(true)"
      @seek="(ms) => api.playerSeek(ms)"
      @set-volume="(v) => api.playerSetVolume(v)"
      @toggle-mute="api.playerToggleMute()"
      @cycle-mode="api.playerCycleMode()"
      @toggle-favorite="toggleCurrentFavorite"
      @toggle-fast-delete="(v) => api.playerSetFastDelete(v)"
      @delete-current="() => { if (playerSnapshot.current_song) void requestDeleteSongs([playerSnapshot.current_song.id], false); }"
      @toggle-lyrics="toggleLyricDrawer"
      @undo-delete="undoLastDelete"
    />

    <!-- 删歌确认浮层 -->
    <div
      v-if="deleteConfirmPending"
      class="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4"
    >
      <div class="card-box w-[420px] p-5 space-y-4">
        <div class="text-sm font-bold text-[#f8fafc]">确认移入回收站？</div>
        <div class="text-xs text-[#cbd5e1] leading-relaxed">
          确定删除 {{ deleteConfirmPending.label }} 吗？文件将先移入本地回收站（5 秒内可撤销恢复，之后同步从云端移除）。
        </div>
        <div class="flex justify-end gap-2">
          <button type="button" @click="deleteConfirmPending = null" class="btn-base">取消</button>
          <button type="button" @click="confirmPendingDelete" class="btn-base btn-danger-solid">确认删除</button>
        </div>
      </div>
    </div>

    <!-- 全局轻提示 -->
    <div
      v-if="toastMsg"
      class="fixed top-12 right-5 z-50 px-4 py-2 rounded-lg bg-[#162235] border border-[#38bdf8]/40 text-xs text-[#f8fafc] shadow-xl"
    >
      {{ toastMsg }}
    </div>

    <!-- 原生模态对话框 -->
    <UpdateDialog
      :open="updateDialogOpen"
      :initial-info="latestUpdateInfo"
      :current-version="appVersion"
      :install-mode="installMode"
      :auto-check-update="config?.auto_check_update ?? true"
      @close="updateDialogOpen = false"
      @update-found="(u) => { latestUpdateInfo = u; }"
      @toggle-auto-check="toggleAutoCheckUpdate"
    />

    <SourceConfigDialog
      :open="sourceConfigOpen"
      :initial-cfg="config?.sources ?? { enabled: ['qq', 'kuwo', '163'], qq_cookie: '', quality: '320', ffmpeg_path: '' }"
      :detected-ffmpeg="ffmpegPath"
      @close="sourceConfigOpen = false"
      @saved="(saved: SourcesConfig, chk: QqCookieCheckResult | null) => {
        if (config) config.sources = saved;
        if (chk) { qqCheckResult = chk; qqVipActive = chk.ok; }
      }"
    />

    <LyricReplaceDialog
      :open="lyricReplaceOpen"
      :default-keyword="lyricReplaceTarget?.keyword ?? ''"
      :target-duration="lyricReplaceTarget?.duration ?? 0"
      :song-title="lyricReplaceTarget?.title ?? ''"
      @close="lyricReplaceOpen = false"
      @apply="applyReplacedLyric"
    />
  </div>
</template>
