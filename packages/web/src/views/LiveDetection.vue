<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted, watch } from "vue";
import { ElMessage } from "element-plus";
import {
  VideoPause,
  VideoPlay,
  Refresh,
  Plus,
  Link,
  Check,
  Close,
  Warning,
  Loading,
  Connection,
} from "@element-plus/icons-vue";
import { stationApi, type StationItem } from "@/api/station";
import { workorderApi, type WorkOrderItem } from "@/api/workorder";
import { sopApi, type SOPTemplate } from "@/api/sop";
import { replayApi } from "@/api/replay";
import { useStationWebSocket } from "@/composables/useWebSocket";
import { parseErrorMsg } from "@/utils/httpError";

interface StepDetection {
  vlmAction: string;
  vlmConfidence: number;
  vlmMatches: boolean;
  yoloObjects: string[];
  timestamp: string;
  snapshot: string;
}

interface StepInfo {
  index: number;
  name: string;
  status: "pending" | "active" | "ok" | "ng" | "timeout";
  detection: StepDetection | null;
}

interface SopStatus {
  type: string;
  station_id: string;
  timestamp: string;
  work_order_sn: string;
  run_id?: string;
  sop_name: string;
  total_steps: number;
  step_names: string[];
  current_step_index: number;
  current_step_name: string;
  status: string;
  event: string;
  vlm_action: string;
  vlm_confidence: number;
  vlm_matches: boolean;
  yolo_objects: string[];
  snapshot: string;
}

const stations = ref<StationItem[]>([]);
const selectedStationId = ref("");
const loading = ref(false);
const workorderLoading = ref(false);
const creatingWorkorder = ref(false);
const startingWorkorder = ref(false);
const monitoring = ref(false);

const runningWorkorders = ref<WorkOrderItem[]>([]);
const templates = ref<SOPTemplate[]>([]);
const selectedWorkorderId = ref<number | null>(null);
const newWorkorderSn = ref("");
const selectedTemplateId = ref<number | null>(null);

const snapshotSrc = ref("");
// 边缘端 MJPEG 需要短时票据；票据 5 分钟过期，按 4 分钟提前续签。
const streamTicket = ref("");
const streamError = ref(false);
let streamTicketTimer: number | undefined;
let streamRetryTimer: number | undefined;
const streamSrc = computed(() =>
  streamTicket.value ? `/mjpeg/stream?ticket=${encodeURIComponent(streamTicket.value)}` : "",
);
const sopStatus = ref<SopStatus | null>(null);
const latestVlm = ref<{ action: string; confidence: number; matches: boolean; timestamp: string } | null>(null);
const detectionCount = ref(0);
const yoloObjects = ref<string[]>([]);
const eventLog = ref<{ time: string; text: string; type: "info" | "success" | "warning" | "danger" }[]>([]);
const lastUpdateTime = ref("");

const steps = ref<StepInfo[]>([]);
let _loadedSopName = "";
let _displayRunId = "";
const _retiredRunIds = new Set<string>();

const selectedStation = computed(() => {
  return stations.value.find((s) => (s.edge_device_id || String(s.id)) === selectedStationId.value) || null;
});

const selectedWorkorder = computed(() => {
  return runningWorkorders.value.find((w) => w.id === selectedWorkorderId.value) || null;
});

const templateNameById = computed(() => {
  const m = new Map<number, string>();
  for (const t of templates.value) {
    m.set(t.id, `${t.name} v${t.version}`);
  }
  return m;
});

const canCreateWorkorder = computed(() => {
  return Boolean(selectedStation.value && newWorkorderSn.value.trim() && selectedTemplateId.value && !monitoring.value);
});

const canStartMonitoring = computed(() => {
  if (!selectedStation.value || monitoring.value || startingWorkorder.value) return false;
  if (selectedWorkorderId.value) return true;
  return Boolean(newWorkorderSn.value.trim() && selectedTemplateId.value);
});

