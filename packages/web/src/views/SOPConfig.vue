<script setup lang="ts">
import { ref, computed, onMounted, watch } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { ArrowDown, ArrowUp } from "@element-plus/icons-vue";
import { sopApi, type SOPTemplate } from "@/api/sop";
import { useAuthStore } from "@/stores/auth";
import { getJwtRole } from "@/utils/jwt";
import { parseErrorMsg } from "@/utils/httpError";
import { formatDateTime } from "@/utils/date";
import {
  emptyStep, normalizeStep, serializeStep, normalizeReleasePolicy,
  isUnpublishedDraft, collectPublishBlockers, type SOPStep,
} from "@/utils/sopTemplate";

const ACTION_TYPE_OPTIONS = [
  { label: "取起", value: "pick" },
  { label: "放置", value: "place" },
  { label: "目视检查", value: "inspect" },
  { label: "扫码验证", value: "scan" },
  { label: "拧紧", value: "fasten" },
  { label: "装配", value: "assemble" },
  { label: "其他", value: "other" },
] as const;

const auth = useAuthStore();
const isAdmin = computed(() => auth.token ? getJwtRole(auth.token) === "admin" : false);

const templates = ref<SOPTemplate[]>([]);
const drafts = ref<SOPTemplate[]>([]);
const loading = ref(false);
const draftsLoading = ref(false);
const saving = ref(false);
const publishing = ref(false);
const editingLoading = ref(false);

const dialogVisible = ref(false);
const previewVisible = ref(false);
const editingId = ref<number | null>(null);
const editingDraft = ref(false);
const previewTemplate = ref<SOPTemplate | null>(null);

const form = ref({
  name: "",
  version: "1.0",
  product_model: "",
  description: "",
  steps: [] as SOPStep[],
  release_policy: normalizeReleasePolicy(),
});

const previewSteps = computed(() => {
  const t = previewTemplate.value;
  if (!t) return [];
  return t.steps.map((s) => normalizeStep(s as Record<string, unknown>));
});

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

async function loadTemplates() {
  loading.value = true;
  try {
    const { data } = await sopApi.list();
    templates.value = data;
  } catch (e) {
    ElMessage.error(parseErrorMsg(e, "加载失败"));
  } finally {
    loading.value = false;
  }
}

async function loadDrafts() {
  if (!isAdmin.value) {
    drafts.value = [];
    return;
  }
  draftsLoading.value = true;
  try {
    const { data } = await sopApi.listDrafts();
    drafts.value = data.filter((item) => isUnpublishedDraft(item));
  } catch (e) {
    ElMessage.error(parseErrorMsg(e, "加载草稿失败"));
  } finally {
    draftsLoading.value = false;
  }
}

async function reloadAll() {
  await loadTemplates();
  await loadDrafts();
}

function openCreateDialog(): void {
  editingId.value = null;
  editingDraft.value = false;
  form.value = {
    name: "",
    version: "1.0",
    product_model: "",
    description: "",
    steps: [],
    release_policy: normalizeReleasePolicy(),
  };
  dialogVisible.value = true;
}

async function openEditDialog(template: SOPTemplate): Promise<void> {
  editingId.value = template.id;
  editingDraft.value = isUnpublishedDraft(template);
  dialogVisible.value = true;
  editingLoading.value = true;
  try {
    const { data } = await sopApi.get(template.id);
    form.value = {
      name: data.name,
      version: data.version,
      product_model: data.product_model ?? "",
      description: data.description,
      steps: data.steps.map((s) => normalizeStep(s as Record<string, unknown>)),
      release_policy: normalizeReleasePolicy(data.release_policy),
    };
  } catch (e) {
    ElMessage.error(parseErrorMsg(e, "加载模板失败"));
    dialogVisible.value = false;
    editingId.value = null;
    editingDraft.value = false;
  } finally {
    editingLoading.value = false;
  }
}

function openPreviewDialog(template: SOPTemplate): void {
  previewTemplate.value = template;
  previewVisible.value = true;
}

function addStep(): void {
  form.value.steps.push(emptyStep());
}

