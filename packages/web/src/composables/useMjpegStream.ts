import { computed, ref } from "vue";
import { replayApi } from "@/api/replay";
import { parseErrorMsg } from "@/utils/httpError";
import { registerSessionCleanup } from "@/utils/session";

export function useMjpegStream() {
  const ticket = ref("");
  const error = ref(false);
  const active = ref(false);
  let renewTimer: number | undefined;
  let retryTimer: number | undefined;
  let seq = 0;

  const src = computed(() => (ticket.value ? `/mjpeg/stream?ticket=${encodeURIComponent(ticket.value)}` : ""));

  function clearTimers() {
    window.clearTimeout(renewTimer);
    window.clearTimeout(retryTimer);
    renewTimer = undefined;
    retryTimer = undefined;
  }

  async function refresh() {
    if (!active.value) return;
    const current = ++seq;
    try {
      const { data } = await replayApi.getStreamTicket();
      if (!active.value || current !== seq) return;
      ticket.value = data.ticket;
      const renewAfterMs = Math.max((data.expires_in - 60) * 1000, 30_000);
      window.clearTimeout(renewTimer);
      renewTimer = window.setTimeout(() => {
        if (active.value) void refresh();
      }, renewAfterMs);
    } catch (e: unknown) {
      if (!active.value || current !== seq) return;
      ticket.value = "";
      error.value = true;
      retryTimer = window.setTimeout(() => {
        if (active.value) void refresh();
      }, 3000);
      return parseErrorMsg(e, "获取实时画面票据失败");
    }
    return "";
  }

  async function start() {
    active.value = true;
    error.value = false;
    await refresh();
  }

  function stop() {
    active.value = false;
    seq += 1;
    clearTimers();
    ticket.value = "";
    error.value = false;
  }

  registerSessionCleanup(stop);

  return { src, error, active, start, stop, refresh };
}
