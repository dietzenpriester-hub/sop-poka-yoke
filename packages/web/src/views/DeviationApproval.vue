<script setup lang="ts">
import { onMounted, ref } from "vue";
import { ElMessage } from "element-plus";
import api from "@/api";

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

async function approve(id: number) {
  await api.post(`/operations/deviations/${id}/approve`);
  await load();
}

async function execute(id: number) {
  await api.post(`/operations/deviations/${id}/execute`);
  ElMessage.success("已记录人工放行回执，工单保持待复核");
  await load();
}

onMounted(() => {
  load().catch(() => ElMessage.error("特批列表加载失败"));
});
</script>

<template>
  <div>
    <div class="page-header">
      <h2>特批放行</h2>
    </div>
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
          <el-button v-if="row.status === 'pending'" link type="primary" @click="approve(row.id)">批准</el-button>
          <el-button v-if="row.status === 'approved'" link type="warning" @click="execute(row.id)">执行</el-button>
        </template>
      </el-table-column>
    </el-table>
  </div>
</template>
