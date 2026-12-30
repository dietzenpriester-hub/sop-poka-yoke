<script setup lang="ts">
import { RouterView, useRouter, useRoute } from "vue-router";
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { Bell, Expand, Fold, SwitchButton } from "@element-plus/icons-vue";
import { alertApi } from "@/api/alert";
import { useAuthStore } from "@/stores/auth";
import { useAppStore } from "@/stores/app";
import { STORAGE_TOKEN_KEY } from "@/utils/constants";
import { breadcrumbFor, HOME_ITEM, visibleNavGroups } from "@/config/navigation";
import CommandPalette from "@/components/CommandPalette.vue";
import AlertDrawer from "@/components/AlertDrawer.vue";
import { usePolling } from "@/composables/usePolling";

const router = useRouter();
const route = useRoute();
const auth = useAuthStore();
const app = useAppStore();
const unacknowledgedCount = ref(0);
const isNarrow = ref(false);
const mobileNavOpen = ref(false);

const isBareLayout = computed(() =>
  route.path === "/login" || route.name === "station-hud" || route.name === "network-error" || route.name === "not-found",
);
const badgePollEnabled = computed(() => !isBareLayout.value && Boolean(auth.token));
const sidebarCollapsed = computed(() => !isNarrow.value && app.sidebarCollapsed);
const sidebarWidth = computed(() => {
  if (isNarrow.value) return "0px";
  return sidebarCollapsed.value ? "64px" : "228px";
});

const groups = computed(() => visibleNavGroups(auth.role));
const crumb = computed(() => breadcrumbFor(route.path));

async function refreshBadge() {
  if (!sessionStorage.getItem(STORAGE_TOKEN_KEY)) {
    unacknowledgedCount.value = 0;
    return;
  }
  try {
    const { data } = await alertApi.unacknowledgedCount();
    unacknowledgedCount.value = data.count;
  } catch {
    /* 未登录或会话切换时忽略角标失败 */
  }
}

const badgePoll = usePolling(refreshBadge, 10000, { enabled: badgePollEnabled });

function syncNarrow() {
  isNarrow.value = window.matchMedia("(max-width: 767px)").matches;
  if (!isNarrow.value) mobileNavOpen.value = false;
}

function closeMobileNav() {
  mobileNavOpen.value = false;
}

function toggleNav() {
  if (isNarrow.value) {
    mobileNavOpen.value = !mobileNavOpen.value;
    return;
  }
  app.toggleSidebar();
}

function handleLogout() {
  auth.logout();
  void router.replace("/login");
}

function onGlobalKey(event: KeyboardEvent) {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    app.commandPaletteOpen = true;
  }
}

watch(
  () => auth.sessionSeq,
  () => {
    unacknowledgedCount.value = 0;
    app.alertDrawerOpen = false;
    app.commandPaletteOpen = false;
  },
);

watch(
  () => route.path,
  () => {
    closeMobileNav();
  },
);

onMounted(() => {
  window.addEventListener("keydown", onGlobalKey);
  syncNarrow();
  window.addEventListener("resize", syncNarrow);
});

onUnmounted(() => {
  window.removeEventListener("keydown", onGlobalKey);
  window.removeEventListener("resize", syncNarrow);
  badgePoll.stop();
});
</script>

<template>
  <template v-if="isBareLayout">
    <RouterView />
  </template>

  <el-container v-else class="app-layout" :class="{ 'is-narrow': isNarrow, 'is-drawer-open': mobileNavOpen }">
    <div v-if="isNarrow && mobileNavOpen" class="nav-mask" @click="closeMobileNav" />
    <el-aside :width="sidebarWidth" class="app-sidebar" :class="{ 'is-drawer': isNarrow, 'is-open': mobileNavOpen }">
      <div class="sidebar-brand">
        <span class="sidebar-tc-logo">
          <span class="tc-thunder">T</span><span class="tc-comm">c</span>
        </span>
        <span v-if="!sidebarCollapsed" class="sidebar-brand-text">SOP 防呆</span>
      </div>

      <el-scrollbar class="sidebar-scroll">
        <nav class="sidebar-nav" aria-label="主导航">
          <el-tooltip :disabled="!sidebarCollapsed" :content="HOME_ITEM.label" placement="right">
            <router-link
              :to="HOME_ITEM.path"
              class="nav-item"
              :class="{ 'is-active': route.path === '/' }"
              @click="closeMobileNav"
            >
              <el-icon><component :is="HOME_ITEM.icon" /></el-icon>
              <span v-if="!sidebarCollapsed">{{ HOME_ITEM.label }}</span>
            </router-link>
          </el-tooltip>

          <section v-for="group in groups" :key="group.id" class="nav-group">
            <p v-if="!sidebarCollapsed" class="nav-group__label">{{ group.label }}</p>
            <el-tooltip
              v-for="item in group.items"
              :key="item.path"
              :disabled="!sidebarCollapsed"
              :content="item.label"
              placement="right"
            >
              <router-link
                :to="item.path"
                class="nav-item"
                :class="{ 'is-active': route.path === item.path }"
                @click="closeMobileNav"
              >
                <el-icon><component :is="item.icon" /></el-icon>
                <span v-if="!sidebarCollapsed">{{ item.label }}</span>
              </router-link>
            </el-tooltip>
          </section>
        </nav>
      </el-scrollbar>
    </el-aside>

    <el-container class="app-main-container">
      <el-header class="app-header">
        <div class="header-left">
          <button
            type="button"
            class="icon-btn"
            :aria-label="isNarrow ? (mobileNavOpen ? '收起导航' : '打开导航') : (app.sidebarCollapsed ? '展开导航' : '折叠导航')"
            @click="toggleNav()"
          >
            <el-icon :size="18"><component :is="(isNarrow ? !mobileNavOpen : app.sidebarCollapsed) ? Expand : Fold" /></el-icon>
          </button>
          <span class="header-crumb">{{ crumb.group }} / {{ crumb.title }}</span>
        </div>

        <button type="button" class="cmd-trigger" aria-label="打开全局快速跳转" @click="app.commandPaletteOpen = true">
          快速跳转
          <kbd>⌘K</kbd>
        </button>

        <div class="header-right">
          <span class="header-scope">{{ app.dataScopeLabel }}</span>
          <span v-if="app.lastSuccessAt" class="header-updated">更新 {{ app.lastSuccessAt }}</span>
          <el-badge :value="unacknowledgedCount" :hidden="unacknowledgedCount === 0" type="danger">
            <button
              type="button"
              class="icon-btn"
              aria-label="打开告警速览，全部未确认（含搁置）"
              @click="app.alertDrawerOpen = true"
            >
              <el-icon :size="18"><Bell /></el-icon>
            </button>
          </el-badge>
          <span class="role-capsule">{{ auth.roleName }}</span>
          <button type="button" class="logout-btn" @click="handleLogout">
            <el-icon :size="16"><SwitchButton /></el-icon>
            退出
          </button>
        </div>
      </el-header>

      <el-main class="app-content">
        <RouterView />
      </el-main>
    </el-container>
  </el-container>

  <CommandPalette />
  <AlertDrawer />
