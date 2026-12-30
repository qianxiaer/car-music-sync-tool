<script setup lang="ts">
import { computed, ref } from "vue";
import { Check, Download, Play, Search, Settings2, Square } from "@lucide/vue";
import { formatDuration } from "../api/tauri";
import type { OnlineSongItem, QqCookieCheckResult, SourcesConfig } from "../api/types";

const props = defineProps<{
  sourceCfg: SourcesConfig;
  qqCheckResult: QqCookieCheckResult | null;
  qqVipActive: boolean;
  results: OnlineSongItem[];
  searching: boolean;
  searchError: string;
  downloading: boolean;
  downloadLogs: string[];
  currentOnlineId: string | null;
}>();

const emit = defineEmits<{
  (e: "search", keyword: string, sources: string[]): void;
  (e: "preview", song: OnlineSongItem): void;
  (e: "download", songs: OnlineSongItem[]): void;
  (e: "cancel-download"): void;
  (e: "open-source-cfg"): void;
  (e: "update-enabled-sources", enabled: string[]): void;
}>();

const keyword = ref("");
const selectedKeys = ref<Set<string>>(new Set());
const searchInputRef = ref<HTMLInputElement | null>(null);

defineExpose({
  focusSearch: () => searchInputRef.value?.focus(),
});

const allSourceDefs = [
  { key: "qq", label: "QQ音乐" },
  { key: "kuwo", label: "酷我" },
  { key: "163", label: "网易云" },
  { key: "bili", label: "B站音频" },
];

function itemKey(s: OnlineSongItem): string {
  return `${s.source}:${s.id}`;
}

function toggleSource(key: string) {
  const cur = new Set(props.sourceCfg.enabled || ["qq", "kuwo", "163"]);
  if (cur.has(key)) {
    if (cur.size <= 1) return;
    cur.delete(key);
  } else {
    cur.add(key);
  }
  emit("update-enabled-sources", Array.from(cur));
}

function toggleSelect(s: OnlineSongItem) {
  const k = itemKey(s);
  const next = new Set(selectedKeys.value);
  if (next.has(k)) next.delete(k);
  else next.add(k);
  selectedKeys.value = next;
}

function doSearch() {
  const kw = keyword.value.trim();
  if (!kw || props.searching) return;
  selectedKeys.value = new Set();
  emit("search", kw, props.sourceCfg.enabled);
}

function downloadChecked() {
  const picked = props.results.filter((s) => selectedKeys.value.has(itemKey(s)));
  if (!picked.length) return;
  emit("download", picked);
  selectedKeys.value = new Set();
}

const qqStatusText = computed(() => {
  if (props.qqCheckResult) return props.qqCheckResult.message;
  if (props.qqVipActive) return "QQ 会员凭据已配置";
  return "未配置 QQ 会员 Cookie（点击配置可扫码解锁 320k / 无损）";
});
</script>

