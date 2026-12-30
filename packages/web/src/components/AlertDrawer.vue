<script setup lang="ts">
import { ref, watch } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { alertApi, type AlertItem } from "@/api/alert";
import { useAppStore } from "@/stores/app";
import { parseErrorMsg } from "@/utils/httpError";
import { formatDateTime } from "@/utils/date";
import StatusPill from "@/components/system/StatusPill.vue";

const router = useRouter();
const app = useAppStore();
const items = ref<AlertItem[]>([]);
const loading = ref(false);
const error = ref("");

async function load() {
  loading.value = true;
  error.value = "";
  try {
    const { data } = await alertApi.list({ acknowledged: "0", skip: 0, limit: 20 });
    items.value = data.items;
  } catch (e: unknown) {
    error.value = parseErrorMsg(e, "未确认报警加载失败");
    items.value = [];
  } finally {
    loading.value = false;
  }
}

async function acknowledge(id: number) {
  try {
    await alertApi.acknowledge(id);
    ElMessage.success("已确认该报警，质量联锁不会因此解除");
    await load();
  } catch (e: unknown) {
    ElMessage.error(parseErrorMsg(e, "确认失败"));
  }
}

watch(
  () => app.alertDrawerOpen,
  (open) => {
    if (open) void load();
  },
);
</script>

<template>
  <div v-if="app.alertDrawerOpen" class="alert-drawer" role="dialog" aria-label="告警速览">
    <button type="button" class="alert-drawer__mask" aria-label="关闭告警速览" @click="app.alertDrawerOpen = false" />
    <aside class="alert-drawer__panel">
      <header>
        <div>
          <strong>告警速览</strong>
          <p>角标口径：全部未确认（含搁置）</p>
        </div>
        <button type="button" @click="app.alertDrawerOpen = false">关闭</button>
      </header>
      <p v-if="loading">正在加载最近未确认报警…</p>
      <p v-else-if="error">{{ error }} <button type="button" @click="load">重试</button></p>
      <p v-else-if="items.length === 0">当前没有未确认报警。</p>
      <ul v-else>
        <li v-for="item in items" :key="item.id">
          <div>
            <StatusPill kind="review" :label="item.severity" />
            <span class="sop-mono">#{{ item.id }}</span>
          </div>
          <p>{{ item.message || "无消息" }}</p>
          <small>{{ formatDateTime(item.created_at) }}</small>
          <button type="button" @click="acknowledge(item.id)">确认</button>
        </li>
      </ul>
      <footer>
        <button type="button" class="is-primary" @click="app.alertDrawerOpen = false; router.push('/alerts')">
          打开报警管理
        </button>
      </footer>
    </aside>
  </div>
</template>

<style scoped>
.alert-drawer {
  position: fixed;
  inset: 0;
  z-index: 45;
}

.alert-drawer__mask {
  position: absolute;
  inset: 0;
  border: 0;
  background: rgba(21, 35, 52, 0.28);
}

.alert-drawer__panel {
  position: absolute;
  top: 0;
  right: 0;
  width: min(400px, 100%);
  height: 100%;
  background: var(--sop-bg-panel);
  box-shadow: var(--sop-shadow-float);
  display: flex;
  flex-direction: column;
  padding: 16px;
  gap: 12px;
}

.alert-drawer__panel header,
.alert-drawer__panel footer {
  display: flex;
  justify-content: space-between;
  gap: 8px;
}

.alert-drawer__panel header p,
.alert-drawer__panel small {
  margin: 4px 0 0;
  color: var(--sop-text-secondary);
  font-size: 12px;
}

.alert-drawer__panel ul {
  list-style: none;
  margin: 0;
  padding: 0;
  overflow: auto;
  display: grid;
  gap: 10px;
}

.alert-drawer__panel li {
  border: 1px solid var(--sop-border);
  border-radius: var(--sop-radius-panel);
  padding: 10px;
}

.alert-drawer__panel button {
  min-height: 32px;
  border: 1px solid var(--sop-border);
  border-radius: var(--sop-radius-ctrl);
  background: var(--sop-bg-panel);
  cursor: pointer;
}

.alert-drawer__panel button.is-primary {
  background: var(--sop-primary);
  border-color: var(--sop-primary);
  color: #fff;
}
</style>
