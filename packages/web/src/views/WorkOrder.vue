<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import PageShell from "@/components/system/PageShell.vue";
import FilterToolbar from "@/components/system/FilterToolbar.vue";
import MasterDetailLayout from "@/components/system/MasterDetailLayout.vue";
import StatusPill from "@/components/system/StatusPill.vue";
import ActionConfirmDialog from "@/components/system/ActionConfirmDialog.vue";
import { workorderApi, type StepRecordItem, type WorkOrderItem } from "@/api/workorder";
import { stationApi, type StationItem } from "@/api/station";
import { sopApi, type SOPTemplate } from "@/api/sop";
import { parseErrorMsg } from "@/utils/httpError";
import { formatDateTime } from "@/utils/date";
import { downloadExcel } from "@/utils/export";
import { useAuthStore } from "@/stores/auth";
import { clearReturnContext, readReturnContext, saveReturnContext } from "@/utils/returnContext";
import { isValidWorkorderSn, WORKORDER_SN_ERROR } from "@/utils/workorderSn";

const router = useRouter();
const auth = useAuthStore();
const statusLabels: Record<string, string> = {
  running: "进行中",
  awaiting_review: "待检验/复核",
  done: "检验合格",
  aborted: "已异常终止",
};

const workorders = ref<WorkOrderItem[]>([]);
const totalWorkorders = ref(0);
const loading = ref(false);
const listError = ref("");
const lastSuccessAt = ref("");
const stations = ref<StationItem[]>([]);
const templates = ref<SOPTemplate[]>([]);
const filters = ref({ sn: "", status: "", dateRange: null as [string, string] | null });
const pagination = ref({ skip: 0, limit: 50 });
const selectedId = ref<number | null>(null);
const detailWorkorder = ref<WorkOrderItem | null>(null);
const detailSteps = ref<StepRecordItem[]>([]);
const detailLoading = ref(false);
const detailTab = ref("steps");
const leftNotice = ref("");
const showCreate = ref(false);
const createStep = ref<1 | 2>(1);
const createForm = ref({ sn: "", station_id: undefined as number | undefined, sop_template_id: undefined as number | undefined });
const snError = ref("");
const confirmOpen = ref(false);
const confirmKind = ref<"complete" | "abort" | "delete" | "create">("complete");
const confirmTarget = ref<WorkOrderItem | null>(null);
const confirmBusy = ref(false);
const confirmSent = ref(false);
const releaseReasons = ref<string[]>([]);
let detailSeq = 0;
let listSeq = 0;

const activeFilterCount = computed(() => {
  let n = 0;
  if (filters.value.sn) n += 1;
  if (filters.value.status) n += 1;
  if (filters.value.dateRange) n += 1;
  return n;
});

function statusKind(status: string): "ok" | "review" | "ng" | "neutral" {
  if (status === "done") return "ok";
  if (status === "awaiting_review" || status === "running") return "review";
  if (status === "aborted") return "ng";
  return "neutral";
}

async function loadStationsAndTemplates() {
  try {
    const [stRes, tpls] = await Promise.all([stationApi.list(), sopApi.listAllActive()]);
    stations.value = stRes.data;
    templates.value = tpls;
  } catch (e: unknown) {
    ElMessage.warning(parseErrorMsg(e, "加载工位或模板列表失败"));
  }
}

async function loadWorkorders() {
  const seq = ++listSeq;
  loading.value = true;
  listError.value = "";
  try {
    const params: Record<string, unknown> = { ...pagination.value };
    if (filters.value.sn) params.sn = filters.value.sn;
    if (filters.value.status) params.status = filters.value.status;
    if (filters.value.dateRange?.length === 2) {
      params.start_date = filters.value.dateRange[0];
      params.end_date = filters.value.dateRange[1];
    }
    const { data } = await workorderApi.list(params as Parameters<typeof workorderApi.list>[0]);
    if (seq !== listSeq) return;
    workorders.value = data.items;
    totalWorkorders.value = data.total;
    lastSuccessAt.value = new Date().toLocaleString("zh-CN", { hour12: false });
    if (selectedId.value && !data.items.some((item) => item.id === selectedId.value) && !detailWorkorder.value) {
      leftNotice.value = "该工单已离开当前列表";
    }
  } catch (e: unknown) {
    if (seq !== listSeq) return;
    listError.value = parseErrorMsg(e, "加载工单列表失败");
    workorders.value = [];
  } finally {
    if (seq === listSeq) loading.value = false;
  }
}

