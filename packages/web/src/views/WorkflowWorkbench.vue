<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import { ElMessage } from "element-plus";
import { workflowApi, type WorkflowDocument } from "@/api/workflow";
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

const canEdit = computed(() => {
  const token = sessionStorage.getItem(STORAGE_TOKEN_KEY);
  const role = token ? getJwtRole(token) : "";
  return role === "admin" || role === "process" || role === "quality";
});

const currentStation = computed(() =>
  documentState.value?.station_profiles.find((item) => item.station_code === stationCode.value) || null,
);

function draw() {
  const canvas = canvasRef.value;
  const station = currentStation.value;
  if (!canvas || !station) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.fillStyle = "#1f2937";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  Object.entries(station.slots).forEach(([slotId, roi]) => {
    const [x1, y1, x2, y2] = roi;
    ctx.strokeStyle = slotId === selectedSlot.value ? "#f59e0b" : "#38bdf8";
    ctx.lineWidth = 2;
    ctx.strokeRect(x1 * canvas.width, y1 * canvas.height, (x2 - x1) * canvas.width, (y2 - y1) * canvas.height);
    ctx.fillStyle = "#e5e7eb";
    ctx.fillText(slotId, x1 * canvas.width + 6, y1 * canvas.height + 16);
  });
}

async function loadDemo() {
  loading.value = true;
  try {
    const { data } = await workflowApi.demo();
    documentState.value = data;
    stationCode.value = data.station_profiles[0]?.station_code || "DEMO-A";
    selectedSlot.value = Object.keys(data.station_profiles[0]?.slots || { S1: [] })[0] || "S1";
    report.value = null;
    gaps.value = [];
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
  const { data } = await workflowApi.replay(documentState.value, stationCode.value);
  report.value = data;
  sessionStorage.setItem("workflow-shadow-report", JSON.stringify(data));
}

async function saveDraft() {
  if (!documentState.value || !canEdit.value) return;
  const { data } = await workflowApi.saveDraft(documentState.value.process.id, documentState.value);
  ElMessage.success(`已保存草稿 ${data.revision}，未启用`);
}

async function copyStation() {
  if (!documentState.value || !canEdit.value) return;
  const { data } = await workflowApi.copyStation(documentState.value, stationCode.value);
  documentState.value = data;
  ElMessage.success("已复制工位配置，请重新框选区域");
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
  draw();
}

onMounted(loadDemo);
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
      <el-select v-model="stationCode" style="width: 160px" @change="draw">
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
      <el-button type="primary" @click="replay">回放本站正常件</el-button>
      <el-button :disabled="!canEdit" @click="copyStation">复制工位</el-button>
      <el-button :disabled="!canEdit" type="success" @click="saveDraft">保存修订</el-button>
    </div>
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
      </div>
    </div>
    <el-card v-if="report" class="report">
      <template #header>旁路结果 {{ report.result }} · 放行 {{ report.release_allowed ? "是" : "否" }}</template>
      <p v-for="hint in (report.operator_hints as string[] || [])" :key="hint">{{ hint }}</p>
      <pre>{{ JSON.stringify(report.failures || report.reviews || [], null, 2) }}</pre>
    </el-card>
  </div>
</template>

<style scoped>
.workbench { display: flex; flex-direction: column; gap: 16px; }
.toolbar { display: flex; flex-wrap: wrap; gap: 8px; }
.layout { display: grid; grid-template-columns: 640px 1fr; gap: 16px; }
canvas { width: 640px; height: 360px; border-radius: 8px; cursor: crosshair; background: #111827; }
.report pre { white-space: pre-wrap; }
</style>
