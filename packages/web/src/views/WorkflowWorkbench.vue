<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from "vue";
import { onBeforeRouteLeave } from "vue-router";
import { ElMessage } from "element-plus";
import { workflowApi, type WorkflowDocument, type WorkflowDraftSummary } from "@/api/workflow";
import { getJwtRole } from "@/utils/jwt";
import { STORAGE_TOKEN_KEY } from "@/utils/constants";
import MediaStage from "@/components/system/MediaStage.vue";
import JsonCodeViewer from "@/components/system/JsonCodeViewer.vue";
import ActionConfirmDialog from "@/components/system/ActionConfirmDialog.vue";
import { pointerToNormalized, stepSlotId } from "@/composables/useWorkflowDraft";

const loading = ref(false);
const documentState = ref<WorkflowDocument | null>(null);
const stationCode = ref("");
const selectedSlot = ref("");
const gaps = ref<Array<{ path: string; reason: string }>>([]);
const report = ref<Record<string, unknown> | null>(null);
const canvasRef = ref<HTMLCanvasElement | null>(null);
const drag = reactive({ active: false, x1: 0, y1: 0, x2: 0, y2: 0 });
const drafts = ref<WorkflowDraftSummary[]>([]);
const currentDraftId = ref<number | null>(null);
const currentRevision = ref<string>("");
const compareRevision = ref<string>("");
const diffResult = ref<Record<string, unknown> | null>(null);
const evidenceMode = ref<"synthetic_demo" | "imported_events">("synthetic_demo");
const importedPayload = ref("");
const replayTicket = ref(0);
const unsavedHint = ref("");
const baseImage = ref<HTMLImageElement>();
const imageFile = ref<File>();
const imageHash = ref("");
const zoneMode = ref(false);
const moveMode = ref(false);
const carrierBoxMode = ref(false);
const variantParamsText = ref("{}");
const selectedStepId = ref("");
const busy = ref(false);
const drawn = ref(false);
const regionsConfirmed = ref(false);
const dirty = ref(false);
const leaveOpen = ref(false);
const pendingLeave = ref<null | (() => void)>(null);
const rightCollapsed = ref(false);
const inspectorTab = ref("props");
const highlightedGap = ref("");
let imageRequest = 0;

function markDirty() {
  dirty.value = true;
  unsavedHint.value = "未保存";
}

const hasLegalSlots = computed(() => {
  const slots = currentStation.value?.slots || {};
  const entries = Object.values(slots);
  return entries.length > 0 && entries.every((roi) =>
    Array.isArray(roi) && roi.length === 4 && roi[0] < roi[2] && roi[1] < roi[3]
    && roi.every((value) => Number.isFinite(value) && value >= 0 && value <= 1));
});

const canCalibrate = computed(() =>
  Boolean(imageFile.value && currentStation.value?.source && currentStation.value?.camera_id
    && (drawn.value || (hasLegalSlots.value && regionsConfirmed.value))));

const canEdit = computed(() => {
  const token = sessionStorage.getItem(STORAGE_TOKEN_KEY);
  const role = token ? getJwtRole(token) : "";
  return role === "admin" || role === "process" || role === "quality";
});

const currentStation = computed(() =>
  documentState.value?.station_profiles.find((item) => item.station_code === stationCode.value) || null,
);

const variantParamNames = computed(() =>
  Object.keys((documentState.value?.process.variant_schema || {}) as Record<string, unknown>),
);

const currentHistory = computed(() => {
  const draft = drafts.value.find((item) => item.id === currentDraftId.value);
  return draft?.history || [];
});

function applyCarrierMode(mode: string) {
  const station = currentStation.value;
  if (!station || !canEdit.value) return;
  if (mode === "fixed") {
    delete station.carrier;
    carrierBoxMode.value = false;
  } else {
    station.carrier = { ...(station.carrier || {}), mode };
    carrierBoxMode.value = true;
  }
  invalidateCalibration();
  markDirty();
  draw();
}

function formatParam(value: unknown): string {
  if (value && typeof value === "object" && "$param" in (value as Record<string, unknown>)) {
    return `$param:${String((value as Record<string, unknown>).$param)}`;
  }
  return value == null ? "" : String(value);
}