function handleWsMessage(data: unknown) {
  if (!data || typeof data !== "object") return;
  const envelope = data as Record<string, unknown>;
  // 服务端将检测数据包在 payload 内，兼容直接发送的旧消息。
  const msg = envelope.payload && typeof envelope.payload === "object"
    ? { ...envelope, ...envelope.payload as Record<string, unknown> }
    : envelope;

  if (typeof msg.run_id === "string" && _retiredRunIds.has(msg.run_id)) return;
  if (typeof msg.run_id === "string" && msg.run_id && msg.run_id !== _displayRunId) {
    // 离线步骤补传不能切换实时画面的执行对象。
    if (msg.type !== "sop_status" && typeof msg.detect_count !== "number") return;
    if (_displayRunId) _retiredRunIds.add(_displayRunId);
    _displayRunId = msg.run_id;
    steps.value = [];
    latestVlm.value = null;
    sopStatus.value = null;
    snapshotSrc.value = "";
    yoloObjects.value = [];
    detectionCount.value = 0;
    _loadedSopName = "";
  }

  // 推理结果与状态心跳分别发送；保留最近一次结果，不让空心跳覆盖它。
  if (typeof msg.vlm_action === "string" && msg.vlm_action) {
    latestVlm.value = {
      action: msg.vlm_action,
      confidence: typeof msg.vlm_confidence === "number" ? msg.vlm_confidence : 0,
      matches: msg.vlm_matches === true,
      timestamp: String(msg.timestamp || ""),
    };
  }

  if (msg.type === "sop_status" || (msg.payload && (msg.payload as Record<string, unknown>).type === "sop_status")) {
    const status = (msg.type === "sop_status" ? msg : msg.payload) as SopStatus;
    sopStatus.value = status;
    lastUpdateTime.value = status.timestamp;

    if (status.snapshot) {
      snapshotSrc.value = `data:image/jpeg;base64,${status.snapshot}`;
    }

    if (status.total_steps > 0 && steps.value.length !== status.total_steps) {
      steps.value = Array.from({ length: status.total_steps }, (_, i) => ({
        index: i,
        name: status.step_names?.[i] || `步骤 ${i + 1}`,
        status: "pending" as const,
        detection: null,
      }));
    } else if (status.step_names?.length && status.sop_name !== _loadedSopName) {
      // SOP 切换时用新的步骤名更新
      status.step_names.forEach((name, i) => {
        if (i < steps.value.length) steps.value[i].name = name;
      });
    }
    if (status.sop_name) _loadedSopName = status.sop_name;
    for (const s of steps.value) {
      if (s.index < status.current_step_index) {
        if (s.status === "pending" || s.status === "active") s.status = "ok";
      } else if (s.index === status.current_step_index) {
        if (s.status === "pending") s.status = "active";
      }
    }

    if (status.current_step_name && status.current_step_index < steps.value.length) {
      steps.value[status.current_step_index].name = status.current_step_name;
    }

    const curStep = steps.value[status.current_step_index];
    if (curStep) {
      curStep.detection = {
        vlmAction: status.vlm_action || "",
        vlmConfidence: status.vlm_confidence || 0,
        vlmMatches: status.vlm_matches || false,
        yoloObjects: status.yolo_objects || [],
        timestamp: status.timestamp,
        snapshot: status.snapshot || "",
      };
    }

    if (status.event === "step_ok") {
      const idx = status.current_step_index;
      if (idx > 0 && idx - 1 < steps.value.length) {
        steps.value[idx - 1].status = "ok";
      }
      addEvent("success", `步骤 ${idx} 完成`);
    } else if (status.event === "step_ng") {
      if (status.current_step_index < steps.value.length) {
        steps.value[status.current_step_index].status = "ng";
      }
      addEvent("danger", `步骤 ${status.current_step_index + 1} NG`);
    } else if (status.event === "complete") {
      addEvent("warning", "作业步骤已结束，质量结论请查看工单检验状态");
    }

    yoloObjects.value = status.yolo_objects || [];
  }

  const snap = (msg.snapshot as string) || (msg.payload as Record<string, unknown>)?.snapshot as string;
  if (snap && !snapshotSrc.value.includes(snap.slice(0, 20))) {
    snapshotSrc.value = `data:image/jpeg;base64,${snap}`;
  }
  if (typeof msg.detect_count === "number") {
    detectionCount.value = msg.detect_count as number;
  }
  if (Array.isArray(msg.unique_classes)) {
    yoloObjects.value = msg.unique_classes as string[];
  }
}

const { ready: wsReady } = useStationWebSocket(selectedStationId, handleWsMessage);