async function openDetail(row: WorkOrderItem) {
  selectedId.value = row.id;
  detailWorkorder.value = row;
  detailSteps.value = [];
  detailLoading.value = true;
  const seq = ++detailSeq;
  try {
    const [{ data: wo }, { data: steps }] = await Promise.all([workorderApi.get(row.id), workorderApi.steps(row.id)]);
    if (seq !== detailSeq) return;
    detailWorkorder.value = wo;
    detailSteps.value = steps;
  } catch (e: unknown) {
    if (seq !== detailSeq) return;
    ElMessage.error(parseErrorMsg(e, "加载工单详情失败"));
  } finally {
    if (seq === detailSeq) detailLoading.value = false;
  }
}

function closeDetail() {
  selectedId.value = null;
  detailWorkorder.value = null;
}

function goBackToDashboard() {
  const ctx = readReturnContext();
  if (ctx?.source === "dashboard") {
    saveReturnContext({ ...ctx, scrollTop: ctx.scrollTop });
    void router.push("/");
    return;
  }
  clearReturnContext();
}

async function handleExport() {
  const unsupported: string[] = [];
  if (filters.value.sn) unsupported.push("SN 筛选不会进入导出结果");
  if (unsupported.length) {
    ElMessage.warning(`导出范围说明：${unsupported.join("；")}。将按状态与日期导出。`);
  }
  try {
    const params: Record<string, string | undefined> = {};
    if (filters.value.status) params.status = filters.value.status;
    if (filters.value.dateRange?.[0]) params.start_date = filters.value.dateRange[0];
    if (filters.value.dateRange?.[1]) params.end_date = filters.value.dateRange[1];
    await downloadExcel("/export/workorders", "工单列表.xlsx", params);
    ElMessage.success("导出成功");
  } catch {
    ElMessage.error("导出失败");
  }
}

function validateSn(sn: string): boolean {
  if (!isValidWorkorderSn(sn)) {
    snError.value = WORKORDER_SN_ERROR;
    return false;
  }
  snError.value = "";
  return true;
}

function onSnEnter(event: KeyboardEvent) {
  event.preventDefault();
}

function goCreateReview() {
  if (!createForm.value.station_id) {
    ElMessage.warning("请选择工位");
    return;
  }
  if (!createForm.value.sop_template_id) {
    ElMessage.warning("请选择 SOP 模板");
    return;
  }
  if (!validateSn(createForm.value.sn.trim())) return;
  createStep.value = 2;
}

async function submitCreate() {
  confirmBusy.value = true;
  confirmSent.value = true;
  try {
    await workorderApi.create({
      sn: createForm.value.sn.trim(),
      station_id: createForm.value.station_id,
      sop_template_id: createForm.value.sop_template_id,
    });
    ElMessage.success("工单已创建。启动指令由现场页显式确认，本页不会追加 start。");
    showCreate.value = false;
    createStep.value = 1;
    confirmOpen.value = false;
    await loadWorkorders();
  } catch (e: unknown) {
    const status = (e as { response?: { status?: number } }).response?.status;
    if (status === 409) {
      ElMessage.error(parseErrorMsg(e, "该工位已有占用工单，请核对本机输入与实际占用原因"));
    } else if ((e as { code?: string }).code === "ECONNABORTED") {
      ElMessage.warning("结果未知，请核对本站工单");
      await loadWorkorders();
    } else {
      ElMessage.error(parseErrorMsg(e, "创建失败"));
    }
  } finally {
    confirmBusy.value = false;
  }
}

async function prepareComplete(row: WorkOrderItem) {
  try {
    const { data } = await workorderApi.releaseCheck(row.id);
    if (!data.eligible) {
      releaseReasons.value = data.reasons;
      ElMessage.warning(data.reasons.join("；") || "尚未满足合格条件");
      return;
    }
    confirmKind.value = "complete";
    confirmTarget.value = row;
    confirmSent.value = false;
    confirmOpen.value = true;
  } catch (e: unknown) {
    ElMessage.error(parseErrorMsg(e, "放行检查失败"));
  }
}

