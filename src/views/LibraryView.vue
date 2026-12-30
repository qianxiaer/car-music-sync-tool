<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import {
  ArrowDownUp,
  Check,
  FolderOpen,
  Heart,
  ListPlus,
  Music2,
  Play,
  RefreshCw,
  Replace,
  Search,
  Sparkles,
  Tag,
  Trash2,
} from "@lucide/vue";
import { formatDuration, localFileUrl } from "../api/tauri";
import type { LibrarySnapshot, SongRecord } from "../api/types";

const props = defineProps<{
  snapshot: LibrarySnapshot;
  libraryDir: string;
  currentPlayingId: number | null;
  skipFavorites: boolean;
  embedRunning: boolean;
  embedProgress: { message: string; pct: number } | null;
}>();

const emit = defineEmits<{
  (e: "refresh"): void;
  (e: "play", song: SongRecord): void;
  (e: "enqueue-next", song: SongRecord): void;
  (e: "toggle-favorite", song: SongRecord): void;
  (e: "delete-songs", ids: number[]): void;
  (e: "reveal-file", song: SongRecord): void;
  (e: "replace-lyric", song: SongRecord): void;
  (e: "toggle-skip-favorites", val: boolean): void;
  (e: "cleanup-orphans"): void;
  (e: "start-embed", force: boolean): void;
  (e: "cancel-embed"): void;
}>();

const searchKeyword = ref("");
const onlyDups = ref(false);
const sortKey = ref<"id" | "title" | "artist" | "album">("id");
const sortAsc = ref(true);
const selectedIds = ref<Set<number>>(new Set());

// 右键菜单
const ctxMenu = ref<{ x: number; y: number; song: SongRecord } | null>(null);
const filterInputRef = ref<HTMLInputElement | null>(null);

defineExpose({
  focusSearch: () => filterInputRef.value?.focus(),
});

const dupSet = computed(() => new Set(props.snapshot.dup_song_ids));
const favCount = computed(() => props.snapshot.songs.filter((s) => s.favorite).length);
const orphanCount = computed(
  () => props.snapshot.orphan_info.orphan_covers.length + props.snapshot.orphan_info.orphan_lyrics.length
);

const filteredSongs = computed(() => {
  const kw = searchKeyword.value.trim().toLowerCase();
  let list = props.snapshot.songs.filter((s) => {
    if (onlyDups.value && !dupSet.value.has(s.id)) return false;
    if (props.skipFavorites && s.favorite && !onlyDups.value) return false;
    if (!kw) return true;
    return (
      s.title.toLowerCase().includes(kw) ||
      s.artist.toLowerCase().includes(kw) ||
      s.album.toLowerCase().includes(kw) ||
      String(s.id).includes(kw)
    );
  });

  if (onlyDups.value) {
    list = [...list].sort((a, b) => {
      const ka = `${a.title.toLowerCase()}|${a.artist.toLowerCase()}`;
      const kb = `${b.title.toLowerCase()}|${b.artist.toLowerCase()}`;
      return ka.localeCompare(kb, "zh-CN") || a.id - b.id;
    });
  } else {
    const dir = sortAsc.value ? 1 : -1;
    list = [...list].sort((a, b) => {
      if (sortKey.value === "id") return (a.id - b.id) * dir;
      const va = a[sortKey.value] || "";
      const vb = b[sortKey.value] || "";
      return va.localeCompare(vb, "zh-CN") * dir;
    });
  }
  return list;
});

function toggleSort(key: "id" | "title" | "artist" | "album") {
  onlyDups.value = false;
  if (sortKey.value === key) {
    sortAsc.value = !sortAsc.value;
  } else {
    sortKey.value = key;
    sortAsc.value = true;
  }
}

function toggleSelect(id: number) {
  const s = new Set(selectedIds.value);
  if (s.has(id)) s.delete(id);
  else s.add(id);
  selectedIds.value = s;
}

function toggleSelectAll() {
  if (selectedIds.value.size === filteredSongs.value.length && filteredSongs.value.length > 0) {
    selectedIds.value = new Set();
  } else {
    selectedIds.value = new Set(filteredSongs.value.map((s) => s.id));
  }
}