function clearTransient() {
  replayTicket.value++;
  report.value = null;
  gaps.value = [];
  diffResult.value = null;
  sessionStorage.removeItem("workflow-shadow-report");
}

function resetImage() {
  imageRequest++;
  baseImage.value = undefined;
  imageFile.value = undefined;
  imageHash.value = "";
  drawn.value = false;
  regionsConfirmed.value = false;
  drag.active = false;
  if (canvasRef.value) {
    canvasRef.value.width = 640;
    canvasRef.value.height = 360;
  }
}

function invalidateCalibration() {
  const station = currentStation.value;
  if (!station) return;
  delete station.calibration;
  delete station.calibration_revision;
  station.requires_calibration = station.needs_recalibration = true;
  clearTransient();
}

async function loadImage(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (!file || !canEdit.value) return;
  if (file.size > 32 * 1024 * 1024) return ElMessage.error("底图或视频不能超过 32 MiB");
  const ticket = ++imageRequest;
  const form = new FormData();
  form.append("file", file);
  busy.value = true;
  try {
    const { data } = await workflowApi.image(form);
    const img = new Image();
    img.src = `data:image/png;base64,${data.image}`;
    await img.decode();
    if (ticket !== imageRequest || !canvasRef.value) return;
    invalidateCalibration();
    drawn.value = false;
    regionsConfirmed.value = false;
    baseImage.value = img;
    imageFile.value = file;
    imageHash.value = data.image_sha256;
    canvasRef.value.width = img.naturalWidth;
    canvasRef.value.height = img.naturalHeight;
    draw();
  } catch {
    ElMessage.error("底图读取失败，请检查文件格式和尺寸");
  } finally {
    busy.value = false;
  }
}

async function calibrate() {
  if (!canEdit.value || !canCalibrate.value || !currentStation.value || !imageFile.value) return;
  const form = new FormData();
  const original = JSON.stringify(documentState.value);
  form.append("file", imageFile.value);
  form.append("image_sha256", imageHash.value);
  form.append("station_code", stationCode.value);
  form.append("document", original);
  const ticket = imageRequest;
  busy.value = true;
  try {
    const { data } = await workflowApi.calibrate(form);
    if (ticket !== imageRequest || original !== JSON.stringify(documentState.value)) return;
    Object.assign(currentStation.value, { calibration: data.calibration_record,
      calibration_revision: data.calibration_record.revision, needs_recalibration: false });
    clearTransient();
    ElMessage.success("本站标定已就绪，请保存修订");
  } catch {
    ElMessage.error("标定失败，请核对采集源、相机和区域");
  } finally {
    busy.value = false;
  }
}

function syncStationSelection(preferred?: string) {
  const profiles = documentState.value?.station_profiles || [];
  const codes = profiles.map((item) => item.station_code);
  if (preferred && codes.includes(preferred)) {
    stationCode.value = preferred;
  } else if (!codes.includes(stationCode.value)) {
    stationCode.value = codes[0] || "";
  }
  const slots = Object.keys(currentStation.value?.slots || {});
  if (!slots.includes(selectedSlot.value)) {
    selectedSlot.value = slots[0] || "";
  }
}

function draw() {
  const canvas = canvasRef.value;
  const station = currentStation.value;
  if (!canvas || !station) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.fillStyle = "#1f2937";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  if (baseImage.value) ctx.drawImage(baseImage.value, 0, 0);
  const scale = Math.max(1, canvas.width / 640);
  ctx.font = `${14 * scale}px sans-serif`;
  for (const [x,y,u,v] of Object.values(station.forbidden_zones || {})) {
    ctx.fillStyle = "rgba(220,38,38,.28)";
    ctx.strokeStyle = "#ef4444";
    ctx.lineWidth = scale * 2;
    ctx.fillRect(x * canvas.width, y * canvas.height, (u-x)*canvas.width, (v-y)*canvas.height);
    ctx.strokeRect(x * canvas.width, y * canvas.height, (u-x)*canvas.width, (v-y)*canvas.height);
  }
  Object.entries(station.slots || {}).forEach(([slotId, roi]) => {
    const [x1, y1, x2, y2] = roi;
    ctx.strokeStyle = slotId === selectedSlot.value ? "#f59e0b" : "#38bdf8";
    ctx.lineWidth = 2 * scale;
    ctx.strokeRect(x1 * canvas.width, y1 * canvas.height, (x2 - x1) * canvas.width, (y2 - y1) * canvas.height);
    ctx.fillStyle = "#e5e7eb";
    ctx.fillText(slotId, x1 * canvas.width + 6, y1 * canvas.height + 16 * scale);
  });
}

