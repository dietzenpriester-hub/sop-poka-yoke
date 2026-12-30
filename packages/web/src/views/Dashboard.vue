<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import {
  Aim,
  ArrowRight,
  DocumentChecked,
  Monitor,
  Notebook,
  Operation,
  Stamp,
  User,
  VideoCamera,
} from "@element-plus/icons-vue";
import PageShell from "@/components/system/PageShell.vue";
import MetricStrip, { type MetricItem } from "@/components/system/MetricStrip.vue";
import MasterDetailLayout from "@/components/system/MasterDetailLayout.vue";
import StatusPill from "@/components/system/StatusPill.vue";
import EmptyState from "@/components/system/EmptyState.vue";
import { useECharts } from "@/composables/useECharts";
import { usePolling } from "@/composables/usePolling";
import {
  dashboardApi,
  type DashboardOverview,
  type FleetStation,
  type HourlyTrend,
  type RecentAlert,
} from "@/api/dashboard";
import { workorderApi, type StepRecordItem, type WorkOrderItem } from "@/api/workorder";
import { useFleetWebSocket } from "@/composables/useWebSocket";
import { useRealtimeStore } from "@/stores/realtime";
import { useAuthStore } from "@/stores/auth";
import { useAppStore } from "@/stores/app";
import { saveReturnContext, readReturnContext } from "@/utils/returnContext";
import { formatDateTime } from "@/utils/date";

const router = useRouter();
const auth = useAuthStore();
const app = useAppStore();
const realtime = useRealtimeStore();

const overview = ref<DashboardOverview | null>(null);
const overviewError = ref("");
const fleet = ref<FleetStation[]>([]);
const fleetError = ref("");
const recentAlerts = ref<RecentAlert[]>([]);
const alertsError = ref("");
const trendError = ref("");
const reviewOrders = ref<WorkOrderItem[]>([]);
const reviewError = ref("");
const selectedId = ref<number | null>(null);
const selectedOrder = ref<WorkOrderItem | null>(null);
const detailSteps = ref<StepRecordItem[]>([]);
const detailLoading = ref(false);
const liveStations = ref<Set<string>>(new Set());
const leftListNotice = ref("");
let detailSeq = 0;
let loadSeq = 0;

const { chartRef: trendChartRef, setOption: setTrendOption, resize: resizeTrend } = useECharts();

function unwrapLivePayload(data: unknown): Record<string, unknown> {
  if (!data || typeof data !== "object") return {};
  const envelope = data as Record<string, unknown>;
  if (envelope.payload && typeof envelope.payload === "object") {
    return { ...envelope, ...(envelope.payload as Record<string, unknown>) };
  }
  return envelope;
}

const fleetSocket = useFleetWebSocket(
  (stationId, data) => {
    liveStations.value = new Set([...liveStations.value, stationId]);
    const payload = unwrapLivePayload(data);
    const previous = realtime.stations.get(stationId);
    realtime.updateStation({
      station_id: stationId,
      status: "live",
      current_step: typeof payload.current_step_name === "string"
        ? payload.current_step_name
        : previous?.current_step || "",
      work_order_sn: typeof payload.work_order_sn === "string"
        ? payload.work_order_sn
        : previous?.work_order_sn || "",
      updated_at: Date.now(),
    });
  },
  (stationId) => {
    const next = new Set(liveStations.value);
    next.delete(stationId);
    liveStations.value = next;
  },
);

const scopeRestricted = computed(() => Array.isArray(auth.stationScope) && auth.role !== "admin");
const scopeLabel = computed(() => (scopeRestricted.value ? "授权工位范围" : "全厂口径"));

function metricValue(ok: boolean, value: number | null | undefined, emptyText: string): string {
  if (!ok) return "未获取";
  if (value == null) return emptyText;
  return String(value);
}