function coverSrc(song: SongRecord): string {
  const rel = song.cover || `covers/${song.id}.jpg`;
  const sep = props.libraryDir.includes("\\") ? "\\" : "/";
  const abs = `${props.libraryDir.replace(/[\\/]+$/, "")}${sep}${rel.replace(/\//g, sep)}`;
  return localFileUrl(abs);
}

function openContextMenu(ev: MouseEvent, song: SongRecord) {
  ev.preventDefault();
  ctxMenu.value = {
    x: Math.min(ev.clientX, window.innerWidth - 200),
    y: Math.min(ev.clientY, window.innerHeight - 280),
    song,
  };
}

function closeContextMenu() {
  ctxMenu.value = null;
}

function copyTitle(song: SongRecord) {
  void navigator.clipboard.writeText(`${song.artist} - ${song.title}`);
  closeContextMenu();
}

function deleteSelected() {
  if (selectedIds.value.size === 0) return;
  emit("delete-songs", Array.from(selectedIds.value));
  selectedIds.value = new Set();
}

onMounted(() => window.addEventListener("click", closeContextMenu));
onBeforeUnmount(() => window.removeEventListener("click", closeContextMenu));
</script>

<template>
  <div class="h-full flex flex-col p-5 gap-3.5 overflow-hidden">
    <!-- 顶部统计与维护区 -->
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 class="text-lg font-bold text-[#f8fafc] m-0">我的音乐库</h2>
        <div class="text-xs text-[#94a3b8] mt-0.5">
          共 {{ snapshot.songs.length }} 首 · 收藏 {{ favCount }} 首 · 封面 {{ snapshot.orphan_info.valid_cover_count }} / 歌词 {{ snapshot.orphan_info.valid_lyric_count }}
        </div>
      </div>

      <div class="flex flex-wrap items-center gap-2">
        <button
          type="button"
          @click="onlyDups = !onlyDups"
          class="btn-base text-xs"
          :class="onlyDups ? 'btn-primary' : ''"
        >
          <Sparkles class="w-3.5 h-3.5" />
          {{ onlyDups ? "退出筛重复" : `筛重复 (${snapshot.dup_group_count} 组)` }}
        </button>

        <button
          type="button"
          v-if="orphanCount > 0"
          @click="emit('cleanup-orphans')"
          class="btn-base btn-warning text-xs"
        >
          清理孤立冗余 ({{ orphanCount }})
        </button>

        <button
          type="button"
          v-if="!embedRunning"
          @click="emit('start-embed', false)"
          class="btn-base text-xs"
          title="批量为曲库 MP3 补写车机 ID3v2.3 封面与歌词标签"
        >
          <Tag class="w-3.5 h-3.5 text-[#38bdf8]" />
          补写 ID3 标签
        </button>
        <button
          type="button"
          v-else
          @click="emit('cancel-embed')"
          class="btn-base btn-danger text-xs"
        >
          停止补写 ({{ embedProgress?.pct ?? 0 }}%)
        </button>

        <button type="button" @click="emit('refresh')" class="btn-base text-xs">
          <RefreshCw class="w-3.5 h-3.5" />
          刷新
        </button>
      </div>
    </div>

    <!-- ID3 批量进度 -->
    <div v-if="embedProgress && embedRunning" class="card-box px-3 py-2 flex items-center gap-3 text-xs">
      <span class="text-[#38bdf8] truncate flex-1">{{ embedProgress.message }}</span>
      <span class="font-mono text-[#94a3b8]">{{ embedProgress.pct }}%</span>
    </div>

    <!-- 搜索过滤与操作条 -->
    <div class="flex flex-wrap items-center gap-3">
      <div class="relative flex-1 min-w-[220px]">
        <Search class="w-4 h-4 text-[#64748b] absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
        <input
          ref="filterInputRef"
          v-model="searchKeyword"
          type="text"
          placeholder="搜索歌名、歌手、专辑或 ID (Ctrl+F)..."
          class="input-dark w-full !pl-9"
        />
      </div>

      <label class="flex items-center gap-1.5 text-xs text-[#cbd5e1] cursor-pointer">
        <input
          type="checkbox"
          :checked="skipFavorites"
          @change="emit('toggle-skip-favorites', ($event.target as HTMLInputElement).checked)"
          class="accent-[#0284c7]"
        />
        <span>曲库页隐藏「我喜欢」({{ favCount }})</span>
      </label>

      <button
        v-if="selectedIds.size > 0"
        type="button"
        @click="deleteSelected"
        class="btn-base btn-danger text-xs"
      >
        <Trash2 class="w-3.5 h-3.5" />
        删除所选 ({{ selectedIds.size }})
      </button>
    </div>

    <!-- 曲库列表表格 -->
    <div class="flex-1 min-h-0 rounded-xl bg-[#11141c] border border-[#1e2330] flex flex-col overflow-hidden">
      <!-- 表头 -->
      <div class="grid grid-cols-[36px_54px_46px_1.5fr_1fr_1fr_72px_92px] items-center px-3 py-2 bg-[#151923] border-b border-[#1f2536] text-xs font-semibold text-[#64748b] shrink-0">
        <button type="button" @click="toggleSelectAll" class="flex items-center justify-center cursor-pointer">
          <span
            class="w-4 h-4 rounded border flex items-center justify-center"
            :class="selectedIds.size > 0 && selectedIds.size === filteredSongs.length ? 'bg-[#0284c7] border-[#38bdf8]' : 'border-[#475569]'"
          >
            <Check v-if="selectedIds.size > 0 && selectedIds.size === filteredSongs.length" class="w-3 h-3 text-white" />
          </span>
        </button>
        <button type="button" @click="toggleSort('id')" class="flex items-center gap-1 text-left hover:text-white cursor-pointer">
          ID <ArrowDownUp class="w-3 h-3" />
        </button>
        <span>封面</span>
        <button type="button" @click="toggleSort('title')" class="flex items-center gap-1 text-left hover:text-white cursor-pointer">
          歌曲名 <ArrowDownUp class="w-3 h-3" />
        </button>
        <button type="button" @click="toggleSort('artist')" class="flex items-center gap-1 text-left hover:text-white cursor-pointer">
          歌手 <ArrowDownUp class="w-3 h-3" />
        </button>
        <button type="button" @click="toggleSort('album')" class="flex items-center gap-1 text-left hover:text-white cursor-pointer">
          专辑 <ArrowDownUp class="w-3 h-3" />
        </button>
        <span>时长</span>
        <span class="text-right">操作</span>
      </div>

      <!-- 列表主体 -->
      <div class="flex-1 overflow-y-auto scroller">
        <div
          v-if="!filteredSongs.length"
          class="h-full flex flex-col items-center justify-center text-xs text-[#64748b] py-12"
        >
          <p class="text-sm text-[#94a3b8] font-medium">没有找到匹配的歌曲</p>
          <p class="mt-1">可清空过滤词、关闭「隐藏我喜欢」或去「在线搜歌下载」扩充曲库</p>
        </div>

        <div
          v-for="(s, idx) in filteredSongs"
          :key="s.id"
          @dblclick="emit('play', s)"
          @contextmenu="openContextMenu($event, s)"
          class="deferred-row grid grid-cols-[36px_54px_46px_1.5fr_1fr_1fr_72px_92px] items-center px-3 h-[52px] text-[13px] transition-colors cursor-pointer border-b border-[#181c26]/60"
          :class="[
            currentPlayingId === s.id
              ? 'bg-[#16304a] text-white'
              : idx % 2 === 1
                ? 'bg-[#141822] hover:bg-[#1b2233]'
                : 'hover:bg-[#1b2233]',
          ]"
        >
          <button type="button" @click.stop="toggleSelect(s.id)" class="flex items-center justify-center cursor-pointer">
            <span
              class="w-4 h-4 rounded border flex items-center justify-center"
              :class="selectedIds.has(s.id) ? 'bg-[#0284c7] border-[#38bdf8]' : 'border-[#475569]'"
            >
              <Check v-if="selectedIds.has(s.id)" class="w-3 h-3 text-white" />
            </span>
          </button>

          <span class="text-xs text-[#64748b] font-mono">{{ s.id }}</span>

          <div class="w-9 h-9 rounded-md bg-[#1a2030] overflow-hidden flex items-center justify-center">
            <img :src="coverSrc(s)" loading="lazy" alt="" class="w-full h-full object-cover" @error="($event.target as HTMLImageElement).style.display = 'none'" />
          </div>

          <div class="pr-2 truncate font-medium flex items-center gap-1.5">
            <span class="truncate" :class="currentPlayingId === s.id ? 'text-[#38bdf8] font-bold' : ''">
              {{ s.title }}
            </span>
            <span v-if="dupSet.has(s.id)" class="shrink-0 text-[10px] px-1 rounded bg-[#2b2112] text-[#fbbf24]">重</span>
          </div>

          <span class="pr-2 truncate text-[#cbd5e1]">{{ s.artist }}</span>
          <span class="pr-2 truncate text-[#94a3b8] text-xs">{{ s.album || "-" }}</span>
          <span class="text-xs text-[#94a3b8] tabular-nums">{{ formatDuration(s.duration) }}</span>

          <div class="flex items-center justify-end gap-1">
            <button
              type="button"
              title="播放"
              @click.stop="emit('play', s)"
              class="p-1.5 rounded hover:bg-[#0284c7]/30 text-[#38bdf8] cursor-pointer"
            >
              <Play class="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              :title="s.favorite ? '取消收藏' : '收藏'"
              @click.stop="emit('toggle-favorite', s)"
              class="p-1.5 rounded hover:bg-[#1e2330] cursor-pointer"
            >
              <Heart class="w-3.5 h-3.5" :class="s.favorite ? 'text-[#fb7185] fill-[#fb7185]' : 'text-[#64748b]'" />
            </button>
            <button
              type="button"
              title="删除"
              @click.stop="emit('delete-songs', [s.id])"
              class="p-1.5 rounded hover:bg-[#7f1d1d]/50 text-[#94a3b8] hover:text-[#fca5a5] cursor-pointer"
            >
              <Trash2 class="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      </div>
    </div>

    <!-- 右键菜单 -->
    <div
      v-if="ctxMenu"
      :style="{ left: `${ctxMenu.x}px`, top: `${ctxMenu.y}px` }"
      @click.stop
      class="fixed z-50 w-48 rounded-lg bg-[#181c27] border border-[#2c3345] shadow-2xl py-1.5 text-xs text-[#e2e8f0]"
    >
      <button type="button" @click="emit('play', ctxMenu.song); closeContextMenu()" class="w-full px-3.5 py-2 flex items-center gap-2 hover:bg-[#14324a] hover:text-[#38bdf8] cursor-pointer">
        <Play class="w-3.5 h-3.5" /> 立即播放
      </button>
      <button type="button" @click="emit('enqueue-next', ctxMenu.song); closeContextMenu()" class="w-full px-3.5 py-2 flex items-center gap-2 hover:bg-[#14324a] hover:text-[#38bdf8] cursor-pointer">
        <ListPlus class="w-3.5 h-3.5" /> 下一首插队播放
      </button>
      <button type="button" @click="emit('toggle-favorite', ctxMenu.song); closeContextMenu()" class="w-full px-3.5 py-2 flex items-center gap-2 hover:bg-[#14324a] hover:text-[#38bdf8] cursor-pointer">
        <Heart class="w-3.5 h-3.5" /> {{ ctxMenu.song.favorite ? "取消我喜欢" : "加入我喜欢" }}
      </button>
      <button type="button" @click="emit('replace-lyric', ctxMenu.song); closeContextMenu()" class="w-full px-3.5 py-2 flex items-center gap-2 hover:bg-[#14324a] hover:text-[#38bdf8] cursor-pointer">
        <Replace class="w-3.5 h-3.5" /> 在线替换歌词
      </button>
      <button type="button" @click="emit('reveal-file', ctxMenu.song); closeContextMenu()" class="w-full px-3.5 py-2 flex items-center gap-2 hover:bg-[#14324a] hover:text-[#38bdf8] cursor-pointer">
        <FolderOpen class="w-3.5 h-3.5" /> 打开所在文件夹
      </button>
      <button type="button" @click="copyTitle(ctxMenu.song)" class="w-full px-3.5 py-2 flex items-center gap-2 hover:bg-[#14324a] hover:text-[#38bdf8] cursor-pointer">
        <Music2 class="w-3.5 h-3.5" /> 复制「歌手 - 歌名」
      </button>
      <div class="my-1 h-px bg-[#252b3b]" />
      <button type="button" @click="emit('delete-songs', [ctxMenu.song.id]); closeContextMenu()" class="w-full px-3.5 py-2 flex items-center gap-2 text-[#fca5a5] hover:bg-[#7f1d1d]/60 cursor-pointer">
        <Trash2 class="w-3.5 h-3.5" /> 移入回收站并删除
      </button>
    </div>
  </div>
</template>
