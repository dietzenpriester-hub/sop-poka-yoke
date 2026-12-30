<script setup lang="ts">
import { ref, computed, watch, onMounted, onUnmounted } from "vue";
import axios from "axios";
import { ElMessage, ElMessageBox } from "element-plus";
import { learningApi, type LearningTask, type LearningStep } from "@/api/learning";
import { parseErrorMsg } from "@/utils/httpError";
import { formatDateTime } from "@/utils/date";
import EyewearTrial from "./EyewearTrial.vue";
import PageShell from "@/components/system/PageShell.vue";
import LearningPhaseStepper from "@/components/learning/LearningPhaseStepper.vue";
import LearningUploadPanel from "@/components/learning/LearningUploadPanel.vue";
import LearningReviewWorkspace from "@/components/learning/LearningReviewWorkspace.vue";
import { getJwtRole } from "@/utils/jwt";
import { useAuthStore } from "@/stores/auth";

const auth = useAuthStore();
const isAdmin = computed(() => getJwtRole(auth.token ?? "") === "admin");
const section = ref(isAdmin.value ? "trial" : "draft");
watch(section, value => {
  if (value === "draft") void loadTasks();
});

function isAnalysisRunning(status: string): boolean {
  return !["completed", "failed", "confirmed", "needs_review"].includes(status);
}

function phaseProgress(status: string): string {
  const map: Record<string, string> = {
    phase_1: "运动分析 → 动作段自动分割",
    phase_2: "YOLO 检测每段中的物体",
    phase_3: "VLM 逐段识别操作动作",
    phase_4: "组装步骤 + 生成判定标准",
    phase_5: "绑定参考帧截图",
  };
  return map[status] || "";
}

function statusLabel(status: string): string {
  const map: Record<string, string> = {
    queued: "排队中",
    analyzing: "分析中",
    phase_1: "阶段1·动作分割",
    phase_2: "阶段2·目标检测",
    phase_3: "阶段3·逐段识别",
    phase_4: "阶段4·步骤组装",
    phase_5: "阶段5·参考帧绑定",
    completed: "已完成",
    needs_review: "待复核",
    failed: "失败",
    confirmed: "已确认",
  };
  return map[status] || status;
}

function statusTagType(status: string): "info" | "success" | "warning" | "danger" {
  if (status === "failed") return "danger";
  if (status === "completed") return "success";
  if (status === "confirmed") return "success";
  if (status === "needs_review") return "warning";
  if (isAnalysisRunning(status)) return "warning";
  return "info";
}

type ReviewStatus = LearningStep["review_status"];
type EvidenceStatus = LearningStep["evidence_status"];

function qualityReport(task: LearningTask | null): Record<string, unknown> | null {
  const quality = task?.analysis_detail?.quality;
  if (!quality || typeof quality !== "object" || Array.isArray(quality)) return null;
  return quality as Record<string, unknown>;
}




function inferEvidenceStatus(raw: Record<string, unknown>): EvidenceStatus {
  if (raw.grounding_supported === false || raw.name === "无法确认动作") return "missing";
  const confidence = typeof raw.grounding_confidence === "number" ? raw.grounding_confidence : null;
  if (confidence !== null && confidence < 0.65) return "weak";
  if (!raw.reference_frame_b64 && !raw.reference_frame_url) return "weak";
  return "supported";
}






function reviewProgressText(steps: LearningStep[] | undefined): string {
  const list = steps || [];
  const active = list.filter((s) => s.review_status !== "ignored");
  if (!active.length) return "0/0";
  const confirmed = active.filter((s) => s.review_status === "confirmed").length;
  return `${confirmed}/${active.length}`;
}