const metrics = computed<MetricItem[]>(() => {
  const ov = overview.value;
  const ok = !overviewError.value && ov != null;
  const sample = (ov?.today_ok ?? 0) + (ov?.today_ng ?? 0);
  let rate = "未获取";
  if (ok) {
    if (sample === 0) rate = "暂无样本";
    else rate = `${ov?.ok_rate ?? 0}%`;
  }
  return [
    { key: "active", label: "活跃工单", value: metricValue(ok, ov?.active_orders, "0") },
    { key: "ok", label: "今日 OK", value: metricValue(ok, ov?.today_ok, "0"), tone: "ok", hint: "UTC 零点起按步骤记录计数" },
    { key: "ng", label: "今日 NG", value: metricValue(ok, ov?.today_ng, "0"), tone: "ng" },
    { key: "rate", label: "合格率", value: rate, hint: sample === 0 && ok ? "分母为 0，不填 0%" : "今日 OK / (OK+NG)" },
    { key: "unack", label: "未确认报警（不含搁置）", value: metricValue(ok, ov?.unacknowledged_alerts, "0"), tone: "review" },
    { key: "today", label: "今日报警", value: metricValue(ok, ov?.today_alerts, "0") },
  ];
});

function applyTrendChart(trend: HourlyTrend) {
  setTrendOption({
    tooltip: { trigger: "axis" },
    legend: { data: ["OK", "NG"], top: 8, right: 12 },
    grid: { left: 48, right: 20, bottom: 32, top: 40 },
    xAxis: { type: "category", boundaryGap: false, data: trend.hours },
    yAxis: { type: "value", name: "次数" },
    series: [
      { name: "OK", type: "line", smooth: true, showSymbol: false, color: "#056951", data: trend.ok },
      { name: "NG", type: "line", smooth: true, showSymbol: false, color: "#b5273d", data: trend.ng },
    ],
  });
  void nextTick(() => resizeTrend());
}

async function loadReviewOrders() {
  try {
    const { data } = await workorderApi.list({ status: "awaiting_review", skip: 0, limit: 50 });
    reviewOrders.value = data.items;
    reviewError.value = "";
    if (selectedId.value && !data.items.some((item) => item.id === selectedId.value)) {
      leftListNotice.value = "该工单已离开待复核列表";
    }
  } catch {
    reviewError.value = "待复核工单获取失败";
    reviewOrders.value = [];
  }
}

async function loadDashboard() {
  const seq = ++loadSeq;
  overviewError.value = "";
  fleetError.value = "";
  alertsError.value = "";
  trendError.value = "";
  const results = await Promise.allSettled([
    dashboardApi.overview(),
    dashboardApi.recentAlerts(),
    dashboardApi.hourlyTrend(),
    dashboardApi.fleetHealth(),
    loadReviewOrders(),
  ]);
  if (seq !== loadSeq) return;

  const [ovRes, alRes, trRes, flRes] = results;
  if (ovRes.status === "fulfilled") overview.value = ovRes.value.data;
  else {
    overview.value = null;
    overviewError.value = "汇总统计获取失败";
  }
  if (alRes.status === "fulfilled") recentAlerts.value = alRes.value.data;
  else {
    recentAlerts.value = [];
    alertsError.value = "最近报警获取失败";
  }
  if (trRes.status === "fulfilled") applyTrendChart(trRes.value.data);
  else trendError.value = "趋势图获取失败";
  if (flRes.status === "fulfilled") {
    fleet.value = flRes.value.data.stations;
    fleetSocket.sync(flRes.value.data.stations.map((station) => station.station_code));
  } else {
    fleet.value = [];
    fleetError.value = "工位健康数据获取失败";
  }
  app.setPageMeta(scopeLabel.value);
  app.markUpdated();
}

async function selectOrder(row: WorkOrderItem) {
  selectedId.value = row.id;
  selectedOrder.value = row;
  detailSteps.value = [];
  leftListNotice.value = "";
  const seq = ++detailSeq;
  detailLoading.value = true;
  try {
    const [{ data: wo }, { data: steps }] = await Promise.all([
      workorderApi.get(row.id),
      workorderApi.steps(row.id),
    ]);
    if (seq !== detailSeq) return;
    selectedOrder.value = wo;
    detailSteps.value = steps;
  } catch {
    if (seq !== detailSeq) return;
    ElMessage.error("工单摘要加载失败");
  } finally {
    if (seq === detailSeq) detailLoading.value = false;
  }
}

