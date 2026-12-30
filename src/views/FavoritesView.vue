<script setup lang="ts">
import { computed, ref } from "vue";
import { Heart, Play, Search, Trash2 } from "@lucide/vue";
import { formatDuration, localFileUrl } from "../api/tauri";
import type { LibrarySnapshot, SongRecord } from "../api/types";

const props = defineProps<{
  snapshot: LibrarySnapshot;
  libraryDir: string;
  currentPlayingId: number | null;
}>();

const emit = defineEmits<{
  (e: "play", song: SongRecord): void;
  (e: "unfavorite", song: SongRecord): void;
  (e: "delete-songs", ids: number[]): void;
  (e: "cleanup-unfavorited"): void;
}>();

const keyword = ref("");
const favSongs = computed(() => {
  const kw = keyword.value.trim().toLowerCase();
  return props.snapshot.songs
    .filter((s) => s.favorite)
    .filter((s) => !kw || s.title.toLowerCase().includes(kw) || s.artist.toLowerCase().includes(kw));
});

const unfavCount = computed(() => props.snapshot.songs.filter((s) => !s.favorite).length);

function coverSrc(song: SongRecord): string {
  const rel = song.cover || `covers/${song.id}.jpg`;
  const sep = props.libraryDir.includes("\\") ? "\\" : "/";
  const abs = `${props.libraryDir.replace(/[\\/]+$/, "")}${sep}${rel.replace(/\//g, sep)}`;
  return localFileUrl(abs);
}
</script>

<template>
  <div class="h-full flex flex-col p-5 gap-3.5 overflow-hidden">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 class="text-lg font-bold text-[#f8fafc] m-0 flex items-center gap-2">
          <Heart class="w-5 h-5 text-[#fb7185] fill-[#fb7185]" />
          我喜欢
        </h2>
        <div class="text-xs text-[#94a3b8] mt-0.5">
          共收藏 {{ favSongs.length }} 首精选常听曲目
        </div>
      </div>

      <button
        type="button"
        v-if="unfavCount > 0 && favSongs.length > 0"
        @click="emit('cleanup-unfavorited')"
        class="btn-base btn-danger text-xs"
      >
        <Trash2 class="w-3.5 h-3.5" />
        一键清理未收藏曲目 ({{ unfavCount }})
      </button>
    </div>

    <div class="relative">
      <Search class="w-4 h-4 text-[#64748b] absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
      <input
        v-model="keyword"
        type="text"
        placeholder="筛选「我喜欢」中的歌名或歌手..."
        class="input-dark w-full !pl-9"
      />
    </div>

    <div class="flex-1 min-h-0 rounded-xl bg-[#11141c] border border-[#1e2330] flex flex-col overflow-hidden">
      <div class="grid grid-cols-[54px_46px_1.5fr_1fr_1fr_72px_92px] items-center px-3 py-2 bg-[#151923] border-b border-[#1f2536] text-xs font-semibold text-[#64748b] shrink-0">
        <span>ID</span>
        <span>封面</span>
        <span>歌曲名</span>
        <span>歌手</span>
        <span>专辑</span>
        <span>时长</span>
        <span class="text-right">操作</span>
      </div>

      <div class="flex-1 overflow-y-auto scroller">
        <div v-if="!favSongs.length" class="h-full flex flex-col items-center justify-center text-xs text-[#64748b] py-12">
          <p class="text-sm text-[#94a3b8]">暂无收藏歌曲</p>
          <p class="mt-1">听歌时点击底部红心按钮或按 Ctrl+L 即可加入「我喜欢」</p>
        </div>

        <div
          v-for="(s, idx) in favSongs"
          :key="s.id"
          @dblclick="emit('play', s)"
          class="deferred-row grid grid-cols-[54px_46px_1.5fr_1fr_1fr_72px_92px] items-center px-3 h-[52px] text-[13px] cursor-pointer border-b border-[#181c26]/60"
          :class="currentPlayingId === s.id ? 'bg-[#16304a] text-white' : idx % 2 === 1 ? 'bg-[#141822] hover:bg-[#1b2233]' : 'hover:bg-[#1b2233]'"
        >
          <span class="text-xs text-[#64748b] font-mono">{{ s.id }}</span>
          <div class="w-9 h-9 rounded-md bg-[#1a2030] overflow-hidden">
            <img :src="coverSrc(s)" loading="lazy" alt="" class="w-full h-full object-cover" @error="($event.target as HTMLImageElement).style.display = 'none'" />
          </div>
          <span class="pr-2 truncate font-medium" :class="currentPlayingId === s.id ? 'text-[#38bdf8] font-bold' : ''">{{ s.title }}</span>
          <span class="pr-2 truncate text-[#cbd5e1]">{{ s.artist }}</span>
          <span class="pr-2 truncate text-[#94a3b8] text-xs">{{ s.album || "-" }}</span>
          <span class="text-xs text-[#94a3b8] tabular-nums">{{ formatDuration(s.duration) }}</span>
          <div class="flex items-center justify-end gap-1">
            <button type="button" title="播放" @click.stop="emit('play', s)" class="p-1.5 rounded hover:bg-[#0284c7]/30 text-[#38bdf8] cursor-pointer">
              <Play class="w-3.5 h-3.5" />
            </button>
            <button type="button" title="移出我喜欢" @click.stop="emit('unfavorite', s)" class="p-1.5 rounded hover:bg-[#1e2330] cursor-pointer">
              <Heart class="w-3.5 h-3.5 text-[#fb7185] fill-[#fb7185]" />
            </button>
            <button type="button" title="删除" @click.stop="emit('delete-songs', [s.id])" class="p-1.5 rounded hover:bg-[#7f1d1d]/50 text-[#94a3b8] hover:text-[#fca5a5] cursor-pointer">
              <Trash2 class="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
