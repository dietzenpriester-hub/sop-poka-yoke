<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import { workflowApi, type WorkflowDocument, type WorkflowDraftSummary } from "@/api/workflow";
import { getJwtRole } from "@/utils/jwt";
import { STORAGE_TOKEN_KEY } from "@/utils/constants";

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
const busy = ref(false);
const drawn = ref(false);
const regionsConfirmed = ref(false);
let imageRequest = 0;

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

const currentHistory = computed(() => {
  const draft = drafts.value.find((item) => item.id === currentDraftId.value);
  return draft?.history || [];
});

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

async function loadDemo() {
  loading.value = true;
  try {
    const { data } = await workflowApi.demo();
    documentState.value = data;
    currentDraftId.value = null;
    currentRevision.value = "";
    evidenceMode.value = "synthetic_demo";
    syncStationSelection(data.station_profiles[0]?.station_code);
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
    const { data } = await workflowApi.replay(
      documentState.value,
      stationCode.value,
      identity,
      events,
      evidenceMode.value,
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
  const rect = canvasRef.value.getBoundingClientRect();
  drag.active = true;
  drag.x1 = (event.clientX - rect.left) / rect.width;
  drag.y1 = (event.clientY - rect.top) / rect.height;
  drag.x2 = drag.x1;
  drag.y2 = drag.y1;
}

function onPointerUp(event: PointerEvent) {
  if (!drag.active || !canvasRef.value || !currentStation.value) return;
  const rect = canvasRef.value.getBoundingClientRect();
  drag.x2 = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
  drag.y2 = Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height));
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
  else if (zoneMode.value) {
    const zones = currentStation.value.forbidden_zones ??= {};
    let n = 1;
    while (`zone-${n}` in zones) n++;
    zones[`zone-${n}`] = [x1,y1,x2,y2];
  } else if (selectedSlot.value) {
    currentStation.value.slots[selectedSlot.value] = [x1, y1, x2, y2];
    drawn.value = true;
  }
  if (currentStation.value.calibration || baseImage.value) invalidateCalibration();
  clearTransient();
  draw();
}

watch([stationCode, documentState], () => {
  resetImage();
  onStationChange();
});

