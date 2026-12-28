import api from "./index";

export interface DashboardOverview {
  active_orders: number;
  today_ok: number;
  today_ng: number;
  ok_rate: number;
  unacknowledged_alerts: number;
  today_alerts: number;
}

export interface StationStatusItem {
  id: number;
  name: string;
  line_id: string;
  active_orders: number;
  status: "busy" | "idle";
}

export interface RecentAlert {
  id: number;
  alert_type: string;
  severity: string;
  message: string;
  station_code: string;
  acknowledged: string;
  created_at: string;
}

export interface HourlyTrend {
  hours: string[];
  ok: number[];
  ng: number[];
}

export interface FleetStation {
  station_id: number;
  station_code: string;
  name: string;
  health: "online" | "stale" | "offline" | string;
  interlock_reasons: string[];
  quality_interlock: string;
  frame_age_seconds: number | null;
  sync_queue_depth: number | null;
  open_alerts: Record<string, number>;
  shelved_alerts: number;
  quarantine_count: number;
  awaiting_review: number;
}

export interface FleetHealth {
  stations: FleetStation[];
  quarantine_total: number;
  release_blocked: number;
}

export const dashboardApi = {
  overview: () => api.get<DashboardOverview>("/dashboard/overview"),
  stationStatus: () => api.get<StationStatusItem[]>("/dashboard/station-status"),
  recentAlerts: () => api.get<RecentAlert[]>("/dashboard/recent-alerts"),
  hourlyTrend: () => api.get<HourlyTrend>("/dashboard/hourly-trend"),
  fleetHealth: () => api.get<FleetHealth>("/dashboard/fleet-health"),
};
