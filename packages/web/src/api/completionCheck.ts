import api from "./index";

export interface CompletionCheckItem {
  id: number;
  workorder_id: number;
  result: string;
  check_items: Record<string, unknown>[] | null;
  completion_photo_url: string;
  reference_photo_url: string;
  similarity_score: number | null;
  defects: string;
  checked_at: string;
}

export interface CompletionCheckStats {
  total: number;
  pass_count: number;
  fail_count: number;
  rework_count: number;
  review_count: number;
  pass_rate: number;
}

export interface CompletionCheckListResult {
  items: CompletionCheckItem[];
  total: number;
}

export const completionCheckApi = {
  list: (params?: { workorder_id?: number; result?: string; skip?: number; limit?: number }) =>
    api.get<CompletionCheckListResult>("/completion-check/", { params }),
  create: (data: Omit<CompletionCheckItem, "id" | "checked_at">) =>
    api.post<CompletionCheckItem>("/completion-check/", data),
  get: (id: number) => api.get<CompletionCheckItem>(`/completion-check/${id}`),
  byWorkorder: (workorderId: number) =>
    api.get<CompletionCheckItem[]>(`/completion-check/workorder/${workorderId}`),
  stats: (params?: { workorder_id?: number }) =>
    api.get<CompletionCheckStats>("/completion-check/stats", { params }),
};

export interface ShadowReview {
  id: number;
  station_code: string;
  cycle: string;
  start: number;
  end: number;
  result: "PASS" | "NG" | "REVIEW";
  left: string;
  right: string;
  receipt: "MATCH" | "MISMATCH" | "REVIEW";
  receipt_sec: number | null;
  patch_times: number[];
  scan_times: number[];
  workorder_id: number | null;
  final_check: "MATCH" | "REVIEW";
  standard_sha256: string | null;
  video_sha256: string;
  same_as_reference: boolean;
  warnings: string[];
  defects: string[];
  frames: { sec: number; left: number | null; right: number | null }[];
  has_clip: boolean;
}

export interface ShadowDetail extends ShadowReview {
  images: string[];
  video_url: string | null;
}

export const shadowApi = {
  list: (params: { skip: number; limit: number; station_code?: string; result?: string }) =>
    api.get<{ items: ShadowReview[]; total: number }>("/eyewear-reviews/", { params }),
  detail: (id: number) => api.get<ShadowDetail>(`/eyewear-reviews/${id}`),
};
