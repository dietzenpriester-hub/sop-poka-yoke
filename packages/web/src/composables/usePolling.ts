import { onMounted, onUnmounted, ref, watch, type Ref } from "vue";
import { getAuthSessionSeq, isCurrentSession, registerSessionCleanup } from "@/utils/session";

export interface PollingState {
  initialLoading: Ref<boolean>;
  refreshing: Ref<boolean>;
  lastSuccessAt: Ref<string>;
  error: Ref<string>;
  refresh: () => Promise<void>;
  stop: () => void;
  start: () => void;
}

export function usePolling(
  loader: () => Promise<void>,
  intervalMs: number,
  options?: { immediate?: boolean; enabled?: Ref<boolean> },
): PollingState {
  const initialLoading = ref(true);
  const refreshing = ref(false);
  const lastSuccessAt = ref("");
  const error = ref("");
  let timer: ReturnType<typeof setInterval> | null = null;
  let inFlight = false;
  let started = false;

  const stop = () => {
    if (timer) {
      clearInterval(timer);
      timer = null;
    }
  };

  const isEnabled = () => options?.enabled?.value !== false;

  const start = () => {
    if (!isEnabled() || timer || document.hidden) return;
    timer = setInterval(() => {
      void refresh();
    }, intervalMs);
  };

  const refresh = async () => {
    if (inFlight || !isEnabled()) return;
    const seq = getAuthSessionSeq();
    inFlight = true;
    if (started) refreshing.value = true;
    try {
      await loader();
      if (!isCurrentSession(seq)) return;
      lastSuccessAt.value = new Date().toLocaleString("zh-CN", { hour12: false });
      error.value = "";
    } catch (e: unknown) {
      if (!isCurrentSession(seq)) return;
      error.value = e instanceof Error ? e.message : "刷新失败";
    } finally {
      if (isCurrentSession(seq)) {
        initialLoading.value = false;
        refreshing.value = false;
      }
      inFlight = false;
      started = true;
    }
  };

  const onVisibility = () => {
    if (document.hidden || !isEnabled()) {
      stop();
      return;
    }
    void refresh();
    start();
  };

  const unregister = registerSessionCleanup(() => {
    stop();
  });

  if (options?.enabled) {
    watch(
      options.enabled,
      (enabled) => {
        if (!enabled) {
          stop();
          return;
        }
        void refresh();
        start();
      },
    );
  }

  onMounted(() => {
    document.addEventListener("visibilitychange", onVisibility);
    if (!isEnabled()) {
      initialLoading.value = false;
      return;
    }
    if (options?.immediate !== false) void refresh();
    start();
  });

  onUnmounted(() => {
    document.removeEventListener("visibilitychange", onVisibility);
    stop();
    unregister();
  });

  return { initialLoading, refreshing, lastSuccessAt, error, refresh, stop, start };
}