function addEvent(type: "info" | "success" | "warning" | "danger", text: string) {
  const now = new Date().toLocaleTimeString("zh-CN");
  eventLog.value.unshift({ time: now, text, type });
  if (eventLog.value.length > 50) eventLog.value.length = 50;
}

async function loadStations() {
  loading.value = true;
  try {
    const [stationRes, templateRes] = await Promise.all([stationApi.list(), sopApi.list()]);
    stations.value = stationRes.data;
    templates.value = templateRes.data;
    if (selectedStation.value) {
      await loadRunningWorkorders();
    }
  } catch (e: unknown) {
    ElMessage.error(parseErrorMsg(e, "加载工位或 SOP 模板失败"));
  } finally {
    loading.value = false;
  }
}

async function loadRunningWorkorders(autoSelect = true) {
  const station = selectedStation.value;
  runningWorkorders.value = [];
  selectedWorkorderId.value = null;
  if (!station) return;

  workorderLoading.value = true;
  try {
    const { data } = await workorderApi.list({
      station_id: station.id,
      status: "running",
      limit: 100,
    });
    runningWorkorders.value = data.items;
    if (autoSelect && data.items.length > 0) {
      selectedWorkorderId.value = data.items[0].id;
    }
  } catch (e: unknown) {
    ElMessage.error(parseErrorMsg(e, "加载运行中工单失败"));
  } finally {
    workorderLoading.value = false;
  }
}

function workorderLabel(wo: WorkOrderItem) {
  const templateName = wo.sop_template_id ? templateNameById.value.get(wo.sop_template_id) || `模板 #${wo.sop_template_id}` : "未绑定 SOP";
  return `${wo.sn} · ${templateName}`;
}

function resetMonitorState() {
  latestVlm.value = null;
  eventLog.value = [];
  steps.value = [];
  sopStatus.value = null;
  snapshotSrc.value = "";
  yoloObjects.value = [];
  detectionCount.value = 0;
  lastUpdateTime.value = "";
  _loadedSopName = "";
}

async function createAndBindWorkorder(showMessage = true): Promise<WorkOrderItem | null> {
  const station = selectedStation.value;
  const sn = newWorkorderSn.value.trim();
  const templateId = selectedTemplateId.value || undefined;
  if (!station) {
    ElMessage.warning("请先选择工位");
    return null;
  }
  if (!sn) {
    ElMessage.warning("请填写新工单 SN");
    return null;
  }
  if (!templateId) {
    ElMessage.warning("请选择 SOP 模板");
    return null;
  }

  creatingWorkorder.value = true;
  try {
    const { data } = await workorderApi.create({
      sn,
      station_id: station.id,
      sop_template_id: templateId,
    });
    runningWorkorders.value = [data, ...runningWorkorders.value.filter((w) => w.id !== data.id)];
    selectedWorkorderId.value = data.id;
    newWorkorderSn.value = "";
    if (showMessage) ElMessage.success("工单已创建并绑定");
    return data;
  } catch (e: unknown) {
    ElMessage.error(parseErrorMsg(e, "创建工单失败"));
    return null;
  } finally {
    creatingWorkorder.value = false;
  }
}

async function refreshStreamTicket() {
  try {
    const { data } = await replayApi.getStreamTicket();
    if (!monitoring.value) return;
    streamTicket.value = data.ticket;
    const renewAfterMs = Math.max((data.expires_in - 60) * 1000, 30_000);
    window.clearTimeout(streamTicketTimer);
    streamTicketTimer = window.setTimeout(() => {
      if (monitoring.value) void refreshStreamTicket();
    }, renewAfterMs);
  } catch (e: unknown) {
    if (!monitoring.value) return;
    streamTicket.value = "";
    addEvent("warning", parseErrorMsg(e, "获取实时画面票据失败"));
    handleStreamError();
  }
}

function handleStreamError() {
  if (!monitoring.value) return;
  streamError.value = true;
  streamTicket.value = "";
  window.clearTimeout(streamTicketTimer);
  window.clearTimeout(streamRetryTimer);
  streamRetryTimer = window.setTimeout(() => {
    if (monitoring.value) void refreshStreamTicket();
  }, 3000);
}

function handleStreamLoaded() {
  streamError.value = false;
  window.clearTimeout(streamRetryTimer);
}

