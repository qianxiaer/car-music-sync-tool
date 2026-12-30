<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from "vue";
import { open as openDialog } from "@tauri-apps/plugin-dialog";
import { CheckCircle2, QrCode, RefreshCw, ShieldCheck, X } from "@lucide/vue";
import { api } from "../api/tauri";
import type { QqCookieCheckResult, SourcesConfig } from "../api/types";

const props = defineProps<{
  open: boolean;
  initialCfg: SourcesConfig;
  detectedFfmpeg: string;
}>();

const emit = defineEmits<{
  (e: "close"): void;
  (e: "saved", cfg: SourcesConfig, checkRes: QqCookieCheckResult | null): void;
}>();

const dialogRef = ref<HTMLDialogElement | null>(null);
const cookieInput = ref("");
const quality = ref("320");
const ffmpegPath = ref("");
const checking = ref(false);
const checkResult = ref<QqCookieCheckResult | null>(null);

// 扫码登录面板状态
const qrVisible = ref(false);
const qrProvider = ref<"qqmusic" | "qq" | "wechat">("qqmusic");
const qrSessionId = ref("");
const qrImageUrl = ref("");
const qrStatusText = ref("");
const qrLoading = ref(false);
let pollTimer: number | null = null;

watch(
  () => props.open,
  (val) => {
    const dlg = dialogRef.value;
    if (!dlg) return;
    if (val) {
      cookieInput.value = props.initialCfg.qq_cookie || "";
      quality.value = props.initialCfg.quality || "320";
      ffmpegPath.value = props.initialCfg.ffmpeg_path || "";
      checkResult.value = null;
      if (!dlg.open) dlg.showModal();
    } else {
      stopQrSession();
      if (dlg.open) dlg.close();
    }
  }
);

onBeforeUnmount(() => {
  stopQrSession();
});

async function stopQrSession() {
  if (pollTimer !== null) {
    window.clearInterval(pollTimer);
    pollTimer = null;
  }
  if (qrSessionId.value) {
    const sid = qrSessionId.value;
    qrSessionId.value = "";
    await api.qrLoginCancel(sid).catch(() => {});
  }
}

async function startQr(provider: "qqmusic" | "qq" | "wechat") {
  await stopQrSession();
  qrVisible.value = true;
  qrProvider.value = provider;
  qrLoading.value = true;
  qrImageUrl.value = "";
  qrStatusText.value = "正在向服务器获取登录二维码...";
  try {
    const res = await api.qrLoginStart(provider);
    qrSessionId.value = res.session_id;
    qrImageUrl.value = res.qr_data_url;
    qrStatusText.value = res.message;
    pollTimer = window.setInterval(() => {
      void pollOnce();
    }, 1500);
  } catch (e) {
    qrStatusText.value = `获取二维码失败：${String(e)}`;
  } finally {
    qrLoading.value = false;
  }
}

async function pollOnce() {
  if (!qrSessionId.value) return;
  const sid = qrSessionId.value;
  try {
    const res = await api.qrLoginPoll(sid);
    if (res.message) qrStatusText.value = res.message;
    if (res.status === "confirmed" && res.cookie_str) {
      cookieInput.value = res.cookie_str;
      await stopQrSession();
      qrVisible.value = false;
      await checkCookie();
    } else if (res.status === "expired" || res.status === "error") {
      await stopQrSession();
    }
  } catch {
    // ignore transient poll errors
  }
}

async function checkCookie() {
  checking.value = true;
  try {
    checkResult.value = await api.checkQqCookie(cookieInput.value);
  } catch (e) {
    checkResult.value = {
      ok: false,
      message: String(e),
      detail: { uin: "", vip: false, mp3_320: false, flac: false },
    };
  } finally {
    checking.value = false;
  }
}

async function pickFfmpeg() {
  const selected = await openDialog({
    title: "选择 ffmpeg.exe",
    filters: [{ name: "FFmpeg", extensions: ["exe"] }],
  });
  if (typeof selected === "string") {
    ffmpegPath.value = selected;
  }
}

async function saveAndClose() {
  const nextCfg: SourcesConfig = {
    enabled: props.initialCfg.enabled?.length ? props.initialCfg.enabled : ["qq", "kuwo", "163"],
    qq_cookie: cookieInput.value.trim(),
    quality: quality.value,
    ffmpeg_path: ffmpegPath.value.trim(),
  };
  const saved = await api.saveSourceConfig(nextCfg);
  emit("saved", saved, checkResult.value);
  onClose();
}

function onClose() {
  void stopQrSession();
  qrVisible.value = false;
  emit("close");
}
</script>