function openWorkorders() {
  if (!selectedOrder.value) return;
  saveReturnContext({
    source: "dashboard",
    workorderId: selectedOrder.value.id,
    status: "awaiting_review",
    skip: 0,
    limit: 50,
    scrollTop: window.scrollY,
  });
  void router.push("/workorders");
}

function stationFreshness(code: string, index: number): string {
  if (index >= 8) return "定时更新";
  return liveStations.value.has(code) ? "实时" : "定时更新";
}

function fleetKind(station: FleetStation): "ok" | "review" | "ng" | "offline" {
  if (station.health === "offline" || station.health === "stale") return "offline";
  if (station.awaiting_review > 0 || station.interlock_reasons.length > 0) return "review";
  return "ok";
}

function liveStepOf(code: string): string {
  return realtime.stations.get(code)?.current_step || "—";
}

function liveSnOf(code: string): string {
  return realtime.stations.get(code)?.work_order_sn || "—";
}

function stepKind(result: string): "ok" | "ng" | "review" | "neutral" {
  if (result === "OK" || result === "ok") return "ok";
  if (result === "NG" || result === "ng") return "ng";
  if (result === "SKIP" || result === "OVERRIDE") return "review";
  return "neutral";
}

const polling = usePolling(loadDashboard, 15000);

onMounted(() => {
  const ctx = readReturnContext();
  if (ctx?.source === "dashboard") {
    void loadDashboard().then(() => {
      const found = reviewOrders.value.find((item) => item.id === ctx.workorderId);
      if (!found) leftListNotice.value = "该工单已离开待复核列表";
      else void selectOrder(found);
      window.scrollTo(0, ctx.scrollTop);
    });
  }
});
</script>