function releaseStreamTicket() {
  window.clearTimeout(streamTicketTimer);
  window.clearTimeout(streamRetryTimer);
  streamTicketTimer = undefined;
  streamRetryTimer = undefined;
  streamTicket.value = "";
  streamError.value = false;
}

async function startMonitoring() {
  const station = selectedStation.value;
  if (!station) {
    ElMessage.warning("请先选择工位");
    return;
  }

  let wo = selectedWorkorder.value;
  let createdNow = false;
  if (!wo) {
    wo = await createAndBindWorkorder(false);
    createdNow = Boolean(wo);
  }
  if (!wo) {
    ElMessage.warning("请先选择运行中工单，或新建工单后再开始监控");
    return;
  }

  startingWorkorder.value = true;
  try {
    if (!createdNow) {
      await workorderApi.start(wo.id);
    }
    resetMonitorState();
    monitoring.value = true;
    await refreshStreamTicket();
    addEvent("success", `${createdNow ? "创建并绑定" : "绑定"}工单 ${wo.sn}`);
    addEvent("info", `开始监控工位 ${station.edge_device_id || station.id}`);
  } catch (e: unknown) {
    ElMessage.error(parseErrorMsg(e, "下发工单到边缘端失败"));
  } finally {
    startingWorkorder.value = false;
  }
}

function stopMonitoring() {
  monitoring.value = false;
  releaseStreamTicket();
  addEvent("info", "停止监控");
}

const shadowHints = computed(() => {
  try {
    const raw = sessionStorage.getItem("workflow-shadow-report");
    if (!raw) return [] as string[];
    const report = JSON.parse(raw) as { operator_hints?: string[]; result?: string };
    return report.operator_hints || [];
  } catch {
    return [] as string[];
  }
});

const progressPercent = computed(() => {
  if (!sopStatus.value || sopStatus.value.total_steps === 0) return 0;
  return Math.round((sopStatus.value.current_step_index / sopStatus.value.total_steps) * 100);
});

const statusColor = computed(() => {
  if (!sopStatus.value) return wsReady.value ? "#909399" : "#f56c6c";
  switch (sopStatus.value.status) {
    case "running": return "#409eff";
    case "complete":
    case "completed": return "#e6a23c";
    case "timeout": return "#e6a23c";
    case "error": return "#f56c6c";
    default: return "#909399";
  }
});

const statusText = computed(() => {
  if (!sopStatus.value) return wsReady.value ? "等待 SOP" : "连接中";
  switch (sopStatus.value.status) {
    case "running": return "检测中";
    case "complete":
    case "completed": return "作业结束，待核对检验状态";
    case "timeout": return "超时";
    case "error": return "异常";
    default: return sopStatus.value.status;
  }
});

const sopEmptyDescription = computed(() => {
  if (!wsReady.value) return "正在连接实时消息...";
  if (!monitoring.value) return "请先选择工位并开始监控";
  return "已连接，等待工单或 SOP 状态...";
});

const confidenceColor = computed(() => {
  if (!latestVlm.value) return "";
  const c = latestVlm.value.confidence;
  if (c >= 0.8) return "#67c23a";
  if (c >= 0.5) return "#e6a23c";
  return "#f56c6c";
});

watch(selectedStationId, () => {
  if (monitoring.value) return;
  selectedWorkorderId.value = null;
  newWorkorderSn.value = "";
  selectedTemplateId.value = null;
  loadRunningWorkorders();
});

watch(selectedWorkorderId, (id) => {
  const wo = runningWorkorders.value.find((item) => item.id === id);
  if (wo?.sop_template_id) {
    selectedTemplateId.value = wo.sop_template_id;
  }
});

onMounted(() => {
  loadStations();
});

onUnmounted(() => {
  monitoring.value = false;
  releaseStreamTicket();
});
</script>

