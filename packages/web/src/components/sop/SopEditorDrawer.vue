<script setup lang="ts">
import { ArrowDown, ArrowUp } from "@element-plus/icons-vue";
import type { ReleasePolicy } from "@/api/sop";
import type { SOPStep } from "@/utils/sopTemplate";

export interface SopEditorForm {
  name: string;
  version: string;
  product_model: string;
  description: string;
  steps: SOPStep[];
  release_policy: ReleasePolicy;
}

defineProps<{
  modelValue: boolean;
  title: string;
  form: SopEditorForm;
  editingId: number | null;
  editingDraft: boolean;
  editingLoading: boolean;
  saving: boolean;
  publishing: boolean;
  publishBlockers: string[];
  actionTypeOptions: ReadonlyArray<{ label: string; value: string }>;
}>();

const emit = defineEmits<{
  "update:modelValue": [value: boolean];
  save: [];
  closed: [];
  addStep: [];
  removeStep: [index: number];
  moveStepUp: [index: number];
  moveStepDown: [index: number];
}>();

function requiredObjectsInputValue(step: SOPStep): string {
  return step.required_objects.join(", ");
}

function setRequiredObjectsFromInput(step: SOPStep, value: string): void {
  step.required_objects = value
    .split(/[,，]/)
    .map((s) => s.trim())
    .filter(Boolean);
}

function setRoiFromInput(step: SOPStep, field: "source_roi" | "target_roi", value: string): void {
  const textField = field === "source_roi" ? "source_roi_text" : "target_roi_text";
  step[textField] = value;
  const values = value.split(/[,，]/).map((s) => Number(s.trim()));
  step[field] = values.length === 4 && values.every(Number.isFinite) ? values : [];
}
</script>

