<script setup lang="ts">
import { computed, ref } from "vue";
import type { StepObservation, TrialCycle } from "@/api/eyewearTrial";

const props = defineProps<{ cycle: TrialCycle; busy: boolean }>();
const emit = defineEmits<{ save: [evidence: Record<string, StepObservation>] }>();
const rows = computed(() => props.cycle.steps ?? []);
const pending = computed(() => rows.value.filter(s => s.status === "REVIEW").length);
const drafts = ref<Record<string, { status: "" | "OK" | "NG"; sec?: number }>>(
  Object.fromEntries(rows.value.map(s => [s.key, { status: "" }])),
);
const message = ref("");
const groups: Record<string, string> = {
  protection: "防护与工具", upstream: "1 · 前道检查", tape: "2 · 高温胶纸", connector: "3 · 排扣与理线",
  frame_liner: "4 · 撕膜与入槽",
};
function save() {
  message.value = "";
  const evidence: Record<string, StepObservation> = {};
  for (const step of rows.value) {
    const { status, sec } = drafts.value[step.key];
    if (!status) continue;
    if (sec == null || !Number.isFinite(sec) || sec < props.cycle.start || sec >= props.cycle.end) {
      message.value = `请填写「${step.title}」的本件录像时间（秒）`;
      return;
    }
    evidence[step.key] = { status, sec };
  }
  if (!Object.keys(evidence).length) {
    message.value = "请选择有证据的复核项，无法确认的项目保持待复核。";
    return;
  }
  emit("save", evidence);
}
</script>

<template>
  <details class="checklist">
    <summary>工序与品质复核 · {{ pending }} / {{ rows.length }} 项待核对</summary>
    <p>按整段录像填写时间，范围 {{ cycle.start }} ≤ 秒数 &lt; {{ cycle.end }}。看不清请保留待复核。保存为新报告，不覆盖原始证据。</p>
    <template v-for="step in rows" :key="step.key">
      <h4 v-if="groups[step.key]">{{ groups[step.key] }}</h4>
      <div class="check-row">
        <div><strong>{{ step.title }}</strong><div class="detail">{{ step.detail }}</div></div>
        <div v-if="step.status !== 'REVIEW'" :class="{ bad: step.status === 'NG' }">
          {{ step.status === "OK" ? "人工确认" : "人工判异" }} · {{ step.sec }} 秒
        </div>
        <div v-else class="inputs">
          <select v-model="drafts[step.key].status" :aria-label="`${step.title}结论`" :disabled="busy">
            <option value="">待复核</option>
            <option value="OK">符合</option>
            <option value="NG">不符合</option>
          </select>
          <input v-model.number="drafts[step.key].sec" type="number" step="0.1" :min="cycle.start" :max="cycle.end"
            :disabled="busy || !drafts[step.key].status" :aria-label="`${step.title}证据秒数`" placeholder="秒数" />
        </div>
      </div>
    </template>
    <h4>5 · 双码绑定过站</h4>
    <p>{{ cycle.receipt.reason || `过站回执已核对 · ${cycle.receipt.bound_sec} 秒` }}。只接受读码与过站记录，不能手动勾选。</p>
    <p v-if="message" class="bad" role="alert">{{ message }}</p>
    <el-button v-if="pending" type="primary" :loading="busy" @click="save">保存本件复核</el-button>
  </details>
</template>

<style scoped>
.checklist { border-top: 1px solid var(--el-border-color-lighter); padding: 12px 0; }
summary { cursor: pointer; font-weight: 600; color: #165ca4; }
h4 { margin: 16px 0 4px; color: var(--el-text-color-secondary); }
.check-row, .inputs { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
.check-row { justify-content: space-between; padding: 8px 0; border-bottom: 1px solid var(--el-border-color-lighter); }
.check-row > div:first-child { flex: 1 1 300px; }
select, input { box-sizing: border-box; height: 34px; font: inherit; color: inherit; padding: 0 8px; border-radius: 4px; border: 1px solid var(--el-border-color); }
input { width: 94px; }
input:disabled { background: var(--el-fill-color-light); }
.detail, p { color: var(--el-text-color-regular); }
.bad { color: #a71c16; }
</style>