<template>
  <div class="live-detection">
    <div class="page-header">
      <h2>实时作业检测</h2>
      <div class="page-header-actions">
        <el-tag
          :type="wsReady ? 'success' : 'danger'"
          effect="dark"
          round
          size="small"
        >
          <span class="ws-dot" :class="{ online: wsReady }" />
          {{ wsReady ? "消息服务已连接" : "消息服务未连接" }}
        </el-tag>
      </div>
    </div>

    <el-alert
      v-if="shadowHints.length"
      type="info"
      :closable="false"
      show-icon
      title="通用旁路纠正提示（非正式放行）"
    >
      <p v-for="hint in shadowHints" :key="hint">{{ hint }}</p>
    </el-alert>

    <!-- 工位选择与控制 -->
    <el-card class="control-bar" shadow="never">
      <div class="control-row">
        <div class="control-left">
          <el-select
            v-model="selectedStationId"
            placeholder="选择工位"
            :disabled="monitoring"
            style="width: 220px"
          >
            <el-option
              v-for="s in stations"
              :key="s.id"
              :label="`${s.name} (${s.edge_device_id || s.line_id || '—'})`"
              :value="s.edge_device_id || String(s.id)"
            />
          </el-select>
          <el-select
            v-model="selectedWorkorderId"
            placeholder="选择运行中工单"
            :disabled="monitoring || !selectedStationId"
            :loading="workorderLoading"
            filterable
            clearable
            style="width: 300px"
          >
            <el-option
              v-for="wo in runningWorkorders"
              :key="wo.id"
              :label="workorderLabel(wo)"
              :value="wo.id"
            >
              <div class="workorder-option">
                <span>{{ wo.sn }}</span>
                <small>{{ wo.sop_template_id ? templateNameById.get(wo.sop_template_id) || `模板 #${wo.sop_template_id}` : "未绑定 SOP" }}</small>
              </div>
            </el-option>
          </el-select>
          <el-input
            v-model="newWorkorderSn"
            placeholder="新工单 SN"
            :disabled="monitoring || Boolean(selectedWorkorderId) || !selectedStationId"
            clearable
            style="width: 180px"
          />
          <el-select
            v-model="selectedTemplateId"
            placeholder="SOP 模板"
            :disabled="monitoring || Boolean(selectedWorkorderId) || !selectedStationId"
            filterable
            clearable
            style="width: 220px"
          >
            <el-option
              v-for="t in templates"
              :key="t.id"
              :label="`${t.name} v${t.version}`"
              :value="t.id"
            />
          </el-select>
          <el-button
            :icon="Plus"
            :disabled="!canCreateWorkorder || Boolean(selectedWorkorderId)"
            :loading="creatingWorkorder"
            @click="createAndBindWorkorder()"
          >
            创建并绑定
          </el-button>
          <el-button
            v-if="!monitoring"
            type="primary"
            :icon="VideoPlay"
            :disabled="!canStartMonitoring"
            :loading="startingWorkorder"
            @click="startMonitoring"
          >
            开始监控
          </el-button>
          <el-button
            v-else
            type="danger"
            :icon="VideoPause"
            @click="stopMonitoring"
          >
            停止监控
          </el-button>
          <el-button :icon="Refresh" @click="loadStations" :loading="loading || workorderLoading">
            刷新
          </el-button>
        </div>
        <div class="control-right">
          <el-tag v-if="selectedWorkorder" type="primary" effect="plain" class="bound-workorder-tag">
            <el-icon><Link /></el-icon>
            {{ selectedWorkorder.sn }}
          </el-tag>
          <span v-if="lastUpdateTime" class="last-update">
            最后更新: {{ lastUpdateTime }}
          </span>
        </div>
      </div>
    </el-card>

    <template v-if="monitoring">
      <el-row :gutter="16" style="margin-top: 16px">
        <!-- 左：摄像头画面 + VLM 结果 -->
        <el-col :xs="24" :lg="14">
          <el-card class="video-card" shadow="never">
            <template #header>
              <div class="card-header-row">
                <span class="card-title">摄像头实时画面</span>
                <el-tag size="small" :type="streamError ? 'warning' : 'info'">
                  {{ streamError ? "画面连接失败，正在重试" : "实时取流" }}
                </el-tag>
              </div>
            </template>
            <div class="video-container">
              <img
                v-if="monitoring && streamSrc"
                :src="streamSrc"
                class="snapshot-img"
                style="transform: scaleX(-1)"
                alt="MJPEG 实时视频"
                @error="handleStreamError"
                @load="handleStreamLoaded"
              />
              <div v-else class="video-placeholder">
                <el-icon :size="48" color="#c0c4cc"><Connection /></el-icon>
                <p>{{ streamError ? "摄像头画面连接失败，正在自动重试..." : "等待摄像头数据..." }}</p>
              </div>
            </div>

            <!-- VLM 识别结果叠加 -->
            <div v-if="sopStatus" class="vlm-overlay">
              <div class="vlm-result-row">
                <span class="vlm-label">最近一次 VLM 识别:</span>
                <span class="vlm-action">{{ latestVlm?.action || "等待推理..." }}</span>
                <small v-if="latestVlm">{{ latestVlm.timestamp }}</small>
              </div>
              <div class="vlm-result-row">
                <span class="vlm-label">置信度:</span>
                <el-progress
                  :percentage="Math.round((latestVlm?.confidence || 0) * 100)"
                  :color="confidenceColor"
                  :stroke-width="14"
                  style="flex: 1"
                />
              </div>
              <div class="vlm-result-row">
                <span class="vlm-label">匹配:</span>
                <el-tag
                  :type="!latestVlm ? 'info' : latestVlm.matches ? 'success' : 'danger'"
                  size="small"
                  effect="dark"
                >
                  <el-icon style="margin-right: 2px">
                    <component :is="!latestVlm ? Loading : latestVlm.matches ? Check : Close" />
                  </el-icon>
                  {{ !latestVlm ? "等待推理" : latestVlm.matches ? "匹配" : "不匹配" }}
                </el-tag>
              </div>
            </div>
          </el-card>

          <!-- YOLO 检测物体 -->
          <el-card class="objects-card" shadow="never" style="margin-top: 16px">
            <template #header>
              <span class="card-title">YOLO 目标检测</span>
            </template>
            <div v-if="yoloObjects.length > 0" class="object-tags">
              <el-tag
                v-for="obj in yoloObjects"
                :key="obj"
                type="info"
                effect="plain"
                size="large"
                class="object-tag"
              >
                {{ obj }}
              </el-tag>
            </div>
            <el-empty v-else description="暂无检测到物体" :image-size="40" />
            <div class="detect-count">
              累计检测: <strong>{{ detectionCount }}</strong> 次
            </div>
          </el-card>
        </el-col>

        <!-- 右：SOP 步骤进度 + 事件日志 -->
        <el-col :xs="24" :lg="10">
          <!-- SOP 总体状态 -->
          <el-card class="status-card" shadow="never">
            <template #header>
              <div class="card-header-row">
                <span class="card-title">SOP 执行状态</span>
                <el-tag :color="statusColor" effect="dark" size="small" style="color:#fff; border:none">
                  {{ statusText }}
                </el-tag>
              </div>
            </template>

            <div v-if="sopStatus" class="status-info">
              <div class="info-row">
                <span class="info-label">工单:</span>
                <span>{{ sopStatus.work_order_sn || "—" }}</span>
              </div>
              <div class="info-row">
                <span class="info-label">当前步骤:</span>
                <span class="current-step-text">
                  {{ sopStatus.current_step_index + 1 }} / {{ sopStatus.total_steps }}
                  — {{ sopStatus.current_step_name || "—" }}
                </span>
              </div>
              <el-progress
                :percentage="progressPercent"
                :stroke-width="18"
                :color="[
                  { color: '#f56c6c', percentage: 20 },
                  { color: '#e6a23c', percentage: 40 },
                  { color: '#409eff', percentage: 70 },
                  { color: '#67c23a', percentage: 100 },
                ]"
                style="margin-top: 12px"
              />
            </div>
            <el-empty v-else :description="sopEmptyDescription" :image-size="50" />
          </el-card>

          <!-- 步骤列表 + 检测详情 -->
          <el-card class="steps-card" shadow="never" style="margin-top: 16px">
            <template #header>
              <span class="card-title">步骤检测明细</span>
            </template>
            <el-scrollbar max-height="480px">
              <div v-if="steps.length > 0" class="step-list">
                <div
                  v-for="s in steps"
                  :key="s.index"
                  class="step-item-detail"
                  :class="`step-${s.status}`"
                >
                  <div class="step-header-row">
                    <div class="step-icon">
                      <el-icon v-if="s.status === 'ok'" color="#67c23a"><Check /></el-icon>
                      <el-icon v-else-if="s.status === 'ng'" color="#f56c6c"><Close /></el-icon>
                      <el-icon v-else-if="s.status === 'active'" color="#409eff" class="spin"><Loading /></el-icon>
                      <el-icon v-else-if="s.status === 'timeout'" color="#e6a23c"><Warning /></el-icon>
                      <span v-else class="step-num">{{ s.index + 1 }}</span>
                    </div>
                    <div class="step-text">
                      <span class="step-name">{{ s.name }}</span>
                      <el-tag
                        v-if="s.status !== 'pending'"
                        :type="s.status === 'ok' ? 'success' : s.status === 'ng' ? 'danger' : s.status === 'active' ? '' : 'warning'"
                        size="small"
                        style="margin-left: 8px"
                      >
                        {{ s.status === 'ok' ? '完成' : s.status === 'ng' ? 'NG' : s.status === 'active' ? '执行中' : '超时' }}
                      </el-tag>
                    </div>
                  </div>

                  <!-- 检测详情 -->
                  <div v-if="s.detection" class="step-detection">
                    <div class="det-row">
                      <span class="det-label">VLM 动作:</span>
                      <span class="det-value">{{ s.detection.vlmAction || "—" }}</span>
                    </div>
                    <div class="det-row">
                      <span class="det-label">置信度:</span>
                      <el-progress
                        :percentage="Math.round(s.detection.vlmConfidence * 100)"
                        :color="s.detection.vlmConfidence >= 0.8 ? '#67c23a' : s.detection.vlmConfidence >= 0.5 ? '#e6a23c' : '#f56c6c'"
                        :stroke-width="12"
                        style="flex: 1; margin-left: 8px"
                      />
                    </div>
                    <div class="det-row">
                      <span class="det-label">匹配:</span>
                      <el-tag :type="s.detection.vlmMatches ? 'success' : 'danger'" size="small" effect="plain">
                        {{ s.detection.vlmMatches ? "匹配" : "不匹配" }}
                      </el-tag>
                    </div>
                    <div v-if="s.detection.yoloObjects.length > 0" class="det-row">
                      <span class="det-label">检测物体:</span>
                      <div class="det-tags">
                        <el-tag
                          v-for="obj in s.detection.yoloObjects"
                          :key="obj"
                          type="info"
                          size="small"
                          effect="plain"
                        >{{ obj }}</el-tag>
                      </div>
                    </div>
                    <div class="det-row det-time">
                      <span>{{ s.detection.timestamp }}</span>
                    </div>
                  </div>
                  <div v-else-if="s.status === 'pending'" class="step-detection step-pending-hint">
                    <span>等待执行...</span>
                  </div>
                </div>
              </div>
              <el-empty v-else description="等待步骤数据..." :image-size="40" />
            </el-scrollbar>
          </el-card>

          <!-- 事件日志 -->
          <el-card class="log-card" shadow="never" style="margin-top: 16px">
            <template #header>
              <span class="card-title">事件日志</span>
            </template>
            <el-scrollbar max-height="200px">
              <div v-if="eventLog.length > 0" class="event-log">
                <div v-for="(e, i) in eventLog" :key="i" class="log-entry">
                  <span class="log-time">{{ e.time }}</span>
                  <el-tag :type="e.type" size="small" effect="plain">
                    {{ e.text }}
                  </el-tag>
                </div>
              </div>
              <el-empty v-else description="暂无事件" :image-size="30" />
            </el-scrollbar>
          </el-card>
        </el-col>
      </el-row>
    </template>

    <!-- 未开始监控 -->
    <div v-else class="idle-hint">
      <el-empty description="请选择工位并绑定工单后开始监控">
        <template #image>
          <el-icon :size="80" color="#c0c4cc"><Monitor /></el-icon>
        </template>
      </el-empty>
    </div>
  </div>
