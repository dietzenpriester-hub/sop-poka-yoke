<script setup lang="ts">
import { ref } from "vue";
import LearningGuideFields from "@/views/LearningGuideFields.vue";

defineProps<{
  productModel: string;
  processName: string;
  uploadLoading: boolean;
  uploadPercent: number;
  uploadError: string;
  selectedFile: File | null;
  needsEncoding: boolean;
}>();

const emit = defineEmits<{
  "update:productModel": [value: string];
  "update:processName": [value: string];
  fileSelected: [event: Event];
  submit: [];
}>();

const guideFields = ref<InstanceType<typeof LearningGuideFields>>();
const fileInputRef = ref<HTMLInputElement>();

function appendTo(formData: FormData): string {
  return guideFields.value?.appendTo(formData) ?? "";
}

function resetFileInput() {
  if (fileInputRef.value) fileInputRef.value.value = "";
}

defineExpose({ appendTo, resetFileInput });
</script>

<template>
  <el-card class="section-card" shadow="never">
    <template #header>新建学习任务</template>
    <el-form label-width="100px" class="upload-form" :disabled="uploadLoading" @submit.prevent>
      <el-form-item label="产品型号">
        <el-input
          :model-value="productModel"
          placeholder="如 PCB-A100"
          clearable
          @update:model-value="emit('update:productModel', $event)"
        />
      </el-form-item>
      <el-form-item label="工序名称">
        <el-input
          :model-value="processName"
          placeholder="如 螺丝装配"
          clearable
          @update:model-value="emit('update:processName', $event)"
        />
      </el-form-item>
      <LearningGuideFields ref="guideFields" :disabled="uploadLoading" />
      <el-form-item label="标准视频">
        <div class="video-picker">
          <input
            ref="fileInputRef"
            type="file"
            accept="video/*"
            class="hidden-file"
            :disabled="uploadLoading"
            @change="emit('fileSelected', $event)"
          />
          <el-button type="primary" @click="fileInputRef?.click()">选择视频文件</el-button>
          <span v-if="selectedFile" class="video-name">
            {{ selectedFile.name }}（{{ (selectedFile.size / 1024 ** 2).toFixed(1) }} MB）
          </span>
          <div class="el-upload__tip">单个视频最大 5 GB。MOV 或超过 100 MB 的视频将自动转码。</div>
          <div v-if="uploadLoading" role="status">
            <el-progress v-if="uploadPercent < 100" :percentage="uploadPercent" />
            <span v-else>{{ needsEncoding ? "传输完成，正在转码并创建任务，请勿关闭页面" : "传输完成，正在保存并创建任务" }}</span>
          </div>
          <div v-if="uploadError" role="alert" class="upload-error">{{ uploadError }}</div>
        </div>
      </el-form-item>
      <el-form-item>
        <el-button type="success" :loading="uploadLoading" @click="emit('submit')">上传并开始分析</el-button>
      </el-form-item>
    </el-form>
  </el-card>
</template>

<style scoped>
.section-card {
  margin-bottom: 20px;
}

.upload-form {
  max-width: 560px;
}

.video-picker {
  width: 100%;
  min-width: 0;
  overflow-wrap: anywhere;
}

.hidden-file {
  display: none;
}

.video-name {
  margin-left: 8px;
}

.upload-error {
  color: var(--sop-ng);
  line-height: 1.5;
  margin-top: 6px;
}
</style>