function removeStep(index: number): void {
  form.value.steps.splice(index, 1);
}

function moveStepUp(index: number): void {
  if (index <= 0) return;
  const arr = form.value.steps;
  const prev = arr[index - 1];
  const cur = arr[index];
  if (prev === undefined || cur === undefined) return;
  arr[index - 1] = cur;
  arr[index] = prev;
}

function moveStepDown(index: number): void {
  const arr = form.value.steps;
  if (index >= arr.length - 1) return;
  const cur = arr[index];
  const next = arr[index + 1];
  if (cur === undefined || next === undefined) return;
  arr[index] = next;
  arr[index + 1] = cur;
}

function buildSavePayload() {
  return {
    name: form.value.name,
    version: form.value.version,
    description: form.value.description,
    product_model: form.value.product_model.trim() || null,
    steps: form.value.steps.map(serializeStep),
    release_policy: normalizeReleasePolicy(form.value.release_policy),
  };
}

function validateEditorForm(): boolean {
  const nameTrim = form.value.name.trim();
  if (!nameTrim) {
    ElMessage.warning("请填写模板名称");
    return false;
  }
  form.value.name = nameTrim;

  if (form.value.steps.length === 0) {
    ElMessage.warning("请至少添加一个步骤");
    return false;
  }

  for (let i = 0; i < form.value.steps.length; i++) {
    const s = form.value.steps[i];
    if (!s) continue;
    if (!s.name.trim()) {
      ElMessage.warning(`请填写步骤 ${i + 1} 的名称`);
      return false;
    }
    s.name = s.name.trim();
    if (s.evidence_mode !== "vlm") {
      if (!s.object_class.trim()) {
        ElMessage.warning(`步骤 ${i + 1} 使用轨迹判定时必须配置目标类别`);
        return false;
      }
      if (s.action_type === "pick" && s.source_roi.length !== 4) {
        ElMessage.warning(`步骤 ${i + 1} 的取起动作必须配置有效源 ROI`);
        return false;
      }
      if (s.action_type === "place" && s.target_roi.length !== 4) {
        ElMessage.warning(`步骤 ${i + 1} 的放置动作必须配置有效目标 ROI`);
        return false;
      }
      if (!["pick", "place"].includes(s.action_type)) {
        ElMessage.warning(`步骤 ${i + 1} 当前只有取起和放置支持轨迹判定`);
        return false;
      }
    }
  }
  return true;
}

async function handleSave(): Promise<void> {
  if (saving.value || editingLoading.value) return;
  if (!validateEditorForm()) return;

  saving.value = true;
  try {
    if (editingId.value === null) {
      await sopApi.create(buildSavePayload());
      ElMessage.success("创建成功");
    } else {
      const { data } = await sopApi.update(editingId.value, buildSavePayload());
      if (editingDraft.value) {
        ElMessage.success(`已保存草稿修订 ${data.version}（ID: ${data.id}），确认启用前仍不可用于开测`);
      } else {
        ElMessage.success(`已生成新修订 ${data.version}（ID: ${data.id}），原版本保留供追溯`);
      }
    }
    dialogVisible.value = false;
    editingId.value = null;
    editingDraft.value = false;
    await reloadAll();
  } catch (e) {
    ElMessage.error(parseErrorMsg(e, editingId.value === null ? "创建失败" : "保存失败"));
  } finally {
    saving.value = false;
  }
}

