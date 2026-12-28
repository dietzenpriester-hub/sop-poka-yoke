import api from "./index";

export interface ReleasePolicy {
  material_check_required: boolean;
  required_bom_items: string[];
  completion_check_required: boolean;
  pilot?: { mode: "strict_shadow"; reference_b64: string; items: string[] };
}

export interface SOPTemplate {
  id: number;
  name: string;
  version: string;
  steps: Record<string, unknown>[];
  product_model: string | null;
  description: string;
  release_policy: ReleasePolicy | null;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface SOPPublishPayload {
  confirm: true;
  version?: string;
  release_policy: ReleasePolicy;
}

export const sopApi = {
  list: () => api.get<SOPTemplate[]>("/sop/"),
  listDrafts: () => api.get<SOPTemplate[]>("/sop/drafts"),
  get: (id: number) => api.get<SOPTemplate>(`/sop/${id}`),
  create: (data: Partial<SOPTemplate>) => api.post<SOPTemplate>("/sop/", data),
  update: (id: number, data: Partial<SOPTemplate>) => api.put<SOPTemplate>(`/sop/${id}`, data),
  publish: (id: number, data: SOPPublishPayload) => api.post<SOPTemplate>(`/sop/${id}/publish`, data),
  delete: (id: number) => api.delete(`/sop/${id}`),
};
