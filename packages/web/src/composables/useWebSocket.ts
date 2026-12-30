import { onUnmounted, ref, watch, isRef, type Ref } from "vue";
import { STORAGE_TOKEN_KEY } from "@/utils/constants";
import { getAuthSessionSeq, isCurrentSession, registerSessionCleanup, trackWebSocket } from "@/utils/session";

export type WsMessageHandler = (data: unknown) => void;

export function useStationWebSocket(
  stationId: string | Ref<string>,
  onMessage: WsMessageHandler,
  apiBaseWs: string = import.meta.env.VITE_WS_BASE || `${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}`
): { send: (obj: unknown) => void; ready: Ref<boolean> } {
  const ready = ref(false);
  let ws: WebSocket | null = null;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let retryCount = 0;
  let intentionalClose = false;
  const MAX_RETRIES = 10;

  const stationIdRef = isRef(stationId) ? stationId : ref(stationId);

  const clearTimer = () => {
    if (timer) {
      clearTimeout(timer);
      timer = null;
    }
  };

  const closeSocket = () => {
    clearTimer();
    if (ws) {
      const s = ws;
      ws = null;
      s.onclose = null;
      s.close();
    }
    ready.value = false;
  };

  const connect = () => {
    if (intentionalClose) return;
    const id = String(stationIdRef.value ?? "").trim();
    if (!id) {
      ready.value = false;
      return;
    }
    const token = sessionStorage.getItem(STORAGE_TOKEN_KEY);
    if (!token) {
      return;
    }
    ws = new WebSocket(`${apiBaseWs}/api/ws/live/${encodeURIComponent(id)}`);
    trackWebSocket(ws);
    const seq = getAuthSessionSeq();
    ws.onopen = () => {
      retryCount = 0;
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ token }));
        ready.value = true;
      }
    };
    ws.onmessage = (event) => {
      if (!isCurrentSession(seq)) return;
      try {
        const data = JSON.parse(event.data as string);
        onMessage(data);
      } catch {
        onMessage({ type: "raw", data: event.data });
      }
    };
    ws.onerror = () => {
      ready.value = false;
    };
    ws.onclose = () => {
      ready.value = false;
      if (!intentionalClose && retryCount < MAX_RETRIES) {
        const delay = Math.min(1000 * Math.pow(2, retryCount), 30000);
        retryCount++;
        timer = setTimeout(connect, delay);
      }
    };
  };

  watch(
    stationIdRef,
    () => {
      intentionalClose = true;
      closeSocket();
      intentionalClose = false;
      retryCount = 0;
      connect();
    },
    { immediate: true }
  );

  const unregister = registerSessionCleanup(() => {
    intentionalClose = true;
    closeSocket();
  });

  onUnmounted(() => {
    unregister();
    intentionalClose = true;
    closeSocket();
  });

  const send = (obj: unknown) => {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(obj));
    }
  };

  return { send, ready };
}

export function useFleetWebSocket(
  onMessage: (stationId: string, data: unknown) => void,
  onClose?: (stationId: string) => void,
) {
  const sockets = new Map<string, WebSocket>();
  let stopped = false;

  const connectOne = (stationId: string) => {
    const token = sessionStorage.getItem(STORAGE_TOKEN_KEY);
    if (!token || stopped || sockets.has(stationId)) return;
    const base = import.meta.env.VITE_WS_BASE || `${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}`;
    const ws = new WebSocket(`${base}/api/ws/live/${encodeURIComponent(stationId)}`);
    trackWebSocket(ws);
    sockets.set(stationId, ws);
    const seq = getAuthSessionSeq();
    ws.onopen = () => {
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ token }));
    };
    ws.onmessage = (event) => {
      if (!isCurrentSession(seq)) return;
      try {
        onMessage(stationId, JSON.parse(event.data as string));
      } catch {
        onMessage(stationId, { type: "raw" });
      }
    };
    ws.onclose = () => {
      if (sockets.get(stationId) === ws) sockets.delete(stationId);
      onClose?.(stationId);
      if (!stopped && isCurrentSession(seq)) {
        window.setTimeout(() => {
          if (!stopped && isCurrentSession(seq)) connectOne(stationId);
        }, 1500);
      }
    };
  };

  const sync = (stationIds: string[]) => {
    const wanted = new Set(stationIds.filter(Boolean).slice(0, 8));
    for (const [id, ws] of sockets) {
      if (!wanted.has(id)) {
        ws.close();
        sockets.delete(id);
      }
    }
    for (const id of wanted) connectOne(id);
  };

  const unregister = registerSessionCleanup(() => {
    stopped = true;
    for (const ws of sockets.values()) ws.close();
    sockets.clear();
  });

  onUnmounted(() => {
    unregister();
    stopped = true;
    for (const ws of sockets.values()) ws.close();
    sockets.clear();
  });

  return { sync };
}
