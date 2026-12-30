export interface WorkOrderReturnContext {
  source: "dashboard" | "workorders";
  workorderId: number;
  status: string;
  skip: number;
  limit: number;
  scrollTop: number;
}

const KEY = "sop-return-context";

export function saveReturnContext(ctx: WorkOrderReturnContext): void {
  sessionStorage.setItem(KEY, JSON.stringify(ctx));
}

export function readReturnContext(): WorkOrderReturnContext | null {
  const raw = sessionStorage.getItem(KEY);
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as WorkOrderReturnContext;
    if (typeof parsed.workorderId !== "number") return null;
    return parsed;
  } catch {
    return null;
  }
}

export function clearReturnContext(): void {
  sessionStorage.removeItem(KEY);
}
