<script setup lang="ts">
import { computed, ref } from "vue";
import StatusPill, { type StatusKind } from "@/components/system/StatusPill.vue";

export interface LiveStepDetection {
  vlmAction: string;
  vlmConfidence: number;
  vlmMatches: boolean;
  yoloObjects: string[];
  timestamp: string;
  snapshot: string;
}

export interface LiveStepItem {
  index: number;
  name: string;
  status: "pending" | "active" | "ok" | "ng" | "timeout";
  detection: LiveStepDetection | null;
}

const props = defineProps<{
  steps: LiveStepItem[];
  currentIndex: number;
  latestVlm: { action: string; confidence: number; matches: boolean; timestamp: string } | null;
  yoloObjects: string[];
}>();

const expanded = ref<Record<number, boolean>>({});

const doneCount = computed(() => props.steps.filter((step) => step.status === "ok").length);
const progress = computed(() => (props.steps.length ? Math.round((doneCount.value / props.steps.length) * 100) : 0));

function statusKind(status: LiveStepItem["status"]): StatusKind {
  if (status === "ok") return "ok";
  if (status === "ng" || status === "timeout") return "ng";
  if (status === "active") return "review";
  return "neutral";
}

function statusLabel(status: LiveStepItem["status"]): string {
  if (status === "ok") return "通过";
  if (status === "ng") return "NG";
  if (status === "timeout") return "超时";
  if (status === "active") return "进行中";
  return "待执行";
}

function confidenceText(value: number): string {
  return `${Math.round(value * 1000) / 10}%`;
}

function toggleSnapshot(index: number) {
  expanded.value = { ...expanded.value, [index]: !expanded.value[index] };
}
</script>

<template>
  <section class="live-timeline">
    <header class="live-timeline__head">
      <h3>步骤时间轴</h3>
      <span class="sop-num">{{ doneCount }} / {{ steps.length || 0 }}</span>
    </header>
    <div class="live-timeline__bar" role="progressbar" :aria-valuenow="progress" aria-valuemin="0" aria-valuemax="100">
      <span :style="{ width: `${progress}%` }" />
    </div>

    <ol class="live-timeline__list">
      <li
        v-for="step in steps"
        :key="step.index"
        class="live-step"
        :class="{ 'is-current': step.index === currentIndex || step.status === 'active' }"
        :data-status="step.status"
      >
        <div class="live-step__rail">
          <span class="live-step__index sop-num">{{ step.index + 1 }}</span>
        </div>
        <div class="live-step__body">
          <div class="live-step__title">
            <strong>{{ step.name }}</strong>
            <StatusPill :kind="statusKind(step.status)" :label="statusLabel(step.status)" />
          </div>
          <div v-if="step.detection" class="live-step__detect">
            <p>
              VLM
              <span>{{ step.detection.vlmAction || "待识别" }}</span>
              <StatusPill
                :kind="step.detection.vlmMatches ? 'match' : 'review'"
                :label="step.detection.vlmMatches ? '匹配' : '待核对'"
              />
            </p>
            <div class="live-step__meter">
              <span class="sop-num">{{ confidenceText(step.detection.vlmConfidence) }}</span>
              <i :style="{ width: `${Math.max(0, Math.min(100, step.detection.vlmConfidence * 100))}%` }" />
            </div>
            <div v-if="step.detection.yoloObjects.length" class="live-step__tags">
              <span v-for="item in step.detection.yoloObjects" :key="item">{{ item }}</span>
            </div>
            <button
              v-if="step.detection.snapshot"
              type="button"
              class="live-step__snap-btn"
              @click="toggleSnapshot(step.index)"
            >
              {{ expanded[step.index] ? "收起快照" : "展开步骤快照" }}
            </button>
            <img
              v-if="expanded[step.index] && step.detection.snapshot"
              class="live-step__snap"
              :src="`data:image/jpeg;base64,${step.detection.snapshot}`"
              :alt="`${step.name} 步骤快照`"
            />
          </div>
        </div>
      </li>
    </ol>

    <div v-if="latestVlm" class="live-timeline__vlm">
      <p>最近识别：{{ latestVlm.action }}</p>
      <div class="live-step__meter">
        <span class="sop-num">{{ confidenceText(latestVlm.confidence) }}</span>
        <i :style="{ width: `${Math.max(0, Math.min(100, latestVlm.confidence * 100))}%` }" />
      </div>
      <StatusPill :kind="latestVlm.matches ? 'match' : 'review'" :label="latestVlm.matches ? '匹配' : '待核对'" />
    </div>

    <div v-if="yoloObjects.length" class="live-step__tags">
      <span v-for="item in yoloObjects" :key="item">{{ item }}</span>
    </div>
  </section>
