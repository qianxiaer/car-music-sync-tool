<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { Music2, Replace, RotateCcw, Save } from "@lucide/vue";
import { localFileUrl } from "../api/tauri";
import type { PlayerSnapshot } from "../api/types";

const props = defineProps<{
  snapshot: PlayerSnapshot;
}>();

const emit = defineEmits<{
  (e: "seek", ms: number): void;
  (e: "nudge-offset", deltaMs: number): void;
  (e: "save-lyric-offset"): void;
  (e: "open-lyric-replace"): void;
}>();

const listRef = ref<HTMLElement | null>(null);

const titleText = computed(() => {
  if (props.snapshot.current_song) return props.snapshot.current_song.title;
  if (props.snapshot.online_song) return props.snapshot.online_song.title;
  return "沉浸歌词面板";
});

const artistText = computed(() => {
  if (props.snapshot.current_song) {
    const alb = props.snapshot.current_song.album ? ` · ${props.snapshot.current_song.album}` : "";
    return `${props.snapshot.current_song.artist}${alb}`;
  }
  if (props.snapshot.online_song) return props.snapshot.online_song.artist;
  return "双击任意歌曲即可开始听歌";
});

const coverUrl = computed(() => localFileUrl(props.snapshot.cover_path));

const offsetLabel = computed(() => {
  const ms = props.snapshot.lyric_offset_ms || 0;
  if (ms === 0) return "同步 0.0s";
  const sign = ms > 0 ? "+" : "";
  return `偏移 ${sign}${(ms / 1000).toFixed(1)}s`;
});

watch(
  () => props.snapshot.lyric_line_index,
  async (idx) => {
    if (idx < 0 || !listRef.value) return;
    await nextTick();
    const el = listRef.value.querySelector(`[data-lrc-idx="${idx}"]`) as HTMLElement | null;
    if (el) {
      el.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }
);
</script>

<template>
  <aside class="w-[310px] shrink-0 bg-[#12151e] border-l border-[#1e2330] flex flex-col p-4 gap-3 overflow-hidden">
    <!-- 大封面与歌曲信息 -->
    <div class="flex flex-col items-center gap-2.5 pt-1">
      <div class="w-44 h-44 rounded-2xl bg-[#161b26] border border-[#262d3d] overflow-hidden flex items-center justify-center shadow-lg">
        <img v-if="coverUrl" :src="coverUrl" alt="专辑大封面" class="w-full h-full object-cover" />
        <Music2 v-else class="w-12 h-12 text-[#334155]" />
      </div>
      <div class="w-full text-center px-1">
        <div class="text-sm font-bold text-[#f8fafc] truncate">{{ titleText }}</div>
        <div class="text-xs text-[#94a3b8] truncate mt-0.5">{{ artistText }}</div>
      </div>
    </div>

    <!-- 歌词微调工具栏 -->
    <div class="card-box p-2 flex flex-col gap-1.5">
      <div class="flex items-center justify-between text-[11px] text-[#94a3b8] px-1">
        <span>{{ offsetLabel }}</span>
        <div class="flex items-center gap-1">
          <button
            type="button"
            title="歌词提前 0.5 秒"
            :disabled="!snapshot.lrc_entries.length"
            @click="emit('nudge-offset', -500)"
            class="px-1.5 py-0.5 rounded bg-[#1e2330] hover:bg-[#2a3142] text-[#cbd5e1] disabled:opacity-40 cursor-pointer"
          >
            -0.5s
          </button>
          <button
            type="button"
            title="重置偏移"
            :disabled="snapshot.lyric_offset_ms === 0"
            @click="emit('nudge-offset', 0)"
            class="p-1 rounded bg-[#1e2330] hover:bg-[#2a3142] text-[#cbd5e1] disabled:opacity-40 cursor-pointer"
          >
            <RotateCcw class="w-3 h-3" />
          </button>
          <button
            type="button"
            title="歌词延后 0.5 秒"
            :disabled="!snapshot.lrc_entries.length"
            @click="emit('nudge-offset', 500)"
            class="px-1.5 py-0.5 rounded bg-[#1e2330] hover:bg-[#2a3142] text-[#cbd5e1] disabled:opacity-40 cursor-pointer"
          >
            +0.5s
          </button>
        </div>
      </div>

      <div class="flex items-center gap-1.5">
        <button
          type="button"
          :disabled="!snapshot.current_song && !snapshot.online_song"
          @click="emit('open-lyric-replace')"
          class="btn-base flex-1 !py-1 text-xs"
        >
          <Replace class="w-3.5 h-3.5" />
          替换歌词
        </button>
        <button
          type="button"
          :disabled="!snapshot.current_song || snapshot.lyric_offset_ms === 0"
          @click="emit('save-lyric-offset')"
          class="btn-base btn-primary flex-1 !py-1 text-xs"
        >
          <Save class="w-3.5 h-3.5" />
          保存偏移
        </button>
      </div>
    </div>

    <!-- 同步滚动 LRC 歌词列表 -->
    <div ref="listRef" class="flex-1 overflow-y-auto scroller pr-1 space-y-1">
      <div
        v-if="!snapshot.lrc_entries.length"
        class="h-full flex flex-col items-center justify-center text-center text-xs text-[#64748b] px-4"
      >
        <p>当前歌曲暂无时间轴歌词</p>
        <p class="mt-1">可点击上方「替换歌词」在线匹配</p>
      </div>

      <div
        v-for="(line, idx) in snapshot.lrc_entries"
        :key="`${idx}-${line.time_ms}`"
        :data-lrc-idx="idx"
        @dblclick="emit('seek', line.time_ms)"
        title="双击跳转到该句进度"
        class="px-2.5 py-1.5 rounded-md text-center cursor-pointer transition-all duration-150"
        :class="
          idx === snapshot.lyric_line_index
            ? 'text-[#38bdf8] font-bold text-[14px] bg-[#14324a]/40'
            : 'text-[#94a3b8] text-[12px] hover:bg-[#1a1f2c] hover:text-[#e2e8f0]'
        "
      >
        {{ line.text }}
      </div>
    </div>
  </aside>
</template>
