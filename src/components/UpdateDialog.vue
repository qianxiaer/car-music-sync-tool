<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { RefreshCw, X } from "@lucide/vue";
import { api } from "../api/tauri";
import type { UpdateCheckResponse, UpdateProgressEvent } from "../api/types";

const props = defineProps<{
  open: boolean;
  initialInfo: UpdateCheckResponse | null;
  currentVersion: string;
  installMode: string;
  autoCheckUpdate: boolean;
}>();

const emit = defineEmits<{
  (e: "close"): void;
  (e: "update-found", info: UpdateCheckResponse): void;
  (e: "toggle-auto-check", enabled: boolean): void;
}>();

const dialogRef = ref<HTMLDialogElement | null>(null);
const checking = ref(false);
const downloading = ref(false);
const cancelGuard = ref(false);
const checkError = ref("");
const info = ref<UpdateCheckResponse | null>(props.initialInfo);
const progressPct = ref(0);
const progressText = ref("");
const showProgress = ref(false);

const cachedPath = ref("");
const cachedMode = ref("");
const cachedVersion = ref("");
const confirmTasksPrompt = ref<string[] | null>(null);

let unlistenProgress: (() => void) | null = null;

watch(
  () => props.open,
  async (val) => {
    const dlg = dialogRef.value;
    if (!dlg) return;
    if (val) {
      confirmTasksPrompt.value = null;
      if (props.initialInfo) {
        info.value = props.initialInfo;
        checkError.value = "";
      }
      if (!dlg.open) dlg.showModal();
      if (!info.value) {
        void startCheck();
      }
    } else if (dlg.open) {
      dlg.close();
    }
  }
);

watch(
  () => props.initialInfo,
  (val) => {
    if (val && !info.value) info.value = val;
  }
);

onMounted(async () => {
  unlistenProgress = await api.onEvent<UpdateProgressEvent>("update://progress", (ev) => {
    if (ev.total > 0) {
      const pct = Math.max(0, Math.min(100, Math.floor((ev.downloaded * 100) / ev.total)));
      progressPct.value = pct;
      const dlMb = (ev.downloaded / (1024 * 1024)).toFixed(1);
      const totMb = (ev.total / (1024 * 1024)).toFixed(1);
      const spd =
        ev.speed_bps >= 1024 * 1024
          ? `${(ev.speed_bps / (1024 * 1024)).toFixed(2)} MB/s`
          : `${Math.round(ev.speed_bps / 1024)} KB/s`;
      progressText.value = `${ev.status} ${dlMb} / ${totMb} MB (${pct}%) · ${spd}`;
    } else {
      progressText.value = ev.status || "正在下载更新包...";
    }
  });
});

onBeforeUnmount(() => {
  if (unlistenProgress) unlistenProgress();
});

const modeLabel = computed(() => {
  if (props.installMode === "installer") return "标准安装版（支持静默覆盖升级并重启）";
  return "绿色便携版（支持原地无缝更新重启）";
});

const metaSummary = computed(() => {
  if (!info.value) return "";
  const r = info.value.info;
  const pub = r.published_at ? r.published_at.slice(0, 10) : "未知日期";
  const a = info.value.recommended_asset;
  const sizeTxt = a && a.size > 0 ? `${(a.size / (1024 * 1024)).toFixed(1)} MB` : "未知大小";
  const pkgTxt = a ? `${a.name}（${sizeTxt}）` : "未找到匹配安装包";
  return `最新版本：${r.tag_name}  |  发布日期：${pub}  |  更新包：${pkgTxt}  |  来源：${r.source}`;
});

const hasCachedReady = computed(
  () => Boolean(cachedPath.value && info.value && cachedVersion.value === info.value.info.tag_name)
);

const primaryLabel = computed(() => {
  if (downloading.value) return "取消下载";
  if (!info.value) return "一键更新并重启";
  if (!info.value.has_update) return "已是最新版本";
  if (!info.value.recommended_asset) return "暂无可用更新包";
  if (hasCachedReady.value) return "重试重启（免重下）";
  return "一键更新并重启";
});

