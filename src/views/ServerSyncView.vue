<script setup lang="ts">
import { onMounted, reactive, ref, watch } from "vue";
import { Cloud, PlugZap, RefreshCw, Save, Trash2 } from "@lucide/vue";
import { api } from "../api/tauri";
import type { CloudStatusEvent, ServerConfig } from "../api/types";

const props = defineProps<{
  serverCfg: ServerConfig;
  cloudStatus: CloudStatusEvent;
  cloudLogs: string[];
}>();

const emit = defineEmits<{
  (e: "saved", srv: ServerConfig): void;
  (e: "append-log", line: string): void;
}>();

const form = reactive<ServerConfig>({ ...props.serverCfg });
const testing = ref(false);
const testResult = ref<{ ok: boolean; msg: string } | null>(null);
const deleteRemoteExtra = ref(true);
const mirroring = ref(false);
const mirrorProgress = ref<{ message: string; pct: number } | null>(null);

watch(
  () => props.serverCfg,
  (val) => {
    Object.assign(form, val);
  },
  { deep: true }
);

onMounted(async () => {
  await api.onEvent<{ message: string; pct: number }>("cloud://mirror-progress", (p) => {
    mirrorProgress.value = p;
  });
});

async function saveCfg() {
  const saved = await api.saveServerConfig({
    ...form,
    port: Number(form.port) || 22,
  });
  emit("saved", saved);
  emit("append-log", "✓ 已保存云端服务器配置。");
}

async function testConn() {
  testing.value = true;
  testResult.value = null;
  try {
    const [ok, msg] = await api.testServerConnection({
      ...form,
      port: Number(form.port) || 22,
    });
    testResult.value = { ok, msg };
    emit("append-log", `${ok ? "✓" : "✗"} ${msg}`);
  } catch (e) {
    testResult.value = { ok: false, msg: String(e) };
  } finally {
    testing.value = false;
  }
}

async function startMirror() {
  await saveCfg();
  mirroring.value = true;
  mirrorProgress.value = { message: "准备镜像同步...", pct: 0 };
  try {
    const [ok, summary] = await api.startServerMirror(deleteRemoteExtra.value);
    emit("append-log", `${ok ? "✓" : "✗"} ${summary}`);
  } catch (e) {
    emit("append-log", `✗ 镜像同步失败：${String(e)}`);
  } finally {
    mirroring.value = false;
  }
}
</script>