<template>
  <dialog ref="dialogRef" aria-labelledby="src-cfg-title" @close="onClose" class="w-[640px]">
    <div class="p-5 flex flex-col gap-3.5 max-h-[88vh] overflow-y-auto scroller">
      <div class="flex items-center justify-between">
        <h1 id="src-cfg-title" class="text-[15px] font-bold text-[#f8fafc] m-0">
          音源与 QQ 音乐会员配置
        </h1>
        <button type="button" @click="onClose" class="btn-base btn-ghost !p-1">
          <X class="w-4 h-4" />
        </button>
      </div>

      <p class="m-0 text-xs text-[#94a3b8] leading-relaxed">
        支持手机「QQ 音乐 App / 手机 QQ / 微信」扫码一键获取会员凭据（仅存本机，不上传第三方）。也可从 y.qq.com 复制 Cookie 粘贴下方。
      </p>

      <textarea
        v-model="cookieInput"
        rows="4"
        placeholder="点击下方「扫码一键登录」自动填入，或手动粘贴 QQ 音乐 Cookie..."
        class="input-dark w-full resize-none font-mono text-xs"
      />

      <div class="flex flex-wrap items-center gap-2">
        <button type="button" @click="startQr('qqmusic')" class="btn-base btn-primary text-xs">
          <QrCode class="w-3.5 h-3.5" />
          QQ音乐 App 扫码
        </button>
        <button type="button" @click="startQr('qq')" class="btn-base text-xs">
          手机 QQ 扫码
        </button>
        <button type="button" @click="startQr('wechat')" class="btn-base text-xs">
          微信扫码
        </button>
        <button type="button" :disabled="checking" @click="checkCookie" class="btn-base text-xs">
          <ShieldCheck class="w-3.5 h-3.5 text-[#38bdf8]" />
          {{ checking ? "检测中..." : "检测会员状态" }}
        </button>
        <button type="button" @click="cookieInput = ''" class="btn-base text-xs">清空</button>
      </div>

      <!-- 内嵌扫码区 -->
      <div v-if="qrVisible" class="card-box p-3.5 flex items-center gap-4">
        <div class="w-36 h-36 rounded-lg bg-white p-1.5 flex items-center justify-center shrink-0">
          <img v-if="qrImageUrl" :src="qrImageUrl" alt="登录二维码" class="w-full h-full object-contain" />
          <RefreshCw v-else class="w-6 h-6 text-[#0284c7] animate-spin" />
        </div>
        <div class="flex-1 space-y-2">
          <div class="text-xs font-semibold text-[#38bdf8]">
            当前通道：{{ qrProvider === "qqmusic" ? "QQ音乐 App" : qrProvider === "qq" ? "手机 QQ" : "微信开放平台" }}
          </div>
          <div class="text-xs text-[#e2e8f0]">{{ qrStatusText }}</div>
          <div class="flex items-center gap-2 pt-1">
            <button type="button" :disabled="qrLoading" @click="startQr(qrProvider)" class="btn-base text-xs">
              刷新二维码
            </button>
            <button type="button" @click="qrVisible = false; stopQrSession()" class="btn-base text-xs">
              收起扫码
            </button>
          </div>
        </div>
      </div>

      <div
        v-if="checkResult"
        class="rounded-lg px-3 py-2 text-xs flex items-center gap-2"
        :class="
          checkResult.ok
            ? 'bg-[#0f766e]/25 border border-[#14b8a6]/40 text-[#34d399]'
            : 'bg-[#2c151a] border border-[#7f1d1d] text-[#fca5a5]'
        "
      >
        <CheckCircle2 v-if="checkResult.ok" class="w-4 h-4 shrink-0" />
        <span>{{ checkResult.message }}</span>
      </div>

      <!-- 音质与 FFmpeg -->
      <div class="grid grid-cols-1 gap-3 pt-1">
        <div>
          <label class="block text-xs font-semibold text-[#94a3b8] mb-1">下载目标音质</label>
          <select v-model="quality" class="input-dark w-full">
            <option value="320">高品质 320kbps MP3（推荐，直接落盘无需转码）</option>
            <option value="flac">优先无损 FLAC 自动转 320k MP3（需 FFmpeg）</option>
            <option value="128">标准 128kbps MP3</option>
          </select>
        </div>

        <div>
          <label class="block text-xs font-semibold text-[#94a3b8] mb-1">
            FFmpeg 路径（用于无损 FLAC / B站音频转 320k MP3）
          </label>
          <div class="flex gap-2">
            <input
              v-model="ffmpegPath"
              type="text"
              :placeholder="detectedFfmpeg ? `自动检测到: ${detectedFfmpeg}` : '留空将自动探测 PATH / WinGet / 同目录 ffmpeg.exe'"
              class="input-dark flex-1"
            />
            <button type="button" @click="pickFfmpeg" class="btn-base text-xs">浏览...</button>
          </div>
        </div>
      </div>

      <div class="flex justify-end gap-2 pt-2">
        <button type="button" @click="onClose" class="btn-base">取消</button>
        <button type="button" @click="saveAndClose" class="btn-base btn-primary">保存配置</button>
      </div>
    </div>
  </dialog>
</template>
