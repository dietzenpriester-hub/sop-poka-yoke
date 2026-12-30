<script setup lang="ts">
defineProps<{
  title: string;
  scopeLabel?: string;
  lastSuccessAt?: string;
  initialLoading?: boolean;
  refreshing?: boolean;
}>();
</script>

<template>
  <section class="page-shell">
    <header class="page-shell__header">
      <div>
        <h1>{{ title }}</h1>
        <p class="page-shell__meta">
          <span>{{ scopeLabel || "授权范围内数据" }}</span>
          <span v-if="lastSuccessAt">最后成功更新 {{ lastSuccessAt }}</span>
          <span v-if="refreshing" class="page-shell__sync">正在同步</span>
        </p>
      </div>
      <div class="page-shell__actions">
        <slot name="actions" />
      </div>
    </header>

    <div v-if="initialLoading" class="page-shell__skeleton" aria-busy="true">
      <span class="sop-skeleton" style="height: 88px" />
      <span class="sop-skeleton" style="height: 240px" />
    </div>
    <div v-else class="page-shell__body">
      <slot />
    </div>
  </section>
</template>

<style scoped>
.page-shell {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}

.page-shell__header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
}

.page-shell__header h1 {
  margin: 0;
  font-size: 24px;
  font-weight: 700;
  color: var(--sop-text-primary);
}

.page-shell__meta {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--sop-text-secondary);
}

.page-shell__sync {
  color: var(--sop-primary);
}

.page-shell__actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.page-shell__skeleton {
  display: grid;
  gap: 12px;
}

.page-shell__body {
  min-width: 0;
}
</style>
