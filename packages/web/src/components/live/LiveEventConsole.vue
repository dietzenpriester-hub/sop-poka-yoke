<script setup lang="ts">
export interface LiveEventItem {
  time: string;
  text: string;
  type: "info" | "success" | "warning" | "danger";
}

defineProps<{
  events: LiveEventItem[];
}>();

function levelLabel(type: LiveEventItem["type"]): string {
  if (type === "success") return "完成";
  if (type === "warning") return "提示";
  if (type === "danger") return "异常";
  return "信息";
}
</script>

<template>
  <section class="event-console">
    <header>
      <h3>事件日志</h3>
      <span class="sop-num">{{ events.length }}</span>
    </header>
    <ol class="event-console__list">
      <li v-for="(item, index) in events" :key="`${item.time}-${index}`" :data-level="item.type">
        <time class="sop-num">{{ item.time }}</time>
        <span class="event-console__level">{{ levelLabel(item.type) }}</span>
        <span>{{ item.text }}</span>
      </li>
    </ol>
    <p v-if="events.length === 0" class="event-console__empty">暂无本站事件</p>
  </section>
</template>

<style scoped>
.event-console {
  display: grid;
  gap: 8px;
  padding: 10px;
  border: 1px solid var(--sop-rail-border);
  border-radius: var(--sop-radius-panel);
  background: var(--sop-stage-bg);
  color: #d7e2ee;
}

.event-console header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.event-console h3 {
  margin: 0;
  font-size: 13px;
  color: #fff;
}

.event-console__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 6px;
  max-height: 220px;
  overflow: auto;
  font-family: var(--sop-font-mono);
  font-size: 12px;
}

.event-console__list li {
  display: grid;
  grid-template-columns: 72px 44px minmax(0, 1fr);
  gap: 8px;
  align-items: start;
}

.event-console__level {
  display: inline-flex;
  justify-content: center;
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  background: rgba(255, 255, 255, 0.08);
}

.event-console__list li[data-level="success"] .event-console__level {
  color: var(--sop-dark-ok);
  background: rgba(87, 229, 173, 0.12);
}

.event-console__list li[data-level="warning"] .event-console__level {
  color: var(--sop-dark-review);
  background: rgba(255, 209, 102, 0.12);
}

.event-console__list li[data-level="danger"] .event-console__level {
  color: var(--sop-dark-ng);
  background: rgba(255, 121, 121, 0.12);
}

.event-console__empty {
  margin: 0;
  color: rgba(255, 255, 255, 0.48);
  font-size: 12px;
}
</style>
