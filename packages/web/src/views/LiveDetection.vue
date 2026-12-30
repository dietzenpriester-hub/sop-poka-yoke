<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import { useRoute } from "vue-router";
import { ElMessage } from "element-plus";
import PageShell from "@/components/system/PageShell.vue";
import MediaStage from "@/components/system/MediaStage.vue";
import ActionConfirmDialog from "@/components/system/ActionConfirmDialog.vue";
import StatusPill from "@/components/system/StatusPill.vue";
import StationSwitchPanel from "@/components/live/StationSwitchPanel.vue";
import StationPickPanel from "@/components/live/StationPickPanel.vue";
import CreateOrderPanel from "@/components/live/CreateOrderPanel.vue";
import LiveStepTimeline from "@/components/live/LiveStepTimeline.vue";
import LiveEventConsole from "@/components/live/LiveEventConsole.vue";
import { sopApi, type SOPTemplate } from "@/api/sop";
import { workorderApi } from "@/api/workorder";
import { useStationWebSocket } from "@/composables/useWebSocket";
import { useStationContext } from "@/composables/useStationContext";
import { useWorkOrderSession } from "@/composables/useWorkOrderSession";
import { useMjpegStream } from "@/composables/useMjpegStream";
import { parseErrorMsg } from "@/utils/httpError";
import { isValidWorkorderSn, WORKORDER_SN_ERROR } from "@/utils/workorderSn";
import type { StationItem } from "@/api/station";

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
  completed_indices?: number[];
}

const route = useRoute();
const stationCtx = useStationContext();
const session = useWorkOrderSession();
const stream = useMjpegStream();
const {
  stations,
  selected: selectedStation,
  selectedCode,
  verifyError,
} = stationCtx;
const { occupancy, activeOrder, checking: occupancyChecking, error: occupancyError } = session;
const { src: streamSrc, error: streamError } = stream;

const templates = ref<SOPTemplate[]>([]);
const monitoring = ref(false);
const monitorStationId = ref("");
const newWorkorderSn = ref("");
const selectedTemplateId = ref<number | null>(null);
const snError = ref("");
const createStep = ref<1 | 2>(1);
const startHint = ref("");
const switchOpen = ref(false);
const createOpen = ref(false);
const createUnknown = ref(false);
const confirmOpen = ref(false);
const confirmKind = ref<"start" | "create">("start");
const confirmBusy = ref(false);
const confirmSent = ref(false);
const sourceVerified = ref(false);

const snapshotSrc = ref("");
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

