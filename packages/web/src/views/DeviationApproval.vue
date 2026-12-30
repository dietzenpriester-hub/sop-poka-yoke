<script setup lang="ts">
import { onMounted, ref } from "vue";
import { ElMessage } from "element-plus";
import api from "@/api";
import { useAuthStore } from "@/stores/auth";
import PageShell from "@/components/system/PageShell.vue";
import ActionConfirmDialog from "@/components/system/ActionConfirmDialog.vue";

interface DeviationRow {
  id: number;
  workorder_id: number;
  run_id: string;
  reason_code: string;
  reason_text: string;
  requested_by: number;
  approved_by: number | null;
  status: string;
  manual_release: boolean;
}

const rows = ref<DeviationRow[]>([]);
const workorderId = ref<number | null>(null);
const reasonCode = ref("PROCESS_DEVIATION");
const reasonText = ref("");
const auth = useAuthStore();
const confirmOpen = ref(false);
const confirmKind = ref<"approve" | "execute">("approve");
const confirmRow = ref<DeviationRow | null>(null);
const confirmBusy = ref(false);
const confirmSent = ref(false);

async function load() {
  const response = await api.get<DeviationRow[]>("/operations/deviations");
  rows.value = response.data;
}

async function requestDeviation() {
  if (!workorderId.value) {
    ElMessage.warning("请填写工单编号");
    return;
  }
  await api.post("/operations/deviations", {
    workorder_id: workorderId.value,
    reason_code: reasonCode.value,
    reason_text: reasonText.value,
  });
  ElMessage.success("已提交特批申请，批准后仍不能自动合格");
  await load();
}

function askApprove(row: DeviationRow) {
  if (auth.userId != null && row.requested_by === auth.userId) {
    ElMessage.error("申请人不能批准自己的特批申请");
    return;
  }
  if (!["admin", "supervisor", "quality"].includes(auth.role)) {
    ElMessage.error("当前角色无权批准特批");
    return;
  }
  confirmKind.value = "approve";
  confirmRow.value = row;
  confirmSent.value = false;
  confirmOpen.value = true;
}

function askExecute(row: DeviationRow) {
  confirmKind.value = "execute";
  confirmRow.value = row;
  confirmSent.value = false;
  confirmOpen.value = true;
}

async function onConfirm() {
  const row = confirmRow.value;
  if (!row) return;
  confirmBusy.value = true;
  confirmSent.value = true;
  try {
    if (confirmKind.value === "approve") await api.post(`/operations/deviations/${row.id}/approve`);
    if (confirmKind.value === "execute") {
      await api.post(`/operations/deviations/${row.id}/execute`);
      ElMessage.success("已记录人工放行回执，工单保持待复核");
    }
    confirmOpen.value = false;
    await load();
  } catch {
    ElMessage.error(confirmKind.value === "approve" ? "批准失败，运行可能已变化，请重核" : "执行失败");
  } finally {
    confirmBusy.value = false;
  }
}

onMounted(() => {
  load().catch(() => ElMessage.error("特批列表加载失败"));
});
</script>

<template>
  <PageShell title="特批放行" scope-label="申请、批准、执行三阶段分开">
    <el-alert
      title="特批只保留双人原因和执行回执，不会把本次运行写成自动合格。"
      type="warning"
      show-icon
      :closable="false"
      style="margin-bottom: 16px"
    />
    <el-form inline>
      <el-form-item label="工单 ID">
        <el-input-number v-model="workorderId" :min="1" />
      </el-form-item>
      <el-form-item label="原因码">
        <el-input v-model="reasonCode" style="width: 220px" />
      </el-form-item>
      <el-form-item label="说明">
        <el-input v-model="reasonText" style="width: 280px" />
      </el-form-item>
      <el-form-item>
        <el-button type="primary" @click="requestDeviation">申请</el-button>
      </el-form-item>
    </el-form>
    <el-table :data="rows" size="small">
      <el-table-column prop="id" label="单号" width="80" />
      <el-table-column prop="run_id" label="运行" min-width="220" />
      <el-table-column prop="reason_code" label="原因码" width="180" />
      <el-table-column prop="status" label="状态" width="120" />
      <el-table-column label="操作" width="180">
        <template #default="{ row }">
          <el-button v-if="row.status === 'pending'" link type="primary" @click="askApprove(row)">批准</el-button>
          <el-button v-if="row.status === 'approved'" link type="warning" @click="askExecute(row)">执行</el-button>
        </template>
      </el-table-column>
    </el-table>
    <ActionConfirmDialog
      v-model="confirmOpen"
      :title="confirmKind === 'approve' ? '确认批准特批' : '确认执行回执'"
      :target="confirmRow ? `特批 #${confirmRow.id} / 运行 ${confirmRow.run_id}` : ''"
      :impact="confirmKind === 'execute' ? '执行成功仅写入人工回执，工单仍处待复核而非已完工。' : '批准前请核对该运行是否仍有效。'"
      :submitting="confirmBusy"
      :request-sent="confirmSent"
      @confirm="onConfirm"
    />
  </PageShell>
</template>
