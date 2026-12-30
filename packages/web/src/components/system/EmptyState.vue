<script setup lang="ts">
defineProps<{
  kind: "empty" | "filtered" | "error";
  title: string;
  description?: string;
  lastSuccessAt?: string;
}>();

const emit = defineEmits<{
  retry: [];
  clear: [];
}>();
</script>

<template>
  <div class="empty-state" :data-kind="kind" role="status">
    <strong>{{ title }}</strong>
    <p v-if="description">{{ description }}</p>
    <p v-if="kind === 'error' && lastSuccessAt" class="empty-state__meta">
      最后成功时间：{{ lastSuccessAt }}
    </p>
    <div class="empty-state__actions">
      <button v-if="kind === 'error'" type="button" class="empty-state__btn" @click="emit('retry')">
        重试
      </button>
      <button v-if="kind === 'filtered'" type="button" class="empty-state__btn" @click="emit('clear')">
        清除筛选
      </button>
      <slot />
    </div>
  </div>
</template>

<style scoped>
.empty-state {
  padding: 36px 16px;
  text-align: center;
  color: var(--sop-text-secondary);
}

.empty-state strong {
  display: block;
  color: var(--sop-text-primary);
  font-size: 15px;
}

.empty-state p {
  margin: 8px 0 0;
  font-size: 13px;
}

.empty-state__meta {
  color: var(--sop-text-muted);
}

.empty-state__actions {
  margin-top: 14px;
  display: flex;
  justify-content: center;
  gap: 8px;
}

.empty-state__btn {
  min-height: 32px;
  padding: 0 12px;
  border: 1px solid var(--sop-border-strong);
  border-radius: var(--sop-radius-ctrl);
  background: var(--sop-bg-panel);
  color: var(--sop-text-primary);
  cursor: pointer;
}
</style>