<template>
  <PageShell
    title="工作首页"
    :scope-label="scopeLabel"
    :last-success-at="polling.lastSuccessAt.value"
    :initial-loading="polling.initialLoading.value"
    :refreshing="polling.refreshing.value"
  >
    <section v-if="auth.role === 'quality' || auth.role === 'supervisor'" class="role-block">
      <h2>待复核工单</h2>
      <p v-if="leftListNotice" class="notice">{{ leftListNotice }}</p>
      <EmptyState v-if="reviewError" kind="error" :title="reviewError" @retry="loadReviewOrders" />
      <MasterDetailLayout
        v-else
        :selected-key="selectedId"
        :detail-title="selectedOrder ? `工单 #${selectedOrder.id}` : ''"
        :detail-loading="detailLoading"
        @close="selectedId = null; selectedOrder = null"
      >
        <template #list>
          <button
            v-for="row in reviewOrders"
            :key="row.id"
            type="button"
            class="review-row"
            :class="{ 'is-selected': selectedId === row.id }"
            @click="selectOrder(row)"
          >
            <span class="sop-mono">#{{ row.id }}</span>
            <span>{{ row.station_code || row.station_id || "工位待核对" }}</span>
            <span class="sop-mono">{{ row.sn }}</span>
          </button>
          <EmptyState v-if="reviewOrders.length === 0" kind="empty" title="当前没有待复核工单" />
        </template>
        <template #detail>
          <template v-if="selectedOrder">
            <p>工位：{{ selectedOrder.station_code || selectedOrder.station_id || "待核对" }}</p>
            <p>完整 SN：<span class="sop-mono">{{ selectedOrder.sn }}</span></p>
            <p>运行修订：{{ selectedOrder.template_revision || selectedOrder.run_id || "运行版本待核实" }}</p>
            <ol class="review-timeline">
              <li v-for="step in detailSteps" :key="step.id">
                <span class="sop-num">{{ step.step_index }}</span>
                <span>{{ step.step_name }}</span>
                <StatusPill :kind="stepKind(step.result)" :label="step.result" />
              </li>
            </ol>
            <el-button type="primary" @click="openWorkorders">查看工单记录</el-button>
          </template>
        </template>
      </MasterDetailLayout>
    </section>

    <section v-else-if="auth.role === 'process'" class="role-cards">
      <button type="button" @click="router.push('/workflow')">
        <el-icon><Operation /></el-icon>
        <span><strong>工艺工作台</strong><small>编排步骤、槽位与旁路回放</small></span>
        <el-icon class="role-arrow"><ArrowRight /></el-icon>
      </button>
      <button type="button" @click="router.push('/sop')">
        <el-icon><Notebook /></el-icon>
        <span><strong>SOP 配置</strong><small>维护启用模板与放行策略</small></span>
        <el-icon class="role-arrow"><ArrowRight /></el-icon>
      </button>
      <button type="button" @click="router.push('/learning')">
        <el-icon><VideoCamera /></el-icon>
        <span><strong>工位验证与学习</strong><small>从标准视频生成未启用草稿</small></span>
        <el-icon class="role-arrow"><ArrowRight /></el-icon>
      </button>
    </section>

    <section v-else-if="auth.role === 'operator'" class="role-cards">
      <button type="button" @click="router.push('/live')">
        <el-icon><Aim /></el-icon>
        <span><strong>进入本站作业检测</strong><small>确认工位后只读监看或开测</small></span>
        <el-icon class="role-arrow"><ArrowRight /></el-icon>
      </button>
      <button type="button" @click="router.push('/workorders')">
        <el-icon><DocumentChecked /></el-icon>
        <span><strong>查看本站活动工单</strong><small>核对本站进行中与待复核记录</small></span>
        <el-icon class="role-arrow"><ArrowRight /></el-icon>
      </button>
    </section>

    <section v-else class="role-cards">
      <button type="button" @click="router.push('/stations')">
        <el-icon><Monitor /></el-icon>
        <span><strong>异常工位门禁</strong><small>核对链路失联与质量闭锁</small></span>
        <el-icon class="role-arrow"><ArrowRight /></el-icon>
      </button>
      <button type="button" @click="router.push('/workorders')">
        <el-icon><Stamp /></el-icon>
        <span><strong>待复核汇总</strong><small>集中处理待复核工单</small></span>
        <el-icon class="role-arrow"><ArrowRight /></el-icon>
      </button>
      <button v-if="auth.isAdmin" type="button" @click="router.push('/users')">
        <el-icon><User /></el-icon>
        <span><strong>系统治理</strong><small>账号、角色与授权范围</small></span>
        <el-icon class="role-arrow"><ArrowRight /></el-icon>
      </button>
    </section>

    <section class="cockpit">
      <h2>监控态势</h2>
      <p class="hint">今日统计以 UTC 零点按步骤记录计数；未确认报警不含搁置。</p>
      <MetricStrip :items="metrics" />
      <EmptyState v-if="overviewError" kind="error" :title="overviewError" :last-success-at="polling.lastSuccessAt.value" @retry="polling.refresh" />

      <div class="cockpit-grid">
        <article class="panel">
          <h3>今日 OK / NG 趋势</h3>
          <EmptyState v-if="trendError" kind="error" :title="trendError" @retry="polling.refresh" />
          <div v-else ref="trendChartRef" class="chart" />
        </article>
        <article class="panel">
          <h3>最近 10 条报警</h3>
          <EmptyState v-if="alertsError" kind="error" :title="alertsError" @retry="polling.refresh" />
          <ul v-else class="alert-list">
            <li v-for="item in recentAlerts" :key="item.id">
              <StatusPill :kind="item.acknowledged === '0' ? 'review' : 'ok'" :label="item.acknowledged === '0' ? '未确认' : '已确认'" />
              <span>{{ item.message || item.alert_type }}</span>
              <small>{{ formatDateTime(item.created_at) }}</small>
            </li>
          </ul>
        </article>
      </div>

      <article class="panel">
        <h3>工位实时状态与质量门禁</h3>
        <EmptyState v-if="fleetError" kind="error" :title="fleetError" @retry="polling.refresh" />
        <table v-else class="fleet-table">
          <thead>
            <tr>
              <th>工位</th>
              <th>链路</th>
              <th>更新方式</th>
              <th>当前步骤</th>
              <th>工单 SN</th>
              <th>待复核</th>
              <th>闭锁</th>
              <th>快捷操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(station, index) in fleet" :key="station.station_code">
              <td>{{ station.name }} <span class="sop-mono">{{ station.station_code }}</span></td>
              <td>
                <StatusPill
                  :kind="fleetKind(station)"
                  :label="station.health === 'offline' || station.health === 'stale' ? '链路失联 · 数据不可用' : station.health"
                />
              </td>
              <td>{{ stationFreshness(station.station_code, index) }}</td>
              <td>{{ liveStepOf(station.station_code) }}</td>
              <td class="sop-mono">{{ liveSnOf(station.station_code) }}</td>
              <td class="sop-num">{{ station.awaiting_review }}</td>
              <td>{{ station.interlock_reasons.join("、") || "无" }}</td>
              <td class="fleet-actions">
                <router-link :to="`/live?station=${encodeURIComponent(station.station_code)}`">进入检测</router-link>
                <router-link :to="`/station-hud/${encodeURIComponent(station.station_code)}`">工位屏</router-link>
              </td>
            </tr>
          </tbody>
        </table>
      </article>
    </section>
  </PageShell>
