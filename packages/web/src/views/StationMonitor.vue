<script setup lang="ts">
import { ref, onMounted } from "vue";
import { ElMessage } from "element-plus";
import { stationApi, type StationItem, type StationStats } from "@/api/station";
import { parseErrorMsg } from "@/utils/httpError";
import { formatDateTime } from "@/utils/date";
import PageShell from "@/components/system/PageShell.vue";
import FilterToolbar from "@/components/system/FilterToolbar.vue";
import ActionConfirmDialog from "@/components/system/ActionConfirmDialog.vue";

const stations = ref<StationItem[]>([]);
const loading = ref(false);
const lineFilter = ref("");

const showCreateDialog = ref(false);
const showEditDialog = ref(false);
const showStatsDialog = ref(false);
const editingStation = ref<StationItem | null>(null);
const stationStats = ref<StationStats | null>(null);

const createForm = ref({ name: "", line_id: "", edge_device_id: "", rtsp_url: "", description: "" });
const editForm = ref({ name: "", line_id: "", edge_device_id: "", rtsp_url: "", description: "" });
const deleteOpen = ref(false);
const deleteTarget = ref<StationItem | null>(null);
const deleteBusy = ref(false);

async function loadStations() {
  loading.value = true;
  try {
    const params: Record<string, unknown> = {};
    if (lineFilter.value) params.line_id = lineFilter.value;
    const { data } = await stationApi.list(params as Parameters<typeof stationApi.list>[0]);
    stations.value = data;
  } catch (e: unknown) {
    ElMessage.error(parseErrorMsg(e, "加载工位列表失败"));
  } finally {
    loading.value = false;
  }
}

async function handleCreate() {
  if (!createForm.value.name) {
    ElMessage.warning("请填写工位名称");
    return;
  }
  try {
    await stationApi.create(createForm.value);
    ElMessage.success("工位已创建");
    showCreateDialog.value = false;
    createForm.value = { name: "", line_id: "", edge_device_id: "", rtsp_url: "", description: "" };
    loadStations();
  } catch (e: unknown) {
    ElMessage.error(parseErrorMsg(e, "创建失败"));
  }
}

function openEdit(station: StationItem) {
  editingStation.value = station;
  editForm.value = {
    name: station.name,
    line_id: station.line_id,
    edge_device_id: station.edge_device_id,
    // 接口返回的是脱敏地址，留空表示不修改；填写则整体覆盖。
    rtsp_url: "",
    description: station.description,
  };
  showEditDialog.value = true;
}

async function handleUpdate() {
  if (!editingStation.value) return;
  try {
    const payload: {
      name: string;
      line_id: string;
      edge_device_id: string;
      description: string;
      rtsp_url?: string;
    } = {
      name: editForm.value.name,
      line_id: editForm.value.line_id,
      edge_device_id: editForm.value.edge_device_id,
      description: editForm.value.description,
    };
    if (editForm.value.rtsp_url.trim()) payload.rtsp_url = editForm.value.rtsp_url.trim();
    await stationApi.update(editingStation.value.id, payload);
    ElMessage.success("工位信息已更新");
    showEditDialog.value = false;
    loadStations();
  } catch (e: unknown) {
    ElMessage.error(parseErrorMsg(e, "更新失败"));
  }
}

function askDelete(station: StationItem) {
  deleteTarget.value = station;
  deleteOpen.value = true;
}

async function handleDelete() {
  const station = deleteTarget.value;
  if (!station) return;
  deleteBusy.value = true;
  try {
    await stationApi.delete(station.id);
    ElMessage.success("工位已删除");
    deleteOpen.value = false;
    loadStations();
  } catch (e: unknown) {
    const status = (e as { response?: { status?: number } }).response?.status;
    ElMessage.error(status === 409 ? parseErrorMsg(e, "工位仍有关联记录，已保留原对象") : parseErrorMsg(e, "删除失败"));
  } finally {
    deleteBusy.value = false;
  }
}

async function viewStats(station: StationItem) {
  try {
    const { data } = await stationApi.stats(station.id);
    stationStats.value = data;
    showStatsDialog.value = true;
  } catch (e: unknown) {
    ElMessage.error(parseErrorMsg(e, "获取统计失败"));
  }
}

onMounted(() => loadStations());
</script>