const primaryDisabled = computed(() => {
  if (checking.value) return true;
  if (downloading.value) return false;
  if (!info.value || !info.value.has_update || !info.value.recommended_asset) return true;
  return false;
});

async function startCheck() {
  if (checking.value || downloading.value) return;
  checking.value = true;
  checkError.value = "";
  showProgress.value = false;
  confirmTasksPrompt.value = null;
  try {
    const res = await api.checkForUpdates();
    info.value = res;
    emit("update-found", res);
  } catch (e) {
    checkError.value = String(e);
  } finally {
    checking.value = false;
  }
}

async function onPrimaryClick() {
  if (downloading.value) {
    cancelGuard.value = true;
    await api.cancelUpdateDownload();
    progressText.value = "正在取消下载，已清理临时文件...";
    return;
  }
  if (!info.value || !info.value.has_update || !info.value.recommended_asset) return;

  if (hasCachedReady.value) {
    await attemptApplyAndRestart(cachedPath.value, cachedMode.value);
    return;
  }

  cancelGuard.value = false;
  downloading.value = true;
  showProgress.value = true;
  progressPct.value = 0;
  progressText.value = "正在连接下载服务器...";
  checkError.value = "";

  try {
    const path = await api.startUpdateDownload(
      info.value.recommended_asset,
      info.value.info.tag_name
    );
    downloading.value = false;
    if (cancelGuard.value) {
      cancelGuard.value = false;
      progressPct.value = 0;
      progressText.value = "已取消更新，未对当前程序做任何修改。";
      return;
    }
    cachedPath.value = path;
    cachedMode.value = info.value.effective_mode;
    cachedVersion.value = info.value.info.tag_name;
    progressPct.value = 100;
    progressText.value = "完整性校验通过，准备切换新版本...";
    await attemptApplyAndRestart(path, info.value.effective_mode);
  } catch (e) {
    downloading.value = false;
    const msg = String(e);
    if (cancelGuard.value || msg.includes("CANCELLED")) {
      cancelGuard.value = false;
      progressPct.value = 0;
      progressText.value = "已取消更新，未对当前程序做任何修改。";
      return;
    }
    checkError.value = msg;
    progressText.value = `下载或校验失败：${msg}`;
  }
}

async function attemptApplyAndRestart(packagePath: string, effectiveMode: string) {
  if (cancelGuard.value) return;
  const tasks = await api.hasRunningBackgroundTasks();
  if (tasks.length > 0 && !confirmTasksPrompt.value) {
    confirmTasksPrompt.value = tasks;
    progressText.value = `检测到后台任务正在运行（${tasks.join("、")}），请确认是否立即重启。`;
    return;
  }
  confirmTasksPrompt.value = null;
  await doFinalRestart(packagePath, effectiveMode);
}

async function doFinalRestart(packagePath: string, effectiveMode: string) {
  progressText.value = "正在切换新版本并拉起新进程...";
  try {
    await api.applyUpdateAndRestart(packagePath, effectiveMode);
  } catch (e) {
    checkError.value = String(e);
    progressText.value = `启动新版本失败（已保护当前版本未损坏）：${String(e)}`;
  }
}

function onDialogClose() {
  if (downloading.value) {
    cancelGuard.value = true;
    void api.cancelUpdateDownload();
  }
  emit("close");
}
</script>

