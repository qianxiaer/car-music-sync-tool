<script setup lang="ts">
import { ref, watch } from "vue";
import { Search, X } from "@lucide/vue";
import { api, formatDuration } from "../api/tauri";
import type { LyricCandidate } from "../api/types";

const props = defineProps<{
  open: boolean;
  defaultKeyword: string;
  targetDuration: number;
  songTitle: string;
}>();

const emit = defineEmits<{
  (e: "close"): void;
  (e: "apply", lrcText: string): void;
}>();

const dialogRef = ref<HTMLDialogElement | null>(null);
const keyword = ref("");
const searching = ref(false);
const loadingLrc = ref(false);
const candidates = ref<LyricCandidate[]>([]);
const selectedKey = ref("");
const previewLrc = ref("");
const statusMsg = ref("输入歌名/歌手搜索候选歌词，选中后右侧实时预览。");

watch(
  () => props.open,
  (val) => {
    const dlg = dialogRef.value;
    if (!dlg) return;
    if (val) {
      keyword.value = props.defaultKeyword;
      candidates.value = [];
      selectedKey.value = "";
      previewLrc.value = "";
      if (!dlg.open) dlg.showModal();
      if (keyword.value.trim()) {
        void doSearch();
      }
    } else if (dlg.open) {
      dlg.close();
    }
  }
);

async function doSearch() {
  const kw = keyword.value.trim();
  if (!kw || searching.value) return;
  searching.value = true;
  statusMsg.value = "正在从 QQ 音乐与网易云搜索歌词候选...";
  try {
    candidates.value = await api.searchLyricCandidates(kw, props.targetDuration || 0);
    statusMsg.value = candidates.value.length
      ? `找到 ${candidates.value.length} 条候选版本，单击左侧列表即可预览`
      : "未找到匹配歌词，可精简关键词重试";
  } catch (e) {
    statusMsg.value = `搜索歌词失败：${String(e)}`;
  } finally {
    searching.value = false;
  }
}

async function selectCandidate(cand: LyricCandidate) {
  selectedKey.value = `${cand.source}:${cand.id}`;
  loadingLrc.value = true;
  previewLrc.value = "正在拉取歌词...";
  try {
    const txt = await api.fetchLrcByCandidate(cand.source, cand.id);
    previewLrc.value = txt;
    statusMsg.value = txt ? `已加载 [${cand.source_label}]《${cand.title}》歌词` : "该候选版本暂无可用歌词，请换下一条";
  } catch (e) {
    previewLrc.value = "";
    statusMsg.value = `拉取失败：${String(e)}`;
  } finally {
    loadingLrc.value = false;
  }
}

function applyLyric() {
  if (!previewLrc.value.trim()) return;
  emit("apply", previewLrc.value);
}
</script>

<template>
  <dialog ref="dialogRef" aria-labelledby="lrc-dlg-title" @close="emit('close')" class="w-[780px]">
    <div class="p-5 flex flex-col gap-3">
      <div class="flex items-center justify-between">
        <h1 id="lrc-dlg-title" class="text-[15px] font-bold text-[#f8fafc] m-0">
          替换歌词 · {{ songTitle }}
        </h1>
        <button type="button" @click="emit('close')" class="btn-base btn-ghost !p-1">
          <X class="w-4 h-4" />
        </button>
      </div>

      <form @submit.prevent="doSearch" class="flex gap-2">
        <input
          v-model="keyword"
          type="text"
          placeholder="输入歌名、歌手或版本关键词回车搜索..."
          class="input-dark flex-1"
        />
        <button type="submit" :disabled="searching" class="btn-base btn-primary">
          <Search class="w-4 h-4" />
          {{ searching ? "搜索中..." : "搜索歌词" }}
        </button>
      </form>

      <div class="text-xs text-[#94a3b8]">{{ statusMsg }}</div>

      <div class="grid grid-cols-2 gap-3 h-[340px]">
        <div class="scroller overflow-y-auto rounded-lg bg-[#11141c] border border-[#1e2330] p-1.5 space-y-1">
          <div
            v-for="c in candidates"
            :key="`${c.source}:${c.id}`"
            @click="selectCandidate(c)"
            class="px-3 py-2 rounded-md cursor-pointer transition-colors"
            :class="
              selectedKey === `${c.source}:${c.id}`
                ? 'bg-[#16304a] text-white'
                : 'hover:bg-[#1b2233] text-[#cbd5e1]'
            "
          >
            <div class="flex items-center justify-between gap-2 text-xs font-semibold">
              <span class="truncate">{{ c.title }} - {{ c.artist }}</span>
              <span class="shrink-0 text-[11px] text-[#38bdf8]">{{ c.source_label }}</span>
            </div>
            <div class="flex items-center justify-between text-[11px] text-[#64748b] mt-0.5">
              <span class="truncate">{{ c.album || "未知专辑" }}</span>
              <span class="shrink-0">
                {{ formatDuration(c.duration) }}
                <template v-if="c.duration_diff !== null">
                  ({{ c.duration_diff >= 0 ? `+${c.duration_diff}` : c.duration_diff }}s)
                </template>
              </span>
            </div>
          </div>
          <div v-if="!candidates.length && !searching" class="h-full flex items-center justify-center text-xs text-[#64748b]">
            暂无候选歌词
          </div>
        </div>

        <textarea
          v-model="previewLrc"
          readonly
          placeholder="右侧将预览选中的 LRC 歌词原文..."
          class="input-dark scroller h-full w-full resize-none font-mono text-xs"
        />
      </div>

      <div class="flex justify-end gap-2 pt-1">
        <button type="button" @click="emit('close')" class="btn-base">取消</button>
        <button
          type="button"
          :disabled="loadingLrc || !previewLrc.trim()"
          @click="applyLyric"
          class="btn-base btn-primary"
        >
          应用并保存歌词
        </button>
      </div>
    </div>
  </dialog>
</template>
