<script setup lang="ts">
import { computed, ref, watch } from "vue";
import {
  Heart,
  ListMusic,
  Music2,
  Pause,
  Play,
  Repeat,
  Repeat1,
  RotateCcw,
  Shuffle,
  SkipBack,
  SkipForward,
  Trash2,
  Volume2,
  VolumeX,
} from "@lucide/vue";
import { formatMs, localFileUrl } from "../api/tauri";
import type { PlayerSnapshot } from "../api/types";

const props = defineProps<{
  snapshot: PlayerSnapshot;
  lyricDrawerVisible: boolean;
  undoBanner: { label: string; secondsLeft: number } | null;
}>();

const emit = defineEmits<{
  (e: "toggle-play"): void;
  (e: "prev"): void;
  (e: "next"): void;
  (e: "seek", ms: number): void;
  (e: "set-volume", vol: number): void;
  (e: "toggle-mute"): void;
  (e: "cycle-mode"): void;
  (e: "toggle-favorite"): void;
  (e: "toggle-fast-delete", val: boolean): void;
  (e: "delete-current"): void;
  (e: "toggle-lyrics"): void;
  (e: "undo-delete"): void;
}>();

const isSeeking = ref(false);
const dragMs = ref(0);

const displayPosMs = computed(() => (isSeeking.value ? dragMs.value : props.snapshot.position_ms));
const durationMs = computed(() => Math.max(1, props.snapshot.duration_ms || 0));

const displayTitle = computed(() => {
  if (props.snapshot.current_song) return props.snapshot.current_song.title;
  if (props.snapshot.online_song) return props.snapshot.online_song.title;
  return "未在播放";
});

const displaySub = computed(() => {
  if (props.snapshot.current_song) {
    return `${props.snapshot.current_song.artist} · ${props.snapshot.lyric_text || "本地曲库"}`;
  }
  if (props.snapshot.online_song) {
    const label = props.snapshot.preview_label ? ` [${props.snapshot.preview_label}]` : "";
    return `${props.snapshot.online_song.artist}${label} · ${props.snapshot.lyric_text || ""}`;
  }
  return "从曲库双击歌曲或点击「播放」开始";
});

const coverUrl = computed(() => localFileUrl(props.snapshot.cover_path));
const isFav = computed(() => Boolean(props.snapshot.current_song?.favorite));
const hasTrack = computed(() => Boolean(props.snapshot.current_song || props.snapshot.online_song));

const modeLabel = computed(() => {
  if (props.snapshot.play_mode === "loop") return "列表循环";
  if (props.snapshot.play_mode === "single") return "单曲循环";
  return "随机播放";
});

function onSeekInput(ev: Event) {
  const val = Number((ev.target as HTMLInputElement).value);
  isSeeking.value = true;
  dragMs.value = val;
}

function onSeekCommit(ev: Event) {
  const val = Number((ev.target as HTMLInputElement).value);
  isSeeking.value = false;
  emit("seek", val);
}

watch(
  () => props.snapshot.position_ms,
  () => {
    if (!isSeeking.value) dragMs.value = props.snapshot.position_ms;
  }
);
</script>

