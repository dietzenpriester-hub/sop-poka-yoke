<script setup lang="ts">
import MetricTile from "./MetricTile.vue";

export interface MetricItem {
  key: string;
  label: string;
  value: string;
  hint?: string;
  tone?: "neutral" | "ok" | "review" | "ng";
}

defineProps<{
  items: MetricItem[];
}>();
</script>

<template>
  <div class="metric-strip">
    <MetricTile
      v-for="item in items"
      :key="item.key"
      :label="item.label"
      :value="item.value"
      :hint="item.hint"
      :tone="item.tone"
    />
  </div>
</template>

<style scoped>
.metric-strip {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 12px;
}

@media (max-width: 1200px) {
  .metric-strip {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

@media (max-width: 768px) {
  .metric-strip {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
