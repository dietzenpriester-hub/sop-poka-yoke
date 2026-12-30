<script setup lang="ts">
import { formatDateTime } from "@/utils/date";
import type { LearningStep, LearningTask } from "@/api/learning";

type Cycle = { cycle_no: number; start: number; end: number; actions: string[]; missing: string[] };
type ReviewStatus = LearningStep["review_status"];
type EvidenceStatus = LearningStep["evidence_status"];

defineProps<{
  currentTask: LearningTask | null;
  editingSteps: LearningStep[];
  cycles: Cycle[];
  boundariesConfirmed: boolean;
  canEditSteps: boolean;
  canConfirmSteps: boolean;
  canRetryAnalysis: boolean;
  allActiveStepsConfirmed: boolean;
  confirmedStepCount: number;
  activeStepCount: number;
  weakEvidenceCount: number;
  savedReview: string;
  reviewSignature: string;
  stepsSaving: boolean;
  confirmLoading: boolean;
  retryLoading: boolean;
  guideInfo: {
    product_type?: string;
    material?: string;
    quantity?: number;
    focus?: string;
    required_actions?: string[];
    scan_required?: boolean;
    standard_image?: string;
    tray_roi?: number[];
    cycle_cuts?: number[];
  };
}>();

const emit = defineEmits<{
  "update:boundariesConfirmed": [value: boolean];
  save: [];
  confirm: [];
  retry: [];
}>();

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
  if (status === "completed" || status === "confirmed") return "success";
  if (status === "needs_review") return "warning";
  return "info";
}

function qualityReport(task: LearningTask | null): Record<string, unknown> | null {
  const quality = task?.analysis_detail?.quality;
  if (!quality || typeof quality !== "object" || Array.isArray(quality)) return null;
  return quality as Record<string, unknown>;
}

function qualityIssues(task: LearningTask | null): Array<{ code: string; message: string }> {
  const issues = qualityReport(task)?.issues;
  if (!Array.isArray(issues)) return [];
  return issues.map((item) => {
    const issue = item as Record<string, unknown>;
    return { code: String(issue.code || ""), message: String(issue.message || "") };
  });
}

function qualityAlertType(task: LearningTask | null): "success" | "warning" {
  return qualityReport(task)?.passed === true ? "success" : "warning";
}

function qualityAlertTitle(task: LearningTask | null): string {
  const report = qualityReport(task);
  if (!report) return "";
  const score = typeof report.score === "number" ? `，评分 ${Math.round(report.score * 100)}%` : "";
  if (report.passed === true && report.manual_reviewed === true) return `人工复核通过${score}`;
  return report.passed === true ? `质量评估通过${score}` : `学习结果需要人工复核${score}`;
}

function reviewStatusLabel(status: ReviewStatus): string {
  const map: Record<ReviewStatus, string> = {
    pending: "待确认",
    confirmed: "已确认",
    ignored: "已忽略",
    needs_rework: "需重分析",
  };
  return map[status] || status;
}

function reviewStatusTagType(status: ReviewStatus): "info" | "success" | "warning" | "danger" {
  if (status === "confirmed") return "success";
  if (status === "ignored") return "info";
  if (status === "needs_rework") return "danger";
  return "warning";
}

function evidenceStatusLabel(status: EvidenceStatus): string {
  const map: Record<string, string> = {
    supported: "证据充分",
    weak: "证据偏弱",
    missing: "证据不足",
    "": "未评估",
  };
  return map[status] || status;
}

function evidenceStatusTagType(status: EvidenceStatus): "info" | "success" | "warning" | "danger" {
  if (status === "supported") return "success";
  if (status === "missing") return "danger";
  if (status === "weak") return "warning";
  return "info";
}

function groundingConfidenceText(step: LearningStep): string {
  if (step.evidence_status === "missing") return "";
  if (typeof step.grounding_confidence !== "number") return "";
  return `${Math.round(step.grounding_confidence * 100)}%`;
}