</template>

<script lang="ts">
import { Monitor } from "@element-plus/icons-vue";
export default { components: { Monitor } };
</script>

<style scoped>
.live-detection {
  max-width: 1440px;
}

.page-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 16px;
}

.page-header h2 {
  margin: 0;
  font-size: 18px;
}

.control-bar {
  border-radius: var(--sop-radius-lg, 12px);
}

.control-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.control-left {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.control-right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  justify-content: flex-end;
}

.workorder-option {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.workorder-option small {
  color: #909399;
  font-size: 12px;
}

.bound-workorder-tag {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: 260px;
}

.last-update {
  font-size: 12px;
  color: #909399;
}

.card-header-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.card-title {
  font-weight: 600;
  font-size: 14px;
}

.video-card,
.objects-card,
.status-card,
.steps-card,
.log-card {
  border-radius: var(--sop-radius-lg, 12px);
}

.video-container {
  background: #000;
  border-radius: 8px;
  overflow: hidden;
  aspect-ratio: 16 / 10;
  display: flex;
  align-items: center;
  justify-content: center;
}

.snapshot-img {
  width: 100%;
  height: 100%;
  object-fit: contain;
}

.video-placeholder {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  color: #c0c4cc;
}

.video-placeholder p {
  margin: 0;
  font-size: 14px;
}

.vlm-overlay {
  margin-top: 12px;
  background: #f5f7fa;
  border-radius: 8px;
  padding: 12px 16px;
}

.vlm-result-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 8px;
}

