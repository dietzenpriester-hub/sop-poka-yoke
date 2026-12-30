<script setup lang="ts">
import { computed } from "vue";

export type StatusKind =
  | "empty"
  | "undecided"
  | "offline"
  | "review"
  | "ng"
  | "ok"
  | "match"
  | "neutral";

const props = defineProps<{
  kind: StatusKind;
  label: string;
}>();

const icon = computed(() => {
  switch (props.kind) {
    case "ok":
    case "match":
      return "●";
    case "ng":
      return "▲";
    case "review":
      return "◆";
    case "offline":
      return "○";
    case "undecided":
      return "◌";
    case "empty":
      return "–";
    default:
      return "■";
  }
});
</script>

<template>
  <span class="status-pill" :data-kind="kind">
    <span class="status-pill__icon" aria-hidden="true">{{ icon }}</span>
    <span class="status-pill__label">{{ label }}</span>
  </span>
</template>

<style scoped>
.status-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 24px;
  padding: 0 8px;
  border-radius: 999px;
  border: 1px solid var(--sop-neutral-border);
  background: var(--sop-neutral-soft);
  color: var(--sop-neutral);
  font-size: 12px;
  font-weight: 600;
  line-height: 1;
}

.status-pill[data-kind="ok"],
.status-pill[data-kind="match"] {
  color: var(--sop-ok);
  background: var(--sop-ok-soft);
  border-color: var(--sop-ok-border);
}

.status-pill[data-kind="review"] {
  color: var(--sop-review);
  background: var(--sop-review-soft);
  border-color: var(--sop-review-border);
}

.status-pill[data-kind="ng"] {
  color: var(--sop-ng);
  background: var(--sop-ng-soft);
  border-color: var(--sop-ng-border);
}

.status-pill[data-kind="offline"],
.status-pill[data-kind="undecided"],
.status-pill[data-kind="empty"] {
  color: var(--sop-neutral);
  background: var(--sop-neutral-soft);
  border-color: var(--sop-neutral-border);
}

.status-pill__icon {
  font-size: 10px;
}
</style>
