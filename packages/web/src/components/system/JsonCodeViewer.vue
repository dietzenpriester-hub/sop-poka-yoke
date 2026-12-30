<script setup lang="ts">
import { computed, ref } from "vue";

const props = defineProps<{
  value: unknown;
  maskedKeys?: string[];
}>();

const copied = ref(false);
const collapsed = ref(false);

const SENSITIVE = ["password", "token", "secret", "webhook", "rtsp", "authorization", "access_token"];

function maskValue(input: unknown, key = ""): unknown {
  const keys = [...SENSITIVE, ...(props.maskedKeys || [])].map((item) => item.toLowerCase());
  if (keys.some((item) => key.toLowerCase().includes(item))) {
    if (input == null || input === "") return input;
    return "******";
  }
  if (Array.isArray(input)) return input.map((item) => maskValue(item));
  if (input && typeof input === "object") {
    return Object.fromEntries(
      Object.entries(input as Record<string, unknown>).map(([childKey, child]) => [childKey, maskValue(child, childKey)]),
    );
  }
  return input;
}

const text = computed(() => {
  try {
    return JSON.stringify(maskValue(props.value), null, 2);
  } catch {
    return String(props.value ?? "");
  }
});

async function copy() {
  try {
    await navigator.clipboard.writeText(text.value);
    copied.value = true;
    window.setTimeout(() => {
      copied.value = false;
    }, 1200);
  } catch {
    copied.value = false;
  }
}
</script>

<template>
  <div class="json-viewer">
    <div class="json-viewer__bar">
      <button type="button" @click="collapsed = !collapsed">{{ collapsed ? "展开" : "折叠" }}</button>
      <button type="button" @click="copy">{{ copied ? "已复制" : "复制" }}</button>
    </div>
    <pre v-if="!collapsed">{{ text }}</pre>
  </div>
</template>

<style scoped>
.json-viewer {
  border: 1px solid var(--sop-border);
  border-radius: var(--sop-radius-panel);
  background: var(--sop-bg-subtle);
  overflow: hidden;
}

.json-viewer__bar {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding: 6px 8px;
  border-bottom: 1px solid var(--sop-border);
}

.json-viewer__bar button {
  border: 1px solid var(--sop-border);
  background: var(--sop-bg-panel);
  border-radius: var(--sop-radius-ctrl);
  min-height: 28px;
  padding: 0 8px;
  cursor: pointer;
}

pre {
  margin: 0;
  padding: 12px;
  overflow: auto;
  font-family: var(--sop-font-mono);
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
}
</style>