async function onConfirm(reason: string) {
  const row = confirmTarget.value;
  confirmBusy.value = true;
  confirmSent.value = true;
  try {
    if (confirmKind.value === "create") {
      await submitCreate();
      return;
    }
    if (!row) return;
    if (confirmKind.value === "complete") await workorderApi.complete(row.id);
    if (confirmKind.value === "abort") await workorderApi.abort(row.id, reason);
    if (confirmKind.value === "delete") await workorderApi.delete(row.id);
    ElMessage.success("操作已提交");
    confirmOpen.value = false;
    await loadWorkorders();
  } catch (e: unknown) {
    ElMessage.error(parseErrorMsg(e, "操作失败"));
  } finally {
    confirmBusy.value = false;
  }
}

onMounted(async () => {
  await loadStationsAndTemplates();
  const ctx = readReturnContext();
  if (ctx?.source === "dashboard") {
    filters.value.status = ctx.status;
    pagination.value.skip = ctx.skip;
    pagination.value.limit = ctx.limit;
  }
  await loadWorkorders();
  if (ctx?.workorderId) {
    const found = workorders.value.find((item) => item.id === ctx.workorderId);
    if (found) await openDetail(found);
    else {
      try {
        const { data } = await workorderApi.get(ctx.workorderId);
        await openDetail(data);
        leftNotice.value = data.status !== "awaiting_review" ? "该工单已离开待复核列表" : "";
      } catch {
        leftNotice.value = "该工单已离开待复核列表";
      }
    }
  }
});
</script>