.vlm-result-row:last-child {
  margin-bottom: 0;
}

.vlm-label {
  font-size: 13px;
  color: #606266;
  white-space: nowrap;
  min-width: 64px;
}

.vlm-action {
  font-size: 14px;
  font-weight: 600;
  color: #303133;
}

.object-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.object-tag {
  font-size: 14px !important;
}

.detect-count {
  margin-top: 12px;
  font-size: 13px;
  color: #909399;
  text-align: right;
}

.status-info {
  padding: 4px 0;
}

.info-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
  font-size: 14px;
}

.info-label {
  color: #909399;
  min-width: 64px;
  flex-shrink: 0;
}

.current-step-text {
  font-weight: 600;
  color: #409eff;
}

.step-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.step-item {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 10px 12px;
  border-radius: 8px;
  transition: background 0.2s;
}

.step-item.step-active {
  background: rgba(64, 158, 255, 0.08);
}

.step-item.step-ok {
  background: rgba(103, 194, 58, 0.06);
}

.step-item.step-ng {
  background: rgba(245, 108, 108, 0.08);
}

.step-icon {
  width: 28px;
  height: 28px;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 50%;
  background: #f5f7fa;
  flex-shrink: 0;
}

.step-active .step-icon {
  background: rgba(64, 158, 255, 0.12);
}

