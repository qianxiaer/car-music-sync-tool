<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { Heart, Music2, Pause, Play, Repeat, Repeat1, Shuffle, SkipBack, SkipForward } from "@lucide/vue";
import { api, localFileUrl } from "../api/tauri";
import type { PlayerSnapshot, TaskbarStatus } from "../api/types";

const snap = ref<PlayerSnapshot>({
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

const isLight = ref(false);
const unlisteners: (() => void)[] = [];

const titleLine = computed(() => {
  if (snap.value.current_song) return `${snap.value.current_song.title} · ${snap.value.current_song.artist}`;
  if (snap.value.online_song) return `${snap.value.online_song.title} · ${snap.value.online_song.artist}`;
  return "车载音乐管家";
});

const lyricLine = computed(() => snap.value.lyric_text || "点击打开主界面");
const coverUrl = computed(() => localFileUrl(snap.value.cover_path));
const isFav = computed(() => Boolean(snap.value.current_song?.favorite));

onMounted(async () => {
  snap.value = await api.playerGetSnapshot();
  unlisteners.push(
    await api.onEvent<PlayerSnapshot>("player://state", (s) => {
      snap.value = s;
    }),
    await api.onEvent<TaskbarStatus>("taskbar://theme", (tb) => {
      isLight.value = tb.is_light;
    })
  );
});

onBeforeUnmount(() => {
  for (const fn of unlisteners) fn();
});
</script>

<template>
  <div
    class="w-screen h-screen rounded-lg px-2 flex items-center gap-2 transition-colors border"
    :class="
      isLight
        ? 'bg-white/80 text-slate-900 border-slate-900/10'
        : 'bg-[#121620]/85 text-[#f1f5f9] border-white/10'
    "
  >
    <!-- 封面 + 歌名/歌词点击唤起主窗 -->
    <div
      @click="api.restoreMainWindow()"
      title="点击打开主界面"
      class="flex-1 min-w-0 flex items-center gap-2 cursor-pointer"
    >
      <div class="w-7 h-7 rounded bg-[#1e293b]/70 overflow-hidden flex items-center justify-center shrink-0">
        <img v-if="coverUrl" :src="coverUrl" alt="" class="w-full h-full object-cover" />
        <Music2 v-else class="w-3.5 h-3.5 text-[#38bdf8]" />
      </div>
      <div class="min-w-0 flex-1 leading-tight">
        <div class="text-[11px] font-bold truncate">{{ titleLine }}</div>
        <div class="text-[10px] truncate opacity-75">{{ lyricLine }}</div>
      </div>
    </div>

    <!-- 极简控制 -->
    <div class="flex items-center gap-0.5 shrink-0">
      <button
        type="button"
        title="收藏"
        :disabled="!snap.current_song"
        @click="snap.current_song && api.setSongsFavorite([snap.current_song.id], !isFav)"
        class="p-1 rounded hover:bg-black/15 disabled:opacity-35 cursor-pointer"
      >
        <Heart class="w-3.5 h-3.5" :class="isFav ? 'text-[#fb7185] fill-[#fb7185]' : ''" />
      </button>
      <button type="button" title="上一首" @click="api.playerPrevious()" class="p-1 rounded hover:bg-black/15 cursor-pointer">
        <SkipBack class="w-3.5 h-3.5" />
      </button>
      <button type="button" title="播放/暂停" @click="api.playerTogglePlayPause()" class="p-1 rounded hover:bg-black/15 cursor-pointer">
        <Pause v-if="snap.playing" class="w-3.5 h-3.5" />
        <Play v-else class="w-3.5 h-3.5" />
      </button>
      <button type="button" title="下一首" @click="api.playerNext(true)" class="p-1 rounded hover:bg-black/15 cursor-pointer">
        <SkipForward class="w-3.5 h-3.5" />
      </button>
      <button type="button" title="切换播放模式" @click="api.playerCycleMode()" class="p-1 rounded hover:bg-black/15 cursor-pointer">
        <Repeat1 v-if="snap.play_mode === 'single'" class="w-3 h-3 text-[#38bdf8]" />
        <Repeat v-else-if="snap.play_mode === 'loop'" class="w-3 h-3 text-[#38bdf8]" />
        <Shuffle v-else class="w-3 h-3 opacity-80" />
      </button>
    </div>
  </div>
</template>