function handleWsMessage(data: unknown) {
  if (!data || typeof data !== "object") return;
  const envelope = data as Record<string, unknown>;
  const msg = envelope.payload && typeof envelope.payload === "object"
    ? { ...envelope, ...envelope.payload as Record<string, unknown> }
    : envelope;

  if (typeof msg.station_id === "string" && monitorStationId.value && msg.station_id !== monitorStationId.value) return;
  if (typeof msg.run_id === "string" && _retiredRunIds.has(msg.run_id)) return;
  if (typeof msg.run_id === "string" && msg.run_id && msg.run_id !== _displayRunId) {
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
      status.step_names.forEach((name, i) => {
        if (i < steps.value.length) steps.value[i].name = name;
      });
    }
    if (status.sop_name) _loadedSopName = status.sop_name;

    const completed = Array.isArray(status.completed_indices)
      ? status.completed_indices
      : Array.isArray((status as unknown as Record<string, unknown>).completed_indices)
        ? ((status as unknown as Record<string, unknown>).completed_indices as number[])
        : null;

    for (const s of steps.value) {
      if (completed) {
        if (completed.includes(s.index)) s.status = "ok";
        else if (s.index === status.current_step_index) {
          if (s.status === "pending" || s.status === "ok") s.status = "active";
        } else if (s.status === "ok" && !completed.includes(s.index)) {
          s.status = "pending";
        }
      } else if (s.index < status.current_step_index) {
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
      if (!completed && idx > 0 && idx - 1 < steps.value.length) {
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

const { ready: wsReady } = useStationWebSocket(monitorStationId, handleWsMessage);

function addEvent(type: "info" | "success" | "warning" | "danger", text: string) {
  const now = new Date().toLocaleTimeString("zh-CN");
  eventLog.value.unshift({ time: now, text, type });
  if (eventLog.value.length > 50) eventLog.value.length = 50;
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
  _displayRunId = "";
  startHint.value = "";
}

function clearStationResidue() {
  stopViewing();
  resetMonitorState();
  session.reset();
  newWorkorderSn.value = "";
  selectedTemplateId.value = null;
  createStep.value = 1;
  createOpen.value = false;
  createUnknown.value = false;
  snError.value = "";
}

async function loadTemplates() {
  templates.value = await sopApi.listAllActive();
}

async function bootstrap() {
  await stationCtx.loadStations();
  await loadTemplates();
  const queryStation = typeof route.query.station === "string" ? route.query.station : "";
  if (queryStation) {
    const found = stationCtx.stations.value.find((item) => stationCtx.stationCodeOf(item) === queryStation);
    if (found) stationCtx.confirmStation(found);
  } else {
    await stationCtx.restorePreferred();
  }
  if (stationCtx.selected.value) await session.checkOccupancy(stationCtx.selected.value);
}

async function confirmFirstStation(station: StationItem) {
  clearStationResidue();
  stationCtx.confirmStation(station);
  await session.checkOccupancy(station);
}

async function confirmSwitch(station: StationItem) {
  switchOpen.value = false;
  if (stationCtx.selected.value?.id === station.id) return;
  clearStationResidue();
  stationCtx.confirmStation(station);
  await session.checkOccupancy(station);
}

async function enterMonitor() {
  const station = stationCtx.selected.value;
  const order = session.activeOrder.value;
  if (!station || !order || session.occupancy.value !== "running") return;
  resetMonitorState();
  monitoring.value = true;
  monitorStationId.value = stationCtx.stationCodeOf(station);
  sourceVerified.value = false;
  await stream.start();
  addEvent("info", `开始只读监看工位 ${monitorStationId.value}，未下发启动指令`);
}

function stopViewing() {
  monitoring.value = false;
  monitorStationId.value = "";
  stream.stop();
}

function validateSn(): boolean {
  const sn = newWorkorderSn.value.trim();
  if (!isValidWorkorderSn(sn)) {
    snError.value = WORKORDER_SN_ERROR;
    return false;
  }
  snError.value = "";
  return true;
}

function goCreateReview() {
  if (!selectedTemplateId.value) {
    ElMessage.warning("请选择 SOP 模板");
    return;
  }
  if (!validateSn()) return;
  createStep.value = 2;
}

async function requestStart() {
  const order = session.activeOrder.value;
  if (!order) return;
  confirmBusy.value = true;
  confirmSent.value = true;
  try {
    await workorderApi.start(order.id);
    startHint.value = "已请求启动，设备状态待核实";
    confirmOpen.value = false;
  } catch (e: unknown) {
    ElMessage.error(parseErrorMsg(e, "请求启动失败"));
  } finally {
    confirmBusy.value = false;
  }
}

async function createOrder() {
  const station = stationCtx.selected.value;
  if (!station || !selectedTemplateId.value) return;
  confirmBusy.value = true;
  confirmSent.value = true;
  try {
    await workorderApi.create({
      sn: newWorkorderSn.value.trim(),
      station_id: station.id,
      sop_template_id: selectedTemplateId.value,
    });
    confirmOpen.value = false;
    createStep.value = 1;
    newWorkorderSn.value = "";
    createOpen.value = false;
    await session.checkOccupancy(station);
    startHint.value = "工单已创建，等待边缘端运行身份匹配消息";
  } catch (e: unknown) {
    const status = (e as { response?: { status?: number } }).response?.status;
    if (status === 409) {
      startHint.value = parseErrorMsg(e, "本站已有占用工单，请核对待核实记录");
      await session.checkOccupancy(station);
    } else if ((e as { code?: string }).code === "ECONNABORTED") {
      createUnknown.value = true;
      startHint.value = "结果未知，请核对本站工单";
      await session.checkOccupancy(station);
    } else {
      ElMessage.error(parseErrorMsg(e, "创建工单失败"));
    }
  } finally {
    confirmBusy.value = false;
  }
}

async function recheckOccupancy() {
  const station = stationCtx.selected.value;
  if (!station) return;
  await session.checkOccupancy(station);
}

const mediaLabel = computed(() => {
  if (snapshotSrc.value) return "本站快照（更新时间）";
  if (streamSrc.value && sourceVerified.value) return "本站实时视频";
  if (monitoring.value) return "画面来源待核对";
  return "暂无本站画面";
});

const occupancyText = computed(() => {
  if (occupancyChecking.value) return "正在核对本站工单";
  if (occupancy.value === "partial") return occupancyError.value;
  if (occupancy.value === "conflict") return "同站返回多条占用记录，冲突待核实";
  if (occupancy.value === "awaiting_review") return "上一单待复核，暂不能换单";
  if (occupancy.value === "running") return "本站存在进行中工单";
  if (occupancy.value === "idle") return "本站暂无进行中或待复核工单";
  return "请先确认本站工位";
});

onMounted(() => {
  void bootstrap();
});

onUnmounted(() => {
  stopViewing();
});
</script>

<template>
  <PageShell title="作业检测" scope-label="本机确认工位" :last-success-at="lastUpdateTime">
    <p v-if="verifyError" class="warn">{{ verifyError }}</p>

    <StationPickPanel
      v-if="!selectedStation"
      :stations="stations"
      @confirm="confirmFirstStation"
    />

    <section v-else class="panel">
      <div class="station-bar">
        <div>
          <strong>{{ selectedStation.name }}</strong>
          <span class="sop-mono">{{ selectedCode }}</span>
        </div>
        <button type="button" class="touch-btn" @click="switchOpen = true">切换工位</button>
      </div>
      <p>{{ occupancyText }}</p>
      <p v-if="startHint" class="warn">{{ startHint }}</p>
      <button
        v-if="occupancy === 'partial' || occupancy === 'conflict' || createUnknown"
        type="button"
        class="touch-btn"
        @click="recheckOccupancy"
      >
        重新核对本站工单
      </button>

      <div v-if="occupancy === 'running' && activeOrder" class="order-box">
        <p>完整 SN：<span class="sop-mono">{{ activeOrder.sn }}</span></p>
        <p>运行修订：{{ activeOrder.template_revision || activeOrder.run_id || "运行版本待核实" }}</p>
        <button v-if="!monitoring" type="button" class="touch-btn primary" @click="enterMonitor">进入监看</button>
        <button v-else type="button" class="touch-btn" @click="stopViewing">停止查看</button>
        <button type="button" class="touch-btn" @click="confirmKind = 'start'; confirmOpen = true; confirmSent = false">请求启动</button>
        <p class="hint">停止查看仅结束本页画面与消息监看，不会停止设备或终止工单。</p>
      </div>

      <div v-else-if="occupancy === 'awaiting_review'" class="order-box">
        <p>上一单待复核，暂不能换单。</p>
        <router-link to="/workorders">查看待复核工单</router-link>
      </div>

      <div v-else-if="occupancy === 'idle'" class="order-box">
        <p>本站暂无进行中或待复核工单</p>
        <button v-if="!createOpen" type="button" class="touch-btn primary" @click="createOpen = true; createStep = 1">新建工单</button>
        <CreateOrderPanel
          v-else
          :station-name="selectedStation.name"
          :sn="newWorkorderSn"
          :sn-error="snError"
          :template-id="selectedTemplateId"
          :templates="templates"
          :create-step="createStep"
          @update:sn="newWorkorderSn = $event"
          @update:template-id="selectedTemplateId = $event"
          @review="goCreateReview"
          @submit="confirmKind = 'create'; confirmOpen = true; confirmSent = false"
          @cancel="createStep === 2 ? (createStep = 1) : (createOpen = false)"
        />
      </div>
    </section>

    <StationSwitchPanel
      :open="switchOpen"
      :current="selectedStation"
      :stations="stations"
      @close="switchOpen = false"
      @confirm="confirmSwitch"
    />

    <section v-if="monitoring" class="live-grid">
      <MediaStage :source-label="mediaLabel" :updated-at="lastUpdateTime">
        <img
          v-if="snapshotSrc"
          :src="snapshotSrc"
          alt="本站快照"
          class="live-mirror"
        />
        <img
          v-else-if="streamSrc"
          :src="streamSrc"
          alt="画面来源待核对"
          class="live-mirror"
          @error="streamError = true"
        />
        <p v-else>等待本站画面</p>
      </MediaStage>
      <div class="panel live-side">
        <StatusPill :kind="wsReady ? 'ok' : 'offline'" :label="wsReady ? '消息已连接' : '消息未连接'" />
        <LiveStepTimeline
          :steps="steps"
          :current-index="sopStatus?.current_step_index ?? -1"
          :latest-vlm="latestVlm"
          :yolo-objects="yoloObjects"
        />
        <LiveEventConsole :events="eventLog" />
      </div>
    </section>

    <ActionConfirmDialog
      v-model="confirmOpen"
      :title="confirmKind === 'start' ? '确认请求启动' : '确认创建工单'"
      :target="activeOrder ? activeOrder.sn : newWorkorderSn"
      :impact="confirmKind === 'start' ? '将向边缘端发送 1 次启动请求。' : '仅创建 1 次工单，成功后不会追加 start。'"
      :submitting="confirmBusy"
      :request-sent="confirmSent"
      @confirm="confirmKind === 'start' ? requestStart() : createOrder()"
    />
  </PageShell>
</template>

<style scoped>
.panel, .order-box, .live-grid { display: grid; gap: 10px; }
.panel, .order-box {
  padding: 16px;
  border: 1px solid var(--sop-border);
  border-radius: var(--sop-radius-panel);
  background: var(--sop-bg-panel);
}
.station-bar { display: flex; justify-content: space-between; gap: 12px; align-items: center; }
.touch-btn {
  min-height: 48px;
  min-width: 48px;
  padding: 0 14px;
  border: 1px solid var(--sop-border-strong);
  border-radius: var(--sop-radius-ctrl);
  background: var(--sop-bg-panel);
  cursor: pointer;
}
.touch-btn.primary { background: var(--sop-primary); color: #fff; border-color: var(--sop-primary); }
.sn-input, select { min-height: 48px; width: 100%; }
.warn { color: var(--sop-review); }
.hint { color: var(--sop-text-secondary); font-size: 12px; }
.live-grid { grid-template-columns: 1.4fr 1fr; }
.live-side { align-content: start; }
.live-mirror { transform: scaleX(-1); }
@media (max-width: 900px) { .live-grid { grid-template-columns: 1fr; } }
</style>
