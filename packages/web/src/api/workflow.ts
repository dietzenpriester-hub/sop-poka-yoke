import api from "./index";

export interface WorkflowDocument {
  schema_version: string;
  mode: string;
  process: {
    id: string;
    revision: string;
    steps: Array<Record<string, unknown>>;
    materials?: Array<Record<string, unknown>>;
    controlled_slots?: string[];
    forbid_extra_parts?: boolean;
    invalidate_dependents_on_removal?: boolean;
  };
  station_profiles: Array<{
    station_code: string;
    source: string;
    slots: Record<string, number[]>;
  }>;
}

export const workflowApi = {
  demo: () => api.get<WorkflowDocument>("/workflow/demo"),
  validate: (document: WorkflowDocument, draft = true) =>
    api.post("/workflow/validate", { document, draft }),
  replay: (document: WorkflowDocument, station_code: string) =>
    api.post("/workflow/replay", { document, station_code }),
  saveDraft: (name: string, document: WorkflowDocument) =>
    api.post("/workflow/drafts", { name, document }),
  listDrafts: () => api.get("/workflow/drafts"),
  copyStation: (document: WorkflowDocument, station_code: string) =>
    api.post("/workflow/copy-station", { document, station_code }),
  exportPackage: (document: WorkflowDocument, station_code: string) =>
    api.post("/workflow/export", { document, station_code }),
};
