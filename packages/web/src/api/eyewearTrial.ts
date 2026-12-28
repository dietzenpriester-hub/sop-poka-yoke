import api, { apiUpload } from "./index";

export type Zone = "anchor" | "left" | "right";
export type Regions = Partial<Record<Zone, number[]>>;
export interface TrialIndex {
  sources: { task_id: string; id: number; product_model: string; process_name: string }[];
  stations: string[];
  trials: { id: number; station: string; revision: string; source_id: string; count: number; created_at: string; reviewed?: boolean; engine?: string }[];
}
export interface TrialSettings {
  source_id: string;
  reference_id: string;
  revision: string;
  station: string;
  order: "either" | "left_first" | "right_first";
  min_correlation: number;
  max_mean_difference: number;
  independent: boolean;
  regions: Regions;
}
interface SideState {
  installed_at: number | null;
  final: string;
  transitions: { state: string; sec: number }[];
}
export interface StepObservation {
  status: "OK" | "NG";
  sec: number;
}
export interface ProcessStep {
  key: string;
  title: string;
  detail: string;
  status: "OK" | "NG" | "REVIEW";
  sec: number | null;
}
export interface TrialCycle {
  id: string;
  start: number;
  end: number;
  cutoff: number | null;
  result: "REVIEW" | "NG" | "MATCH";
  pending: string[];
  defects: string[];
  positioned_at: number | null;
  sides: { left: SideState; right: SideState };
  final_match: boolean;
  receipt: { result: string; reason?: string; sec?: number; product_seen?: boolean; camera_seen?: boolean; bound_sec?: number };
  steps?: ProcessStep[];
  visible_at?: number | null;
  images: { kind: string; sec: number; jpeg: string }[];
  patch: { peak_sec: number }[];
  scanner: { peak_sec: number }[];
}
export interface TrialReport {
  id: number;
  segmentation_warning?: string;
  sop?: { document: string; operation: number; version: string; material: string };
  review?: { parent_id: number; cycle: string; user_id: number };
  config: TrialSettings;
  cycles: TrialCycle[];
  sample_hz: number;
  sampled_frames: number;
  duration_sec: number;
  tail_sec: number;
  standard_sha256: string | null;
  same_as_reference: boolean;
  order_template: Record<string, unknown>;
}

const url = "/eyewear-trials";
export const trialApi = {
  list: () => api.get<TrialIndex>(url),
  detail: (id: number) => api.get<TrialReport>(`${url}/${id}`),
  run: (body: FormData) => apiUpload.post<{ id: number; created: boolean }>(url, body),
  review: (id: number, cycle: string, evidence: Record<string, StepObservation>) =>
    api.post<{ id: number; created: boolean }>(`${url}/${id}/cycles/${cycle}/review`, { evidence }),
};