function normalizeStep(raw: Record<string, unknown>, index: number): LearningStep {
  const req = raw.required_objects;
  const required_objects = Array.isArray(req) ? req.map(String) : [];
  const seg_ids = raw.segment_ids;
  const segment_ids = Array.isArray(seg_ids) ? seg_ids.map(Number) : [];
  return {
    index: typeof raw.index === "number" ? raw.index : index,
    cycle_no: typeof raw.cycle_no === "number" ? raw.cycle_no : 1,
    name: typeof raw.name === "string" ? raw.name : "",
    description: typeof raw.description === "string" ? raw.description : "",
    required_objects,
    action_type: typeof raw.action_type === "string" ? raw.action_type : "",
    timeout_seconds:
      typeof raw.timeout_seconds === "number" && !Number.isNaN(raw.timeout_seconds)
        ? raw.timeout_seconds
        : 30,
    is_optional: Boolean(raw.is_optional),
    reference_frame_url: typeof raw.reference_frame_url === "string" ? raw.reference_frame_url : "",
    reference_frame_b64: typeof raw.reference_frame_b64 === "string" ? raw.reference_frame_b64 : "",
    reference_frame_timestamp: typeof raw.reference_frame_timestamp === "number" ? raw.reference_frame_timestamp : 0,
    ok_criteria: typeof raw.ok_criteria === "string" ? raw.ok_criteria : "",
    ng_criteria: typeof raw.ng_criteria === "string" ? raw.ng_criteria : "",
    start_sec: typeof raw.start_sec === "number" ? raw.start_sec : 0,
    end_sec: typeof raw.end_sec === "number" ? raw.end_sec : 0,
    segment_ids,
    review_status: ["pending", "confirmed", "ignored", "needs_rework"].includes(String(raw.review_status))
      ? (raw.review_status as ReviewStatus)
      : "pending",
    evidence_status: ["supported", "weak", "missing"].includes(String(raw.evidence_status))
      ? (raw.evidence_status as EvidenceStatus)
      : inferEvidenceStatus(raw),
    confirmation_note: typeof raw.confirmation_note === "string" ? raw.confirmation_note : "",
    human_reviewed: Boolean(raw.human_reviewed),
    reviewed_at: typeof raw.reviewed_at === "string" ? raw.reviewed_at : "",
    grounding_supported: typeof raw.grounding_supported === "boolean" ? raw.grounding_supported : null,
    grounding_confidence: typeof raw.grounding_confidence === "number" ? raw.grounding_confidence : null,
    grounding_issue: typeof raw.grounding_issue === "string" ? raw.grounding_issue : "",
    source_confidence: typeof raw.source_confidence === "number" ? raw.source_confidence : null,
  };
}


const listLoading = ref(false);
const tasks = ref<LearningTask[]>([]);
const total = ref(0);

const productModel = ref("");
const processName = ref("");
const uploadLoading = ref(false);
const uploadPercent = ref(0);
const uploadError = ref("");
const uploadPanel = ref<InstanceType<typeof LearningUploadPanel>>();
const selectedFile = ref<File | null>(null);
const needsEncoding = computed(() => {
  const file = selectedFile.value;
  return file && (file.type !== "video/mp4" || file.size > 100 * 1024 ** 2);
});

const detailVisible = ref(false);
const detailLoading = ref(false);
const currentTask = ref<LearningTask | null>(null);
const editingSteps = ref<LearningStep[]>([]);
const boundariesConfirmed = ref(false);
const savedReview = ref("");
type Cycle = { cycle_no: number; start: number; end: number; actions: string[]; missing: string[] };
const cycles = computed(() => (qualityReport(currentTask.value)?.cycles ?? []) as Cycle[]);
const guideInfo = computed(() => (currentTask.value?.analysis_detail?.guide ?? {}) as {
  product_type?: string; material?: string; quantity?: number; focus?: string;
  required_actions?: string[]; scan_required?: boolean; standard_image?: string;
  tray_roi?: number[]; cycle_cuts?: number[];
});
const reviewSignature = computed(() => JSON.stringify([editingSteps.value, boundariesConfirmed.value]));
const stepsSaving = ref(false);
const confirmLoading = ref(false);
const retryLoading = ref(false);

let pollTimer: ReturnType<typeof setInterval> | null = null;
let detailReqId = 0;

const shouldPoll = computed(() => {
  const listHasActive = tasks.value.some((t) => isAnalysisRunning(t.status));
  const dialogActive =
    detailVisible.value && currentTask.value && isAnalysisRunning(currentTask.value.status);
  return listHasActive || dialogActive;
});