.step-ok .step-icon {
  background: rgba(103, 194, 58, 0.12);
}

.step-ng .step-icon {
  background: rgba(245, 108, 108, 0.12);
}

.step-num {
  font-size: 12px;
  color: #c0c4cc;
  font-weight: 600;
}

.step-text {
  display: flex;
  align-items: center;
}

.step-item-detail {
  padding: 10px 12px;
  border-radius: 8px;
  transition: background 0.2s;
  border-bottom: 1px solid #f0f0f0;
}
.step-item-detail:last-child {
  border-bottom: none;
}
.step-item-detail.step-active {
  background: rgba(64, 158, 255, 0.08);
}
.step-item-detail.step-ok {
  background: rgba(103, 194, 58, 0.06);
}
.step-item-detail.step-ng {
  background: rgba(245, 108, 108, 0.08);
}
.step-header-row {
  display: flex;
  align-items: center;
  gap: 12px;
}
.step-detection {
  margin-top: 8px;
  margin-left: 40px;
  padding: 8px 12px;
  background: rgba(0, 0, 0, 0.02);
  border-radius: 6px;
  font-size: 13px;
}
.step-pending-hint {
  color: #c0c4cc;
  font-style: italic;
}
.det-row {
  display: flex;
  align-items: center;
  margin-bottom: 4px;
  gap: 6px;
}
.det-row:last-child {
  margin-bottom: 0;
}
.det-label {
  color: #909399;
  white-space: nowrap;
  min-width: 65px;
}
.det-value {
  color: #303133;
  font-weight: 500;
}
.det-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.det-time {
  justify-content: flex-end;
  font-size: 11px;
  color: #c0c4cc;
}

.step-name {
  font-size: 14px;
  color: #303133;
}

.spin {
  animation: spin 1.5s linear infinite;
}

@keyframes spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}

.event-log {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.log-entry {
  display: flex;
  align-items: center;
  gap: 8px;
}

.log-time {
  font-size: 12px;
  color: #c0c4cc;
  font-family: monospace;
  white-space: nowrap;
}

.idle-hint {
  margin-top: 60px;
}

.ws-dot {
  display: inline-block;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #f56c6c;
  margin-right: 4px;
  vertical-align: middle;
}

.ws-dot.online {
  background: #67c23a;
  animation: pulse 2s infinite;
}

@keyframes pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.4; }
}
</style>
