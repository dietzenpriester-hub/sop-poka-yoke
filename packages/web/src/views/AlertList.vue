<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { alertApi, type AlertCodeItem, type AlertItem, type AlertStats } from "@/api/alert";
import { parseErrorMsg } from "@/utils/httpError";
import { formatDateTime } from "@/utils/date";
import { severityTagType } from "@/utils/severity";
import { downloadExcel } from "@/utils/export";
import PageShell from "@/components/system/PageShell.vue";
import MasterDetailLayout from "@/components/system/MasterDetailLayout.vue";
import MetricStrip from "@/components/system/MetricStrip.vue";
import FilterToolbar from "@/components/system/FilterToolbar.vue";
import { usePolling } from "@/composables/usePolling";

const alerts = ref<AlertItem[]>([]);
const stats = ref<AlertStats>({ total: 0, unacknowledged: 0, by_severity: {} });
const alertCodes = ref<AlertCodeItem[]>([]);
const loading = ref(false);
const selectedIds = ref<number[]>([]);
const selectedAlert = ref<AlertItem | null>(null);

const filters = ref({
  severity: "",
  alert_type: "",
  acknowledged: "",
});
const pagination = ref({ skip: 0, limit: 50 });

let alertReqId = 0;

const activeFilterCount = computed(() =>
  [filters.value.severity, filters.value.alert_type, filters.value.acknowledged].filter(Boolean).length,
);

async function loadAlerts(silent = false) {
  if (!silent) loading.value = true;
  const reqId = ++alertReqId;
  try {
    const params: Record<string, unknown> = { ...pagination.value };
    if (filters.value.severity) params.severity = filters.value.severity;
    if (filters.value.alert_type) params.alert_type = filters.value.alert_type;
    if (filters.value.acknowledged) params.acknowledged = filters.value.acknowledged;
    const { data } = await alertApi.list(params as Parameters<typeof alertApi.list>[0]);
    if (reqId !== alertReqId) return;
    alerts.value = data.items;
  } catch (e: unknown) {
    if (reqId !== alertReqId) return;
    ElMessage.error(parseErrorMsg(e, "加载报警列表失败"));
  } finally {
    if (reqId === alertReqId && !silent) loading.value = false;
  }
}

async function loadStats() {
  try {
    const { data } = await alertApi.stats();
    stats.value = data;
  } catch (e: unknown) {
    ElMessage.warning(parseErrorMsg(e, "统计数据加载失败"));
  }
}

async function loadAlertCodes() {
  try {
    const { data } = await alertApi.codes();
    alertCodes.value = data.items;
  } catch (e: unknown) {
    ElMessage.warning(parseErrorMsg(e, "报警类型字典加载失败"));
  }
}

async function handleAcknowledge(id: number) {
  try {
    await alertApi.acknowledge(id);
    ElMessage.success("已确认");
    loadAlerts();
    loadStats();
  } catch (e: unknown) {
    ElMessage.error(parseErrorMsg(e, "确认失败"));
  }
}

async function handleExport() {
  const unsupported: string[] = [];
  if (filters.value.alert_type) unsupported.push("报警类型筛选不会进入导出结果");
  if (filters.value.acknowledged) unsupported.push("确认状态筛选不会进入导出结果");
  if (unsupported.length) {
    ElMessage.warning(`导出范围说明：已生效范围为严重度；${unsupported.join("；")}。`);
  }
  try {
    const params: Record<string, string | undefined> = {};
    if (filters.value.severity) params.severity = filters.value.severity;
    await downloadExcel("/export/alerts", "报警记录.xlsx", params);
    ElMessage.success("导出成功");
  } catch {
    ElMessage.error("导出失败");
  }
}

async function handleBatchAcknowledge() {
  if (selectedIds.value.length === 0) {
    ElMessage.warning("请选择要确认的报警");
    return;
  }
  try {
    await ElMessageBox.confirm(
      `确认处理 ${selectedIds.value.length} 条报警？`,
      "批量确认",
      { type: "warning" }
    );
    const { data } = await alertApi.batchAcknowledge(selectedIds.value);
    const ok = data.acknowledged_ids?.length ?? 0;
    const missed = selectedIds.value.length - ok;
    ElMessage.success(missed > 0 ? `已确认 ${ok} 条，${missed} 条需刷新核对` : `已确认 ${ok} 条`);
    selectedIds.value = [];
    loadAlerts();
    loadStats();
  } catch (e) {
    if (e !== "cancel") ElMessage.error(parseErrorMsg(e, "批量确认失败"));
  }
}

function handleSelectionChange(rows: AlertItem[]) {
  selectedIds.value = rows.map((r) => r.id);
}

function handleSearch() {
  pagination.value.skip = 0;
  selectedIds.value = [];
  selectedAlert.value = null;
  loadAlerts();
}

function handleReset() {
  filters.value = { severity: "", alert_type: "", acknowledged: "" };
  pagination.value = { skip: 0, limit: 50 };
  selectedIds.value = [];
  selectedAlert.value = null;
  loadAlerts();
}

function openDetail(row: AlertItem) {
  selectedAlert.value = row;
}