<template>
  <dialog
    ref="dialogRef"
    aria-labelledby="update-dialog-title"
    @close="onDialogClose"
    class="w-[560px]"
  >
    <div class="p-5 flex flex-col gap-3.5">
      <div class="flex items-start justify-between gap-3">
        <div class="flex items-center gap-2.5">
          <div class="w-8 h-8 rounded-lg bg-[#14324a] border border-[#38bdf8]/40 flex items-center justify-center">
            <RefreshCw class="w-4 h-4 text-[#38bdf8]" :class="checking ? 'animate-spin' : ''" />
          </div>
          <div>
            <h1 id="update-dialog-title" class="text-[15px] font-bold text-[#f8fafc] m-0">
              车载音乐管家 · 版本更新
            </h1>
            <div class="text-xs text-[#94a3b8] mt-0.5">
              当前版本：{{ currentVersion }} ｜ 运行形态：{{ modeLabel }}
            </div>
          </div>
        </div>
        <button type="button" @click="onDialogClose" class="btn-base btn-ghost !p-1">
          <X class="w-4 h-4" />
        </button>
      </div>

      <!-- 状态卡片 -->
      <div class="card-box p-3.5 space-y-1.5">
        <div v-if="checking" class="text-[13px] font-semibold text-[#38bdf8]">
          正在连接 GitHub Releases 检查最新版本...
        </div>
        <div v-else-if="checkError" class="text-[13px] font-semibold text-[#f87171]">
          操作失败：{{ checkError }}
        </div>
        <div
          v-else-if="info && info.has_update"
          class="text-[13px] font-semibold text-[#38bdf8]"
        >
          发现新版本 {{ info.info.tag_name }}，可一键下载校验并重启升级。
        </div>
        <div v-else-if="info" class="text-[13px] font-semibold text-[#34d399]">
          当前已是最新版本（{{ currentVersion }}），无需更新。
        </div>

        <div v-if="metaSummary" class="text-xs text-[#94a3b8]">{{ metaSummary }}</div>
      </div>

      <!-- 更新日志 -->
      <div>
        <div class="text-xs font-semibold text-[#94a3b8] mb-1.5">更新说明</div>
        <pre
          class="scroller m-0 h-40 overflow-y-auto rounded-lg bg-[#151923] border border-[#262d3d] p-3 text-xs text-[#e2e8f0] whitespace-pre-wrap font-sans leading-relaxed"
        >{{ info?.info.notes || "检查完成后将在此展示发布日志..." }}</pre>
      </div>

      <!-- 后台任务确认提示 -->
      <div
        v-if="confirmTasksPrompt"
        class="rounded-lg bg-[#2b2112] border border-[#78350f] p-3 text-xs text-[#fde68a] flex items-center justify-between gap-3"
      >
        <span>
          当前正在运行【{{ confirmTasksPrompt.join("、") }}】，立即重启会中断当前任务（云端队列已持久化将自动续传）。
        </span>
        <div class="flex items-center gap-2 shrink-0">
          <button type="button" @click="confirmTasksPrompt = null" class="btn-base !py-1 !px-2 text-xs">
            暂缓
          </button>
          <button
            type="button"
            @click="doFinalRestart(cachedPath, cachedMode)"
            class="btn-base btn-warning !py-1 !px-2.5 text-xs"
          >
            仍要立即重启
          </button>
        </div>
      </div>

      <!-- 进度条 -->
      <div v-if="showProgress" class="space-y-1.5">
        <div class="h-2.5 rounded-full bg-[#1e2330] overflow-hidden">
          <div
            class="h-full bg-gradient-to-r from-[#0284c7] to-[#38bdf8] transition-all duration-150"
            :style="{ width: `${progressPct}%` }"
          />
        </div>
        <div class="text-xs text-[#94a3b8]">{{ progressText }}</div>
      </div>

      <label class="flex items-center gap-2 text-xs text-[#cbd5e1] cursor-pointer">
        <input
          type="checkbox"
          :checked="autoCheckUpdate"
          @change="emit('toggle-auto-check', ($event.target as HTMLInputElement).checked)"
          class="accent-[#0284c7]"
        />
        <span>启动时后台静默检查新版本</span>
      </label>

      <div class="flex items-center gap-2 pt-1">
        <button
          type="button"
          :disabled="checking || downloading"
          @click="startCheck"
          class="btn-base"
        >
          重新检查
        </button>
        <button
          type="button"
          @click="api.openReleasesPage(info?.info.html_url)"
          class="btn-base"
        >
          打开发布页
        </button>
        <div class="flex-1" />
        <button
          type="button"
          :disabled="primaryDisabled"
          @click="onPrimaryClick"
          class="btn-base btn-primary"
        >
          {{ primaryLabel }}
        </button>
        <button type="button" @click="onDialogClose" class="btn-base">
          关闭
        </button>
      </div>
    </div>
  </dialog>
</template>