<template>
  <div class="h-full flex flex-col p-5 gap-3.5 overflow-hidden">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 class="text-lg font-bold text-[#f8fafc] m-0">在线搜歌下载</h2>
        <div
          class="text-xs mt-0.5"
          :class="qqVipActive || qqCheckResult?.ok ? 'text-[#34d399]' : 'text-[#94a3b8]'"
        >
          {{ qqStatusText }}
        </div>
      </div>

      <button type="button" @click="emit('open-source-cfg')" class="btn-base text-xs">
        <Settings2 class="w-3.5 h-3.5 text-[#38bdf8]" />
        音源与 QQ 会员配置
      </button>
    </div>

    <!-- 搜索框与音源勾选 -->
    <form @submit.prevent="doSearch" class="flex flex-wrap items-center gap-2.5">
      <div class="relative flex-1 min-w-[260px]">
        <Search class="w-4 h-4 text-[#64748b] absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
        <input
          ref="searchInputRef"
          v-model="keyword"
          type="text"
          placeholder="输入歌名或歌手回车搜索（支持多源聚合）..."
          class="input-dark w-full !pl-9"
        />
      </div>

      <div class="flex items-center gap-2 px-2">
        <label
          v-for="src in allSourceDefs"
          :key="src.key"
          class="flex items-center gap-1.5 text-xs text-[#cbd5e1] cursor-pointer"
        >
          <input
            type="checkbox"
            :checked="sourceCfg.enabled.includes(src.key)"
            @change="toggleSource(src.key)"
            class="accent-[#0284c7]"
          />
          <span>{{ src.label }}</span>
        </label>
      </div>

      <button type="submit" :disabled="searching" class="btn-base btn-primary">
        {{ searching ? "搜索中..." : "搜索" }}
      </button>
    </form>

    <div v-if="searchError" class="rounded-lg px-3 py-2 bg-[#2c151a] border border-[#7f1d1d] text-xs text-[#fca5a5]">
      {{ searchError }}
    </div>

    <!-- 结果列表 -->
    <div class="flex-1 min-h-0 rounded-xl bg-[#11141c] border border-[#1e2330] flex flex-col overflow-hidden">
      <div class="grid grid-cols-[36px_1.4fr_1fr_1fr_78px_72px_88px] items-center px-3 py-2 bg-[#151923] border-b border-[#1f2536] text-xs font-semibold text-[#64748b] shrink-0">
        <span>选</span>
        <span>歌曲名</span>
        <span>歌手</span>
        <span>专辑</span>
        <span>来源</span>
        <span>时长</span>
        <span class="text-right">操作</span>
      </div>

      <div class="flex-1 overflow-y-auto scroller">
        <div
          v-if="!results.length && !searching"
          class="h-full flex flex-col items-center justify-center text-xs text-[#64748b]"
        >
          <p class="text-sm text-[#94a3b8]">还没有搜索记录</p>
          <p class="mt-1">输入歌名或歌手回车搜索，支持先在线试听再勾选批量下载</p>
        </div>

        <div
          v-for="(s, idx) in results"
          :key="itemKey(s)"
          @dblclick="emit('preview', s)"
          class="grid grid-cols-[36px_1.4fr_1fr_1fr_78px_72px_88px] items-center px-3 h-12 text-[13px] cursor-pointer border-b border-[#181c26]/60"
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

          <div class="pr-2 truncate flex items-center gap-1.5">
            <span class="truncate font-medium">{{ s.title }}</span>
            <span v-if="s.in_library" class="shrink-0 text-[10px] px-1.5 rounded bg-[#0f766e]/40 text-[#34d399]">已有</span>
            <span v-if="s.is_vip" class="shrink-0 text-[10px] px-1 rounded bg-[#2b2112] text-[#fbbf24]">VIP</span>
          </div>

          <span class="pr-2 truncate text-[#cbd5e1]">{{ s.artist }}</span>
          <span class="pr-2 truncate text-xs text-[#94a3b8]">{{ s.album || "-" }}</span>
          <span class="text-xs text-[#38bdf8]">{{ s.source }} · {{ s.quality_label }}</span>
          <span class="text-xs text-[#94a3b8] tabular-nums">{{ formatDuration(s.duration) }}</span>

          <div class="flex items-center justify-end gap-1">
            <button type="button" title="在线试听" @click.stop="emit('preview', s)" class="p-1.5 rounded hover:bg-[#0284c7]/30 text-[#38bdf8] cursor-pointer">
              <Play class="w-3.5 h-3.5" />
            </button>
            <button type="button" title="下载到曲库" :disabled="downloading" @click.stop="emit('download', [s])" class="p-1.5 rounded hover:bg-[#0f766e]/40 text-[#34d399] cursor-pointer">
              <Download class="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      </div>
    </div>

    <!-- 下载操作与日志 -->
    <div class="card-box p-3 flex flex-col gap-2">
      <div class="flex items-center justify-between gap-2">
        <span class="text-xs text-[#94a3b8]">
          已勾选 {{ selectedKeys.size }} 首（下载时自动防 VIP 试听拦截、匹配封面与歌词并写入 ID3v2.3）
        </span>
        <div class="flex items-center gap-2">
          <button
            v-if="downloading"
            type="button"
            @click="emit('cancel-download')"
            class="btn-base btn-danger text-xs"
          >
            <Square class="w-3.5 h-3.5" />
            取消下载
          </button>
          <button
            type="button"
            :disabled="downloading || selectedKeys.size === 0"
            @click="downloadChecked"
            class="btn-base btn-success text-xs"
          >
            <Download class="w-3.5 h-3.5" />
            {{ downloading ? "下载队列执行中..." : `下载选中歌曲 (${selectedKeys.size})` }}
          </button>
        </div>
      </div>

      <div
        v-if="downloadLogs.length"
        class="scroller h-24 overflow-y-auto rounded-lg bg-[#0e1118] border border-[#1e2330] p-2 font-mono text-[11px] text-[#94a3b8] space-y-0.5"
      >
        <div v-for="(line, i) in downloadLogs" :key="i">{{ line }}</div>
      </div>
    </div>
  </div>
</template>
