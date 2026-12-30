<script setup lang="ts">
import { ref } from "vue";
import { Check, Download, Play, RefreshCw, Sparkles, ThumbsDown } from "@lucide/vue";
import { formatDuration } from "../api/tauri";
import type { DailyPayload, OnlineSongItem } from "../api/types";

defineProps<{
  payload: DailyPayload | null;
  loading: boolean;
  progressMsg: string;
  downloading: boolean;
  currentOnlineId: string | null;
}>();

const emit = defineEmits<{
  (e: "refresh", force: boolean): void;
  (e: "preview", song: OnlineSongItem): void;
  (e: "download", songs: OnlineSongItem[]): void;
  (e: "dislike", song: OnlineSongItem): void;
}>();

const selectedKeys = ref<Set<string>>(new Set());

function itemKey(s: OnlineSongItem): string {
  return `${s.source}:${s.id}`;
}

function toggleSelect(s: OnlineSongItem) {
  const k = itemKey(s);
  const next = new Set(selectedKeys.value);
  if (next.has(k)) next.delete(k);
  else next.add(k);
  selectedKeys.value = next;
}

function downloadChecked(songs: OnlineSongItem[]) {
  const picked = songs.filter((s) => selectedKeys.value.has(itemKey(s)));
  if (!picked.length) return;
  emit("download", picked);
  selectedKeys.value = new Set();
}
</script>

<template>
  <div class="h-full flex flex-col p-5 gap-3.5 overflow-hidden">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 class="text-lg font-bold text-[#f8fafc] m-0 flex items-center gap-2">
          <Sparkles class="w-5 h-5 text-[#38bdf8]" />
          个性化每日推荐
        </h2>
        <div class="text-xs text-[#94a3b8] mt-0.5">
          <template v-if="payload?.taste_artists?.length">
            常听口味画像：{{ payload.taste_artists.join(" · ") }}
          </template>
          <template v-else>
            结合你的本地曲库风格与全网热门新歌榜筛选（已自动过滤重复、黑名单与 VIP 片段）
          </template>
        </div>
      </div>

      <div class="flex items-center gap-2">
        <button
          v-if="selectedKeys.size > 0 && payload"
          type="button"
          :disabled="downloading"
          @click="downloadChecked(payload.songs)"
          class="btn-base btn-success text-xs"
        >
          <Download class="w-3.5 h-3.5" />
          下载入库 ({{ selectedKeys.size }})
        </button>
        <button
          type="button"
          :disabled="loading"
          @click="emit('refresh', true)"
          class="btn-base btn-primary text-xs"
        >
          <RefreshCw class="w-3.5 h-3.5" :class="loading ? 'animate-spin' : ''" />
          {{ loading ? "生成中..." : "换一批" }}
        </button>
      </div>
    </div>

    <div v-if="loading" class="card-box p-4 text-xs text-[#38bdf8]">
      {{ progressMsg || "正在结合口味画像筛选可完整播放的曲目..." }}
    </div>

    <div class="flex-1 min-h-0 rounded-xl bg-[#11141c] border border-[#1e2330] flex flex-col overflow-hidden">
      <div class="grid grid-cols-[36px_1.5fr_1fr_1fr_70px_110px] items-center px-3 py-2 bg-[#151923] border-b border-[#1f2536] text-xs font-semibold text-[#64748b] shrink-0">
        <span>选</span>
        <span>歌曲名</span>
        <span>歌手</span>
        <span>推荐理由</span>
        <span>时长</span>
        <span class="text-right">操作</span>
      </div>

      <div class="flex-1 overflow-y-auto scroller">
        <div
          v-if="!payload?.songs?.length && !loading"
          class="h-full flex flex-col items-center justify-center text-xs text-[#64748b]"
        >
          <p>点击右上角「换一批」立即生成今日精选推荐</p>
        </div>

        <div
          v-for="(s, idx) in payload?.songs || []"
          :key="itemKey(s)"
          @dblclick="emit('preview', s)"
          class="grid grid-cols-[36px_1.5fr_1fr_1fr_70px_110px] items-center px-3 h-12 text-[13px] cursor-pointer border-b border-[#181c26]/60"
          :class="currentOnlineId === s.id ? 'bg-[#16304a] text-white' : idx % 2 === 1 ? 'bg-[#141822] hover:bg-[#1b2233]' : 'hover:bg-[#1b2233]'"
        >
          <button type="button" @click.stop="toggleSelect(s)" class="flex items-center justify-center cursor-pointer">
            <span
              class="w-4 h-4 rounded border flex items-center justify-center"
              :class="selectedKeys.has(itemKey(s)) ? 'bg-[#0284c7] border-[#38bdf8]' : 'border-[#475569]'"
            >
              <Check v-if="selectedKeys.has(itemKey(s))" class="w-3 h-3 text-white" />
            </span>
          </button>

          <span class="pr-2 truncate font-medium">{{ s.title }}</span>
          <span class="pr-2 truncate text-[#cbd5e1]">{{ s.artist }}</span>
          <span class="pr-2 truncate text-xs text-[#38bdf8]">{{ s.reason || s.preview_source }}</span>
          <span class="text-xs text-[#94a3b8] tabular-nums">{{ formatDuration(s.duration) }}</span>

          <div class="flex items-center justify-end gap-1">
            <button type="button" title="在线试听" @click.stop="emit('preview', s)" class="p-1.5 rounded hover:bg-[#0284c7]/30 text-[#38bdf8] cursor-pointer">
              <Play class="w-3.5 h-3.5" />
            </button>
            <button type="button" title="下载入库" :disabled="downloading" @click.stop="emit('download', [s])" class="p-1.5 rounded hover:bg-[#0f766e]/40 text-[#34d399] cursor-pointer">
              <Download class="w-3.5 h-3.5" />
            </button>
            <button type="button" title="不喜欢（永久拉黑）" @click.stop="emit('dislike', s)" class="p-1.5 rounded hover:bg-[#7f1d1d]/50 text-[#94a3b8] hover:text-[#fca5a5] cursor-pointer">
              <ThumbsDown class="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