async function refreshDrafts() {
  const { data } = await workflowApi.listDrafts();
  drafts.value = data;
}

async function loadPreset(kind: "demo" | "assembly" | "packaging") {
  loading.value = true;
  try {
    if (kind === "demo") {
      const { data } = await workflowApi.demo();
      documentState.value = data;
    } else {
      const { data } = await workflowApi.presets();
      documentState.value = data[kind];
    }
    if (!documentState.value) throw new Error("预设缺失");
    currentDraftId.value = null;
    currentRevision.value = "";
    evidenceMode.value = "synthetic_demo";
    dirty.value = false;
    unsavedHint.value = "";
    syncStationSelection(documentState.value.station_profiles[0]?.station_code);
    clearTransient();
    draw();
  } finally {
    loading.value = false;
  }
}

async function openDraft(id: number) {
  loading.value = true;
  try {
    const { data } = await workflowApi.getDraft(id);
    documentState.value = data.document;
    currentDraftId.value = data.id;
    currentRevision.value = data.revision;
    dirty.value = false;
    unsavedHint.value = "";
    syncStationSelection(data.document.station_profiles[0]?.station_code);
    clearTransient();
    draw();
  } finally {
    loading.value = false;
  }
}

async function validate() {
  if (!documentState.value) return;
  const { data } = await workflowApi.validate(documentState.value, true);
  gaps.value = [...(data.issues || []), ...(data.gaps || [])];
  ElMessage[data.ready ? "success" : "warning"](data.ready ? "配置已就绪，仍仅允许旁路" : "存在未就绪缺口");
}

async function replay() {
  if (!documentState.value) return;
  clearTransient();
  const ticket = ++replayTicket.value;
  let identity: Record<string, unknown> | undefined;
  let events: Array<Record<string, unknown>> | undefined;
  if (evidenceMode.value === "imported_events") {
    try {
      const parsed = JSON.parse(importedPayload.value || "");
      identity = parsed?.identity;
      events = parsed?.events;
    } catch {
      ElMessage.error("导入记录不是合法 JSON");
      return;
    }
    if (!identity || typeof identity !== "object" || !Array.isArray(events) || !events.length) {
      ElMessage.error("外部输入不完整：缺少身份或事件");
      return;
    }
  }
  try {
    let variant_params: Record<string, unknown> | undefined;
    try {
      const parsed = JSON.parse(variantParamsText.value || "{}");
      if (parsed && typeof parsed === "object") variant_params = parsed;
    } catch {
      ElMessage.error("换型参数不是合法 JSON");
      return;
    }
    const { data } = await workflowApi.replay(
      documentState.value,
      stationCode.value,
      identity,
      events,
      evidenceMode.value,
      variant_params,
    );
    if (ticket !== replayTicket.value) return;
    report.value = data;
    sessionStorage.setItem("workflow-shadow-report", JSON.stringify(data));
  } catch (error) {
    if (ticket !== replayTicket.value) return;
    report.value = null;
    ElMessage.error("回放失败：外部输入不完整或配置无法编译");
  }
}

