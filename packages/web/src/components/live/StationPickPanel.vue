<script setup lang="ts">
import { ref } from "vue";
import type { StationItem } from "@/api/station";

defineProps<{
  stations: StationItem[];
}>();

const emit = defineEmits<{
  confirm: [station: StationItem];
}>();

const pending = ref<StationItem | null>(null);

function codeOf(station: StationItem): string {
  return station.edge_device_id || String(station.id);
}
</script>

<template>
  <section class="pick-panel">
    <h2>请选择并确认本站</h2>
    <p>首次进入不会自动选择列表第一项。</p>
    <p>待确认工位：{{ pending ? `${pending.name} (${codeOf(pending)})` : "尚未选择" }}</p>
    <button
      v-for="station in stations"
      :key="station.id"
      type="button"
      class="touch-btn"
      :class="{ 'is-pending': pending?.id === station.id }"
      @click="pending = station"
    >
      选择 {{ station.name }} ({{ codeOf(station) }})
    </button>
    <button type="button" class="touch-btn primary" :disabled="!pending" @click="pending && emit('confirm', pending)">
      确认本站
    </button>
  </section>
</template>

<style scoped>
.pick-panel {
  display: grid;
  gap: 10px;
  padding: 16px;
  border: 1px solid var(--sop-border);
  border-radius: var(--sop-radius-panel);
  background: var(--sop-bg-panel);
}
.touch-btn {
  min-height: 48px;
  padding: 0 14px;
  border: 1px solid var(--sop-border-strong);
  border-radius: var(--sop-radius-ctrl);
  background: var(--sop-bg-panel);
  cursor: pointer;
  text-align: left;
}
.touch-btn.is-pending {
  border-color: var(--sop-primary);
  background: var(--sop-primary-soft);
}
.touch-btn.primary {
  background: var(--sop-primary);
  color: #fff;
  border-color: var(--sop-primary);
  text-align: center;
}
.touch-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
</style>
