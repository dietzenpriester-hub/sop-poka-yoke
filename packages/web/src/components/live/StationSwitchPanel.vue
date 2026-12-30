<script setup lang="ts">
import { ref, watch } from "vue";
import type { StationItem } from "@/api/station";

const props = defineProps<{
  open: boolean;
  current: StationItem | null;
  stations: StationItem[];
}>();

const emit = defineEmits<{
  close: [];
  confirm: [station: StationItem];
}>();

const pending = ref<StationItem | null>(null);

watch(
  () => props.open,
  (open) => {
    if (open) pending.value = null;
  },
);

function codeOf(station: StationItem): string {
  return station.edge_device_id || String(station.id);
}
</script>

<template>
  <div v-if="open" class="switch-panel" role="dialog" aria-label="切换工位">
    <h2>切换工位</h2>
    <p>切换仅改变本机查看和操作的工位，不会停止原工位作业。</p>
    <p>原工位：{{ current ? `${current.name} (${codeOf(current)})` : "尚未确认" }}</p>
    <p>目标工位：{{ pending ? `${pending.name} (${codeOf(pending)})` : "尚未选择" }}</p>
    <div class="switch-list">
      <button
        v-for="station in stations"
        :key="station.id"
        type="button"
        :class="{ 'is-pending': pending?.id === station.id }"
        @click="pending = station"
      >
        选择 {{ station.name }} ({{ codeOf(station) }})
      </button>
    </div>
    <div class="switch-actions">
      <button type="button" @click="emit('close')">取消</button>
      <button type="button" :disabled="!pending || pending.id === current?.id" @click="pending && emit('confirm', pending)">
        确认切换
      </button>
    </div>
  </div>
</template>

<style scoped>
.switch-panel {
  border: 1px solid var(--sop-border);
  border-radius: var(--sop-radius-panel);
  background: var(--sop-bg-panel);
  padding: 16px;
  display: grid;
  gap: 10px;
}
.switch-list {
  display: grid;
  gap: 8px;
}
.switch-list button,
.switch-actions button {
  min-height: 48px;
  text-align: left;
  padding: 0 12px;
  border: 1px solid var(--sop-border);
  border-radius: var(--sop-radius-ctrl);
  background: var(--sop-bg-subtle);
  cursor: pointer;
}
.switch-list button.is-pending {
  border-color: var(--sop-primary);
  background: var(--sop-primary-soft);
}
.switch-actions {
  display: flex;
  gap: 8px;
}
.switch-actions button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
</style>