<template>
  <el-drawer
    :model-value="modelValue"
    :title="title"
    size="86%"
    destroy-on-close
    @update:model-value="emit('update:modelValue', $event)"
    @closed="emit('closed')"
  >
    <el-form v-loading="editingLoading" :model="form" label-width="100px" class="sop-editor">
      <section class="sop-editor__left">
        <el-alert
          v-if="editingId !== null && !editingDraft"
          title="保存将生成新修订，原版本与已绑定工单保持不变。"
          type="info"
          :closable="false"
          show-icon
        />
        <el-alert
          v-if="editingDraft"
          title="保存后请在学习草稿列表预览新修订，核对物料与完工策略后再确认启用。"
          type="warning"
          :closable="false"
          show-icon
        />
        <el-divider content-position="left">基本信息</el-divider>
        <el-form-item label="名称" required>
          <el-input v-model="form.name" placeholder="模板名称" maxlength="100" show-word-limit />
        </el-form-item>
        <el-form-item label="版本">
          <el-input
            v-model="form.version"
            :disabled="editingDraft"
            :placeholder="editingDraft ? '草稿版本，启用时将生成 1.0' : '如 1.0；保留原值将自动生成新修订号'"
            maxlength="20"
          />
        </el-form-item>
        <el-form-item label="产品型号">
          <el-input v-model="form.product_model" placeholder="可选" />
        </el-form-item>
        <el-form-item label="描述">
          <el-input v-model="form.description" type="textarea" :rows="3" placeholder="模板说明" />
        </el-form-item>

        <el-divider content-position="left">放行要求</el-divider>
        <el-form-item label="物料核对">
          <el-radio-group v-model="form.release_policy.material_check_required">
            <el-radio :value="true">必须完成</el-radio>
            <el-radio :value="false">本工序不适用</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="form.release_policy.material_check_required" label="必需物料">
          <el-select
            v-model="form.release_policy.required_bom_items"
            multiple
            filterable
            allow-create
            default-first-option
            class="full-width"
            placeholder="输入物料编码并回车，逐项添加"
          />
        </el-form-item>
        <el-alert
          v-if="form.release_policy.material_check_required && !form.release_policy.required_bom_items.length"
          title="必需物料清单未配置，工单不会自动放行。请补齐清单；无需物料核对时明确选择不适用。"
          type="warning"
          :closable="false"
          show-icon
        />
        <el-form-item label="完工检查">
          <el-radio-group v-model="form.release_policy.completion_check_required">
            <el-radio :value="true">必须通过</el-radio>
            <el-radio :value="false">本工序不适用</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-alert
          v-if="publishBlockers.length"
          type="warning"
          :closable="false"
          show-icon
          title="发布阻断清单"
        >
          <ul class="blocker-list">
            <li v-for="item in publishBlockers" :key="item">{{ item }}</li>
          </ul>
        </el-alert>
        <p v-else class="blocker-ok">当前草稿未发现发布阻断项。</p>
      </section>

      <section class="sop-editor__right">
        <el-divider content-position="left">步骤精编</el-divider>
        <div v-if="form.steps.length === 0" class="steps-empty">暂无步骤，请点击下方「添加步骤」</div>
        <el-card v-for="(step, index) in form.steps" :key="step.clientKey" shadow="never" class="step-card">
          <template #header>
            <div class="step-card-header">
              <span class="step-index">步骤 {{ index + 1 }}</span>
              <div class="step-card-actions">
                <el-button :disabled="index === 0" size="small" :icon="ArrowUp" circle title="上移" @click="emit('moveStepUp', index)" />
                <el-button
                  :disabled="index === form.steps.length - 1"
                  size="small"
                  :icon="ArrowDown"
                  circle
                  title="下移"
                  @click="emit('moveStepDown', index)"
                />
                <el-button size="small" type="danger" text @click="emit('removeStep', index)">删除</el-button>
              </div>
            </div>
          </template>

          <el-form-item label="名称" :label-width="90">
            <el-input v-model="step.name" placeholder="步骤名称" maxlength="200" show-word-limit />
          </el-form-item>
          <el-form-item label="描述" :label-width="90">
            <el-input v-model="step.description" type="textarea" :rows="2" placeholder="步骤说明" />
          </el-form-item>
          <el-form-item label="动作类型" :label-width="90">
            <el-select v-model="step.action_type" placeholder="选择类型" clearable class="full-width">
              <el-option v-for="opt in actionTypeOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
            </el-select>
          </el-form-item>
          <el-form-item label="超时(秒)" :label-width="90">
            <el-input-number v-model="step.timeout_seconds" :min="0" :step="1" class="full-width" />
          </el-form-item>
          <el-form-item label="可选" :label-width="90">
            <el-checkbox v-model="step.is_optional">此步骤可跳过</el-checkbox>
          </el-form-item>
          <el-form-item label="必需对象" :label-width="90">
            <el-input
              :model-value="requiredObjectsInputValue(step)"
              placeholder="逗号分隔，如：螺丝, 螺母"
              @update:model-value="(v: string) => setRequiredObjectsFromInput(step, v ?? '')"
            />
          </el-form-item>
          <el-form-item label="判定证据" :label-width="90">
            <el-select v-model="step.evidence_mode" class="full-width">
              <el-option label="VLM（兼容模式）" value="vlm" />
              <el-option label="轨迹主判 + VLM复核" value="hybrid" />
              <el-option label="仅轨迹主判" value="geometry" />
            </el-select>
          </el-form-item>
          <template v-if="step.evidence_mode !== 'vlm'">
            <el-form-item label="目标类别" :label-width="90">
              <el-select v-model="step.object_class" filterable allow-create class="full-width" placeholder="cup 或 cell phone">
                <el-option label="水杯 (cup)" value="cup" />
                <el-option label="手机 (cell phone)" value="cell phone" />
              </el-select>
            </el-form-item>
            <el-form-item label="检测别名" :label-width="90">
              <el-select
                v-model="step.detection_classes"
                multiple
                filterable
                allow-create
                default-first-option
                class="full-width"
                placeholder="可选：现场模型实际输出类别"
              >
                <el-option label="cup" value="cup" />
                <el-option label="bottle" value="bottle" />
                <el-option label="cell phone" value="cell phone" />
              </el-select>
            </el-form-item>
            <el-form-item label="源 ROI" :label-width="90">
              <el-input
                :model-value="step.source_roi_text"
                placeholder="归一化 x1,y1,x2,y2；取起步骤必填"
                @update:model-value="(v: string) => setRoiFromInput(step, 'source_roi', v ?? '')"
              />
            </el-form-item>
            <el-form-item label="目标 ROI" :label-width="90">
              <el-input
                :model-value="step.target_roi_text"
                placeholder="归一化 x1,y1,x2,y2；放置步骤必填"
                @update:model-value="(v: string) => setRoiFromInput(step, 'target_roi', v ?? '')"
              />
            </el-form-item>
            <el-form-item label="最小位移" :label-width="90">
              <el-input-number v-model="step.min_displacement" :min="0.01" :max="1" :step="0.01" class="full-width" />
            </el-form-item>
            <el-form-item label="稳定帧数" :label-width="90">
              <el-input-number v-model="step.stable_frames" :min="1" :max="30" :step="1" class="full-width" />
            </el-form-item>
            <el-form-item v-if="step.action_type === 'pick'" label="遮挡取起" :label-width="90">
              <el-checkbox v-model="step.allow_disappearance">
                允许“源区有物→运动中连续消失”作为取起证据
              </el-checkbox>
            </el-form-item>
          </template>
        </el-card>
        <el-button class="add-step-btn" type="primary" plain @click="emit('addStep')">添加步骤</el-button>
      </section>
    </el-form>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :loading="saving" :disabled="editingLoading || publishing" @click="emit('save')">
        {{ editingId === null ? "创建" : editingDraft ? "保存草稿修订" : "保存为新修订" }}
      </el-button>
    </template>
  </el-drawer>
</template>

<style scoped>
.sop-editor {
  display: grid;
  grid-template-columns: minmax(280px, 0.9fr) minmax(0, 1.2fr);
  gap: 20px;
  align-items: start;
}

.sop-editor__left,
.sop-editor__right {
  display: grid;
  gap: 12px;
  min-width: 0;
}

.full-width {
  width: 100%;
}

.steps-empty,
.blocker-ok {
  color: var(--sop-text-secondary);
  font-size: 13px;
}

.blocker-list {
  margin: 8px 0 0;
  padding-left: 18px;
}

.step-card {
  border: 1px solid var(--sop-border);
}

.step-card-header,
.step-card-actions {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 4px;
}

.step-index {
  font-weight: 600;
}

.add-step-btn {
  width: 100%;
}

@media (max-width: 980px) {
  .sop-editor {
    grid-template-columns: 1fr;
  }
}
</style>