async function loadTasks(showError = true) {
  listLoading.value = true;
  try {
    const { data } = await learningApi.listTasks({ skip: 0, limit: 100 });
    tasks.value = data.items;
    total.value = data.total;
  } catch (e) {
    if (showError) ElMessage.error(parseErrorMsg(e, "加载任务列表失败"));
  } finally {
    listLoading.value = false;
  }
}

async function loadTaskDetail(taskId: string) {
  const reqId = ++detailReqId;
  detailLoading.value = true;
  try {
    const { data } = await learningApi.getTask(taskId);
    if (reqId !== detailReqId) return;
    currentTask.value = data;
    editingSteps.value = (data.steps || []).map((s, i) =>
      normalizeStep(s as unknown as Record<string, unknown>, i)
    );
    boundariesConfirmed.value = data.analysis_detail?.boundaries_confirmed === true;
    savedReview.value = reviewSignature.value;
  } catch (e) {
    if (reqId !== detailReqId) return;
    ElMessage.error(parseErrorMsg(e, "加载任务详情失败"));
    currentTask.value = null;
  } finally {
    if (reqId === detailReqId) {
      detailLoading.value = false;
    }
  }
}

function openDetail(row: LearningTask) {
  detailVisible.value = true;
  void loadTaskDetail(row.task_id);
}

function closeDetail() {
  detailVisible.value = false;
  currentTask.value = null;
  editingSteps.value = [];
}

async function refreshDetailIfOpen() {
  if (!detailVisible.value || !currentTask.value) return;
  await loadTaskDetail(currentTask.value.task_id);
}

