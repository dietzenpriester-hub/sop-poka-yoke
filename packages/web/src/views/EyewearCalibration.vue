<script setup lang="ts">
import { computed, onUnmounted, ref } from "vue";
import type { Regions, Zone } from "@/api/eyewearTrial";

const props = defineProps<{ regions: Regions }>();
const emit = defineEmits<{ change: [regions: Regions] }>();
const zoneNames = { anchor: "定位特征", left: "产品左侧", right: "产品右侧" };
const zones = Object.keys(zoneNames) as Zone[];
const active = ref<Zone>("anchor");
const standard = ref("");
const error = ref("");
const drawing = ref<number[]>();
const files: Record<string, File> = {};
const labels = { empty: "双侧未装", single: "双侧各一片", double: "双侧多片（可选）" };
const preview = computed(() => ({ ...props.regions, ...(drawing.value ? { [active.value]: drawing.value } : {}) }));

function choose(event: Event, key: string) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  error.value = "";
  delete files[key];
  if (key === "single") {
    if (standard.value) URL.revokeObjectURL(standard.value);
    standard.value = "";
    emit("change", {});
  }
  if (!file.size || file.size > 5 * 1024 ** 2 || !["image/jpeg", "image/png"].includes(file.type)) {
    input.value = "";
    error.value = "请使用 5 MB 以内的 JPEG 或 PNG 图片";
    return;
  }
  files[key] = file;
  if (key === "single") standard.value = URL.createObjectURL(file);
}
function point(event: PointerEvent) {
  const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
  return [
    Math.max(0, Math.min(1080, Math.round(1080 * (event.clientX - rect.left) / rect.width))),
    Math.max(0, Math.min(1920, Math.round(1920 * (event.clientY - rect.top) / rect.height))),
  ];
}
function start(event: PointerEvent) {
  if (!event.isPrimary || event.button !== 0) return;
  (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
  drawing.value = [...point(event), ...point(event)];
}
function move(event: PointerEvent) {
  if (drawing.value && event.isPrimary) drawing.value = [...drawing.value.slice(0, 2), ...point(event)];
}
function finish(event: PointerEvent) {
  if (!drawing.value || !event.isPrimary) return;
  const [x, y] = drawing.value;
  const [a, b] = point(event);
  drawing.value = undefined;
  if (Math.abs(x - a) < 12 || Math.abs(y - b) < 12) {
    error.value = "请拖出至少 12 × 12 像素的区域";
    return;
  }
  error.value = "";
  emit("change", { ...props.regions, [active.value]: [Math.min(x, a), Math.min(y, b), Math.max(x, a), Math.max(y, b)] });
}
function style(box: number[]) {
  const [x, y, a, b] = box;
  return { left: `${Math.min(x, a) / 10.8}%`, top: `${Math.min(y, b) / 19.2}%`,
    width: `${Math.abs(x - a) / 10.8}%`, height: `${Math.abs(y - b) / 19.2}%` };
}
function appendTo(body: FormData) {
  if (!files.single || !files.empty || zones.some(key => !props.regions[key])) {
    throw new Error("请上传未装和单片标准图，完成三个独立区域的框选");
  }
  for (const [key, file] of Object.entries(files)) body.append(key, file);
}
onUnmounted(() => { if (standard.value) URL.revokeObjectURL(standard.value); });
defineExpose({ appendTo });
</script>

<template>
  <div class="calibration">
    <p>同一固定机位、同一姿态，1080 × 1920 像素。左右以产品为准。多片图只检测可见的重复安装，不能排除完全重叠。</p>
    <label v-for="(text, key) in labels" :key="key" class="file-line">
      {{ text }} <input type="file" accept="image/png,image/jpeg" @change="choose($event, key)" />
    </label>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <div v-if="standard" class="annotation">
      <div class="canvas" @pointerdown="start" @pointermove="move" @pointerup="finish" @pointercancel="drawing = undefined">
        <img :src="standard" draggable="false" alt="双侧单片标准图，在此拖动框选" />
        <template v-for="zone in zones" :key="zone">
          <span v-if="preview[zone]" class="box" :class="zone" :style="style(preview[zone]!)">{{ zoneNames[zone] }}</span>
        </template>
      </div>
      <div>
        <p>选择区域后在图上拖动。定位特征应始终可见，三个区域不可重叠。</p>
        <button v-for="zone in zones" :key="zone" type="button" :aria-pressed="active === zone" @click="active = zone">
          {{ zoneNames[zone] }} · {{ regions[zone]?.join(", ") || "待框选" }}
        </button>
        <el-button link type="primary" @click="emit('change', {})">清空框选</el-button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.calibration { font-size: 14px; line-height: 1.6; }
.file-line { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 6px; margin: 12px 0; }
input { max-width: 100%; }
.annotation { display: grid; gap: 18px; grid-template-columns: minmax(200px, 350px) minmax(170px, 1fr); }
.canvas { position: relative; touch-action: none; user-select: none; cursor: crosshair; align-self: start; }
img { display: block; width: 100%; }
.box { position: absolute; color: white; border: 2px solid #36d6fc; white-space: nowrap; font-size: 12px; text-shadow: 0 1px 3px black; }
.box.left { border-color: #ffb300; }
.box.right { border-color: #4de385; }
button[aria-pressed] { display: block; text-align: left; width: 100%; padding: 10px; margin: 8px 0; color: inherit; background: white; border: 1px solid var(--el-border-color); border-radius: 5px; cursor: pointer; }
button[aria-pressed=true] { border-color: var(--el-color-primary); background: var(--el-color-primary-light-9); }
.error { color: var(--el-color-danger); }
@media (max-width: 840px) { .annotation { grid-template-columns: 1fr; } }
</style>
