import { computed, ref } from "vue";
import { stationApi, type StationItem } from "@/api/station";
import { stationPreferenceKey } from "@/utils/session";

export interface StationPreference {
  id: number;
  code: string;
}

export function stationCodeOf(station: StationItem): string {
  return station.edge_device_id || String(station.id);
}

export function useStationContext() {
  const stations = ref<StationItem[]>([]);
  const selected = ref<StationItem | null>(null);
  const pending = ref<StationItem | null>(null);
  const verifyError = ref("");
  const loading = ref(false);

  const selectedCode = computed(() => (selected.value ? stationCodeOf(selected.value) : ""));

  function readPreference(): StationPreference | null {
    try {
      const raw = localStorage.getItem(stationPreferenceKey());
      if (!raw) return null;
      const parsed = JSON.parse(raw) as StationPreference;
      if (typeof parsed.id !== "number" || typeof parsed.code !== "string") return null;
      return parsed;
    } catch {
      return null;
    }
  }

  function writePreference(station: StationItem) {
    const payload: StationPreference = { id: station.id, code: stationCodeOf(station) };
    localStorage.setItem(stationPreferenceKey(), JSON.stringify(payload));
  }

  async function loadStations() {
    loading.value = true;
    verifyError.value = "";
    try {
      const { data } = await stationApi.list();
      stations.value = data;
    } finally {
      loading.value = false;
    }
  }

  async function restorePreferred(): Promise<boolean> {
    const pref = readPreference();
    if (!pref) return false;
    const found = stations.value.find((item) => item.id === pref.id);
    if (!found) {
      try {
        const { data } = await stationApi.get(pref.id);
        if (stationCodeOf(data) !== pref.code) {
          verifyError.value = "本机记录的工位编码与服务器不一致，已停止自动恢复，请重新确认本站。";
          return false;
        }
        selected.value = data;
        return true;
      } catch {
        verifyError.value = "无法核对本机默认工位的可见性，已停止自动恢复。";
        return false;
      }
    }
    if (stationCodeOf(found) !== pref.code) {
      verifyError.value = "本机记录的工位编码与列表不一致，已停止自动恢复。";
      return false;
    }
    selected.value = found;
    return true;
  }

  function confirmStation(station: StationItem) {
    selected.value = station;
    pending.value = null;
    writePreference(station);
    verifyError.value = "";
  }

  function clearStationView() {
    selected.value = null;
  }

  return {
    stations,
    selected,
    pending,
    verifyError,
    loading,
    selectedCode,
    loadStations,
    restorePreferred,
    confirmStation,
    clearStationView,
    stationCodeOf,
  };
}