</template>

<style scoped>
.live-timeline {
  display: grid;
  gap: 10px;
}

.live-timeline__head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.live-timeline__head h3 {
  margin: 0;
  font-size: 14px;
}

.live-timeline__bar {
  height: 6px;
  border-radius: 999px;
  background: var(--sop-bg-subtle);
  overflow: hidden;
}

.live-timeline__bar span {
  display: block;
  height: 100%;
  background: var(--sop-primary);
}

.live-timeline__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 8px;
}

.live-step {
  display: grid;
  grid-template-columns: 36px minmax(0, 1fr);
  gap: 8px;
  padding: 10px;
  border: 1px solid var(--sop-border);
  border-radius: var(--sop-radius-panel);
  background: var(--sop-bg-subtle);
}

.live-step.is-current {
  border-color: var(--sop-primary);
  box-shadow: inset 3px 0 0 var(--sop-primary);
  background: var(--sop-primary-soft);
}

.live-step__index {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 999px;
  background: var(--sop-bg-panel);
  border: 1px solid var(--sop-border-strong);
  font-size: 12px;
  font-weight: 700;
}

.live-step[data-status="ok"] .live-step__index {
  color: var(--sop-ok);
  border-color: var(--sop-ok-border);
  background: var(--sop-ok-soft);
}

.live-step[data-status="ng"] .live-step__index,
.live-step[data-status="timeout"] .live-step__index {
  color: var(--sop-ng);
  border-color: var(--sop-ng-border);
  background: var(--sop-ng-soft);
}

.live-step[data-status="active"] .live-step__index {
  color: var(--sop-review);
  border-color: var(--sop-review-border);
  background: var(--sop-review-soft);
}

.live-step__title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.live-step__detect,
.live-timeline__vlm {
  display: grid;
  gap: 6px;
  margin-top: 8px;
}

.live-step__detect p,
.live-timeline__vlm p {
  margin: 0;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  font-size: 12px;
}

.live-step__meter {
  position: relative;
  height: 18px;
  border-radius: 999px;
  background: var(--sop-bg-panel);
  overflow: hidden;
  border: 1px solid var(--sop-border);
}

.live-step__meter span {
  position: relative;
  z-index: 1;
  display: block;
  padding: 0 8px;
  font-size: 11px;
  line-height: 16px;
  font-variant-numeric: tabular-nums;
}

.live-step__meter i {
  position: absolute;
  inset: 0 auto 0 0;
  background: var(--sop-primary-soft);
}

.live-step__tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.live-step__tags span {
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid var(--sop-border);
  background: var(--sop-bg-panel);
  font-size: 11px;
}

.live-step__snap-btn {
  justify-self: start;
  min-height: 28px;
  padding: 0 8px;
  border: 1px solid var(--sop-border-strong);
  border-radius: var(--sop-radius-ctrl);
  background: var(--sop-bg-panel);
  cursor: pointer;
}

.live-step__snap {
  width: 100%;
  max-height: 160px;
  object-fit: contain;
  border-radius: var(--sop-radius-ctrl);
  background: var(--sop-stage-bg);
}
</style>
