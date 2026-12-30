<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { Copy, Minus, Music2, Square, X } from "@lucide/vue";

defineProps<{
  title: string;
}>();

const win = getCurrentWindow();
const isMaximized = ref(false);
let unlistenResize: (() => void) | null = null;

async function syncMaxState() {
  try {
    isMaximized.value = await win.isMaximized();
  } catch {
    // ignore
  }
}

onMounted(async () => {
  await syncMaxState();
  unlistenResize = await win.onResized(() => {
    void syncMaxState();
  });
});

onBeforeUnmount(() => {
  if (unlistenResize) unlistenResize();
});
</script>

<template>
  <header
    data-tauri-drag-region
    @dblclick="win.toggleMaximize()"
    class="h-8 shrink-0 flex items-center justify-between pl-3 bg-[#0e1017] border-b border-[#191d28]"
  >
    <div data-tauri-drag-region class="flex items-center gap-2 pointer-events-none">
      <span class="w-4 h-4 rounded bg-[#0284c7] flex items-center justify-center">
        <Music2 class="w-2.5 h-2.5 text-white" />
      </span>
      <span class="text-xs font-medium text-[#64748b]">{{ title }}</span>
    </div>

    <div class="flex items-center h-full">
      <button
        type="button"
        title="最小化"
        @click="win.minimize()"
        class="w-11 h-8 flex items-center justify-center text-[#94a3b8] hover:bg-[#1f2433] hover:text-white transition-colors"
      >
        <Minus class="w-3.5 h-3.5" />
      </button>
      <button
        type="button"
        :title="isMaximized ? '向下还原' : '最大化'"
        @click="win.toggleMaximize()"
        class="w-11 h-8 flex items-center justify-center text-[#94a3b8] hover:bg-[#1f2433] hover:text-white transition-colors"
      >
        <Copy v-if="isMaximized" class="w-3 h-3" />
        <Square v-else class="w-3 h-3" />
      </button>
      <button
        type="button"
        title="隐藏到后台继续播放（托盘右键可彻底退出）"
        @click="win.close()"
        class="w-[46px] h-8 flex items-center justify-center text-[#94a3b8] hover:bg-[#dc2626] hover:text-white transition-colors"
      >
        <X class="w-3.5 h-3.5" />
      </button>
    </div>
  </header>
</template>
