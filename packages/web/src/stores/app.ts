import { defineStore } from "pinia";
import { ref } from "vue";

export const useAppStore = defineStore("app", () => {
  const sidebarCollapsed = ref(false);
  const currentStationId = ref<string | null>(null);
  const lastSuccessAt = ref("");
  const dataScopeLabel = ref("全厂口径");
  const commandPaletteOpen = ref(false);
  const alertDrawerOpen = ref(false);

  function toggleSidebar() {
    sidebarCollapsed.value = !sidebarCollapsed.value;
  }

  function setPageMeta(scope: string, updatedAt?: string) {
    dataScopeLabel.value = scope;
    if (updatedAt) lastSuccessAt.value = updatedAt;
  }

  function markUpdated(at = new Date().toLocaleString("zh-CN", { hour12: false })) {
    lastSuccessAt.value = at;
  }

  return {
    sidebarCollapsed,
    currentStationId,
    lastSuccessAt,
    dataScopeLabel,
    commandPaletteOpen,
    alertDrawerOpen,
    toggleSidebar,
    setPageMeta,
    markUpdated,
  };
});