let _pollInFlight = false;
function startPolling() {
  if (pollTimer) return;
  pollTimer = setInterval(() => {
    if (_pollInFlight) return;
    _pollInFlight = true;
    void (async () => {
      try {
        await loadTasks(false);
        await refreshDetailIfOpen();
      } finally {
        _pollInFlight = false;
      }
    })();
  }, 5000);
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

watch(
  shouldPoll,
  (v) => {
    if (v) startPolling();
    else stopPolling();
  },
  { immediate: true }
);

onMounted(() => {
  if (section.value === "draft") void loadTasks();
});

onUnmounted(() => {
  stopPolling();
});

function onFileSelected(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  uploadError.value = "";
  if (!file.type.startsWith("video/")) uploadError.value = "请选择视频文件，推荐 MP4 或 MOV";
  else if (!file.size) uploadError.value = "视频文件为空，请重新选择";
  else if (file.size > 5 * 1024 ** 3) uploadError.value = "视频不能超过 5 GB，请缩短视频后重试";
  if (uploadError.value) {
    input.value = "";
    selectedFile.value = null;
    return;
  }
  selectedFile.value = file;
}

function uploadFailure(error: unknown): string {
  if (!axios.isAxiosError(error)) return "上传未完成，请检查任务列表后重试";
  const status = error.response?.status;
  if (status === 413) return parseErrorMsg(error, "上传大小超过网关限制，请压缩视频或联系管理员");
  if (status === 504 || error.code === "ECONNABORTED")
    return parseErrorMsg(error, "等待服务端处理超时，请先刷新任务列表，避免重复上传");
  if (!status) return "网络连接中断，请检查网络并刷新任务列表，确认是否已创建任务";
  return parseErrorMsg(error, `上传失败（HTTP ${status}），请联系管理员检查学习服务`);
}

async function submitUpload() {
  if (uploadLoading.value) return;
  if (!productModel.value.trim() || !processName.value.trim()) {
    ElMessage.warning("请填写产品型号和工序名称");
    return;
  }
  if (!selectedFile.value) {
    ElMessage.warning("请选择视频文件");
    return;
  }
  const formData = new FormData();
  uploadError.value = uploadPanel.value?.appendTo(formData) ?? "";
  if (uploadError.value) return;
  uploadLoading.value = true;
  uploadPercent.value = 0;
  formData.append("video", selectedFile.value);
  try {
    await learningApi.uploadVideo(formData, productModel.value.trim(), processName.value.trim(), (percent) => {
      uploadPercent.value = percent;
    });
    ElMessage.success("视频已上传，分析任务已排队");
    selectedFile.value = null;
    uploadPanel.value?.resetFileInput();
    await loadTasks();
  } catch (e) {
    uploadError.value = uploadFailure(e);
  } finally {
    uploadLoading.value = false;
  }
}

async function handleDelete(row: LearningTask) {
  try {
    await ElMessageBox.confirm(`确定删除任务 ${row.task_id.slice(0, 8)}… 吗？`, "删除确认", {
      type: "warning",
    });
  } catch (e) {
    if (e !== "cancel") ElMessage.error(parseErrorMsg(e, "操作失败"));
    return;
  }
  try {
    await learningApi.deleteTask(row.task_id);
    ElMessage.success("已删除");
    if (currentTask.value?.task_id === row.task_id) closeDetail();
    await loadTasks();
  } catch (e) {
    ElMessage.error(parseErrorMsg(e, "删除失败"));
  }
}

const canEditSteps = computed(() => {
  const t = currentTask.value;
  return Boolean(t && (t.status === "completed" || t.status === "needs_review"));
});

const activeSteps = computed(() => editingSteps.value.filter((s) => s.review_status !== "ignored"));

const confirmedStepCount = computed(() =>
  activeSteps.value.filter((s) => s.review_status === "confirmed").length
);

const weakEvidenceCount = computed(() =>
  activeSteps.value.filter((s) => s.evidence_status !== "supported").length
);

const allActiveStepsConfirmed = computed(() =>
  activeSteps.value.length > 0 && confirmedStepCount.value === activeSteps.value.length
);

const reviewStage = computed(() => {
  const task = currentTask.value;
  if (!task) return 1;
  if (isAnalysisRunning(task.status) || task.status === "queued") return 2;
  if (task.status === "needs_review" || (task.status === "completed" && !allActiveStepsConfirmed.value)) return 3;
  if (task.status === "completed" || task.status === "confirmed") return 4;
  return 1;
});

const canConfirmSteps = computed(() => {
  const t = currentTask.value;
  return Boolean(t && t.status === "completed" && allActiveStepsConfirmed.value && !weakEvidenceCount.value
    && reviewSignature.value === savedReview.value && qualityReport(t)?.passed === true);
});

const canRetryAnalysis = computed(() => {
  const t = currentTask.value;
  return Boolean(
    t
      && !t.template_id
      && ["failed", "needs_review", "completed"].includes(t.status)
  );
});

async function saveSteps() {
  if (!currentTask.value) return;
  stepsSaving.value = true;
  try {
    await learningApi.updateSteps(currentTask.value.task_id, editingSteps.value, boundariesConfirmed.value);
    ElMessage.success("步骤已保存");
    await loadTaskDetail(currentTask.value.task_id);
    await loadTasks(false);
  } catch (e) {
    ElMessage.error(parseErrorMsg(e, "保存失败"));
  } finally {
    stepsSaving.value = false;
  }
}

async function confirmGenerate() {
  if (!currentTask.value) return;
  try {
    await ElMessageBox.confirm(
      "确认后将根据当前步骤生成 SOP 草稿模板，是否继续？",
      "确认并生成模板",
      { type: "warning" }
    );
  } catch (e) {
    if (e !== "cancel") ElMessage.error(parseErrorMsg(e, "操作失败"));
    return;
  }
  confirmLoading.value = true;
  try {
    const { data } = await learningApi.confirmTask(currentTask.value.task_id);
    ElMessage.success(`模板已生成，ID: ${data.template_id}`);
    await loadTaskDetail(currentTask.value.task_id);
    await loadTasks(false);
  } catch (e) {
    ElMessage.error(parseErrorMsg(e, "生成失败"));
  } finally {
    confirmLoading.value = false;
  }
}

async function retryAnalysis() {
  if (!currentTask.value) return;
  try {
    const message = currentTask.value.status === "completed"
      ? "重新分析会覆盖当前识别步骤，适合当前结果与视频明显不匹配的情况。是否继续？"
      : "将使用原视频重新排队分析，是否继续？";
    await ElMessageBox.confirm(message, "重新分析", { type: "warning" });
  } catch (e) {
    if (e !== "cancel") ElMessage.error(parseErrorMsg(e, "操作失败"));
    return;
  }
  retryLoading.value = true;
  try {
    const { data } = await learningApi.retryTask(currentTask.value.task_id);
    currentTask.value = data;
    editingSteps.value = [];
    ElMessage.success("分析任务已重新排队");
    await loadTasks(false);
  } catch (e) {
    ElMessage.error(parseErrorMsg(e, "重试失败"));
  } finally {
    retryLoading.value = false;
  }
}

</script>

<template>
  <PageShell title="工位验证与标准学习" scope-label="准备资料 → 五阶段分析进度 → 人工复核 → 生成草稿">
    <LearningPhaseStepper :stage="reviewStage" :phase-hint="currentTask ? phaseProgress(currentTask.status) : ''" />
    <el-tabs v-if="isAdmin" v-model="section" class="learning-sections">
      <el-tab-pane label="工位验证" name="trial" />
      <el-tab-pane label="AI 辅助草稿" name="draft" />
    </el-tabs>
    <EyewearTrial v-if="isAdmin" v-show="section === 'trial'" />
    <section v-show="section === 'draft'">
    <p class="page-desc">
      根据视频整理候选步骤，人工确认后只生成未启用草稿。动作描述不能代替产品检测。
      已覆盖能力可到 <router-link to="/workflow">通用工艺工作台</router-link> 绑定工位并旁路验证。
    </p>

    <el-card class="section-card" shadow="never">
      <template #header>
        <span>学习任务列表</span>
        <span class="header-meta">共 {{ total }} 条</span>
      </template>
      <el-table v-loading="listLoading" :data="tasks" stripe style="width: 100%" empty-text="暂无任务">
        <el-table-column label="任务 ID" min-width="120">
          <template #default="{ row }">
            <el-tooltip :content="row.task_id" placement="top">
              <span class="mono">{{ row.task_id.slice(0, 8) }}…</span>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column prop="product_model" label="产品型号" min-width="110" />
        <el-table-column prop="process_name" label="工序名称" min-width="110" />
        <el-table-column label="状态" width="130">
          <template #default="{ row }">
            <el-tag :type="statusTagType(row.status)" size="small">{{ statusLabel(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="复核" width="100">
          <template #default="{ row }">
            <span class="review-progress">{{ reviewProgressText(row.steps) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="进度" min-width="200">
          <template #default="{ row }">
            <el-progress
              :percentage="Math.round((row.progress ?? 0) * 100)"
              :status="row.status === 'failed' ? 'exception' : undefined"
              :stroke-width="10"
            />
            <span v-if="phaseProgress(row.status)" class="phase-hint">{{ phaseProgress(row.status) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="创建时间" min-width="170">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="160" fixed="right">
          <template #default="{ row }">
            <el-button type="primary" link @click="openDetail(row)">查看详情</el-button>
            <el-button type="danger" link @click="handleDelete(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <LearningUploadPanel
      ref="uploadPanel"
      v-model:product-model="productModel"
      v-model:process-name="processName"
      :upload-loading="uploadLoading"
      :upload-percent="uploadPercent"
      :upload-error="uploadError"
      :selected-file="selectedFile"
      :needs-encoding="Boolean(needsEncoding)"
      @file-selected="onFileSelected"
      @submit="submitUpload"
    />

    <el-dialog
      v-model="detailVisible"
      title="任务详情"
      width="min(920px, 96vw)"
      destroy-on-close
      class="detail-dialog"
      @closed="closeDetail"
    >
      <div v-loading="detailLoading">
        <LearningReviewWorkspace
          :current-task="currentTask"
          :editing-steps="editingSteps"
          :cycles="cycles"
          :boundaries-confirmed="boundariesConfirmed"
          :can-edit-steps="canEditSteps"
          :can-confirm-steps="canConfirmSteps"
          :can-retry-analysis="canRetryAnalysis"
          :all-active-steps-confirmed="allActiveStepsConfirmed"
          :confirmed-step-count="confirmedStepCount"
          :active-step-count="activeSteps.length"
          :weak-evidence-count="weakEvidenceCount"
          :saved-review="savedReview"
          :review-signature="reviewSignature"
          :steps-saving="stepsSaving"
          :confirm-loading="confirmLoading"
          :retry-loading="retryLoading"
          :guide-info="guideInfo"
          @update:boundaries-confirmed="boundariesConfirmed = $event"
          @save="saveSteps"
          @confirm="confirmGenerate"
          @retry="retryAnalysis"
        />
      </div>
    </el-dialog>
    </section>
  </PageShell>
</template>

<style scoped>
.review-steps {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 0;
  margin: 0 0 16px;
  list-style: none;
}
.review-steps li {
  padding: 6px 10px;
  border: 1px solid var(--sop-border);
  border-radius: var(--sop-radius-ctrl);
  background: var(--sop-bg-panel);
}
.review-steps li.is-active {
  border-color: var(--sop-primary);
  background: var(--sop-primary-soft);
}

.page-title {
  margin: 0 0 8px;
  font-size: 22px;
  font-weight: 600;
}

.page-desc {
  margin: 0 0 20px;
  color: var(--el-text-color-secondary);
  font-size: 14px;
}

.section-card {
  margin-bottom: 20px;
}

.section-card :deep(.el-card__header) {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.header-meta {
  font-size: 13px;
  color: var(--el-text-color-secondary);
}

.phase-hint {
  display: block;
  font-size: 11px;
  color: var(--el-text-color-secondary);
  margin-top: 2px;
}

.review-progress {
  color: var(--el-text-color-regular);
  font-variant-numeric: tabular-nums;
}

.mono {
  font-family: ui-monospace, monospace;
  font-size: 12px;
}

.small-path {
  word-break: break-all;
  font-size: 12px;
}

.upload-form {
  max-width: 560px;
}

.cycle-review {
  margin: 16px 0;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.cycle-row {
  padding: 10px 0;
  border-bottom: 1px solid var(--el-border-color-lighter);
}

.video-picker {
  width: 100%;
  min-width: 0;
  overflow-wrap: anywhere;
}

.video-name {
  margin-left: 8px;
}

.upload-error {
  color: var(--el-color-danger);
  line-height: 1.5;
  margin-top: 6px;
}

.task-desc {
  margin-bottom: 16px;
}

.detail-collapse {
  margin-bottom: 16px;
}

.steps-heading {
  margin: 16px 0 12px;
  font-size: 16px;
}

.review-alert {
  margin-bottom: 14px;
}

.step-card {
  margin-bottom: 8px;
}

.detail-actions {
  margin-top: 20px;
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: center;
}

.confirm-disabled-tip {
  color: var(--el-color-warning);
  font-size: 13px;
}

.quality-alert {
  width: 100%;
}

.quality-issues {
  margin: 8px 0 0;
  padding-left: 18px;
  line-height: 1.8;
}

.step-card-body {
  display: flex;
  gap: 16px;
}

.step-ref-frame {
  flex-shrink: 0;
  width: 160px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
}

.step-ref-frame img {
  width: 160px;
  border-radius: 6px;
  border: 1px solid var(--el-border-color-lighter);
  object-fit: cover;
}

.ref-frame-time {
  font-size: 11px;
  color: var(--el-text-color-secondary);
  font-family: ui-monospace, monospace;
}

.step-form-area {
  flex: 1;
  min-width: 0;
}

.step-review-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}

.confidence-text {
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

.step-grounding-alert {
  margin-bottom: 10px;
}

.step-time-badge {
  display: inline-block;
  margin-bottom: 8px;
  padding: 2px 10px;
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
  border-radius: 10px;
  font-size: 12px;
  font-family: ui-monospace, monospace;
}

@media (max-width: 768px) {
  .sop-learning-page {
    padding: 12px;
  }
  .step-card-body {
    flex-direction: column;
  }
  .step-ref-frame {
    width: 100%;
  }
  .step-ref-frame img {
    width: 100%;
    max-height: 200px;
  }
}
</style>
