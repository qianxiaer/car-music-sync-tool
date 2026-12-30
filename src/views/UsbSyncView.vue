<script setup lang="ts">
import { onMounted, ref } from "vue";
import { open as openDialog } from "@tauri-apps/plugin-dialog";
import { FolderOpen, HardDrive, RefreshCw, Usb } from "@lucide/vue";
import { api } from "../api/tauri";
import type { DriveInfo, UsbDiffInfo } from "../api/types";

const props = defineProps<{
  defaultUseSubfolder: boolean;
  defaultSubfolderName: string;
}>();

const drives = ref<DriveInfo[]>([]);
const selectedTarget = ref("");
const useSubfolder = ref(props.defaultUseSubfolder);
const subfolderName = ref(props.defaultSubfolderName || "CarMusic");
const diffInfo = ref<UsbDiffInfo | null>(null);
const syncing = ref(false);
const progress = ref<{ message: string; pct: number } | null>(null);
const syncResult = ref<{ ok: boolean; msg: string } | null>(null);

async function refreshDrives() {
  drives.value = await api.listUsbDrives();
  if (!selectedTarget.value && drives.value.length > 0) {
    selectedTarget.value = drives.value[0].mount;
  }
  if (selectedTarget.value) {
    await analyzeDiff();
  }
}

async function pickCustomDir() {
  const dir = await openDialog({ directory: true, title: "选择车载 U 盘或目标导出文件夹" });
  if (typeof dir === "string") {
    selectedTarget.value = dir;
    await analyzeDiff();
  }
}

async function analyzeDiff() {
  if (!selectedTarget.value) return;
  diffInfo.value = await api.scanUsbDiff(
    selectedTarget.value,
    useSubfolder.value,
    subfolderName.value
  );
}

async function startSync() {
  if (!selectedTarget.value || !diffInfo.value || syncing.value) return;
  syncing.value = true;
  syncResult.value = null;
  progress.value = { message: "准备开始增量同步...", pct: 0 };
  try {
    const [ok, msg] = await api.startUsbSync(selectedTarget.value, diffInfo.value);
    syncResult.value = { ok, msg };
    await analyzeDiff();
  } catch (e) {
    syncResult.value = { ok: false, msg: String(e) };
  } finally {
    syncing.value = false;
  }
}

onMounted(async () => {
  await api.onEvent<{ message: string; pct: number }>("usb://progress", (p) => {
    progress.value = p;
  });
  await refreshDrives();
});
</script>

<template>
  <div class="h-full flex flex-col p-5 gap-4 overflow-y-auto scroller">
    <div>
      <h2 class="text-lg font-bold text-[#f8fafc] m-0 flex items-center gap-2">
        <Usb class="w-5 h-5 text-[#38bdf8]" />
        车载 U 盘增量制作
      </h2>
      <div class="text-xs text-[#94a3b8] mt-0.5">
        仅比对并拷贝新增或变更的有效 MP3、封面、歌词与播放清单，自动跳过未被引用的冗余文件。
      </div>
    </div>

    <div class="card-box p-4 space-y-3">
      <div class="flex flex-wrap items-center gap-2">
        <select
          v-model="selectedTarget"
          @change="analyzeDiff"
          class="input-dark flex-1 min-w-[260px]"
        >
          <option v-if="!drives.length" value="">未检测到可移动磁盘（可点击右侧手动选目录）</option>
          <option v-for="d in drives" :key="d.mount" :value="d.mount">{{ d.label }}</option>
        </select>

        <button type="button" @click="refreshDrives" class="btn-base text-xs">
          <RefreshCw class="w-3.5 h-3.5" />
          刷新盘符
        </button>
        <button type="button" @click="pickCustomDir" class="btn-base text-xs">
          <FolderOpen class="w-3.5 h-3.5" />
          自选目录
        </button>
      </div>

      <div class="flex flex-wrap items-center gap-3">
        <label class="flex items-center gap-2 text-xs text-[#cbd5e1] cursor-pointer">
          <input v-model="useSubfolder" @change="analyzeDiff" type="checkbox" class="accent-[#0284c7]" />
          <span>写入 U 盘子目录（推荐，兼顾新老车机）</span>
        </label>
        <input
          v-model="subfolderName"
          :disabled="!useSubfolder"
          @blur="analyzeDiff"
          type="text"
          class="input-dark w-40 !py-1 text-xs"
        />
        <button type="button" @click="analyzeDiff" class="btn-base text-xs">重新比对差异</button>
      </div>
    </div>

    <!-- 差异摘要卡片 -->
    <div v-if="diffInfo" class="card-box p-4 space-y-3">
      <div class="flex items-center justify-between gap-2">
        <div class="flex items-center gap-2 text-sm font-semibold text-[#f8fafc]">
          <HardDrive class="w-4 h-4 text-[#38bdf8]" />
          目标写入路径：{{ diffInfo.actual_target }}
        </div>
        <span
          class="text-xs px-2 py-0.5 rounded"
          :class="diffInfo.space_enough ? 'bg-[#0f766e]/30 text-[#34d399]' : 'bg-[#2c151a] text-[#fca5a5]'"
        >
          {{ diffInfo.space_enough ? "磁盘空间充足" : "磁盘空间不足" }}
        </span>
      </div>

      <div class="text-xs text-[#cbd5e1]">
        需增量同步：新增/更新音频 <strong>{{ diffInfo.mp3_to_copy.length }}</strong> 首 ｜ 封面
        <strong>{{ diffInfo.covers_to_copy.length }}</strong> 张 ｜ 歌词
        <strong>{{ diffInfo.lyrics_to_copy.length }}</strong> 份 ｜ 合计约
        <strong>{{ (diffInfo.total_bytes / (1024 * 1024)).toFixed(1) }} MB</strong>
      </div>

      <div class="flex items-center justify-end gap-2">
        <button
          v-if="syncing"
          type="button"
          @click="api.cancelUsbSync()"
          class="btn-base btn-danger text-xs"
        >
          取消同步
        </button>
        <button
          type="button"
          :disabled="syncing || !diffInfo.space_enough"
          @click="startSync"
          class="btn-base btn-primary"
        >
          {{ syncing ? "正在同步 U 盘..." : "一键增量同步到 U 盘" }}
        </button>
      </div>

      <div v-if="progress" class="space-y-1">
        <div class="h-2 rounded-full bg-[#1e2330] overflow-hidden">
          <div class="h-full bg-[#38bdf8] transition-all" :style="{ width: `${progress.pct}%` }" />
        </div>
        <div class="text-xs text-[#94a3b8]">{{ progress.message }} ({{ progress.pct }}%)</div>
      </div>

      <div
        v-if="syncResult"
        class="rounded-lg px-3 py-2 text-xs"
        :class="syncResult.ok ? 'bg-[#0f766e]/25 text-[#34d399]' : 'bg-[#2c151a] text-[#fca5a5]'"
      >
        {{ syncResult.msg }}
      </div>
    </div>
  </div>
</template>