function changePage(nextSkip: number) {
  pagination.value.skip = nextSkip;
  selectedIds.value = [];
  selectedAlert.value = null;
  loadAlerts();
}

const polling = usePolling(async () => {
  await Promise.all([loadAlerts(true), loadStats()]);
}, 15000, { immediate: false });

onMounted(() => {
  void loadAlerts();
  void loadStats();
  void loadAlertCodes();
});
</script>

<template>
  <PageShell
    title="报警管理"
    scope-label="查看详情不会自动确认；确认报警不解除质量联锁"
    :last-success-at="polling.lastSuccessAt.value"
    :refreshing="polling.refreshing.value"
  >
    <template #actions>
      <el-button type="primary" @click="loadAlerts()" :loading="loading">刷新</el-button>
      <el-button @click="handleExport">导出 Excel</el-button>
      <el-button type="warning" @click="handleBatchAcknowledge" :disabled="selectedIds.length === 0">
        批量确认 ({{ selectedIds.length }})
      </el-button>
    </template>
    <MetricStrip
      :items="[
        { key: 'total', label: '报警总数', value: String(stats.total) },
        { key: 'unack', label: '未确认报警（不含搁置）', value: String(stats.unacknowledged), tone: 'ng' },
        { key: 'error', label: 'ERROR', value: String((stats.by_severity?.ERROR || 0) + (stats.by_severity?.CRITICAL || 0)), tone: 'ng' },
        { key: 'warn', label: 'WARN', value: String(stats.by_severity?.WARN || 0), tone: 'review' },
      ]"
    />

    <FilterToolbar :active-count="activeFilterCount" @search="handleSearch" @clear="handleReset">
      <el-form-item label="严重度">
        <el-select v-model="filters.severity" clearable placeholder="全部" class="filter-select">
          <el-option label="CRITICAL" value="CRITICAL" />
          <el-option label="ERROR" value="ERROR" />
          <el-option label="WARN" value="WARN" />
          <el-option label="INFO" value="INFO" />
        </el-select>
      </el-form-item>
      <el-form-item label="报警类型">
        <el-select v-model="filters.alert_type" clearable placeholder="全部" class="filter-select-wide">
          <el-option
            v-for="item in alertCodes"
            :key="item.code"
            :label="`${item.code} ${item.description}`"
            :value="item.code"
          />
        </el-select>
      </el-form-item>
      <el-form-item label="状态">
        <el-select v-model="filters.acknowledged" clearable placeholder="全部" class="filter-select">
          <el-option label="未确认" value="0" />
          <el-option label="已确认" value="1" />
        </el-select>
      </el-form-item>
    </FilterToolbar>

    <MasterDetailLayout
      :selected-key="selectedAlert?.id ?? null"
      :detail-title="selectedAlert ? `报警 #${selectedAlert.id}` : ''"
      @close="selectedAlert = null"
    >
      <template #list>
      <el-table
        :data="alerts"
        v-loading="loading"
        @selection-change="handleSelectionChange"
        @row-click="openDetail"
        row-key="id"
      >
        <el-table-column type="selection" width="40" />
        <el-table-column prop="id" label="ID" width="70" />
        <el-table-column prop="alert_type" label="报警代码" width="100" />
        <el-table-column prop="severity" label="严重度" width="100">
          <template #default="{ row }">
            <el-tag :type="severityTagType(row.severity)" size="small">{{ row.severity }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="message" label="消息" min-width="200" show-overflow-tooltip />
        <el-table-column prop="step_index" label="步骤" width="70" />
        <el-table-column prop="station_id" label="工位" width="80" />
        <el-table-column prop="acknowledged" label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="row.acknowledged === '1' ? 'success' : 'danger'" size="small">
              {{ row.acknowledged === "1" ? "已确认" : "未确认" }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="时间" width="170">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="100" fixed="right">
          <template #default="{ row }">
            <el-button
              v-if="row.acknowledged === '0'"
              type="primary"
              size="small"
              @click.stop="handleAcknowledge(row.id)"
            >
              确认
            </el-button>
            <el-text v-else type="success" size="small">已处理</el-text>
          </template>
        </el-table-column>
      </el-table>
      </template>
      <template #detail>
        <template v-if="selectedAlert">
          <p>报警 #{{ selectedAlert.id }}</p>
          <p>{{ selectedAlert.message }}</p>
          <p>查看详情不会触发确认。</p>
          <router-link :to="`/replay?alert=${selectedAlert.id}`">查找 alert-{{ selectedAlert.id }} 录像</router-link>
        </template>
      </template>
    </MasterDetailLayout>

    <div class="pagination-bar">
      <el-button :disabled="pagination.skip === 0" @click="changePage(Math.max(0, pagination.skip - pagination.limit))">
        上一页
      </el-button>
      <span class="page-info">
        第 {{ Math.floor(pagination.skip / pagination.limit) + 1 }} 页
      </span>
      <el-button :disabled="alerts.length < pagination.limit" @click="changePage(pagination.skip + pagination.limit)">
        下一页
      </el-button>
    </div>
  </PageShell>
</template>

<style scoped>
.filter-select {
  width: 120px;
}

.filter-select-wide {
  width: 200px;
}
</style>
