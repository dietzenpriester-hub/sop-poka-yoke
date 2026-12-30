<script setup lang="ts">
import EmptyState from "./EmptyState.vue";

defineProps<{
  title?: string;
  loading?: boolean;
  error?: string;
  empty?: boolean;
  filtered?: boolean;
  lastSuccessAt?: string;
  emptyTitle?: string;
  emptyDescription?: string;
}>();

const emit = defineEmits<{
  retry: [];
  clear: [];
}>();
</script>

<template>
  <section class="data-panel">
    <header v-if="title || $slots.actions" class="data-panel__header">
      <h2 v-if="title">{{ title }}</h2>
      <div class="data-panel__actions">
        <slot name="actions" />
      </div>
    </header>
    <div v-if="loading" class="data-panel__skeleton" aria-busy="true" aria-live="polite">
      <span class="sop-skeleton" style="height: 44px" />
      <span class="sop-skeleton" style="height: 44px" />
      <span class="sop-skeleton" style="height: 44px" />
    </div>
    <EmptyState
      v-else-if="error"
      kind="error"
      :title="error"
      :last-success-at="lastSuccessAt"
      @retry="emit('retry')"
    />
    <EmptyState
      v-else-if="filtered"
      kind="filtered"
      title="没有符合当前筛选的记录"
      description="可清除筛选后重新查看全部记录。"
      @clear="emit('clear')"
    />
    <EmptyState
      v-else-if="empty"
      kind="empty"
      :title="emptyTitle || '暂无业务记录'"
      :description="emptyDescription"
    >
      <slot name="empty-action" />
    </EmptyState>
    <div v-else class="data-panel__body">
      <slot />
    </div>
  </section>
</template>

<style scoped>
.data-panel {
  border: 1px solid var(--sop-border);
  border-radius: var(--sop-radius-panel);
  background: var(--sop-bg-panel);
  overflow: hidden;
}

.data-panel__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--sop-border);
}

.data-panel__header h2 {
  margin: 0;
  font-size: 16px;
}

.data-panel__skeleton {
  display: grid;
  gap: 8px;
  padding: 12px;
}

.data-panel__body {
  overflow: auto;
}
</style>
