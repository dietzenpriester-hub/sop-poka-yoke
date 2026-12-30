import { createRouter, createWebHistory } from "vue-router";
import { parseJwtPayload, isTokenExpired } from "@/utils/jwt";
import { STORAGE_TOKEN_KEY } from "@/utils/constants";
import { useAuthStore } from "@/stores/auth";
import { canAccessNavItem, findNavItem } from "@/config/navigation";

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes: [
    { path: "/login", name: "login", component: () => import("@/views/Login.vue"), meta: { public: true } },
    { path: "/", name: "dashboard", component: () => import("@/views/Dashboard.vue") },
    { path: "/live", name: "live", component: () => import("@/views/LiveDetection.vue") },
    { path: "/sop", name: "sop", component: () => import("@/views/SOPConfig.vue") },
    { path: "/workflow", name: "workflow", component: () => import("@/views/WorkflowWorkbench.vue") },
    { path: "/station-hud/:stationCode", name: "station-hud", component: () => import("@/views/StationHUD.vue") },
    { path: "/learning", name: "learning", component: () => import("@/views/SOPLearning.vue") },
    { path: "/alerts", name: "alerts", component: () => import("@/views/AlertList.vue") },
    { path: "/replay", name: "replay", component: () => import("@/views/Replay.vue") },
    { path: "/report", name: "report", component: () => import("@/views/Report.vue") },
    { path: "/stations", name: "stations", component: () => import("@/views/StationMonitor.vue") },
    { path: "/workorders", name: "workorders", component: () => import("@/views/WorkOrder.vue") },
    { path: "/material-check", name: "material-check", component: () => import("@/views/MaterialCheck.vue") },
    { path: "/completion-check", name: "completion-check", component: () => import("@/views/CompletionCheck.vue") },
    { path: "/override-log", name: "override-log", component: () => import("@/views/OverrideLog.vue"), meta: { requiresAdmin: true } },
    { path: "/deviations", name: "deviations", component: () => import("@/views/DeviationApproval.vue") },
    { path: "/users", name: "users", component: () => import("@/views/UserManage.vue"), meta: { requiresAdmin: true } },
    { path: "/lifecycle", name: "lifecycle", component: () => import("@/views/DataLifecycle.vue"), meta: { requiresAdmin: true } },
    { path: "/notification", name: "notification", component: () => import("@/views/NotificationConfig.vue"), meta: { requiresAdmin: true } },
    { path: "/audit", name: "audit", component: () => import("@/views/AuditLog.vue"), meta: { requiresAdmin: true } },
    { path: "/network-error", name: "network-error", component: () => import("@/views/NetworkError.vue"), meta: { public: true } },
    { path: "/dashboard", redirect: "/" },
    { path: "/workorder", redirect: "/workorders" },
    { path: "/alert", redirect: "/alerts" },
    { path: "/user-manage", redirect: "/users" },
    { path: "/sop-config", redirect: "/sop" },
    { path: "/:pathMatch(.*)*", name: "not-found", component: () => import("@/views/NotFound.vue"), meta: { public: true } },
  ],
});

router.beforeEach((to) => {
  const token = sessionStorage.getItem(STORAGE_TOKEN_KEY);
  if (to.name === "login" && token && !isTokenExpired(token)) {
    return { name: "dashboard" };
  }
  if (!to.meta?.public && (!token || isTokenExpired(token))) {
    sessionStorage.removeItem(STORAGE_TOKEN_KEY);
    useAuthStore().logout();
    return { name: "login", query: { redirect: to.fullPath } };
  }
  if (to.meta?.requiresAdmin && token) {
    const payload = parseJwtPayload(token);
    if (!payload || payload.role !== "admin") return { name: "dashboard" };
  }
  const nav = findNavItem(to.path);
  if (nav && token) {
    const payload = parseJwtPayload(token);
    const role = typeof payload?.role === "string" ? payload.role : null;
    if (!canAccessNavItem(nav, role)) return { name: "dashboard" };
  }
});

export default router;
