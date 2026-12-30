const SESSION_KEYS_TO_CLEAR = [
  "workflow-shadow-report",
  "workflow-draft-id",
  "sop-return-context",
  "sop-live-station-pref",
];

let authSessionSeq = 1;
const cleanups = new Set<() => void>();
const sockets = new Set<WebSocket>();

export function getAuthSessionSeq(): number {
  return authSessionSeq;
}

export function isCurrentSession(seq: number): boolean {
  return seq === authSessionSeq;
}

export function registerSessionCleanup(fn: () => void): () => void {
  cleanups.add(fn);
  return () => {
    cleanups.delete(fn);
  };
}

export function trackWebSocket(ws: WebSocket): void {
  sockets.add(ws);
  ws.addEventListener("close", () => sockets.delete(ws));
}

export function bumpAuthSession(): number {
  authSessionSeq += 1;
  for (const ws of sockets) {
    try {
      ws.close();
    } catch {
      /* 关闭失败不影响会话切换 */
    }
  }
  sockets.clear();
  for (const fn of cleanups) {
    try {
      fn();
    } catch {
      /* 单个清理失败不阻断其余清理 */
    }
  }
  for (const key of SESSION_KEYS_TO_CLEAR) {
    sessionStorage.removeItem(key);
  }
  return authSessionSeq;
}

export function stationPreferenceKey(): string {
  const base = import.meta.env.BASE_URL || "/";
  return `sop-live-station-pref:${base}`;
}
