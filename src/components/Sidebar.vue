<script setup lang="ts">
import { computed } from "vue";
import {
  Cloud,
  FolderOpen,
  Heart,
  Minimize2,
  Music,
  RefreshCw,
  Search,
  Sparkles,
  Usb,
} from "@lucide/vue";
import type { CloudStatusEvent, UpdateCheckResponse } from "../api/types";

export type PageId = "library" | "favorites" | "daily" | "search" | "server" | "usb";

const props = defineProps<{
  activePage: PageId;
  version: string;
  libraryCount: number;
  libraryGb: number;
  favoritesCount: number;
  libraryDir: string;
  cloudStatus: CloudStatusEvent;
  updateInfo: UpdateCheckResponse | null;
}>();

const emit = defineEmits<{
  (e: "navigate", page: PageId): void;
  (e: "choose-library"): void;
  (e: "minimize-tray"): void;
  (e: "open-update"): void;
}>();

const navItems: { id: PageId; label: string; icon: unknown }[] = [
  { id: "library", label: "我的音乐库", icon: Music },
  { id: "favorites", label: "我喜欢", icon: Heart },
  { id: "daily", label: "每日推荐", icon: Sparkles },
  { id: "search", label: "在线搜歌下载", icon: Search },
  { id: "server", label: "云端服务器", icon: Cloud },
  { id: "usb", label: "车载 U 盘", icon: Usb },
];

const shortLibPath = computed(() => {
  const parts = props.libraryDir.replace(/\\/g, "/").split("/").filter(Boolean);
  if (parts.length <= 2) return props.libraryDir;
  return `.../${parts.slice(-2).join("/")}`;
});

const hasUpdate = computed(() => Boolean(props.updateInfo?.has_update));
</script>

<template>
  <aside class="w-[214px] shrink-0 bg-[#12151e] border-r border-[#1e2330] flex flex-col p-3.5 gap-1.5">
    <!-- Brand -->
    <div class="flex items-center gap-2.5 px-1 py-1 mb-3">
      <div class="w-9 h-9 rounded-xl bg-gradient-to-br from-[#0284c7] to-[#0f172a] border border-[#38bdf8]/40 flex items-center justify-center shrink-0">
        <Music class="w-5 h-5 text-[#38bdf8]" />
      </div>
      <div class="min-w-0">
        <div class="text-sm font-bold text-[#f8fafc] truncate">车载音乐管家</div>
        <div class="text-[11px] text-[#64748b] truncate">Desktop Player {{ version }}</div>
      </div>
    </div>

    <div class="text-[11px] font-bold text-[#475569] tracking-wider pl-2.5 mb-1">音乐空间</div>

    <nav class="flex flex-col gap-1">
      <button
        v-for="item in navItems"
        :key="item.id"
        type="button"
        @click="emit('navigate', item.id)"
        class="flex items-center justify-between px-3.5 py-2.5 rounded-lg text-[13px] font-semibold transition-colors text-left cursor-pointer border-l-[3px]"
        :class="
          activePage === item.id
            ? 'bg-gradient-to-r from-[#14324a] to-[#1a2438] text-[#38bdf8] border-[#38bdf8]'
            : 'border-transparent text-[#94a3b8] hover:bg-[#1a1f2c] hover:text-[#f1f5f9]'
        "
      >
        <span class="flex items-center gap-2.5 truncate">
          <component
            :is="item.icon"
            class="w-[17px] h-[17px] shrink-0"
            :class="activePage === item.id ? 'text-[#38bdf8]' : 'text-[#94a3b8]'"
          />
          <span class="truncate">{{ item.label }}</span>
        </span>
        <span
          v-if="item.id === 'favorites' && favoritesCount > 0"
          class="text-[11px] px-1.5 py-0.5 rounded-full bg-[#1e293b] text-[#94a3b8]"
        >
          {{ favoritesCount }}
        </span>
      </button>
    </nav>

    <div class="flex-1" />

    <!-- 底部状态卡片 -->
    <div class="card-box p-3 flex flex-col gap-2">
      <div class="text-xs font-semibold text-[#e2e8f0]">
        {{ libraryCount }} 首 · {{ libraryGb.toFixed(2) }} GB
      </div>

      <button
        type="button"
        @click="emit('navigate', 'server')"
        class="flex items-center gap-1.5 text-left text-xs text-[#94a3b8] hover:text-white transition-colors cursor-pointer py-0.5"
      >
        <span class="text-[10px]" :style="{ color: cloudStatus.color }">●</span>
        <span class="truncate">{{ cloudStatus.text }}</span>
      </button>

      <div class="h-px bg-[#222736]" />

      <button
        type="button"
        :title="libraryDir"
        @click="emit('choose-library')"
        class="flex items-center gap-2 text-xs text-[#94a3b8] hover:text-white hover:bg-[#1e2330] rounded px-1.5 py-1 transition-colors cursor-pointer"
      >
        <FolderOpen class="w-3.5 h-3.5 shrink-0" />
        <span class="truncate">切换曲库目录</span>
      </button>

      <div :title="libraryDir" class="text-[11px] text-[#64748b] px-1.5 truncate">
        {{ shortLibPath }}
      </div>

      <button
        type="button"
        title="隐藏到右下角系统托盘，右键托盘可随时切歌或删歌"
        @click="emit('minimize-tray')"
        class="flex items-center gap-2 text-xs text-[#94a3b8] hover:text-white hover:bg-[#1e2330] rounded px-1.5 py-1 transition-colors cursor-pointer"
      >
        <Minimize2 class="w-3.5 h-3.5 shrink-0" />
        <span class="truncate">最小化后台听歌</span>
      </button>

      <button
        type="button"
        title="检查 GitHub Releases 新版本并支持一键下载重启升级"
        @click="emit('open-update')"
        class="flex items-center gap-2 text-xs rounded px-1.5 py-1 transition-colors cursor-pointer"
        :class="
          hasUpdate
            ? 'text-[#38bdf8] font-bold bg-[#14324a]/50 hover:bg-[#14324a]'
            : 'text-[#94a3b8] hover:text-white hover:bg-[#1e2330]'
        "
      >
        <RefreshCw class="w-3.5 h-3.5 shrink-0" :class="hasUpdate ? 'text-[#38bdf8]' : ''" />
        <span class="truncate">
          {{ hasUpdate ? `发现新版 ${updateInfo?.info.tag_name}` : `检查更新 (${version})` }}
        </span>
      </button>
    </div>
  </aside>
</template>
