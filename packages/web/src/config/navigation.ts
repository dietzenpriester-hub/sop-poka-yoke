import type { Component } from "vue";
import {
  Aim,
  Bell,
  Box,
  ChatDotRound,
  Checked,
  CircleCheck,
  DataAnalysis,
  DocumentChecked,
  Film,
  FolderOpened,
  House,
  Notebook,
  OfficeBuilding,
  Operation,
  Stamp,
  Tickets,
  User,
  VideoCamera,
} from "@element-plus/icons-vue";
import { normalizeRole, type AppRole } from "@/utils/roles";

export interface NavItem {
  path: string;
  name: string;
  label: string;
  icon: Component;
  group: string;
  roles?: AppRole[];
  adminOnly?: boolean;
}

export interface NavGroup {
  id: string;
  label: string;
  items: NavItem[];
}

export const HOME_ITEM: NavItem = {
  path: "/",
  name: "dashboard",
  label: "工作首页",
  icon: House,
  group: "home",
};

export const NAV_GROUPS: NavGroup[] = [
  {
    id: "monitor",
    label: "生产监控",
    items: [
      { path: "/live", name: "live", label: "作业检测", icon: Aim, group: "monitor" },
      { path: "/stations", name: "stations", label: "工位管理", icon: OfficeBuilding, group: "monitor" },
    ],
  },
  {
    id: "process",
    label: "工艺工程",
    items: [
      { path: "/sop", name: "sop", label: "SOP 配置", icon: DocumentChecked, group: "process" },
      { path: "/workflow", name: "workflow", label: "工艺工作台", icon: Operation, group: "process" },
      { path: "/learning", name: "learning", label: "工位验证与学习", icon: VideoCamera, group: "process" },
    ],
  },
  {
    id: "execute",
    label: "生产执行",
    items: [
      { path: "/workorders", name: "workorders", label: "工单管理", icon: Tickets, group: "execute" },
      { path: "/material-check", name: "material-check", label: "物料校验", icon: Box, group: "execute" },
      { path: "/completion-check", name: "completion-check", label: "完工检验", icon: CircleCheck, group: "execute" },
    ],
  },
  {
    id: "quality",
    label: "质量追溯",
    items: [
      { path: "/alerts", name: "alerts", label: "报警管理", icon: Bell, group: "quality" },
      { path: "/replay", name: "replay", label: "视频回放", icon: Film, group: "quality" },
      { path: "/report", name: "report", label: "统计报表", icon: DataAnalysis, group: "quality" },
      { path: "/deviations", name: "deviations", label: "特批放行", icon: Checked, group: "quality" },
      { path: "/override-log", name: "override-log", label: "放行审计", icon: Stamp, group: "quality", adminOnly: true },
    ],
  },
  {
    id: "system",
    label: "系统管理",
    items: [
      { path: "/users", name: "users", label: "用户管理", icon: User, group: "system", adminOnly: true },
      { path: "/lifecycle", name: "lifecycle", label: "数据管理", icon: FolderOpened, group: "system", adminOnly: true },
      { path: "/notification", name: "notification", label: "通知配置", icon: ChatDotRound, group: "system", adminOnly: true },
      { path: "/audit", name: "audit", label: "审计日志", icon: Notebook, group: "system", adminOnly: true },
    ],
  },
];

export function allNavItems(): NavItem[] {
  return [HOME_ITEM, ...NAV_GROUPS.flatMap((group) => group.items)];
}

export function canAccessNavItem(item: NavItem, role: string | null | undefined): boolean {
  const normalized = normalizeRole(role);
  if (item.adminOnly && normalized !== "admin") return false;
  if (item.roles && !item.roles.includes(normalized) && normalized !== "admin") return false;
  return true;
}

export function visibleNavGroups(role: string | null | undefined): NavGroup[] {
  return NAV_GROUPS.map((group) => ({
    ...group,
    items: group.items.filter((item) => canAccessNavItem(item, role)),
  })).filter((group) => group.items.length > 0);
}

export function findNavItem(path: string): NavItem | undefined {
  return allNavItems().find((item) => item.path === path);
}

export function breadcrumbFor(path: string): { group: string; title: string } {
  if (path === "/") return { group: "工作台", title: "工作首页" };
  const item = findNavItem(path);
  if (!item) return { group: "系统", title: "页面" };
  const group = NAV_GROUPS.find((entry) => entry.id === item.group);
  return { group: group?.label || "工作台", title: item.label };
}
