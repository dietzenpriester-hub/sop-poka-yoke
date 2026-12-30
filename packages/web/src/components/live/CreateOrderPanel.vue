<script setup lang="ts">
import type { SOPTemplate } from "@/api/sop";

defineProps<{
  stationName: string;
  sn: string;
  snError: string;
  templateId: number | null;
  templates: SOPTemplate[];
  createStep: 1 | 2;
}>();

const emit = defineEmits<{
  "update:sn": [value: string];
  "update:templateId": [value: number | null];
  review: [];
  submit: [];
  cancel: [];
}>();

function onSnEnter(event: KeyboardEvent) {
  event.preventDefault();
}

function templateLabel(templates: SOPTemplate[], id: number | null): string {
  const found = templates.find((item) => item.id === id);
  return found ? `${found.name} v${found.version}` : "未选择";
}
</script>

<template>
  <div class="create-panel">
    <template v-if="createStep === 1">
      <label>
        产品 SN
        <input
          class="sn-input"
          :value="sn"
          autocomplete="off"
          @input="emit('update:sn', ($event.target as HTMLInputElement).value)"
          @keydown.enter="onSnEnter"
        />
      </label>
      <p v-if="snError" class="warn">{{ snError }}</p>
      <label>
        SOP 模板
        <select
          :value="templateId ?? ''"
          @change="emit('update:templateId', Number(($event.target as HTMLSelectElement).value) || null)"
        >
          <option value="">请选择启用中模板</option>
          <option v-for="item in templates" :key="item.id" :value="item.id">{{ item.name }} v{{ item.version }}</option>
        </select>
      </label>
      <div class="create-actions">
        <button type="button" class="touch-btn" @click="emit('cancel')">取消</button>
        <button type="button" class="touch-btn" @click="emit('review')">下一步核对</button>
      </div>
    </template>
    <template v-else>
      <p>目标工位：{{ stationName }}</p>
      <p>完整 SN：<span class="sop-mono">{{ sn.trim() }}</span></p>
      <p>模板：{{ templateLabel(templates, templateId) }}</p>
      <p>确认后仅创建 1 次工单，成功后不会追加启动指令，等待边缘端运行身份匹配消息。</p>
      <div class="create-actions">
        <button type="button" class="touch-btn" @click="emit('cancel')">返回修改</button>
        <button type="button" class="touch-btn primary" @click="emit('submit')">确认创建工单</button>
      </div>
    </template>
  </div>
</template>

<style scoped>
.create-panel {
  display: grid;
  gap: 10px;
}
.sn-input,
select {
  min-height: 48px;
  width: 100%;
}
.warn {
  color: var(--sop-review);
}
.create-actions {
  display: flex;
  gap: 8px;
}
.touch-btn {
  min-height: 48px;
  padding: 0 14px;
  border: 1px solid var(--sop-border-strong);
  border-radius: var(--sop-radius-ctrl);
  background: var(--sop-bg-panel);
  cursor: pointer;
}
.touch-btn.primary {
  background: var(--sop-primary);
  color: #fff;
  border-color: var(--sop-primary);
}
</style>
