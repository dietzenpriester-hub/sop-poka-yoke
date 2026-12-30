<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { useAppStore } from "@/stores/app";
import { useAuthStore } from "@/stores/auth";
import { allNavItems, canAccessNavItem } from "@/config/navigation";

const router = useRouter();
const app = useAppStore();
const auth = useAuthStore();
const query = ref("");
const active = ref(0);
const inputRef = ref<HTMLInputElement | null>(null);

interface CommandItem {
  id: string;
  label: string;
  hint: string;
  run: () => void;
}

const items = computed<CommandItem[]>(() => {
  const q = query.value.trim().toLowerCase();
  const nav = allNavItems()
    .filter((item) => canAccessNavItem(item, auth.role))
    .filter((item) => !q || item.label.toLowerCase().includes(q) || item.path.includes(q))
    .map((item) => ({
      id: `nav:${item.path}`,
      label: item.label,
      hint: item.path,
      run: () => {
        void router.push(item.path);
      },
    }));

  const extras: CommandItem[] = [];
  const station = query.value.trim();
  if (station && /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(station)) {
    extras.push({
      id: `live:${station}`,
      label: `进入工位 ${station} 作业检测`,
      hint: "/live",
      run: () => {
        void router.push({ path: "/live", query: { station } });
      },
    });
    extras.push({
      id: `hud:${station}`,
      label: `打开工位 ${station} 旁路屏`,
      hint: `/station-hud/${station}`,
      run: () => {
        window.open(`/station-hud/${encodeURIComponent(station)}`, "_blank", "noopener");
      },
    });
  }
  extras.push({
    id: "alerts",
    label: "查看未确认报警",
    hint: "/alerts",
    run: () => {
      void router.push("/alerts");
    },
  });
  return [...nav, ...extras.filter((item) => !q || item.label.toLowerCase().includes(q) || item.hint.includes(q))];
});

watch(
  () => app.commandPaletteOpen,
  async (open) => {
    if (!open) return;
    query.value = "";
    active.value = 0;
    await nextTick();
    inputRef.value?.focus();
  },
);

function close() {
  app.commandPaletteOpen = false;
}

function runActive() {
  const item = items.value[active.value];
  if (!item) return;
  item.run();
  close();
}

function onKey(event: KeyboardEvent) {
  if (event.key === "ArrowDown") {
    event.preventDefault();
    active.value = Math.min(items.value.length - 1, active.value + 1);
  } else if (event.key === "ArrowUp") {
    event.preventDefault();
    active.value = Math.max(0, active.value - 1);
  } else if (event.key === "Enter") {
    event.preventDefault();
    runActive();
  } else if (event.key === "Escape") {
    event.preventDefault();
    close();
  }
}
</script>

<template>
  <div v-if="app.commandPaletteOpen" class="cmd-mask" @click.self="close">
    <div class="cmd-panel" role="dialog" aria-modal="true" aria-label="全局快速跳转">
      <input
        ref="inputRef"
        v-model="query"
        class="cmd-input"
        type="search"
        placeholder="搜索模块、路径或工位编码"
        aria-label="搜索模块、路径或工位编码"
        @keydown="onKey"
      />
      <ul class="cmd-list" role="listbox">
        <li
          v-for="(item, index) in items"
          :key="item.id"
          :class="{ 'is-active': index === active }"
          role="option"
          @mouseenter="active = index"
          @click="item.run(); close()"
        >
          <span>{{ item.label }}</span>
          <small>{{ item.hint }}</small>
        </li>
      </ul>
    </div>
  </div>
</template>

<style scoped>
.cmd-mask {
  position: fixed;
  inset: 0;
  z-index: 60;
  display: grid;
  place-items: start center;
  padding-top: 12vh;
  background: rgba(11, 18, 28, 0.36);
}

.cmd-panel {
  width: min(560px, calc(100vw - 32px));
  border-radius: var(--sop-radius-lg);
  background: var(--sop-bg-panel);
  box-shadow: var(--sop-shadow-float);
  overflow: hidden;
}

.cmd-input {
  width: 100%;
  border: 0;
  border-bottom: 1px solid var(--sop-border);
  padding: 14px 16px;
  font: inherit;
}

.cmd-list {
  list-style: none;
  margin: 0;
  padding: 8px;
  max-height: 360px;
  overflow: auto;
}

.cmd-list li {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border-radius: var(--sop-radius-ctrl);
  cursor: pointer;
}

.cmd-list li.is-active {
  background: var(--sop-primary-soft);
}

.cmd-list small {
  color: var(--sop-text-muted);
  font-family: var(--sop-font-mono);
}
</style>