</template>

<style scoped>
.role-block,
.cockpit,
.panel {
  display: grid;
  gap: 12px;
}

.role-block h2,
.cockpit h2,
.panel h3 {
  margin: 0;
  font-size: 16px;
}

.role-cards {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}

.role-cards button,
.review-row {
  min-height: 48px;
  border: 1px solid var(--sop-border);
  border-radius: var(--sop-radius-panel);
  background: var(--sop-bg-panel);
  text-align: left;
  padding: 12px;
  cursor: pointer;
}

.role-cards button {
  display: grid;
  grid-template-columns: 28px minmax(0, 1fr) 18px;
  gap: 10px;
  align-items: center;
}

.role-cards button span {
  display: grid;
  gap: 4px;
}

.role-cards button small {
  color: var(--sop-text-secondary);
  font-size: 12px;
}

.role-arrow {
  color: var(--sop-text-muted);
}

.review-timeline {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 8px;
}

.review-timeline li {
  display: grid;
  grid-template-columns: 36px minmax(0, 1fr) auto;
  gap: 8px;
  align-items: center;
  padding: 8px 10px;
  border: 1px solid var(--sop-border);
  border-radius: var(--sop-radius-ctrl);
  background: var(--sop-bg-subtle);
}

.fleet-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.fleet-actions a {
  color: var(--sop-primary);
  text-decoration: none;
}

.review-row {
  display: grid;
  grid-template-columns: 80px 1fr 1fr;
  width: 100%;
  border: 0;
  border-bottom: 1px solid var(--sop-border);
  border-radius: 0;
}

.review-row.is-selected {
  background: var(--sop-primary-soft);
  box-shadow: inset 3px 0 0 var(--sop-primary);
}

.cockpit-grid {
  display: grid;
  grid-template-columns: 1.4fr 1fr;
  gap: 12px;
}

.panel {
  padding: 14px;
  border: 1px solid var(--sop-border);
  border-radius: var(--sop-radius-panel);
  background: var(--sop-bg-panel);
}

.chart {
  width: 100%;
  height: 320px;
}

.alert-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 8px;
}

.alert-list li {
  display: grid;
  gap: 4px;
}

.fleet-table {
  width: 100%;
  border-collapse: collapse;
}

.fleet-table th,
.fleet-table td {
  border-bottom: 1px solid var(--sop-border);
  padding: 10px 8px;
  text-align: left;
  font-size: 13px;
}

.hint,
.notice {
  margin: 0;
  color: var(--sop-text-secondary);
  font-size: 12px;
}

.notice {
  color: var(--sop-review);
}

@media (max-width: 1100px) {
  .cockpit-grid,
  .role-cards {
    grid-template-columns: 1fr;
  }
}
</style>