</template>

<style>
.app-layout {
  height: 100vh;
}

.app-sidebar {
  background: var(--sop-rail-bg);
  overflow: hidden;
  transition: width var(--sop-panel-ease);
  border-right: 1px solid var(--sop-rail-border);
}

.sidebar-brand {
  height: var(--sop-header-h);
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 0 16px;
  border-bottom: 1px solid var(--sop-rail-border);
}

.sidebar-tc-logo {
  flex-shrink: 0;
  font-size: 22px;
  line-height: 1;
}

.tc-thunder,
.tc-comm {
  color: var(--sop-brand-crimson);
}

.tc-thunder {
  font-weight: 700;
  font-style: italic;
}

.sidebar-brand-text {
  font-size: 16px;
  font-weight: 700;
  color: #ffffff;
  letter-spacing: 2px;
  white-space: nowrap;
}

.sidebar-scroll {
  height: calc(100vh - var(--sop-header-h));
}

.sidebar-nav {
  padding: 10px 8px 16px;
}

.nav-group {
  margin-top: 12px;
}

.nav-group__label {
  margin: 0 8px 6px;
  font-size: 11px;
  letter-spacing: 0.08em;
  color: rgba(255, 255, 255, 0.42);
}

.nav-item {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 40px;
  padding: 0 10px;
  margin-bottom: 2px;
  border-radius: var(--sop-radius-ctrl);
  color: rgba(255, 255, 255, 0.72);
  text-decoration: none;
  transition: background-color var(--sop-fast), color var(--sop-fast);
}

.nav-item:hover {
  background: rgba(255, 255, 255, 0.06);
  color: #fff;
}

.nav-item.is-active {
  background: rgba(32, 84, 196, 0.28);
  color: #fff;
  box-shadow: inset 3px 0 0 #79dfff;
}

.app-header {
  height: var(--sop-header-h) !important;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 0 16px !important;
  background: var(--sop-bg-panel);
  border-bottom: 1px solid var(--sop-border);
}

.header-left,
.header-right {
  display: flex;
  align-items: center;
  gap: 10px;
}

.header-crumb {
  font-size: 14px;
  font-weight: 600;
  color: var(--sop-text-primary);
}

.cmd-trigger {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 220px;
  min-height: 34px;
  padding: 0 12px;
  border: 1px solid var(--sop-border);
  border-radius: var(--sop-radius-ctrl);
  background: var(--sop-bg-subtle);
  color: var(--sop-text-secondary);
  cursor: pointer;
}

.cmd-trigger kbd {
  margin-left: auto;
  font-family: var(--sop-font-mono);
  font-size: 11px;
}

.icon-btn,
.logout-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-height: 32px;
  padding: 0 8px;
  border: 0;
  border-radius: var(--sop-radius-ctrl);
  background: transparent;
  color: var(--sop-text-secondary);
  cursor: pointer;
}

.icon-btn:hover,
.logout-btn:hover {
  background: var(--sop-bg-hover);
}

.header-scope,
.header-updated {
  font-size: 12px;
  color: var(--sop-text-secondary);
}

.role-capsule {
  padding: 4px 8px;
  border: 1px solid var(--sop-primary-border);
  border-radius: 999px;
  background: var(--sop-primary-soft);
  color: var(--sop-primary);
  font-size: 12px;
  font-weight: 600;
}

.app-content {
  background: var(--sop-bg-page);
  padding: 20px 24px !important;
  overflow-y: auto;
}

@media (max-width: 1100px) {
  .cmd-trigger,
  .header-scope,
  .header-updated {
    display: none;
  }
}

.nav-mask {
  position: fixed;
  inset: 0;
  z-index: 30;
  background: rgba(11, 18, 28, 0.46);
}

.app-sidebar.is-drawer {
  position: fixed;
  inset: 0 auto 0 0;
  z-index: 40;
  width: 228px !important;
  transform: translateX(-100%);
  transition: transform var(--sop-panel-ease);
}

.app-sidebar.is-drawer.is-open {
  transform: translateX(0);
}

@media (max-width: 767px) {
  .app-content {
    padding: 16px !important;
  }
}
</style>