onMounted(async () => {
  await refreshDrafts();
  const lastId = sessionStorage.getItem("workflow-draft-id");
  if (lastId) {
    await openDraft(Number(lastId));
    return;
  }
  await loadDemo();
});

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
    <div class="toolbar">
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
      <el-button @click="loadDemo">载入双工位样例</el-button>
      <el-button @click="validate">校验配置</el-button>
      <el-button type="primary" @click="replay">回放本站</el-button>
      <el-button :disabled="!canEdit" @click="copyStation">复制工位</el-button>
      <el-button :disabled="!canEdit" type="success" @click="saveDraft">保存修订</el-button>
    </div>
    <div class="toolbar">
      <el-select v-model="evidenceMode" style="width: 180px" @change="clearTransient">
        <el-option label="合成演示" value="synthetic_demo" />
        <el-option label="外部观察事件" value="imported_events" />
      </el-select>
      <el-tag type="info">当前来源：{{ evidenceMode === "synthetic_demo" ? "合成演示，不是现场录像" : "外部观察事件" }}</el-tag>
      <el-select
        :model-value="currentDraftId ?? undefined"
        placeholder="打开已保存草稿"
        style="width: 220px"
        @change="(id: number) => openDraft(id)"
      >
        <el-option v-for="item in drafts" :key="item.id" :label="`${item.name} · ${item.revision}`" :value="item.id" />
      </el-select>
      <el-select v-model="compareRevision" placeholder="历史修订" style="width: 160px">
        <el-option v-for="item in currentHistory" :key="item.revision" :label="item.revision" :value="item.revision" />
      </el-select>
      <el-button @click="compareWithHistory">比较差异</el-button>
      <el-button :disabled="!canEdit" @click="restoreHistory">恢复为新修订</el-button>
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
      <el-input v-model.trim="currentStation.source" placeholder="采集源" aria-label="采集源" @input="invalidateCalibration" />
      <el-input v-model.trim="currentStation.camera_id" placeholder="相机编号" aria-label="相机编号" @input="invalidateCalibration" />
      <el-switch v-model="zoneMode" active-text="禁止区" inactive-text="槽位" />
      <el-checkbox v-model="moveMode">移动已有区域</el-checkbox>
      <el-button v-if="Object.keys(currentStation.forbidden_zones || {}).length"
        @click="currentStation.forbidden_zones = {}; invalidateCalibration(); draw()">清空禁止区</el-button>
      <el-checkbox v-if="baseImage && hasLegalSlots" v-model="regionsConfirmed">已核对底图区域</el-checkbox>
      <el-button type="primary" :loading="busy" :disabled="!canCalibrate"
        @click="calibrate">完成本站标定</el-button>
      <span v-if="baseImage">{{ baseImage.naturalWidth }} × {{ baseImage.naturalHeight }}</span>
    </div>
    <div class="layout">
      <canvas
        ref="canvasRef"
        width="640"
        height="360"
        @pointerdown="onPointerDown"
        @pointerup="onPointerUp"
        @pointercancel="drag.active = false"
      />
      <div>
        <h3>工艺步骤</h3>
        <el-table :data="documentState?.process.steps || []" size="small">
          <el-table-column prop="step_id" label="步骤" width="120" />
          <el-table-column prop="capability" label="能力" width="90" />
          <el-table-column prop="part_no" label="物料" width="70" />
          <el-table-column prop="slot_id" label="槽位" width="70" />
          <el-table-column label="前置">
            <template #default="{ row }">{{ (row.depends_on || []).join(", ") || "无" }}</template>
          </el-table-column>
        </el-table>
        <h3>缺口</h3>
        <el-empty v-if="!gaps.length" description="尚未发现缺口" />
        <ul v-else>
          <li v-for="item in gaps" :key="item.path + item.reason">{{ item.path }}：{{ item.reason }}</li>
        </ul>
        <p v-if="currentStation?.needs_recalibration || (currentStation?.requires_calibration && !currentStation.calibration)">
          本站须提供与本站采集源、相机和区域一致的标定记录后才能就绪。客户端待标定标志不能代替标定证据。
        </p>
        <p v-if="currentStation?.calibration" :title="currentStation.calibration.revision">当前标定版本 {{ currentStation.calibration.revision?.slice(0,12) }}，采集源 {{ currentStation.calibration.source }}。</p>
        <p v-if="unsavedHint">{{ unsavedHint }}</p>
        <pre v-if="diffResult">{{ JSON.stringify(diffResult, null, 2) }}</pre>
      </div>
    </div>
    <el-card v-if="report" class="report">
      <template #header>
        旁路结果 {{ report.result }} · 放行 {{ report.release_allowed ? "是" : "否" }} · 来源 {{ report.evidence_source }}
      </template>
      <p v-for="hint in (report.operator_hints as string[] || [])" :key="hint">{{ hint }}</p>
      <pre>{{ JSON.stringify(report.failures || report.reviews || [], null, 2) }}</pre>
    </el-card>
  </div>
</template>

<style scoped>
.workbench { display: flex; flex-direction: column; gap: 16px; }
.toolbar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.layout { display: grid; grid-template-columns: minmax(0, 3fr) minmax(0, 2fr); gap: 16px; align-items: start; }
.layout > div { min-width: 0; overflow-wrap: anywhere; }
.calibration { align-items: center; }
.calibration .el-input { width: 160px; }
.upload { position: relative; border: 1px solid var(--el-border-color); padding: 6px 12px; background: white; border-radius: 4px; color: var(--el-color-primary); }
.upload input { position: absolute; inset: 0; width: 100%; opacity: 0; cursor: pointer; }
.upload:focus-within { outline: 2px solid var(--el-color-primary); }
canvas { width: 100%; height: auto; border-radius: 8px; cursor: crosshair; background: #111827; touch-action: none; }
@media (max-width: 980px) { .layout { grid-template-columns: minmax(0, 1fr); } }
.report pre { white-space: pre-wrap; }
</style>