<template>
  <div class="h-full flex flex-col p-5 gap-4 overflow-y-auto scroller">
    <div>
      <h2 class="text-lg font-bold text-[#f8fafc] m-0 flex items-center gap-2">
        <Cloud class="w-5 h-5 text-[#38bdf8]" />
        云端服务器同步 (SSH / SFTP)
      </h2>
      <div class="text-xs text-[#94a3b8] mt-0.5">
        新歌下载自动上传、删歌自动移除远端，断网任务自动持久化并在下次启动时续传。
      </div>
    </div>

    <!-- 服务器连接表单 -->
    <div class="card-box p-4 space-y-3">
      <div class="grid grid-cols-2 gap-3">
        <div>
          <label class="block text-xs text-[#94a3b8] mb-1">服务器地址 (Host / IP)</label>
          <input v-model="form.host" type="text" placeholder="例如 43.180.xxx.xxx" class="input-dark w-full" />
        </div>
        <div>
          <label class="block text-xs text-[#94a3b8] mb-1">SSH 端口</label>
          <input v-model.number="form.port" type="number" class="input-dark w-full" />
        </div>
        <div>
          <label class="block text-xs text-[#94a3b8] mb-1">用户名</label>
          <input v-model="form.user" type="text" placeholder="root" class="input-dark w-full" />
        </div>
        <div>
          <label class="block text-xs text-[#94a3b8] mb-1">密码（仅存本机 config.json）</label>
          <input v-model="form.password" type="password" class="input-dark w-full" />
        </div>
      </div>

      <div>
        <label class="block text-xs text-[#94a3b8] mb-1">远端曲库根目录</label>
        <input v-model="form.remote_dir" type="text" placeholder="/www/wwwroot/music" class="input-dark w-full" />
      </div>

      <div class="flex flex-wrap items-center gap-5 pt-1">
        <label class="flex items-center gap-2 text-xs text-[#cbd5e1] cursor-pointer">
          <input v-model="form.auto_upload" type="checkbox" class="accent-[#0284c7]" />
          <span>下载新歌后自动原子上传服务器</span>
        </label>
        <label class="flex items-center gap-2 text-xs text-[#cbd5e1] cursor-pointer">
          <input v-model="form.auto_delete" type="checkbox" class="accent-[#0284c7]" />
          <span>本地删歌倒计时结束后同步删服务器文件</span>
        </label>
      </div>

      <div class="flex flex-wrap items-center gap-2 pt-1">
        <button type="button" @click="saveCfg" class="btn-base btn-primary text-xs">
          <Save class="w-3.5 h-3.5" />
          保存配置
        </button>
        <button type="button" :disabled="testing" @click="testConn" class="btn-base text-xs">
          <PlugZap class="w-3.5 h-3.5 text-[#38bdf8]" />
          {{ testing ? "连接测试中..." : "测试连接与空间" }}
        </button>
      </div>

      <div
        v-if="testResult"
        class="rounded-lg px-3 py-2 text-xs"
        :class="testResult.ok ? 'bg-[#0f766e]/25 text-[#34d399]' : 'bg-[#2c151a] text-[#fca5a5]'"
      >
        {{ testResult.msg }}
      </div>
    </div>

    <!-- 一键镜像对齐与队列控制 -->
    <div class="card-box p-4 space-y-3">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div class="text-sm font-semibold text-[#f8fafc]">一键全量差量对齐（以本地为准）</div>
          <div class="text-xs text-[#94a3b8] mt-0.5">
            队列状态：<span :style="{ color: cloudStatus.color }">{{ cloudStatus.text }}</span>
            （待处理 {{ cloudStatus.pending_count }} · 失败 {{ cloudStatus.failed_count }}）
          </div>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <button
            v-if="cloudStatus.failed_count > 0"
            type="button"
            @click="api.cloudQueueRetry()"
            class="btn-base btn-warning text-xs"
          >
            重试失败任务 ({{ cloudStatus.failed_count }})
          </button>
          <button
            v-if="cloudStatus.failed_count > 0"
            type="button"
            @click="api.cloudQueueClearFailed()"
            class="btn-base text-xs"
          >
            <Trash2 class="w-3.5 h-3.5" />
            清空失败
          </button>
        </div>
      </div>

      <div class="flex flex-wrap items-center justify-between gap-3">
        <label class="flex items-center gap-2 text-xs text-[#cbd5e1] cursor-pointer">
          <input v-model="deleteRemoteExtra" type="checkbox" class="accent-[#0284c7]" />
          <span>同时清理服务器上本地已不存在的多余文件</span>
        </label>

        <div class="flex items-center gap-2">
          <button
            v-if="mirroring"
            type="button"
            @click="api.cancelServerMirror()"
            class="btn-base btn-danger text-xs"
          >
            取消对齐
          </button>
          <button
            type="button"
            :disabled="mirroring"
            @click="startMirror"
            class="btn-base btn-success text-xs"
          >
            <RefreshCw class="w-3.5 h-3.5" :class="mirroring ? 'animate-spin' : ''" />
            {{ mirroring ? "正在镜像同步..." : "开始一键镜像对齐" }}
          </button>
        </div>
      </div>

      <div v-if="mirrorProgress" class="space-y-1">
        <div class="h-2 rounded-full bg-[#1e2330] overflow-hidden">
          <div class="h-full bg-[#38bdf8] transition-all" :style="{ width: `${mirrorProgress.pct}%` }" />
        </div>
        <div class="text-xs text-[#94a3b8]">{{ mirrorProgress.message }} ({{ mirrorProgress.pct }}%)</div>
      </div>
    </div>

    <!-- 云端日志 -->
    <div class="flex-1 min-h-[140px] card-box p-3 flex flex-col gap-1.5">
      <div class="text-xs font-semibold text-[#94a3b8]">同步日志</div>
      <div class="flex-1 scroller overflow-y-auto rounded-lg bg-[#0e1118] border border-[#1e2330] p-2.5 font-mono text-[11px] text-[#94a3b8] space-y-0.5">
        <div v-if="!cloudLogs.length" class="text-[#475569]">暂无云端同步记录...</div>
        <div v-for="(line, i) in cloudLogs" :key="i">{{ line }}</div>
      </div>
    </div>
  </div>
</template>