async function handlePublish(template: SOPTemplate): Promise<void> {
  if (!isAdmin.value || publishing.value) return;
  const source = template;
  const blockers = collectPublishBlockers({
    steps: source.steps as Record<string, unknown>[],
    release_policy: source.release_policy,
  });
  if (blockers.length > 0) {
    ElMessage.warning(blockers[0]);
    return;
  }
  if (!source.release_policy
    || typeof source.release_policy.material_check_required !== "boolean"
    || typeof source.release_policy.completion_check_required !== "boolean") {
    ElMessage.warning("启用前必须明确物料核对与完工检查是否适用");
    return;
  }
  try {
    await ElMessageBox.confirm(
      "确认后将生成新的启用版本供开测使用。原草稿保留供追溯。",
      `确认启用「${template.name}」草稿 #${template.id}`,
      { type: "warning", confirmButtonText: "确认启用", cancelButtonText: "取消" },
    );
  } catch (e) {
    if (e !== "cancel") ElMessage.error(parseErrorMsg(e, "已取消启用"));
    return;
  }

  publishing.value = true;
  try {
    const { data } = await sopApi.publish(template.id, {
      confirm: true,
      version: "1.0",
      release_policy: {
        material_check_required: source.release_policy.material_check_required,
        required_bom_items: source.release_policy.required_bom_items ?? [],
        completion_check_required: source.release_policy.completion_check_required,
        ...(source.release_policy.pilot ? { pilot: source.release_policy.pilot } : {}),
      },
    });
    ElMessage.success(`已启用新版本 ${data.version}（ID: ${data.id}），原草稿不可重复发布`);
    dialogVisible.value = false;
    editingId.value = null;
    editingDraft.value = false;
    await reloadAll();
  } catch (e) {
    ElMessage.error(parseErrorMsg(e, "启用失败"));
  } finally {
    publishing.value = false;
  }
}

async function handleDelete(id: number): Promise<void> {
  try {
    await ElMessageBox.confirm("确定要删除此模板吗？", "确认删除", { type: "warning" });
    await sopApi.delete(id);
    ElMessage.success("已删除");
    await reloadAll();
  } catch (e) {
    if (e !== "cancel") ElMessage.error(parseErrorMsg(e, "删除失败"));
  }
}

function onEditDialogClosed(): void {
  editingId.value = null;
  editingDraft.value = false;
}

watch(isAdmin, () => {
  void loadDrafts();
});

onMounted(reloadAll);
</script>

