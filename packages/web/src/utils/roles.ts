export const KNOWN_ROLES = ["admin", "supervisor", "quality", "process", "operator"] as const;

export type KnownRole = (typeof KNOWN_ROLES)[number];
export type AppRole = KnownRole | "unknown";

export const ROLE_LABELS: Record<AppRole, string> = {
  admin: "管理员",
  supervisor: "主管",
  quality: "质量工程师",
  process: "工艺工程师",
  operator: "操作员",
  unknown: "只读访客",
};

export function normalizeRole(role: string | null | undefined): AppRole {
  if (role && (KNOWN_ROLES as readonly string[]).includes(role)) {
    return role as KnownRole;
  }
  return "unknown";
}

export function roleLabel(role: string | null | undefined): string {
  return ROLE_LABELS[normalizeRole(role)];
}

export function isAdminRole(role: string | null | undefined): boolean {
  return normalizeRole(role) === "admin";
}

/** 未知角色一律按最低只读权限，不赋予写操作。 */
export function canWriteOperations(role: string | null | undefined): boolean {
  const value = normalizeRole(role);
  return value === "admin" || value === "supervisor" || value === "operator";
}

export function canReviewQuality(role: string | null | undefined): boolean {
  const value = normalizeRole(role);
  return value === "admin" || value === "supervisor" || value === "quality";
}

export function canEditProcess(role: string | null | undefined): boolean {
  const value = normalizeRole(role);
  return value === "admin" || value === "process" || value === "quality";
}
