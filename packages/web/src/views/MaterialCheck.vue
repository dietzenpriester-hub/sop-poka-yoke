<script setup lang="ts">
import { ref, onMounted } from "vue";
import { ElMessage } from "element-plus";
import { materialCheckApi, type MaterialCheckItem, type MaterialCheckStats } from "@/api/materialCheck";
import { parseErrorMsg } from "@/utils/httpError";
import { formatDateTime } from "@/utils/date";
import PageShell from "@/components/system/PageShell.vue";
import MetricStrip from "@/components/system/MetricStrip.vue";
import FilterToolbar from "@/components/system/FilterToolbar.vue";
import DataPanel from "@/components/system/DataPanel.vue";

const rows = ref<MaterialCheckItem[]>([]);
const total = ref(0);
const stats = ref<MaterialCheckStats>({
  total: 0,
  ok_count: 0,
  ng_count: 0,
  warn_count: 0,
  pass_rate: 0,
});
const loading = ref(false);

const filters = ref({
  workorder_id: null as number | null,
  result: "",
  bom_item: "",
});
const page = ref(1);
const pageSize = ref(50);

function resultTagType(r: string): "success" | "warning" | "danger" | "info" {
  switch (r) {
    case "OK":
      return "success";
    case "NG":
      return "danger";
    case "WARN":
      return "warning";
    default:
      return "info";
  }
}

function confidencePercent(c: number | null | undefined): string {
  if (c == null || !Number.isFinite(c)) return "未获取";
  const p = c <= 1 ? c * 100 : c;
  return `${p.toFixed(1)}%`;
}

async function loadList() {
  loading.value = true;
  try {
    const skip = (page.value - 1) * pageSize.value;
    const params: Record<string, unknown> = { skip, limit: pageSize.value };
    if (filters.value.workorder_id != null) {
      params.workorder_id = filters.value.workorder_id;
    }
    if (filters.value.result) params.result = filters.value.result;
    if (filters.value.bom_item) params.bom_item = filters.value.bom_item;
    const { data } = await materialCheckApi.list(
      params as Parameters<typeof materialCheckApi.list>[0]
    );
    rows.value = data.items;
    total.value = data.total;
  } catch (e) {
    ElMessage.error(parseErrorMsg(e, "加载物料校验列表失败"));
  } finally {
    loading.value = false;
  }
}

async function loadStats() {
  try {
    const params =
      filters.value.workorder_id != null ? { workorder_id: filters.value.workorder_id } : undefined;
    const { data } = await materialCheckApi.stats(params);
    stats.value = data;
  } catch (e) {
    ElMessage.warning(parseErrorMsg(e, "统计数据加载失败，显示可能不准确"));
  }
}

function handleReset() {
  filters.value = { workorder_id: null, result: "", bom_item: "" };
  page.value = 1;
  loadList();
  loadStats();
}

function handlePageSizeChange() {
  page.value = 1;
  loadList();
}

onMounted(() => {
  loadList();
  loadStats();
});
</script>

<template>
  <PageShell title="物料校验记录" scope-label="应装 BOM 与实测识别对照">
    <template #actions>
      <el-button type="primary" @click="loadList(); loadStats()" :loading="loading">刷新</el-button>
    </template>
    <p v-if="filters.result || filters.bom_item">顶部统计仅按工单聚合，结果或 BOM 筛选不会改变统计口径。</p>
    <MetricStrip
      :items="[
        { key: 'total', label: '检验总数', value: String(stats.total) },
        { key: 'ok', label: 'OK 数', value: String(stats.ok_count), tone: 'ok' },
        { key: 'ng', label: 'NG 数', value: String(stats.ng_count), tone: 'ng' },
        { key: 'warn', label: 'WARN 数', value: String(stats.warn_count), tone: 'review' },
        { key: 'rate', label: '通过率', value: stats.total ? `${stats.pass_rate}%` : '暂无样本' },
      ]"
    />

    <FilterToolbar
      :active-count="[filters.workorder_id, filters.result, filters.bom_item].filter(Boolean).length"
      @search="page = 1; loadList(); loadStats()"
      @clear="handleReset"
    >
      <el-input-number v-model="filters.workorder_id" :min="1" :step="1" controls-position="right" placeholder="工单 ID" clearable class="filter-id" />
      <el-select v-model="filters.result" clearable placeholder="结果" class="filter-result">
        <el-option label="OK" value="OK" />
        <el-option label="NG" value="NG" />
        <el-option label="WARN" value="WARN" />
      </el-select>
      <el-input v-model="filters.bom_item" clearable placeholder="BOM 物料" class="filter-bom" />
    </FilterToolbar>

    <DataPanel title="物料校验明细" :loading="loading" :empty="!loading && rows.length === 0">
      <el-table :data="rows">
      <el-table-column prop="id" label="ID" width="70" />
      <el-table-column prop="workorder_id" label="工单 ID" width="90" />
      <el-table-column prop="bom_item" label="BOM 物料" min-width="120" show-overflow-tooltip />
      <el-table-column prop="detected_material" label="检测物料" min-width="120" show-overflow-tooltip />
      <el-table-column prop="result" label="结果" width="90">
        <template #default="{ row }">
          <el-tag :type="resultTagType(row.result)" size="small">{{ row.result }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="confidence" label="置信度" width="100">
        <template #default="{ row }">{{ confidencePercent(row.confidence) }}</template>
      </el-table-column>
      <el-table-column label="快照" width="90">
        <template #default="{ row }">
          <el-image
            v-if="row.snapshot_url"
            class="thumb"
            :src="row.snapshot_url"
            :preview-src-list="[row.snapshot_url]"
            fit="cover"
            preview-teleported
          />
          <span v-else class="muted">—</span>
        </template>
      </el-table-column>
      <el-table-column prop="detail" label="详情" min-width="120">
        <template #default="{ row }">
          <el-tooltip v-if="row.detail" :content="row.detail" placement="top" :show-after="300">
            <span class="detail-ellipsis">{{ row.detail }}</span>
          </el-tooltip>
          <span v-else class="muted">—</span>
        </template>
      </el-table-column>
      <el-table-column prop="checked_at" label="检验时间" width="170">
        <template #default="{ row }">{{ formatDateTime(row.checked_at) }}</template>
      </el-table-column>
    </el-table>
    </DataPanel>

    <div class="pagination-bar">
      <el-pagination
        v-model:current-page="page"
        v-model:page-size="pageSize"
        :total="total"
        :page-sizes="[20, 50, 100, 200]"
        layout="total, sizes, prev, pager, next, jumper"
        background
        @current-change="loadList"
        @size-change="handlePageSizeChange"
      />
    </div>
  </PageShell>
</template>

<style scoped>
.detail-ellipsis {
  display: inline-block;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  vertical-align: bottom;
}

.filter-id { width: 140px; }
.filter-result { width: 120px; }
.filter-bom { width: 180px; }
.thumb { width: 56px; height: 56px; }
.muted { color: var(--sop-text-muted); }
</style>
