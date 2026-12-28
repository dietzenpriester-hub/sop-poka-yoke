<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import { workflowApi, type WorkflowDocument, type WorkflowDraftSummary } from "@/api/workflow";
import { getJwtRole } from "@/utils/jwt";
import { STORAGE_TOKEN_KEY } from "@/utils/constants";

const loading = ref(false);
const documentState = ref<WorkflowDocument | null>(null);
const stationCode = ref("DEMO-A");
const selectedSlot = ref("S1");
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
  report.value = null;
  gaps.value = [];
  diffResult.value = null;
  sessionStorage.removeItem("workflow-shadow-report");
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
  Object.entries(station.slots || {}).forEach(([slotId, roi]) => {
    const [x1, y1, x2, y2] = roi;
    ctx.strokeStyle = slotId === selectedSlot.value ? "#f59e0b" : "#38bdf8";
    ctx.lineWidth = 2;
    ctx.strokeRect(x1 * canvas.width, y1 * canvas.height, (x2 - x1) * canvas.width, (y2 - y1) * canvas.height);
    ctx.fillStyle = "#e5e7eb";
    ctx.fillText(slotId, x1 * canvas.width + 6, y1 * canvas.height + 16);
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
  if (!canEdit.value || !canvasRef.value) return;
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
  drag.x2 = (event.clientX - rect.left) / rect.width;
  drag.y2 = (event.clientY - rect.top) / rect.height;
  drag.active = false;
  const x1 = Math.min(drag.x1, drag.x2);
  const y1 = Math.min(drag.y1, drag.y2);
  const x2 = Math.max(drag.x1, drag.x2);
  const y2 = Math.max(drag.y1, drag.y2);
  if (x2 - x1 < 0.02 || y2 - y1 < 0.02) return;
  currentStation.value.slots[selectedSlot.value] = [x1, y1, x2, y2];
  if (currentStation.value.calibration) {
    currentStation.value.needs_recalibration = true;
  }
  clearTransient();
  draw();
}

watch(stationCode, () => onStationChange());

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
    <div class="layout">
      <canvas
        ref="canvasRef"
        width="640"
        height="360"
        @pointerdown="onPointerDown"
        @pointerup="onPointerUp"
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
        <p v-if="currentStation?.needs_recalibration || currentStation?.requires_calibration">
          本站须提供与本站采集源、相机和区域一致的标定记录后才能就绪。客户端待标定标志不能代替标定证据。
        </p>
        <p v-if="currentStation?.calibration">当前标定版本 {{ currentStation.calibration.revision }}，采集源 {{ currentStation.calibration.source }}。</p>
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
.layout { display: grid; grid-template-columns: 640px 1fr; gap: 16px; }
canvas { width: 640px; height: 360px; border-radius: 8px; cursor: crosshair; background: #111827; }
.report pre { white-space: pre-wrap; }
</style>
