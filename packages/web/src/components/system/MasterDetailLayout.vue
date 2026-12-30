<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";

const props = defineProps<{
  selectedKey: string | number | null;
  detailTitle?: string;
  detailLoading?: boolean;
}>();

const emit = defineEmits<{
  close: [];
}>();

const narrow = ref(false);
const listRef = ref<HTMLElement | null>(null);
const lastFocused = ref<HTMLElement | null>(null);

function updateNarrow() {
  narrow.value = window.innerWidth < 1200;
}

const showDrawer = computed(() => narrow.value && props.selectedKey != null);

watch(
  () => props.selectedKey,
  async (key) => {
    if (key == null) {
      await nextTick();
      lastFocused.value?.focus();
    }
  },
);

function rememberFocus(event: Event) {
  const target = event.target;
  if (target instanceof HTMLElement) lastFocused.value = target;
}

onMounted(() => {
  updateNarrow();
  window.addEventListener("resize", updateNarrow);
});

onUnmounted(() => {
  window.removeEventListener("resize", updateNarrow);
});
</script>

<template>
  <div class="master-detail" :class="{ 'is-narrow': narrow }">
    <div ref="listRef" class="master-detail__list" @focusin="rememberFocus">
      <slot name="list" />
    </div>

    <aside
      v-if="!narrow"
      class="master-detail__detail"
      :aria-hidden="selectedKey == null"
    >
      <header class="master-detail__head">
        <strong>{{ selectedKey == null ? "选择一条记录查看详情" : (detailTitle || "详情") }}</strong>
        <button
          v-if="selectedKey != null"
          type="button"
          class="master-detail__close"
          aria-label="关闭详情"
          @click="emit('close')"
        >
          关闭
        </button>
      </header>
      <div v-if="detailLoading" class="master-detail__loading">正在加载详情…</div>
      <div v-else-if="selectedKey != null" class="master-detail__body">
        <slot name="detail" />
      </div>
      <p v-else class="master-detail__placeholder">点选左侧记录后，详情会固定显示在这里。</p>
    </aside>

    <div v-if="showDrawer" class="master-detail__drawer" role="dialog" aria-modal="true">
      <div class="master-detail__drawer-panel">
        <header class="master-detail__head">
          <strong>{{ detailTitle || "详情" }}</strong>
          <button type="button" class="master-detail__close" aria-label="关闭详情" @click="emit('close')">关闭</button>
        </header>
        <div v-if="detailLoading" class="master-detail__loading">正在加载详情…</div>
        <div v-else class="master-detail__body">
          <slot name="detail" />
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.master-detail {
  display: grid;
  grid-template-columns: minmax(0, 6fr) minmax(380px, 4fr);
  gap: 12px;
  min-width: 0;
}

.master-detail.is-narrow {
  grid-template-columns: minmax(0, 1fr);
}

.master-detail__list,
.master-detail__detail {
  min-width: 0;
  border: 1px solid var(--sop-border);
  border-radius: var(--sop-radius-panel);
  background: var(--sop-bg-panel);
}

.master-detail__detail {
  display: flex;
  flex-direction: column;
  min-height: 360px;
}

.master-detail__head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--sop-border);
}

.master-detail__close {
  border: 1px solid var(--sop-border);
  background: var(--sop-bg-panel);
  border-radius: var(--sop-radius-ctrl);
  min-height: 32px;
  padding: 0 10px;
  cursor: pointer;
}

.master-detail__body,
.master-detail__loading,
.master-detail__placeholder {
  padding: 14px;
}

.master-detail__placeholder,
.master-detail__loading {
  color: var(--sop-text-secondary);
  font-size: 13px;
}

.master-detail__drawer {
  position: fixed;
  inset: 0;
  z-index: 40;
  background: rgba(21, 35, 52, 0.28);
  display: flex;
  justify-content: flex-end;
}

.master-detail__drawer-panel {
  width: min(480px, 100%);
  height: 100%;
  background: var(--sop-bg-panel);
  box-shadow: var(--sop-shadow-float);
  display: flex;
  flex-direction: column;
}

:slotted(.is-selected) {
  background: var(--sop-primary-soft);
  box-shadow: inset 3px 0 0 var(--sop-primary);
}
</style>