<template>
  <footer class="relative shrink-0 bg-[#131620] border-t border-[#222736] px-4 py-2.5">
    <!-- 5 秒删歌撤回倒计时浮动条 -->
    <div
      v-if="undoBanner"
      class="absolute -top-11 left-1/2 -translate-x-1/2 z-30 flex items-center gap-3 px-4 py-1.5 rounded-full bg-[#182235] border border-[#38bdf8]/50 shadow-xl text-xs"
    >
      <span class="text-[#e2e8f0]">
        已将 <strong class="text-[#38bdf8]">{{ undoBanner.label }}</strong> 移入回收站（{{ undoBanner.secondsLeft }}s 后同步云端）
      </span>
      <button
        type="button"
        @click="emit('undo-delete')"
        class="btn-base btn-primary !py-1 !px-2.5 text-xs"
      >
        <RotateCcw class="w-3 h-3" />
        撤销恢复
      </button>
    </div>

    <div class="flex items-center justify-between gap-4">
      <!-- 左侧：封面与歌名 -->
      <div class="flex items-center gap-3 w-[270px] min-w-[210px] shrink-0">
        <div
          @click="emit('toggle-lyrics')"
          class="w-12 h-12 rounded-lg bg-[#1a2030] border border-[#2a3142] overflow-hidden flex items-center justify-center shrink-0 cursor-pointer hover:border-[#38bdf8]/60 transition-colors"
        >
          <img v-if="coverUrl" :src="coverUrl" alt="专辑封面" class="w-full h-full object-cover" />
          <Music2 v-else class="w-5 h-5 text-[#475569]" />
        </div>
        <div class="min-w-0 flex-1">
          <div class="flex items-center gap-1.5">
            <span class="text-[13px] font-bold text-[#f8fafc] truncate">{{ displayTitle }}</span>
            <span
              v-if="snapshot.is_preview"
              class="shrink-0 text-[10px] px-1.5 py-0.2 rounded bg-[#14324a] text-[#38bdf8] border border-[#38bdf8]/30"
            >
              试听
            </span>
          </div>
          <div class="text-xs text-[#94a3b8] truncate mt-0.5">{{ displaySub }}</div>
        </div>
        <button
          type="button"
          :disabled="!snapshot.current_song"
          :title="isFav ? '取消收藏 (Ctrl+L)' : '收藏到我喜欢 (Ctrl+L)'"
          @click="emit('toggle-favorite')"
          class="p-1.5 rounded-md hover:bg-[#1e2330] disabled:opacity-35 cursor-pointer transition-colors"
        >
          <Heart
            class="w-4 h-4"
            :class="isFav ? 'text-[#fb7185] fill-[#fb7185]' : 'text-[#94a3b8]'"
          />
        </button>
      </div>

      <!-- 中部：控制按键 + 进度条 -->
      <div class="flex-1 max-w-[540px] flex flex-col items-center gap-1.5">
        <div class="flex items-center gap-3">
          <button
            type="button"
            :title="`切换模式（当前：${modeLabel}）`"
            @click="emit('cycle-mode')"
            class="btn-base btn-ghost !p-1.5"
          >
            <Repeat1 v-if="snapshot.play_mode === 'single'" class="w-4 h-4 text-[#38bdf8]" />
            <Repeat v-else-if="snapshot.play_mode === 'loop'" class="w-4 h-4 text-[#38bdf8]" />
            <Shuffle v-else class="w-4 h-4 text-[#94a3b8]" />
          </button>

          <button
            type="button"
            title="上一首 (Ctrl+Left)"
            @click="emit('prev')"
            class="btn-base btn-ghost !p-1.5"
          >
            <SkipBack class="w-4 h-4" />
          </button>

          <button
            type="button"
            :title="snapshot.playing ? '暂停' : '播放'"
            @click="emit('toggle-play')"
            class="w-9 h-9 rounded-full bg-[#0284c7] hover:bg-[#0ea5e9] text-white flex items-center justify-center shadow cursor-pointer transition-colors"
          >
            <Pause v-if="snapshot.playing" class="w-4 h-4 fill-white" />
            <Play v-else class="w-4 h-4 fill-white ml-0.5" />
          </button>

          <button
            type="button"
            title="下一首 (Ctrl+Right)"
            @click="emit('next')"
            class="btn-base btn-ghost !p-1.5"
          >
            <SkipForward class="w-4 h-4" />
          </button>

          <button
            type="button"
            title="展开/收起沉浸歌词面板"
            @click="emit('toggle-lyrics')"
            class="btn-base btn-ghost !p-1.5"
            :class="lyricDrawerVisible ? '!bg-[#162a3d] !text-[#38bdf8]' : ''"
          >
            <ListMusic class="w-4 h-4" />
          </button>
        </div>

        <div class="w-full flex items-center gap-2.5 text-[11px] text-[#94a3b8]">
          <span class="w-10 text-right tabular-nums">{{ formatMs(displayPosMs) }}</span>
          <input
            type="range"
            min="0"
            :max="durationMs"
            :value="Math.min(displayPosMs, durationMs)"
            :disabled="!hasTrack"
            @input="onSeekInput"
            @change="onSeekCommit"
            class="flex-1 h-1 accent-[#38bdf8] cursor-pointer"
          />
          <span class="w-10 tabular-nums">{{ formatMs(snapshot.duration_ms) }}</span>
        </div>
      </div>

      <!-- 右侧：快速删歌 + 音量 -->
      <div class="flex items-center justify-end gap-2.5 w-[290px] shrink-0">
        <label class="flex items-center gap-1.5 text-xs text-[#94a3b8] cursor-pointer" title="删歌时不二次确认（仍有 5 秒撤销恢复）">
          <input
            type="checkbox"
            :checked="snapshot.fast_delete"
            @change="emit('toggle-fast-delete', ($event.target as HTMLInputElement).checked)"
            class="accent-[#0284c7] rounded"
          />
          <span>极速删歌</span>
        </label>

        <button
          type="button"
          :disabled="!snapshot.current_song"
          title="删这首并切下一首 (Ctrl+Delete)"
          @click="emit('delete-current')"
          class="btn-base btn-danger-solid !py-1.5 !px-2.5 text-xs"
        >
          <Trash2 class="w-3.5 h-3.5" />
          删这首
        </button>

        <div class="flex items-center gap-1.5 pl-1 border-l border-[#222736]">
          <button
            type="button"
            title="静音 / 取消静音"
            @click="emit('toggle-mute')"
            class="btn-base btn-ghost !p-1"
          >
            <VolumeX v-if="snapshot.muted || snapshot.volume === 0" class="w-4 h-4 text-[#f87171]" />
            <Volume2 v-else class="w-4 h-4" />
          </button>
          <input
            type="range"
            min="0"
            max="100"
            :value="snapshot.muted ? 0 : snapshot.volume"
            @input="emit('set-volume', Number(($event.target as HTMLInputElement).value))"
            class="w-16 h-1 accent-[#38bdf8] cursor-pointer"
          />
        </div>
      </div>
    </div>
  </footer>
</template>