async function saveDraft() {
  if (!documentState.value || !canEdit.value) return;
  if (currentDraftId.value) {
    try {
      const { data } = await workflowApi.updateDraft(
        currentDraftId.value,
        documentState.value.process.id,
        documentState.value,
        currentRevision.value,
      );
      currentRevision.value = data.revision;
      dirty.value = false;
      unsavedHint.value = "";
      ElMessage.success(`已保存修订 ${data.revision}，未启用`);
    } catch (error: unknown) {
      const status = (error as { response?: { status?: number; data?: { detail?: { current_revision?: string } } } })
        .response?.status;
      const latest = (error as { response?: { data?: { detail?: { current_revision?: string } } } }).response?.data
        ?.detail?.current_revision;
      if (status === 409) {
        unsavedHint.value = `保存冲突，服务器当前修订 ${latest || "未知"}。未保存内容已保留，请比较差异后再提交。`;
        ElMessage.error(unsavedHint.value);
        return;
      }
      throw error;
    }
  } else {
    const { data } = await workflowApi.saveDraft(documentState.value.process.id, documentState.value);
    currentDraftId.value = data.id;
    currentRevision.value = data.revision;
    dirty.value = false;
    unsavedHint.value = "";
    ElMessage.success(`已保存草稿 ${data.revision}，未启用`);
  }
  await refreshDrafts();
}

async function copyStation() {
  if (!documentState.value || !canEdit.value) return;
  try {
    const previous = new Set((documentState.value.station_profiles || []).map((item) => item.station_code));
    const { data } = await workflowApi.copyStation(documentState.value, stationCode.value);
    documentState.value = data;
    const added = data.station_profiles.find(
      (item: WorkflowDocument["station_profiles"][number]) => !previous.has(item.station_code),
    );
    syncStationSelection(added?.station_code);
    clearTransient();
    ElMessage.success("已复制工位。现场设备与标定已清空，重新标定前不能就绪");
    draw();
  } catch (error) {
    ElMessage.error("复制失败：未找到源工位或目标编号冲突");
  }
}

async function compareWithHistory() {
  if (!documentState.value || !compareRevision.value) return;
  const history = currentHistory.value.find((item) => item.revision === compareRevision.value);
  if (!history) return;
  const { data } = await workflowApi.diffDrafts(history.document, documentState.value);
  diffResult.value = data;
}

async function restoreHistory() {
  if (!currentDraftId.value || !compareRevision.value || !canEdit.value) return;
  try {
    const { data } = await workflowApi.restoreDraft(
      currentDraftId.value,
      compareRevision.value,
      currentRevision.value,
    );
    currentRevision.value = data.revision;
    documentState.value = data.document;
    syncStationSelection();
    clearTransient();
    await refreshDrafts();
    ElMessage.success(`已恢复为新修订 ${data.revision}`);
    draw();
  } catch (error: unknown) {
    const status = (error as { response?: { status?: number } }).response?.status;
    if (status === 409) {
      unsavedHint.value = "恢复冲突：当前修订已变化，未保存内容已保留。";
      ElMessage.error(unsavedHint.value);
      return;
    }
    throw error;
  }
}

function onStationChange() {
  selectedSlot.value = Object.keys(currentStation.value?.slots || {})[0] || "";
  clearTransient();
  draw();
}

function onPointerDown(event: PointerEvent) {
  if (!canEdit.value || !canvasRef.value || busy.value) return;
  if (event.pointerId && canvasRef.value.hasPointerCapture(event.pointerId) === false && event.isTrusted)
    canvasRef.value.setPointerCapture(event.pointerId);
  const point = pointerToNormalized(event, canvasRef.value);
  if (!point) return;
  drag.active = true;
  drag.x1 = point.x;
  drag.y1 = point.y;
  drag.x2 = drag.x1;
  drag.y2 = drag.y1;
}

