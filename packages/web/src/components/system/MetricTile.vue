<script setup lang="ts">
defineProps<{
  label: string;
  value: string;
  hint?: string;
  tone?: "neutral" | "ok" | "review" | "ng";
}>();
</script>

<template>
  <div class="metric-tile" :data-tone="tone || 'neutral'">
    <span class="metric-tile__label">{{ label }}</span>
    <strong class="metric-tile__value">{{ value }}</strong>
    <span v-if="hint" class="metric-tile__hint">{{ hint }}</span>
  </div>
</template>

<style scoped>
.metric-tile {
  min-width: 0;
  padding: 12px 14px;
  border: 1px solid var(--sop-border);
  border-radius: var(--sop-radius-panel);
  background: var(--sop-bg-panel);
}

.metric-tile__label {
  display: block;
  font-size: 12px;
  color: var(--sop-text-secondary);
}

.metric-tile__value {
  display: block;
  margin-top: 6px;
  font-size: 24px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  color: var(--sop-text-primary);
  line-height: 1.15;
}

.metric-tile[data-tone="ok"] .metric-tile__value { color: var(--sop-ok); }
.metric-tile[data-tone="review"] .metric-tile__value { color: var(--sop-review); }
.metric-tile[data-tone="ng"] .metric-tile__value { color: var(--sop-ng); }

.metric-tile__hint {
  display: block;
  margin-top: 4px;
  font-size: 12px;
  color: var(--sop-text-muted);
}
</style>