<template>
  <div>
    <div class="page-header">
      <h2>SOP 模板管理</h2>
      <div class="page-header-actions">
        <el-button @click="$router.push('/workflow')">通用工艺工作台</el-button>
        <el-button type="primary" @click="openCreateDialog">新建模板</el-button>
      </div>
    </div>

    <div class="data-table">
      <el-table :data="templates" v-loading="loading">
        <el-table-column prop="id" label="ID" width="80" />
      <el-table-column prop="name" label="名称" min-width="120" />
      <el-table-column prop="version" label="版本" width="100" />
      <el-table-column prop="product_model" label="产品型号" min-width="120" />
      <el-table-column prop="steps" label="步骤数" width="100">
        <template #default="{ row }">{{ row.steps?.length || 0 }}</template>
      </el-table-column>
      <el-table-column label="更新时间" width="180">
        <template #default="{ row }">{{ formatDateTime(row.updated_at) }}</template>
      </el-table-column>
      <el-table-column label="操作" width="260" fixed="right">
        <template #default="{ row }">
          <el-button size="small" @click="openPreviewDialog(row)">预览</el-button>
          <el-button size="small" type="primary" @click="openEditDialog(row)">编辑</el-button>
          <el-button size="small" type="danger" @click="handleDelete(row.id)">删除</el-button>
        </template>
      </el-table-column>
      </el-table>
    </div>

    <div v-if="isAdmin" class="draft-section">
      <div class="page-header">
        <h2>学习草稿</h2>
      </div>
      <el-alert
        title="学习产物须人工复核后才会生成草稿。草稿默认未启用，需管理员明确检查策略、必检物料和必做步骤并确认后，才会生成新的启用版本。"
        type="info"
        :closable="false"
        show-icon
        class="draft-alert"
      />
      <div class="data-table">
        <el-table :data="drafts" v-loading="draftsLoading">
          <el-table-column prop="id" label="ID" width="80" />
          <el-table-column prop="name" label="名称" min-width="120" />
          <el-table-column prop="version" label="版本" width="110" />
          <el-table-column label="状态" width="110">
            <template #default>未启用草稿</template>
          </el-table-column>
          <el-table-column prop="product_model" label="产品型号" min-width="120" />
          <el-table-column prop="steps" label="步骤数" width="100">
            <template #default="{ row }">{{ row.steps?.length || 0 }}</template>
          </el-table-column>
          <el-table-column label="更新时间" width="180">
            <template #default="{ row }">{{ formatDateTime(row.updated_at) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="320" fixed="right">
            <template #default="{ row }">
              <el-button size="small" @click="openPreviewDialog(row)">预览</el-button>
              <el-button size="small" type="primary" @click="openEditDialog(row)">修订草稿</el-button>
              <el-button size="small" type="success" :loading="publishing" @click="handlePublish(row)">确认启用</el-button>
              <el-button size="small" type="danger" @click="handleDelete(row.id)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </div>

    <el-dialog
      v-model="dialogVisible"
      :title="editingId === null ? '新建 SOP 模板' : (editingDraft ? '修订学习草稿' : '修订 SOP 模板')"
      width="700px"
      destroy-on-close
      @closed="onEditDialogClosed"
    >
      <el-form v-loading="editingLoading" :model="form" label-width="100px">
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
            multiple filterable allow-create default-first-option
            style="width: 100%"
            placeholder="输入物料编码并回车，逐项添加"
          />
        </el-form-item>
        <el-alert
          v-if="form.release_policy.material_check_required && !form.release_policy.required_bom_items.length"
          title="必需物料清单未配置，工单不会自动放行。请补齐清单；无需物料核对时明确选择不适用。"
          type="warning" :closable="false" show-icon
        />
        <el-form-item label="完工检查">
          <el-radio-group v-model="form.release_policy.completion_check_required">
            <el-radio :value="true">必须通过</el-radio>
            <el-radio :value="false">本工序不适用</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-divider content-position="left">步骤</el-divider>
        <div v-if="form.steps.length === 0" class="steps-empty">暂无步骤，请点击下方「添加步骤」</div>

        <el-card
          v-for="(step, index) in form.steps"
          :key="step.clientKey"
          shadow="never"
          class="step-card"
        >
          <template #header>
            <div class="step-card-header">
              <span class="step-index">步骤 {{ index + 1 }}</span>
              <div class="step-card-actions">
                <el-button
                  :disabled="index === 0"
                  size="small"
                  :icon="ArrowUp"
                  circle
                  title="上移"
                  @click="moveStepUp(index)"
                />
                <el-button
                  :disabled="index === form.steps.length - 1"
                  size="small"
                  :icon="ArrowDown"
                  circle
                  title="下移"
                  @click="moveStepDown(index)"
                />
                <el-button size="small" type="danger" text @click="removeStep(index)">删除</el-button>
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
            <el-select v-model="step.action_type" placeholder="选择类型" clearable style="width: 100%">
              <el-option
                v-for="opt in ACTION_TYPE_OPTIONS"
                :key="opt.value"
                :label="opt.label"
                :value="opt.value"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="超时(秒)" :label-width="90">
            <el-input-number v-model="step.timeout_seconds" :min="0" :step="1" style="width: 100%" />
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
            <el-select v-model="step.evidence_mode" style="width: 100%">
              <el-option label="VLM（兼容模式）" value="vlm" />
              <el-option label="轨迹主判 + VLM复核" value="hybrid" />
              <el-option label="仅轨迹主判" value="geometry" />
            </el-select>
          </el-form-item>
          <template v-if="step.evidence_mode !== 'vlm'">
            <el-form-item label="目标类别" :label-width="90">
              <el-select v-model="step.object_class" filterable allow-create style="width: 100%" placeholder="cup 或 cell phone">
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
                style="width: 100%"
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
              <el-input-number v-model="step.min_displacement" :min="0.01" :max="1" :step="0.01" style="width: 100%" />
            </el-form-item>
            <el-form-item label="稳定帧数" :label-width="90">
              <el-input-number v-model="step.stable_frames" :min="1" :max="30" :step="1" style="width: 100%" />
            </el-form-item>
            <el-form-item v-if="step.action_type === 'pick'" label="遮挡取起" :label-width="90">
              <el-checkbox v-model="step.allow_disappearance">
                允许“源区有物→运动中连续消失”作为取起证据
              </el-checkbox>
            </el-form-item>
          </template>
        </el-card>

        <el-button class="add-step-btn" type="primary" plain @click="addStep">添加步骤</el-button>
      </el-form>

      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" :disabled="editingLoading || publishing" @click="handleSave">{{ editingId === null ? "创建" : (editingDraft ? "保存草稿修订" : "保存为新修订") }}</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="previewVisible" title="模板预览" width="700px" destroy-on-close>
      <template v-if="previewTemplate">
        <el-descriptions :column="1" border>
          <el-descriptions-item label="名称">{{ previewTemplate.name }}</el-descriptions-item>
          <el-descriptions-item label="版本">{{ previewTemplate.version }}</el-descriptions-item>
          <el-descriptions-item label="产品型号">
            {{ previewTemplate.product_model || "—" }}
          </el-descriptions-item>
          <el-descriptions-item label="描述">{{ previewTemplate.description || "—" }}</el-descriptions-item>
          <el-descriptions-item label="物料核对">
            {{ normalizeReleasePolicy(previewTemplate.release_policy).material_check_required ? "必须完成" : "本工序不适用" }}
          </el-descriptions-item>
          <el-descriptions-item label="必需物料">
            {{ normalizeReleasePolicy(previewTemplate.release_policy).required_bom_items.join("、") || "未配置" }}
          </el-descriptions-item>
          <el-descriptions-item label="完工检查">
            {{ normalizeReleasePolicy(previewTemplate.release_policy).completion_check_required ? "必须通过" : "本工序不适用" }}
          </el-descriptions-item>
        </el-descriptions>

        <el-divider content-position="left">步骤</el-divider>
        <el-timeline v-if="previewSteps.length > 0">
          <el-timeline-item
            v-for="(step, idx) in previewSteps"
            :key="idx"
            :timestamp="`步骤 ${idx + 1}`"
            placement="top"
          >
            <el-card shadow="never" class="preview-step-card">
              <div class="preview-step-title">
                {{ step.name || "（未命名）" }}
                <el-tag v-if="step.is_optional" size="small" type="info">可选</el-tag>
              </div>
              <p v-if="step.description" class="preview-desc">{{ step.description }}</p>
              <el-descriptions :column="1" size="small" class="preview-meta">
                <el-descriptions-item v-if="step.action_type" label="动作类型">
                  {{ step.action_type }}
                </el-descriptions-item>
                <el-descriptions-item label="超时">
                  {{ step.timeout_seconds }} 秒
                </el-descriptions-item>
              </el-descriptions>
              <div v-if="step.required_objects.length > 0" class="preview-tags">
                <span class="preview-tags-label">必需对象：</span>
                <el-tag
                  v-for="(tag, tidx) in step.required_objects"
                  :key="tidx"
                  size="small"
                  class="preview-tag"
                >
                  {{ tag }}
                </el-tag>
              </div>
            </el-card>
          </el-timeline-item>
        </el-timeline>
        <el-empty v-else description="暂无步骤" />
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.steps-empty {
  color: var(--el-text-color-secondary);
  font-size: 13px;
  margin-bottom: 12px;
}

.step-card {
  margin-bottom: 12px;
  border: 1px solid var(--el-border-color-lighter);
}

.step-card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.step-index {
  font-weight: 600;
  color: var(--el-text-color-primary);
}

.step-card-actions {
  display: flex;
  align-items: center;
  gap: 4px;
}

.add-step-btn {
  width: 100%;
  margin-top: 4px;
}

.preview-step-card {
  border: 1px solid var(--el-border-color-lighter);
}

.preview-step-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
  margin-bottom: 8px;
}

.preview-desc {
  margin: 0 0 8px;
  color: var(--el-text-color-regular);
  font-size: 13px;
  line-height: 1.5;
}

.preview-meta {
  margin-top: 4px;
}

.preview-tags {
  margin-top: 8px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.preview-tags-label {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.preview-tag {
  margin-right: 0;
}

.draft-section {
  margin-top: 24px;
}

.draft-alert {
  margin-bottom: 12px;
}
</style>