function onPointerUp(event: PointerEvent) {
  if (!drag.active || !canvasRef.value || !currentStation.value) return;
  const point = pointerToNormalized(event, canvasRef.value);
  if (!point) {
    drag.active = false;
    return;
  }
  drag.x2 = point.x;
  drag.y2 = point.y;
  drag.active = false;
  const x1 = Math.min(drag.x1, drag.x2);
  const y1 = Math.min(drag.y1, drag.y2);
  const x2 = Math.max(drag.x1, drag.x2);
  const y2 = Math.max(drag.y1, drag.y2);
  if (moveMode.value) {
    const regions = zoneMode.value ? currentStation.value.forbidden_zones || {} : currentStation.value.slots;
    const hit = Object.entries(regions).find(([, [x,y,u,v]]) =>
      drag.x1 >= x && drag.x1 <= u && drag.y1 >= y && drag.y1 <= v);
    if (!hit) return;
    const [key, [x,y,u,v]] = hit;
    const dx = Math.max(-x, Math.min(1-u, drag.x2-drag.x1));
    const dy = Math.max(-y, Math.min(1-v, drag.y2-drag.y1));
    if (!dx && !dy) return;
    regions[key] = [x+dx,y+dy,u+dx,v+dy];
    if (!zoneMode.value) {
      selectedSlot.value = key;
      drawn.value = true;
    }
  } else if (x2 - x1 < 0.02 || y2 - y1 < 0.02) return;
  else if (carrierBoxMode.value) {
    const carrier = currentStation.value.carrier ??= { mode: "contour" };
    carrier.reference_rect = [x1, y1, x2, y2];
    invalidateCalibration();
  } else if (zoneMode.value) {
    const zones = currentStation.value.forbidden_zones ??= {};
    let n = 1;
    while (`zone-${n}` in zones) n++;
    zones[`zone-${n}`] = [x1,y1,x2,y2];
  } else if (selectedSlot.value) {
    currentStation.value.slots[selectedSlot.value] = [x1, y1, x2, y2];
    drawn.value = true;
  }
  if (currentStation.value.calibration || baseImage.value) invalidateCalibration();
  markDirty();
  clearTransient();
  draw();
}

function selectStep(step: Record<string, unknown>) {
  selectedStepId.value = String(step.step_id || "");
  const slotId = stepSlotId(step);
  if (slotId) selectedSlot.value = slotId;
  draw();
}

function locateGap(item: { path: string; reason: string }) {
  highlightedGap.value = item.path;
  const path = item.path;
  const steps = documentState.value?.process.steps || [];
  const matchedStep = steps.find((step) => path.includes(String(step.step_id || "")));
  if (matchedStep) {
    selectStep(matchedStep);
    inspectorTab.value = "props";
    rightCollapsed.value = false;
  }
  const slots = Object.keys(currentStation.value?.slots || {});
  const matchedSlot = slots.find((slotId) => path.includes(slotId));
  if (matchedSlot) {
    selectedSlot.value = matchedSlot;
    draw();
  }
}

function onBeforeUnload(event: BeforeUnloadEvent) {
  if (!dirty.value) return;
  event.preventDefault();
  event.returnValue = "";
}

const reportReviews = computed(() => {
  const failures = Array.isArray(report.value?.failures) ? report.value?.failures as unknown[] : [];
  const reviews = Array.isArray(report.value?.reviews) ? report.value?.reviews as unknown[] : [];
  return { failures, reviews };
});

onBeforeRouteLeave((_to, _from, next) => {
  if (!dirty.value) {
    next();
    return;
  }
  leaveOpen.value = true;
  pendingLeave.value = () => next();
  next(false);
});

function confirmLeave() {
  dirty.value = false;
  leaveOpen.value = false;
  pendingLeave.value?.();
  pendingLeave.value = null;
}

watch([stationCode, documentState], () => {
  resetImage();
  onStationChange();
});

onMounted(async () => {
  window.addEventListener("beforeunload", onBeforeUnload);
  await refreshDrafts();
  const lastId = sessionStorage.getItem("workflow-draft-id");
  if (lastId) {
    await openDraft(Number(lastId));
    return;
  }
  await loadPreset("demo");
});

onUnmounted(() => {
  window.removeEventListener("beforeunload", onBeforeUnload);
});

async function loadDemo() {
  await loadPreset("demo");
}

watch(currentDraftId, (value) => {
  if (value) sessionStorage.setItem("workflow-draft-id", String(value));
  else sessionStorage.removeItem("workflow-draft-id");
});
</script>

