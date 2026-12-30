import { computed, ref } from "vue";
import { workorderApi, type WorkOrderItem } from "@/api/workorder";
import type { StationItem } from "@/api/station";

export type OccupancyKind = "unknown" | "idle" | "running" | "awaiting_review" | "conflict" | "partial";

export function useWorkOrderSession() {
  const running = ref<WorkOrderItem[]>([]);
  const awaiting = ref<WorkOrderItem[]>([]);
  const occupancy = ref<OccupancyKind>("unknown");
  const checking = ref(false);
  const error = ref("");
  let seq = 0;

  const activeOrder = computed(() => {
    if (occupancy.value === "running" && running.value.length === 1) return running.value[0];
    if (occupancy.value === "awaiting_review" && awaiting.value.length === 1) return awaiting.value[0];
    return null;
  });

  async function checkOccupancy(station: StationItem | null) {
    const ticket = ++seq;
    running.value = [];
    awaiting.value = [];
    occupancy.value = "unknown";
    error.value = "";
    if (!station) return;
    checking.value = true;
    const [runRes, reviewRes] = await Promise.allSettled([
      workorderApi.list({ station_id: station.id, status: "running", limit: 100 }),
      workorderApi.list({ station_id: station.id, status: "awaiting_review", limit: 100 }),
    ]);
    if (ticket !== seq) return;
    checking.value = false;
    if (runRes.status !== "fulfilled" || reviewRes.status !== "fulfilled") {
      occupancy.value = "partial";
      error.value = "工单占用查询未全部成功，不能推断本站空闲。";
      if (runRes.status === "fulfilled") running.value = runRes.value.data.items;
      if (reviewRes.status === "fulfilled") awaiting.value = reviewRes.value.data.items;
      return;
    }
    running.value = runRes.value.data.items;
    awaiting.value = reviewRes.value.data.items;
    const total = running.value.length + awaiting.value.length;
    if (total === 0) occupancy.value = "idle";
    else if (running.value.length > 1 || awaiting.value.length > 1 || (running.value.length && awaiting.value.length)) {
      occupancy.value = "conflict";
    } else if (running.value.length === 1) occupancy.value = "running";
    else occupancy.value = "awaiting_review";
  }

  function reset() {
    seq += 1;
    running.value = [];
    awaiting.value = [];
    occupancy.value = "unknown";
    error.value = "";
  }

  return { running, awaiting, occupancy, checking, error, activeOrder, checkOccupancy, reset };
}
