<script setup lang="ts">
import { nextTick, ref, watch } from "vue";

const props = defineProps<{
  modelValue: boolean;
  title: string;
  target: string;
  impact: string;
  confirmLabel?: string;
  requireReason?: boolean;
  submitting?: boolean;
  requestSent?: boolean;
}>();

const emit = defineEmits<{
  "update:modelValue": [value: boolean];
  confirm: [reason: string];
  cancel: [];
}>();

const reason = ref("");
const locked = ref(false);
const cancelRef = ref<HTMLButtonElement | null>(null);

watch(
  () => props.modelValue,
  async (open) => {
    if (!open) {
      locked.value = false;
      reason.value = "";
      return;
    }
    await nextTick();
    cancelRef.value?.focus();
  },
);

function close() {
  if (props.submitting || props.requestSent) {
    emit("update:modelValue", false);
    return;
  }
  emit("cancel");
  emit("update:modelValue", false);
}

function onConfirm() {
  if (locked.value || props.submitting) return;
  if (props.requireReason && reason.value.trim().length < 2) return;
  locked.value = true;
  emit("confirm", reason.value.trim());
}
</script>

<template>
  <div v-if="modelValue" class="confirm-mask" @keydown.esc.prevent="close">
    <div class="confirm-dialog" role="dialog" aria-modal="true" :aria-labelledby="'confirm-title'">
      <h2 id="confirm-title">{{ title }}</h2>
      <p><strong>目标对象：</strong>{{ target }}</p>
      <p><strong>影响范围：</strong>{{ impact }}</p>
      <label v-if="requireReason" class="confirm-reason">
        原因（必填）
        <textarea v-model="reason" rows="3" />
      </label>
      <p v-if="requestSent" class="confirm-note">请求已发出，关闭窗口不会撤回该操作。</p>
      <div class="confirm-actions">
        <button ref="cancelRef" type="button" class="confirm-btn" @click="close">取消</button>
        <button
          type="button"
          class="confirm-btn is-danger"
          :disabled="locked || submitting || (requireReason && reason.trim().length < 2)"
          @click="onConfirm"
        >
          {{ submitting ? "提交中…" : (confirmLabel || "确认执行") }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.confirm-mask {
  position: fixed;
  inset: 0;
  z-index: 50;
  display: grid;
  place-items: center;
  background: rgba(21, 35, 52, 0.36);
}

.confirm-dialog {
  width: min(480px, calc(100vw - 32px));
  padding: 20px;
  border-radius: var(--sop-radius-lg);
  background: var(--sop-bg-panel);
  box-shadow: var(--sop-shadow-float);
}

.confirm-dialog h2 {
  margin: 0 0 12px;
  font-size: 18px;
}

.confirm-dialog p {
  margin: 0 0 8px;
  color: var(--sop-text-secondary);
  font-size: 13px;
}

.confirm-reason {
  display: grid;
  gap: 6px;
  margin: 12px 0;
  font-size: 13px;
}

.confirm-reason textarea {
  width: 100%;
  border: 1px solid var(--sop-border);
  border-radius: var(--sop-radius-ctrl);
  padding: 8px;
  font: inherit;
}

.confirm-note {
  color: var(--sop-review);
}

.confirm-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 16px;
}

.confirm-btn {
  min-height: 36px;
  padding: 0 14px;
  border: 1px solid var(--sop-border-strong);
  border-radius: var(--sop-radius-ctrl);
  background: var(--sop-bg-panel);
  cursor: pointer;
}

.confirm-btn.is-danger {
  border-color: var(--sop-ng);
  background: var(--sop-ng);
  color: #fff;
}

.confirm-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
</style>