<template>
  <div class="workbench" v-loading="loading">
    <el-alert
      title="通用工艺工作台只做旁路配置与回放，不会创建生产工单或放行。"
      type="warning"
      :closable="false"
      show-icon
    />
    <div class="toolbar-groups">
      <div class="toolbar" data-group="primary">
        <span class="toolbar-label">主操作</span>
        <el-select v-model="stationCode" style="width: 160px">
          <el-option
            v-for="item in documentState?.station_profiles || []"
            :key="item.station_code"
            :label="item.station_code"
            :value="item.station_code"
          />
        </el-select>
        <el-select v-model="selectedSlot" style="width: 120px" @change="draw">
          <el-option v-for="slotId in Object.keys(currentStation?.slots || {})" :key="slotId" :label="slotId" :value="slotId" />
        </el-select>
        <el-select v-model="evidenceMode" style="width: 180px" @change="clearTransient">
          <el-option label="合成演示" value="synthetic_demo" />
          <el-option label="外部观察事件" value="imported_events" />
        </el-select>
        <el-tag type="info">当前来源：{{ evidenceMode === "synthetic_demo" ? "合成演示，不是现场录像" : "外部观察事件" }}</el-tag>
        <el-button @click="validate">校验配置</el-button>
        <el-button type="primary" @click="replay">回放本站</el-button>
      </div>
      <div class="toolbar" data-group="draft">
        <span class="toolbar-label">草稿与修订</span>
        <el-select
          :model-value="currentDraftId ?? undefined"
          placeholder="打开已保存草稿"
          style="width: 220px"
          @change="(id: number) => openDraft(id)"
        >
          <el-option v-for="item in drafts" :key="item.id" :label="`${item.name} · ${item.revision}`" :value="item.id" />
        </el-select>
        <el-button :disabled="!canEdit" type="success" @click="saveDraft">保存修订</el-button>
        <el-select v-model="compareRevision" placeholder="历史修订" style="width: 160px">
          <el-option v-for="item in currentHistory" :key="item.revision" :label="item.revision" :value="item.revision" />
        </el-select>
        <el-button @click="compareWithHistory">比较差异</el-button>
        <el-button :disabled="!canEdit" @click="restoreHistory">恢复为新修订</el-button>
      </div>
      <div class="toolbar" data-group="preset">
        <span class="toolbar-label">预设与复制</span>
        <el-button @click="loadDemo">载入双工位样例</el-button>
        <el-button @click="loadPreset('assembly')">通用精密组装骨架</el-button>
        <el-button @click="loadPreset('packaging')">多层多SKU包装骨架</el-button>
        <el-button :disabled="!canEdit" @click="copyStation">复制工位</el-button>
      </div>
    </div>
    <el-input
      v-if="evidenceMode === 'imported_events'"
      v-model="importedPayload"
      type="textarea"
      :rows="4"
      placeholder='粘贴 {"identity": {...}, "events": [...]}，用于独立复核'
    />
    <div v-if="currentStation && canEdit" class="toolbar calibration">
      <label class="upload">加载底图或视频<input type="file" accept="image/png,image/jpeg,video/mp4" :disabled="busy" @change="loadImage" /></label>
      <el-input v-model.trim="currentStation.source" placeholder="采集源" aria-label="采集源" :disabled="!canEdit" @input="invalidateCalibration(); markDirty()" />
      <el-input v-model.trim="currentStation.camera_id" placeholder="相机编号" aria-label="相机编号" :disabled="!canEdit" @input="invalidateCalibration(); markDirty()" />
      <el-switch v-model="zoneMode" active-text="禁止区" inactive-text="槽位" />
      <el-select
        :model-value="currentStation.carrier?.mode || 'fixed'"
        style="width: 180px"
        @change="applyCarrierMode"
        aria-label="载体模式"
      >
        <el-option label="固定治具" value="fixed" />
        <el-option label="ArUco 基准码跟随" value="fiducial" />
        <el-option label="包装盒外框跟随" value="contour" />
      </el-select>
      <el-checkbox v-model="moveMode">移动已有区域</el-checkbox>
      <el-button v-if="Object.keys(currentStation.forbidden_zones || {}).length"
        @click="currentStation.forbidden_zones = {}; invalidateCalibration(); draw()">清空禁止区</el-button>
      <el-checkbox v-if="baseImage && hasLegalSlots" v-model="regionsConfirmed">已核对底图区域</el-checkbox>
      <el-button type="primary" :loading="busy" :disabled="!canCalibrate"
        @click="calibrate">完成本站标定</el-button>
      <span v-if="baseImage">{{ baseImage.naturalWidth }} × {{ baseImage.naturalHeight }}</span>
    </div>
    <p v-if="unsavedHint">{{ unsavedHint }}</p>
    <p v-if="!canEdit">当前账号只读，表单、画布与快捷操作均不可写入。</p>
    <div class="layout" :class="{ 'is-collapsed': rightCollapsed }">
      <aside class="step-tree">
        <h3>工艺步骤</h3>
        <button
          v-for="step in documentState?.process.steps || []"
          :key="String(step.step_id)"
          type="button"
          class="step-item"
          :class="{ 'is-active': String(step.step_id) === selectedStepId, 'is-gap': highlightedGap.includes(String(step.step_id || '')) }"
          @click="selectStep(step)"
        >
          <strong>{{ step.step_id }}</strong>
          <span>{{ step.capability }} · {{ step.slot_id || "未绑定区域" }}</span>
          <small>前置 {{ Array.isArray(step.depends_on) ? step.depends_on.join(", ") : "无" }}</small>
        </button>
      </aside>
      <MediaStage source-label="画面来源待核对">
        <canvas
          ref="canvasRef"
          width="640"
          height="360"
          @pointerdown="onPointerDown"
          @pointerup="onPointerUp"
          @pointercancel="drag.active = false"
        />
      </MediaStage>
      <aside v-if="!rightCollapsed" class="inspector">
        <button type="button" @click="rightCollapsed = true">收起属性</button>
        <el-tabs v-model="inspectorTab">
          <el-tab-pane label="属性" name="props">
            <div v-if="documentState" class="toolbar">
              <el-select v-model="selectedStepId" placeholder="编辑步骤能力" style="width: 180px" :disabled="!canEdit">
                <el-option v-for="step in documentState.process.steps" :key="String(step.step_id)" :label="String(step.step_id)" :value="String(step.step_id)" />
              </el-select>
              <template v-for="step in documentState.process.steps" :key="String(step.step_id)">
                <template v-if="String(step.step_id) === selectedStepId">
                  <el-select v-model="step.capability" style="width: 140px" :disabled="!canEdit" @change="markDirty">
                    <el-option label="place" value="place" />
                    <el-option label="state_change" value="state_change" />
                    <el-option label="ocr_verify" value="ocr_verify" />
                    <el-option label="weigh" value="weigh" />
                    <el-option label="inspect" value="inspect" />
                  </el-select>
                  <el-input v-if="step.capability === 'state_change'" v-model="step.from_state" placeholder="from_state" style="width: 120px" :disabled="!canEdit" />
                  <el-input v-if="step.capability === 'state_change'" v-model="step.to_state" placeholder="to_state" style="width: 120px" :disabled="!canEdit" />
                  <el-input v-if="step.capability === 'ocr_verify'" :model-value="formatParam(step.expected_text)" placeholder="expected_text 或 $param" style="width: 180px" :disabled="!canEdit" @update:model-value="(value: string) => { step.expected_text = value.startsWith('$param:') ? { $param: value.slice(7) } : value; }" />
                  <el-input v-if="step.capability === 'weigh'" v-model="step.unit" placeholder="g/kg" style="width: 80px" :disabled="!canEdit" />
                  <span v-if="step.capability === 'weigh'">{{ formatParam(step.min_weight) }} ~ {{ formatParam(step.max_weight) }}</span>
                  <el-select
                    v-if="variantParamNames.length"
                    placeholder="绑定 $param"
                    style="width: 180px"
                    :disabled="!canEdit"
                    @change="(name: string) => { if (name) step.part_no = { $param: name }; }"
                  >
                    <el-option v-for="name in variantParamNames" :key="name" :label="`$param:${name}`" :value="name" />
                  </el-select>
                </template>
              </template>
            </div>
            <h3>缺口</h3>
            <el-empty v-if="!gaps.length" description="尚未发现缺口" />
            <ul v-else class="gap-list">
              <li v-for="item in gaps" :key="item.path + item.reason">
                <button type="button" class="gap-item" :class="{ 'is-active': highlightedGap === item.path }" @click="locateGap(item)">
                  {{ item.path }}：{{ item.reason }}
                </button>
              </li>
            </ul>
            <p v-if="currentStation?.needs_recalibration || (currentStation?.requires_calibration && !currentStation.calibration)">
              本站须提供与本站采集源、相机和区域一致的标定记录后才能就绪。客户端待标定标志不能代替标定证据。
            </p>
            <p v-if="currentStation?.calibration" :title="currentStation.calibration.revision">当前标定版本 {{ currentStation.calibration.revision?.slice(0,12) }}，采集源 {{ currentStation.calibration.source }}。</p>
          </el-tab-pane>
          <el-tab-pane label="层级换型" name="variant">
            <h3>层级 layers</h3>
            <JsonCodeViewer :value="documentState?.process.layers || []" />
            <h3>换型 variant_schema</h3>
            <JsonCodeViewer :value="documentState?.process.variant_schema || {}" />
            <el-input v-model="variantParamsText" type="textarea" :rows="3" placeholder='回放 variant_params，例如 {"adapter_pn":"ADAPTER_EU"}' />
          </el-tab-pane>
          <el-tab-pane label="版本对比" name="diff">
            <JsonCodeViewer v-if="diffResult" :value="diffResult" />
            <el-empty v-else description="尚未比较历史修订" />
          </el-tab-pane>
        </el-tabs>
      </aside>
      <button v-else type="button" @click="rightCollapsed = false">展开属性</button>
    </div>
    <el-card v-if="report" class="report">
      <template #header>
        旁路结果 {{ report.result }} · 放行 {{ report.release_allowed ? "是" : "否" }} · 来源 {{ report.evidence_source }}
      </template>
      <p v-for="hint in (report.operator_hints as string[] || [])" :key="hint">{{ hint }}</p>
      <JsonCodeViewer v-if="reportReviews.failures.length" :value="reportReviews.failures" />
      <template v-if="!reportReviews.failures.length && reportReviews.reviews.length">
        <p>待复核项</p>
        <JsonCodeViewer :value="reportReviews.reviews" />
      </template>
    </el-card>
    <ActionConfirmDialog
      v-model="leaveOpen"
      title="未保存修改"
      target="当前工艺草稿"
      impact="离开将丢弃本页尚未保存的修改。"
      confirm-label="仍要离开"
      @confirm="confirmLeave"
    />
  </div>
