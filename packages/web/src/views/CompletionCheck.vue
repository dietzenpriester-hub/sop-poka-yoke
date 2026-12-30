<script setup lang="ts">
import { ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import EyewearReviews from "@/components/EyewearReviews.vue";
import { ElMessage } from "element-plus";
import { completionCheckApi, type CompletionCheckItem, type CompletionCheckStats } from "@/api/completionCheck";
import { parseErrorMsg } from "@/utils/httpError";
import { formatDateTime } from "@/utils/date";
import PageShell from "@/components/system/PageShell.vue";
import MetricStrip from "@/components/system/MetricStrip.vue";
import FilterToolbar from "@/components/system/FilterToolbar.vue";
import DataPanel from "@/components/system/DataPanel.vue";

const rows = ref<CompletionCheckItem[]>([]);
const total = ref(0);
const stats = ref<CompletionCheckStats>({ total: 0, pass_count: 0, fail_count: 0, rework_count: 0, review_count: 0, pass_rate: 0 });
const loading = ref(false);

const filters = ref({ workorder_id: null as number | null, result: "" });
const page = ref(1);
const pageSize = ref(50);

const showDetailDialog = ref(false);
const detailItem = ref<CompletionCheckItem | null>(null);

function resultTagType(r: string): "success" | "warning" | "danger" | "info" {
  switch (r) {
    case "PASS": return "success";
    case "FAIL": return "danger";
    case "REWORK": return "warning";
    case "REVIEW": return "warning";
    default: return "info";
  }
}

function resultLabel(r: string): string {
  switch (r) {
    case "PASS": return "通过";
    case "FAIL": return "不通过";
    case "REWORK": return "返工";
    case "REVIEW": return "待人工复核";
    default: return r;
  }
}

function similarityPercent(s: number | null): string {
  if (s == null || !Number.isFinite(s)) return "未评分";
  const p = s <= 1 ? s * 100 : s;
  return `${p.toFixed(1)}%`;
}

function itemStatus(item: Record<string, unknown>): string {
  if (item.passed === true) return "通过";
  if (item.passed === false) return "未通过";
  const status = String(item.result || "REVIEW");
  return status === "OK" ? "通过" : status === "NG" ? "未通过" : resultLabel(status);
}

async function loadList() {
  loading.value = true;
  try {
    const skip = (page.value - 1) * pageSize.value;
    const params: Record<string, unknown> = { skip, limit: pageSize.value };
    if (filters.value.workorder_id != null) params.workorder_id = filters.value.workorder_id;
    if (filters.value.result) params.result = filters.value.result;
    const { data } = await completionCheckApi.list(params as Parameters<typeof completionCheckApi.list>[0]);
    rows.value = data.items;
    total.value = data.total;
  } catch (e: unknown) {
    ElMessage.error(parseErrorMsg(e, "加载完工检验列表失败"));
  } finally {
    loading.value = false;
  }
}

function handleSearch() {
  page.value = 1;
  loadList();
  loadStats();
}

async function loadStats() {
  try {
    const params =
      filters.value.workorder_id != null ? { workorder_id: filters.value.workorder_id } : undefined;
    const { data } = await completionCheckApi.stats(params);
    stats.value = data;
  } catch (e: unknown) {
    ElMessage.warning(parseErrorMsg(e, "统计数据加载失败"));
  }
}

function handleReset() {
  filters.value = { workorder_id: null, result: "" };
  page.value = 1;
  loadList();
  loadStats();
}

function handlePageSizeChange() {
  page.value = 1;
  loadList();
}

function openDetail(item: CompletionCheckItem) {
  detailItem.value = item;
  showDetailDialog.value = true;
}

const route = useRoute();
const router = useRouter();
watch(() => route.query.view, (view) => {
  showDetailDialog.value = false;
  if (view !== "shadow") handleSearch();
}, { immediate: true });
</script>

<template>
  <PageShell title="完工检验记录" scope-label="正式检验与眼镜旁路复核分栏">

    <el-tabs :model-value="route.query.view === 'shadow' ? 'shadow' : 'production'"
      @tab-change="router.replace({ query: $event === 'shadow' ? { view: 'shadow' } : {} })">
      <el-tab-pane label="正式检验" name="production" />
      <el-tab-pane label="眼镜旁路复核" name="shadow" />
    </el-tabs>
    <EyewearReviews v-if="route.query.view === 'shadow'" />
    <template v-else>
    <MetricStrip
      :items="[
        { key: 'review', label: '待人工复核', value: String(stats.review_count), tone: 'review' },
        { key: 'total', label: '检验总数', value: String(stats.total) },
        { key: 'pass', label: 'PASS', value: String(stats.pass_count), tone: 'ok' },
        { key: 'fail', label: 'FAIL', value: String(stats.fail_count), tone: 'ng' },
        { key: 'rate', label: '通过率', value: `${stats.pass_rate}%` },
      ]"
    />

    <FilterToolbar
      :active-count="[filters.workorder_id, filters.result].filter(Boolean).length"
      @search="handleSearch"
      @clear="handleReset"
    >
      <el-input-number v-model="filters.workorder_id" :min="1" controls-position="right" clearable placeholder="工单 ID" class="filter-id" />
      <el-select v-model="filters.result" clearable placeholder="结果" class="filter-result">
        <el-option label="通过 (PASS)" value="PASS" />
        <el-option label="不通过 (FAIL)" value="FAIL" />
        <el-option label="返工 (REWORK)" value="REWORK" />
        <el-option label="待人工复核 (REVIEW)" value="REVIEW" />
      </el-select>
    </FilterToolbar>

    <DataPanel title="完工检验明细" :loading="loading" :empty="!loading && rows.length === 0">
      <el-table :data="rows">
      <el-table-column prop="id" label="ID" width="70" />
      <el-table-column prop="workorder_id" label="工单 ID" width="90" />
      <el-table-column prop="result" label="结果" width="100">
        <template #default="{ row }">
          <el-tag :type="resultTagType(row.result)" size="small">{{ resultLabel(row.result) }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="相似度" width="100">
        <template #default="{ row }">{{ similarityPercent(row.similarity_score) }}</template>
      </el-table-column>
      <el-table-column prop="defects" label="缺陷描述" min-width="180" show-overflow-tooltip />
      <el-table-column label="完工照片" width="90">
        <template #default="{ row }">
          <el-image v-if="row.completion_photo_url" :src="row.completion_photo_url" :preview-src-list="[row.completion_photo_url]" fit="cover" class="thumb" />
          <span v-else class="muted">—</span>
        </template>
      </el-table-column>
      <el-table-column label="参考照片" width="90">
        <template #default="{ row }">
          <el-image v-if="row.reference_photo_url" :src="row.reference_photo_url" :preview-src-list="[row.reference_photo_url]" fit="cover" class="thumb" />
          <span v-else class="muted">—</span>
        </template>
      </el-table-column>
      <el-table-column prop="checked_at" label="检验时间" width="170">
        <template #default="{ row }">{{ formatDateTime(row.checked_at) }}</template>
      </el-table-column>
      <el-table-column label="操作" width="80" fixed="right">
        <template #default="{ row }">
          <el-button size="small" @click="openDetail(row)">详情</el-button>
        </template>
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

    <el-dialog v-model="showDetailDialog" title="完工检验详情" width="min(800px, 94vw)" destroy-on-close>
      <template v-if="detailItem">
        <el-descriptions :column="2" border>
          <el-descriptions-item label="ID">{{ detailItem.id }}</el-descriptions-item>
          <el-descriptions-item label="工单 ID">{{ detailItem.workorder_id }}</el-descriptions-item>
          <el-descriptions-item label="结果">
            <el-tag :type="resultTagType(detailItem.result)" size="small">{{ resultLabel(detailItem.result) }}</el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="相似度">{{ similarityPercent(detailItem.similarity_score) }}</el-descriptions-item>
          <el-descriptions-item label="缺陷描述" :span="2">{{ detailItem.defects || "无" }}</el-descriptions-item>
          <el-descriptions-item label="检验时间" :span="2">{{ formatDateTime(detailItem.checked_at) }}</el-descriptions-item>
        </el-descriptions>

        <el-divider content-position="left">照片对比</el-divider>
        <el-row :gutter="16">
          <el-col :span="12">
            <div class="photo-title">完工照片</div>
            <el-image v-if="detailItem.completion_photo_url" :src="detailItem.completion_photo_url" :preview-src-list="[detailItem.completion_photo_url]" fit="contain" class="photo-preview" />
            <el-empty v-else description="无完工照片" :image-size="60" />
          </el-col>
          <el-col :span="12">
            <div class="photo-title">参考照片</div>
            <el-image v-if="detailItem.reference_photo_url" :src="detailItem.reference_photo_url" :preview-src-list="[detailItem.reference_photo_url]" fit="contain" class="photo-preview" />
            <el-empty v-else description="无参考照片" :image-size="60" />
          </el-col>
        </el-row>

        <template v-if="detailItem.check_items && detailItem.check_items.length > 0">
          <el-divider content-position="left">检查项目</el-divider>
          <el-table :data="detailItem.check_items">
            <el-table-column label="检查项" min-width="140">
              <template #default="{ row, $index }">{{ row.name || row.item || `检查项 ${$index + 1}` }}</template>
            </el-table-column>
            <el-table-column label="判定" width="120">
              <template #default="{ row }">{{ itemStatus(row) }}</template>
            </el-table-column>
            <el-table-column label="说明" min-width="160">
              <template #default="{ row }">{{ row.message || row.reason || row.description || "—" }}</template>
            </el-table-column>
          </el-table>
        </template>
      </template>
    </el-dialog>
    </template>
  </PageShell>
</template>

<style scoped>
.filter-id { width: 140px; }
.filter-result { width: 180px; }
.thumb { width: 56px; height: 56px; border-radius: 4px; }
.muted { color: var(--sop-text-muted); }
.photo-title { text-align: center; margin-bottom: 8px; font-weight: 600; }
.photo-preview { width: 100%; max-height: 300px; border: 1px solid var(--sop-border); border-radius: 8px; }
</style>
