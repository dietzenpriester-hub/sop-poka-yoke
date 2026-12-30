<script setup lang="ts">
defineProps<{
  stage: number;
  phaseHint?: string;
}>();

const items = [
  { id: 1, label: "准备资料" },
  { id: 2, label: "五阶段分析进度" },
  { id: 3, label: "人工复核" },
  { id: 4, label: "生成草稿" },
];
</script>

<template>
  <ol class="phase-stepper">
    <li v-for="item in items" :key="item.id" :class="{ 'is-active': stage === item.id, 'is-done': stage > item.id }">
      <span class="sop-num">{{ item.id }}</span>
      <strong>{{ item.label }}</strong>
    </li>
  </ol>
  <p v-if="phaseHint" class="phase-stepper__hint">{{ phaseHint }}</p>
</template>

<style scoped>
.phase-stepper {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
  margin: 0 0 16px;
  padding: 0;
  list-style: none;
}

.phase-stepper li {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 44px;
  padding: 8px 10px;
  border: 1px solid var(--sop-border);
  border-radius: var(--sop-radius-ctrl);
  background: var(--sop-bg-panel);
}

.phase-stepper li.is-active {
  border-color: var(--sop-primary);
  background: var(--sop-primary-soft);
}

.phase-stepper li.is-done {
  border-color: var(--sop-ok-border);
  background: var(--sop-ok-soft);
}

.phase-stepper__hint {
  margin: -8px 0 16px;
  color: var(--sop-text-secondary);
  font-size: 12px;
}

@media (max-width: 768px) {
  .phase-stepper {
    grid-template-columns: 1fr 1fr;
  }
}
</style>
