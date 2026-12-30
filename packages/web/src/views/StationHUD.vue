<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { workflowApi } from "@/api/workflow";

interface Status {
  result: "MATCH" | "OK" | "NG" | "REVIEW" | "UNDECIDED";
  identity?: { station_code: string; work_order_sn: string; run_id: string };
  steps: { step_id: string; name?: string; state: string }[];
  operator_hints: string[];
  preview?: string;
}
const route = useRoute();
const station = computed(() => String(route.params.stationCode));
const offline: Status = { result: "REVIEW", steps: [], operator_hints: ["等待本站旁路数据"] };
const status = ref<Status>(offline);
const muted = ref(false);
const current = computed(() => status.value.steps.find(s => s.state !== "passed"));
const done = computed(() => status.value.steps.filter(s => s.state === "passed").length);
const hints = computed(() => [...new Set(status.value.operator_hints)]);
let lastAlert = "";
let timer: number;
let generation = 0;
let lastSuccessAt = 0;
let hidden = document.hidden;

function speak() {
  if (!("speechSynthesis" in window) || muted.value || !status.value.identity) return;
  const message = hints.value[0];
  if (!message || !["NG", "REVIEW"].includes(status.value.result)) {
    lastAlert = "";
    return;
  }
  const key = [station.value, status.value.identity.run_id, status.value.result, message].join("/");
  if (key === lastAlert) return;
  lastAlert = key;
  try {
    const speech = new SpeechSynthesisUtterance(message);
    speech.lang = "zh-CN";
    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(speech);
  } catch { /* 没有可用语音引擎时保留视觉提示 */ }
}

function dropToOffline() {
  status.value = offline;
  lastAlert = "";
  window.speechSynthesis?.cancel();
}

async function poll(id: number) {
  if (hidden) {
    dropToOffline();
    if (generation === id) timer = window.setTimeout(() => poll(id), 1000);
    return;
  }
  try {
    const hang = new Promise<never>((_, reject) => {
      window.setTimeout(() => reject(new Error("hud-timeout")), 5000);
    });
    const { data } = await Promise.race([workflowApi.hud(station.value), hang]);
    if (generation !== id) return;
    const valid = data?.release_allowed === false && data.identity?.station_code === station.value
      && Array.isArray(data.steps) && Array.isArray(data.operator_hints);
    if (!valid) {
      dropToOffline();
    } else {
      status.value = data;
      lastSuccessAt = Date.now();
      speak();
    }
  } catch {
    if (generation === id) dropToOffline();
  } finally {
    if (generation === id) {
      if (lastSuccessAt && Date.now() - lastSuccessAt > 5000) dropToOffline();
      timer = window.setTimeout(() => poll(id), 1000);
    }
  }
}
watch(station, () => {
  clearTimeout(timer);
  dropToOffline();
  lastSuccessAt = 0;
  void poll(++generation);
}, { immediate: true });

function onVisibility() {
  hidden = document.hidden;
  if (hidden) dropToOffline();
}
document.addEventListener("visibilitychange", onVisibility);
watch(muted, value => {
  if (value) window.speechSynthesis?.cancel();
  else speak();
});
onUnmounted(() => {
  generation++;
  clearTimeout(timer);
  document.removeEventListener("visibilitychange", onVisibility);
  window.speechSynthesis?.cancel();
});
</script>

<template>
  <main :data-state="status.result">
    <header>
      <strong>工位 {{ station }}</strong>
      <span>工单 SN　{{ status.identity?.work_order_sn || "—" }}</span>
      <b>旁路观察 · 非生产放行</b>
      <button :aria-pressed="muted" @click="muted = !muted">{{ muted ? "开启语音" : "静音" }}</button>
    </header>
    <div class="grid">
      <section>
        <div class="step"><span>{{ current?.name || current?.step_id || (done ? "步骤已完成" : "等待作业") }}</span>
          <small>{{ done }} / {{ status.steps.length }}</small></div>
        <div class="progress">
          <i v-for="s in status.steps" :key="s.step_id" :class="[s.state, { active: current === s }]" :title="s.step_id" />
        </div>
        <div class="feed">
          <img v-if="status.preview" :src="`data:image/jpeg;base64,${status.preview}`" alt="本站旁路画面" />
          <span v-else>暂无画面</span>
        </div>
      </section>
      <aside aria-live="polite">
        <strong>{{ status.result }}</strong>
        <p v-for="hint in hints" :key="hint">{{ hint }}</p>
      </aside>
    </div>
  </main>
</template>

<style scoped>
main { --tone: #ffd166; background: #0c141d; color: #f5f9ff; min-height: 100dvh; padding: 3vw; box-sizing: border-box; overflow-wrap: anywhere; }
main[data-state="MATCH"], main[data-state="OK"] { --tone: #57e5ad; }
main[data-state="NG"] { --tone: #ff7979; }
header, .step { display: flex; align-items: center; justify-content: space-between; gap: 1rem; flex-wrap: wrap; font-size: clamp(19px,2vw,40px); }
header { padding-bottom: 2vw; border-bottom: 1px solid #43566b; }
header b { background: #ffd166; color: #211700; padding: .45em .8em; border-radius: 6px; }
button { border: 1px solid #829ab0; border-radius: 6px; padding: .6em 1em; background: transparent; color: white; font-size: 18px; cursor: pointer; }
button:hover, button:focus-visible { background: #32465b; }
.grid { display: grid; grid-template-columns: 3fr 2fr; gap: 3vw; margin-top: 3vw; }
.step { font-size: clamp(32px,4vw,80px); font-weight: 700; }
small { font-size: .6em; color: #b7cad9; }
.progress { display: flex; gap: 6px; margin: 1.5rem 0; }
i { height: 14px; flex: 1; background: #344a60; border-radius: 3px; }
i.passed { background: #57e5ad; }
i.active, i.review { background: #ffd166; }
i.ng, i.invalidated { background: #ff7979; }
.feed { aspect-ratio: 16/9; background: #162332; display: grid; place-items: center; font-size: 22px; color: #b7cad9; }
img { width: 100%; max-height: 60vh; object-fit: contain; }
aside { border-top: 8px solid var(--tone); background: #162332; padding: 2vw; font-size: clamp(27px,3vw,60px); }
aside strong { color: var(--tone); font-size: 1.4em; }
p { margin: .7em 0 0; }
@media(max-width: 850px) { .grid { grid-template-columns: 1fr; } aside { grid-row: 1; padding: 20px; } }
</style>