</template>

<style scoped>
.workbench { display: flex; flex-direction: column; gap: 16px; }
.toolbar-groups { display: grid; gap: 8px; }
.toolbar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.toolbar-label { font-size: 12px; color: var(--sop-text-secondary); min-width: 72px; }
.gap-list { list-style: none; margin: 0; padding: 0; display: grid; gap: 6px; }
.gap-item { width: 100%; text-align: left; padding: 8px; border: 1px solid var(--sop-border); border-radius: var(--sop-radius-ctrl); background: var(--sop-bg-panel); cursor: pointer; }
.gap-item.is-active, .step-item.is-gap { border-color: var(--sop-review); background: var(--sop-review-soft); }
.layout { display: grid; grid-template-columns: 248px minmax(0, 1fr) 304px; gap: 16px; align-items: start; }
.layout.is-collapsed { grid-template-columns: 248px minmax(0, 1fr) auto; }
.layout > * { min-width: 0; overflow-wrap: anywhere; }
.step-tree, .inspector { display: grid; gap: 8px; }
.step-item { display: grid; gap: 2px; text-align: left; padding: 8px; border: 1px solid var(--sop-border); border-radius: var(--sop-radius-ctrl); background: var(--sop-bg-panel); cursor: pointer; }
.step-item.is-active { border-color: var(--sop-primary); background: var(--sop-primary-soft); }
.calibration { align-items: center; }
.calibration .el-input { width: 160px; }
.upload { position: relative; border: 1px solid var(--el-border-color); padding: 6px 12px; background: white; border-radius: 4px; color: var(--el-color-primary); }
.upload input { position: absolute; inset: 0; width: 100%; opacity: 0; cursor: pointer; }
.upload:focus-within { outline: 2px solid var(--el-color-primary); }
canvas { width: 100%; height: auto; max-width: 100%; object-fit: contain; border-radius: 8px; cursor: crosshair; background: #111827; touch-action: none; }
@media (max-width: 980px) { .layout, .layout.is-collapsed { grid-template-columns: minmax(0, 1fr); } }
.report pre { white-space: pre-wrap; }
</style>