function formatTimeSec(sec: number): string {
  if (!sec) return "0:00";
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${m}:${s.toString().padStart(2, "0")}`;
}

function analysisDetailEntries(task: LearningTask): { key: string; value: string }[] {
  const d = task.analysis_detail || {};
  return Object.entries(d)
    .filter(([key]) => !["guide", "quality"].includes(key))
    .map(([k, v]) => ({
      key: k,
      value: typeof v === "object" ? JSON.stringify(v) : String(v),
    }));
}
</script>

<template>
  <div v-if="currentTask">
    <el-descriptions :column="2" border class="task-desc">
      <el-descriptions-item label="产品型号">{{ currentTask.product_model }}</el-descriptions-item>
      <el-descriptions-item label="工序名称">{{ currentTask.process_name }}</el-descriptions-item>
      <el-descriptions-item label="状态">
        <el-tag :type="statusTagType(currentTask.status)" size="small">{{ statusLabel(currentTask.status) }}</el-tag>
      </el-descriptions-item>
      <el-descriptions-item label="进度">
        <el-progress
          :percentage="Math.round((currentTask.progress ?? 0) * 100)"
          :status="currentTask.status === 'failed' ? 'exception' : undefined"
        />
      </el-descriptions-item>
      <el-descriptions-item label="视频路径" :span="2">
        <span class="mono small-path">{{ currentTask.video_path || "—" }}</span>
      </el-descriptions-item>
      <el-descriptions-item v-if="currentTask.error_message" label="错误信息" :span="2">
        <el-alert type="error" :closable="false" show-icon>{{ currentTask.error_message }}</el-alert>
      </el-descriptions-item>
      <el-descriptions-item v-if="Object.keys(guideInfo).length" label="工艺引导" :span="2">
        <div>{{ [guideInfo.product_type, guideInfo.material, guideInfo.quantity ? `每件 ${guideInfo.quantity}` : "", guideInfo.focus].filter(Boolean).join(" · ") }}</div>
        <div v-if="guideInfo.required_actions?.length">必做顺序：{{ guideInfo.required_actions.join(" → ") }}</div>
        <div v-if="guideInfo.tray_roi">托盘区域（%）：{{ guideInfo.tray_roi.join("，") }} · 装盘动作须与周期末 5 秒重叠</div>
        <div v-if="guideInfo.cycle_cuts?.length">手动分界（秒）：{{ guideInfo.cycle_cuts.join("，") }}</div>
        <div v-if="guideInfo.scan_required">要求扫码，设备成功回执另行核对</div>
        <img v-if="guideInfo.standard_image" :src="'data:image/jpeg;base64,' + guideInfo.standard_image" width="120" alt="成品参考图，不作为判定证据" />
      </el-descriptions-item>
      <el-descriptions-item v-if="qualityReport(currentTask)" label="质量评估" :span="2">
        <el-alert :type="qualityAlertType(currentTask)" :title="qualityAlertTitle(currentTask)" :closable="false" show-icon class="quality-alert">
          <ul v-if="qualityIssues(currentTask).length" class="quality-issues">
            <li v-for="issue in qualityIssues(currentTask)" :key="issue.code + issue.message">{{ issue.message }}</li>
          </ul>
        </el-alert>
      </el-descriptions-item>
      <el-descriptions-item label="复核进度">{{ confirmedStepCount }} / {{ activeStepCount }}</el-descriptions-item>
      <el-descriptions-item label="弱证据步骤">{{ weakEvidenceCount }}</el-descriptions-item>
      <el-descriptions-item label="模板 ID">{{ currentTask.template_id ?? "—" }}</el-descriptions-item>
      <el-descriptions-item label="完成时间">{{ formatDateTime(currentTask.completed_at) }}</el-descriptions-item>
    </el-descriptions>

    <section v-if="cycles.length > 1" class="cycle-review">
      <h4>逐件核对 · {{ cycles.length }} 个候选周期</h4>
      <div v-for="c in cycles" :key="c.cycle_no" class="cycle-row">
        <strong>第 {{ c.cycle_no }} 件 · {{ c.start }}～{{ c.end }} 秒</strong>
        <div>{{ c.actions.join(" → ") || "暂无证据充分的动作" }}</div>
        <div v-if="c.missing.length" class="upload-error">缺失或顺序不符：{{ c.missing.join("、") }}</div>
      </div>
      <el-checkbox
        :model-value="boundariesConfirmed"
        :disabled="!canEditSteps"
        @update:model-value="emit('update:boundariesConfirmed', Boolean($event))"
      >
        已核对周期分界，确认没有跨件
      </el-checkbox>
      <div>保存后重新比对。各件一致时，仅以第一件生成一套未启用草稿。</div>
    </section>

    <el-collapse class="detail-collapse">
      <el-collapse-item title="分析详情" name="analysis">
        <el-descriptions v-if="analysisDetailEntries(currentTask).length" :column="1" border size="small">
          <el-descriptions-item v-for="item in analysisDetailEntries(currentTask)" :key="item.key" :label="item.key">
            {{ item.value }}
          </el-descriptions-item>
        </el-descriptions>
        <el-empty v-else description="暂无分析详情" />
      </el-collapse-item>
    </el-collapse>

    <h4 class="steps-heading">识别步骤（{{ editingSteps.length }} 步）</h4>
    <el-alert
      v-if="canEditSteps && !allActiveStepsConfirmed"
      type="warning"
      :closable="false"
      show-icon
      class="review-alert"
      title="候选步骤需逐步复核后才能生成模板"
    />
    <el-timeline v-if="editingSteps.length">
      <el-timeline-item
        v-for="(step, idx) in editingSteps"
        :key="idx"
        :timestamp="cycles.length > 1 ? `第 ${step.cycle_no} 件 · #${idx + 1}` : `#${idx + 1}`"
        placement="top"
      >
        <el-card shadow="hover" class="step-card">
          <div class="step-card-body">
            <div v-if="step.reference_frame_b64" class="step-ref-frame">
              <img :src="'data:image/jpeg;base64,' + step.reference_frame_b64" alt="参考帧" />
              <span class="ref-frame-time">{{ formatTimeSec(step.reference_frame_timestamp) }}</span>
            </div>
            <div class="step-form-area">
              <div v-if="step.start_sec || step.end_sec" class="step-time-badge">
                {{ formatTimeSec(step.start_sec) }} ~ {{ formatTimeSec(step.end_sec) }}
              </div>
              <div class="step-review-row">
                <el-tag :type="evidenceStatusTagType(step.evidence_status)" size="small">{{ evidenceStatusLabel(step.evidence_status) }}</el-tag>
                <el-tag :type="reviewStatusTagType(step.review_status)" size="small">{{ reviewStatusLabel(step.review_status) }}</el-tag>
                <span v-if="groundingConfidenceText(step)" class="confidence-text">视觉证据 {{ groundingConfidenceText(step) }}</span>
              </div>
              <el-alert v-if="step.grounding_issue" type="warning" :closable="false" class="step-grounding-alert" :title="step.grounding_issue" />
              <el-form label-width="120px" size="small" :disabled="!canEditSteps">
                <el-form-item label="复核结论">
                  <el-radio-group v-model="step.review_status">
                    <el-radio-button label="pending">待确认</el-radio-button>
                    <el-radio-button label="confirmed" :disabled="step.evidence_status !== 'supported' || step.segment_ids.length > 2">已确认</el-radio-button>
                    <el-radio-button label="needs_rework">需重分析</el-radio-button>
                    <el-radio-button label="ignored">忽略</el-radio-button>
                  </el-radio-group>
                </el-form-item>
                <el-form-item label="名称"><el-input v-model="step.name" /></el-form-item>
                <el-form-item label="描述"><el-input v-model="step.description" type="textarea" :rows="2" /></el-form-item>
                <el-form-item label="动作类型">
                  <el-select v-model="step.action_type" placeholder="选择类型" class="full-width">
                    <el-option label="装配 (assemble)" value="assemble" />
                    <el-option label="检查 (inspect)" value="inspect" />
                    <el-option label="取料 (pick)" value="pick" />
                    <el-option label="放置 (place)" value="place" />
                    <el-option label="拧螺丝 (screw)" value="screw" />
                    <el-option label="其他 (other)" value="other" />
                  </el-select>
                </el-form-item>
                <el-form-item label="超时 (秒)">
                  <el-input-number v-model="step.timeout_seconds" :min="0" :max="600" />
                  <span>0 表示未设置节拍限制</span>
                </el-form-item>
                <el-form-item label="必选对象">
                  <el-select v-model="step.required_objects" multiple filterable allow-create default-first-option placeholder="输入后回车添加" class="full-width" />
                </el-form-item>
                <el-form-item label="可选步骤"><el-switch v-model="step.is_optional" /></el-form-item>
                <el-form-item label="OK 判定">
                  <el-input v-model="step.ok_criteria" :disabled="step.evidence_status === 'missing'" type="textarea" :rows="2" placeholder="合格判定标准（如：螺丝完全拧入，与表面齐平）" />
                </el-form-item>
                <el-form-item label="NG 判定">
                  <el-input v-model="step.ng_criteria" :disabled="step.evidence_status === 'missing'" type="textarea" :rows="2" placeholder="不合格判定标准（如：螺丝凸出、歪斜或未拧紧）" />
                </el-form-item>
                <el-form-item label="复核备注"><el-input v-model="step.confirmation_note" type="textarea" :rows="2" /></el-form-item>
              </el-form>
            </div>
          </div>
        </el-card>
      </el-timeline-item>
    </el-timeline>
    <el-empty v-else description="暂无步骤（分析完成后将显示）" />

    <div class="detail-actions">
      <el-button type="primary" :loading="stepsSaving" :disabled="!canEditSteps || !editingSteps.length" @click="emit('save')">保存复核结果</el-button>
      <el-button type="success" :loading="confirmLoading" :disabled="!canConfirmSteps" @click="emit('confirm')">确认并生成模板</el-button>
      <span v-if="canEditSteps && !allActiveStepsConfirmed" class="confirm-disabled-tip">{{ activeStepCount - confirmedStepCount }} 个有效步骤待确认</span>
      <span v-else-if="canEditSteps && savedReview !== reviewSignature" class="confirm-disabled-tip">请先保存复核结果</span>
      <el-button v-if="canRetryAnalysis" type="warning" :loading="retryLoading" @click="emit('retry')">
        {{ currentTask.status === "completed" ? "重新分析" : "重试分析" }}
      </el-button>
    </div>
  </div>
</template>

<style scoped>
.task-desc,
.detail-collapse,
.review-alert {
  margin-bottom: 16px;
}

.mono {
  font-family: var(--sop-font-mono);
  font-size: 12px;
}

.small-path {
  word-break: break-all;
}

.cycle-review {
  margin: 16px 0;
  line-height: 1.6;
}

.cycle-row {
  padding: 10px 0;
  border-bottom: 1px solid var(--sop-border);
}

.upload-error,
.confirm-disabled-tip {
  color: var(--sop-review);
}

.steps-heading {
  margin: 16px 0 12px;
}

.step-card-body {
  display: flex;
  gap: 16px;
}

.step-ref-frame {
  width: 160px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
}

.step-ref-frame img {
  width: 160px;
  border-radius: 6px;
  border: 1px solid var(--sop-border);
  object-fit: cover;
}

.ref-frame-time,
.confidence-text {
  font-size: 12px;
  color: var(--sop-text-secondary);
}

.step-form-area {
  flex: 1;
  min-width: 0;
}

.step-review-row,
.detail-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}

.detail-actions {
  margin-top: 20px;
}

.step-time-badge {
  display: inline-block;
  margin-bottom: 8px;
  padding: 2px 10px;
  background: var(--sop-primary-soft);
  color: var(--sop-primary);
  border-radius: 10px;
  font-size: 12px;
}

.full-width {
  width: 100%;
}

.quality-issues {
  margin: 8px 0 0;
  padding-left: 18px;
}

@media (max-width: 768px) {
  .step-card-body {
    flex-direction: column;
  }

  .step-ref-frame,
  .step-ref-frame img {
    width: 100%;
  }
}
</style>
