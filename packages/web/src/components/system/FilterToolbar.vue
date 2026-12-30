<script setup lang="ts">
import { computed } from "vue";

const props = defineProps<{
  activeCount: number;
}>();

const emit = defineEmits<{
  search: [];
  clear: [];
}>();

const countLabel = computed(() => (props.activeCount > 0 ? `已启用 ${props.activeCount} 项筛选` : "未启用筛选"));
</script>

<template>
  <div class="filter-toolbar">
    <div class="filter-toolbar__fields">
      <slot />
    </div>
    <div class="filter-toolbar__ops">
      <span class="filter-toolbar__count">{{ countLabel }}</span>
      <button type="button" class="filter-toolbar__btn is-primary" @click="emit('search')">查询</button>
      <button type="button" class="filter-toolbar__btn" @click="emit('clear')">清除筛选</button>
      <slot name="extra" />
    </div>
  </div>
</template>

<style scoped>
.filter-toolbar {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  border: 1px solid var(--sop-border);
  border-radius: var(--sop-radius-panel);
  background: var(--sop-bg-panel);
}

.filter-toolbar__fields,
.filter-toolbar__ops {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.filter-toolbar__count {
  font-size: 12px;
  color: var(--sop-text-secondary);
}

.filter-toolbar__btn {
  min-height: 32px;
  padding: 0 12px;
  border: 1px solid var(--sop-border-strong);
  border-radius: var(--sop-radius-ctrl);
  background: var(--sop-bg-panel);
  cursor: pointer;
}

.filter-toolbar__btn.is-primary {
  border-color: var(--sop-primary);
  background: var(--sop-primary);
  color: #fff;
}
</style>