<template>
  <PageShell title="工单管理" scope-label="授权工位范围内工单" :last-success-at="lastSuccessAt" :initial-loading="loading && workorders.length === 0" :refreshing="loading">
    <template #actions>
      <el-button v-if="readReturnContext()?.source === 'dashboard'" @click="goBackToDashboard">返回工作首页</el-button>
      <el-button @click="handleExport">导出 Excel</el-button>
      <el-button type="primary" @click="showCreate = true; createStep = 1">新建工单</el-button>
    </template>

    <p v-if="leftNotice" class="notice">{{ leftNotice }}</p>

    <FilterToolbar :active-count="activeFilterCount" @search="pagination.skip = 0; loadWorkorders()" @clear="filters = { sn: '', status: '', dateRange: null }; pagination.skip = 0; loadWorkorders()">
      <el-input v-model="filters.sn" placeholder="SN 模糊搜索" clearable style="width: 180px" />
      <el-select v-model="filters.status" clearable placeholder="状态" style="width: 150px">
        <el-option label="进行中" value="running" />
        <el-option label="待检验/复核" value="awaiting_review" />
        <el-option label="检验合格" value="done" />
        <el-option label="已中止" value="aborted" />
      </el-select>
    </FilterToolbar>

    <MasterDetailLayout
      :selected-key="selectedId"
      :detail-title="detailWorkorder ? `工单 #${detailWorkorder.id}` : ''"
      :detail-loading="detailLoading"
      @close="closeDetail"
    >
      <template #list>
        <p v-if="listError" class="notice">{{ listError }} <button type="button" @click="loadWorkorders">重试</button></p>
        <table v-else class="wo-table">
          <thead>
            <tr><th>ID</th><th>SN</th><th>工位</th><th>状态</th><th>开始时间</th></tr>
          </thead>
          <tbody>
            <tr
              v-for="row in workorders"
              :key="row.id"
              :class="{ 'is-selected': selectedId === row.id }"
              @click="openDetail(row)"
            >
              <td class="sop-mono">{{ row.id }}</td>
              <td class="sop-mono">{{ row.sn }}</td>
              <td>{{ row.station_code || row.station_id || "—" }}</td>
              <td><StatusPill :kind="statusKind(row.status)" :label="statusLabels[row.status] || row.status" /></td>
              <td>{{ formatDateTime(row.start_time) }}</td>
            </tr>
          </tbody>
        </table>
      </template>
      <template #detail>
        <template v-if="detailWorkorder">
          <p>工单 ID：<span class="sop-mono">{{ detailWorkorder.id }}</span></p>
          <p>工位：{{ detailWorkorder.station_code || detailWorkorder.station_id || "待核对" }}</p>
          <p>完整 SN：<span class="sop-mono">{{ detailWorkorder.sn }}</span></p>
          <p>运行标识：<span class="sop-mono">{{ detailWorkorder.run_id || "历史记录：未绑定" }}</span></p>
          <StatusPill :kind="statusKind(detailWorkorder.status)" :label="statusLabels[detailWorkorder.status] || detailWorkorder.status" />
          <el-tabs v-model="detailTab">
            <el-tab-pane label="步骤记录" name="steps">
              <ul>
                <li v-for="step in detailSteps" :key="step.id">{{ step.step_index }} {{ step.step_name }} · {{ step.result }} · {{ step.confidence || "未获取" }}</li>
              </ul>
            </el-tab-pane>
            <el-tab-pane label="物料" name="material">物料记录请在物料校验页按工单核对。</el-tab-pane>
            <el-tab-pane label="完工检验" name="completion">完工检验请在完工检验页按工单核对。</el-tab-pane>
            <el-tab-pane label="相关证据" name="evidence">证据请从报警或回放页按精确编号定位。</el-tab-pane>
          </el-tabs>
          <div class="detail-actions">
            <el-button v-if="['running', 'awaiting_review'].includes(detailWorkorder.status)" type="success" @click="prepareComplete(detailWorkorder)">检验合格</el-button>
            <el-button v-if="auth.isAdmin && ['running', 'awaiting_review'].includes(detailWorkorder.status)" type="warning" @click="confirmKind = 'abort'; confirmTarget = detailWorkorder; confirmOpen = true; confirmSent = false">异常终止</el-button>
            <el-button v-if="auth.isAdmin" type="danger" @click="confirmKind = 'delete'; confirmTarget = detailWorkorder; confirmOpen = true; confirmSent = false">删除</el-button>
          </div>
        </template>
      </template>
    </MasterDetailLayout>

    <el-dialog v-model="showCreate" title="新建工单" width="520px" destroy-on-close>
      <template v-if="createStep === 1">
        <el-form label-width="110px">
          <el-form-item label="产品 SN" required>
            <el-input v-model="createForm.sn" placeholder="保留大小写与前导零" @keydown.enter="onSnEnter" />
            <p v-if="snError" class="notice">{{ snError }}</p>
          </el-form-item>
          <el-form-item label="工位" required>
            <el-select v-model="createForm.station_id" placeholder="必选" style="width: 100%">
              <el-option v-for="s in stations" :key="s.id" :label="`${s.name} (#${s.id})`" :value="s.id" />
            </el-select>
          </el-form-item>
          <el-form-item label="SOP 模板" required>
            <el-select v-model="createForm.sop_template_id" filterable placeholder="必选" style="width: 100%">
              <el-option v-for="t in templates" :key="t.id" :label="`${t.name} v${t.version}`" :value="t.id" />
            </el-select>
          </el-form-item>
        </el-form>
      </template>
      <template v-else>
        <p>目标工位：{{ stations.find((s) => s.id === createForm.station_id)?.name }}</p>
        <p>完整 SN：<span class="sop-mono">{{ createForm.sn.trim() }}</span></p>
        <p>模板：{{ templates.find((t) => t.id === createForm.sop_template_id)?.name }}</p>
        <p>确认后仅创建工单，不会自动下发启动指令。</p>
      </template>
      <template #footer>
        <el-button @click="showCreate = false">取消</el-button>
        <el-button v-if="createStep === 1" type="primary" @click="goCreateReview">下一步核对</el-button>
        <el-button v-else type="primary" @click="confirmKind = 'create'; confirmOpen = true; confirmSent = false">创建工单</el-button>
      </template>
    </el-dialog>

    <ActionConfirmDialog
      v-model="confirmOpen"
      :title="confirmKind === 'complete' ? '确认检验合格' : confirmKind === 'abort' ? '确认异常终止' : confirmKind === 'delete' ? '确认删除工单' : '确认创建工单'"
      :target="confirmTarget ? `工单 #${confirmTarget.id}` : createForm.sn"
      :impact="confirmKind === 'abort' ? '终止后需现场核实设备是否停机，重测将使用新运行编号。' : '该操作会写入生产记录。'"
      :require-reason="confirmKind === 'abort'"
      :submitting="confirmBusy"
      :request-sent="confirmSent"
      @confirm="onConfirm"
    />
  </PageShell>
</template>

<style scoped>
.wo-table {
  width: 100%;
  border-collapse: collapse;
}
.wo-table th,
.wo-table td {
  padding: 10px 8px;
  border-bottom: 1px solid var(--sop-border);
  text-align: left;
  font-size: 13px;
}
.wo-table tbody tr {
  cursor: pointer;
  height: 44px;
}
.wo-table tbody tr.is-selected {
  background: var(--sop-primary-soft);
  box-shadow: inset 3px 0 0 var(--sop-primary);
}
.notice { color: var(--sop-review); }
.detail-actions { display: flex; gap: 8px; margin-top: 12px; }
</style>
