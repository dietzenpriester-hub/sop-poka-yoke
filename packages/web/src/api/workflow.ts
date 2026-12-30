import api from "./index";

export interface WorkflowDocument {
  schema_version: string;
  mode: string;
  rule_version?: string;
  process: {
    id: string;
    revision: string;
    steps: Array<Record<string, unknown>>;
    materials?: Array<Record<string, unknown>>;
    controlled_slots?: string[];
    forbid_extra_parts?: boolean;
    invalidate_dependents_on_removal?: boolean;
    layers?: Array<Record<string, unknown>>;
    variant_schema?: Record<string, unknown>;
    branches?: Array<Record<string, unknown>>;
  };
  station_profiles: Array<{
    station_code: string;
    source: string;
    slots: Record<string, number[]>;
    forbidden_zones?: Record<string, number[]>;
    calibration_revision?: string;
    devices?: Record<string, string>;
    needs_recalibration?: boolean;
    requires_calibration?: boolean;
    copied_from?: string;
    camera_id?: string;
    calibration?: {
      station_code?: string;
      source?: string;
      camera_id?: string;
      revision?: string;
      image_sha256?: string;
      frame_width?: number;
      frame_height?: number;
      slots?: Record<string, number[]>;
    };
    carrier?: {
      mode?: string;
      reference_rect?: number[];
      min_confidence?: number;
      max_tilt_deg?: number;
    };
  }>;
}

export interface WorkflowDraftSummary {
  id: number;
  name: string;
  revision: string;
  ready: boolean;
  enabled: boolean;
  gaps: Array<{ path: string; reason: string }>;
  document: WorkflowDocument;
  history?: Array<{ revision: string; document: WorkflowDocument }>;
}

export const workflowApi = {
  image: (body: FormData) => api.post("/workflow/calibration-image", body),
  calibrate: (body: FormData) => api.post("/workflow/calibrate", body),
  hud: (code: string) => api.get(`/workflow/hud/${encodeURIComponent(code)}`, { timeout: 3000 }),
  demo: () => api.get<WorkflowDocument>("/workflow/demo"),
  presets: () => api.get<Record<string, WorkflowDocument>>("/workflow/presets"),

  validate: (document: WorkflowDocument, draft = true) =>
    api.post("/workflow/validate", { document, draft }),
  replay: (
    document: WorkflowDocument,
    station_code: string,
    identity?: Record<string, unknown>,
    events?: Array<Record<string, unknown>>,
    evidence_mode?: "synthetic_demo" | "imported_events",
    variant_params?: Record<string, unknown>,
  ) => api.post("/workflow/replay", { document, station_code, identity, events, evidence_mode, variant_params }),
  saveDraft: (name: string, document: WorkflowDocument) =>
    api.post("/workflow/drafts", { name, document }),
  updateDraft: (
    id: number,
    name: string,
    document: WorkflowDocument,
    expected_revision?: string,
  ) => api.put(`/workflow/drafts/${id}`, { name, document, expected_revision }),
  getDraft: (id: number) => api.get<WorkflowDraftSummary>(`/workflow/drafts/${id}`),
  listDrafts: () => api.get<WorkflowDraftSummary[]>("/workflow/drafts"),
  restoreDraft: (id: number, revision: string, expected_revision?: string) =>
    api.post(`/workflow/drafts/${id}/restore`, { revision, expected_revision }),
  diffDrafts: (left: WorkflowDocument, right: WorkflowDocument) =>
    api.post("/workflow/drafts/diff", { left, right }),
  copyStation: (document: WorkflowDocument, station_code: string) =>
    api.post("/workflow/copy-station", { document, station_code }),
  exportPackage: (document: WorkflowDocument, station_code: string) =>
    api.post("/workflow/export", { document, station_code }),
};