<template>
  <PageShell title="工位管理" scope-label="脱敏 RTSP 留空表示不修改">
    <template #actions>
      <el-button type="primary" @click="showCreateDialog = true">新增工位</el-button>
    </template>
    <FilterToolbar :active-count="lineFilter ? 1 : 0" @search="loadStations" @clear="lineFilter = ''; loadStations()">
      <el-input v-model="lineFilter" placeholder="产线筛选" clearable class="line-filter" />
    </FilterToolbar>

    <div class="data-table">
      <el-table :data="stations" v-loading="loading">
      <el-table-column prop="id" label="ID" width="70" />
      <el-table-column prop="name" label="工位名称" width="120" />
      <el-table-column prop="line_id" label="产线" width="100" />
      <el-table-column prop="edge_device_id" label="边缘设备" width="140" show-overflow-tooltip />
      <el-table-column prop="rtsp_url" label="摄像头 URL" min-width="200" show-overflow-tooltip />
      <el-table-column prop="description" label="描述" min-width="150" show-overflow-tooltip />
      <el-table-column prop="created_at" label="创建时间" width="170">
        <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
      </el-table-column>
      <el-table-column label="操作" width="240" fixed="right">
        <template #default="{ row }">
          <el-button size="small" @click="viewStats(row)">统计</el-button>
          <el-button size="small" @click="openEdit(row)">编辑</el-button>
          <el-button size="small" type="danger" @click="askDelete(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>
    </div>

    <!-- 创建对话框 -->
    <el-dialog v-model="showCreateDialog" title="新增工位" width="520px">
      <el-form :model="createForm" label-width="100px">
        <el-form-item label="工位名称"><el-input v-model="createForm.name" placeholder="如 ST-01" /></el-form-item>
        <el-form-item label="所属产线"><el-input v-model="createForm.line_id" placeholder="如 LINE-A" /></el-form-item>
        <el-form-item label="边缘设备 ID"><el-input v-model="createForm.edge_device_id" /></el-form-item>
        <el-form-item label="摄像头 URL"><el-input v-model="createForm.rtsp_url" placeholder="rtsp://..." /></el-form-item>
        <el-form-item label="描述"><el-input v-model="createForm.description" type="textarea" :rows="2" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showCreateDialog = false">取消</el-button>
        <el-button type="primary" @click="handleCreate">创建</el-button>
      </template>
    </el-dialog>

    <!-- 编辑对话框 -->
    <el-dialog v-model="showEditDialog" title="编辑工位" width="520px">
      <el-form :model="editForm" label-width="100px">
        <el-form-item label="工位名称"><el-input v-model="editForm.name" /></el-form-item>
        <el-form-item label="所属产线"><el-input v-model="editForm.line_id" /></el-form-item>
        <el-form-item label="边缘设备 ID"><el-input v-model="editForm.edge_device_id" /></el-form-item>
        <el-form-item label="摄像头 URL">
          <el-input v-model="editForm.rtsp_url" placeholder="留空表示不修改，填写则整体覆盖" />
        </el-form-item>
        <el-form-item label="描述"><el-input v-model="editForm.description" type="textarea" :rows="2" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showEditDialog = false">取消</el-button>
        <el-button type="primary" @click="handleUpdate">保存</el-button>
      </template>
    </el-dialog>

    <!-- 统计对话框 -->
    <el-dialog v-model="showStatsDialog" :title="`工位统计 — ${stationStats?.name}`" width="400px">
      <el-descriptions :column="1" border v-if="stationStats">
        <el-descriptions-item label="工位名称">{{ stationStats.name }}</el-descriptions-item>
        <el-descriptions-item label="关联工单数">{{ stationStats.workorder_count }}</el-descriptions-item>
        <el-descriptions-item label="报警数">{{ stationStats.alert_count }}</el-descriptions-item>
      </el-descriptions>
    </el-dialog>
    <ActionConfirmDialog
      v-model="deleteOpen"
      title="确认删除工位"
      :target="deleteTarget ? deleteTarget.name : ''"
      impact="删除后该工位将从管理列表移除；若仍有关联记录，服务端会拒绝并保留原对象。"
      confirm-label="确认删除"
      :submitting="deleteBusy"
      @confirm="handleDelete"
    />
  </PageShell>
</template>

<style scoped>
.line-filter {
  width: 140px;
}
</style>
