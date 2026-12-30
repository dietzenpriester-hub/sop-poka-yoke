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
  list: (params?: { skip?: number; limit?: number }) => api.get<SOPTemplate[]>("/sop/", { params }),
  listDrafts: (params?: { skip?: number; limit?: number }) => api.get<SOPTemplate[]>("/sop/drafts", { params }),
  async listAll(): Promise<SOPTemplate[]> {
    const items: SOPTemplate[] = [];
    let skip = 0;
    const limit = 50;
    while (skip < 1000) {
      const { data } = await api.get<SOPTemplate[]>("/sop/", { params: { skip, limit } });
      items.push(...data);
      if (data.length < limit) break;
      skip += limit;
    }
    return items;
  },
  async listAllActive(): Promise<SOPTemplate[]> {
    const items: SOPTemplate[] = [];
    let skip = 0;
    const limit = 50;
    while (skip < 1000) {
      const { data } = await api.get<SOPTemplate[]>("/sop/", { params: { skip, limit } });
      items.push(...data);
      if (data.length < limit) break;
      skip += limit;
    }
    return items.filter((item) => {
      const version = String(item.version || "");
      const name = String(item.name || "");
      const description = String(item.description || "");
      if (!item.is_active) return false;
      if (version.startsWith("draft")) return false;
      if (version.includes("workflow.v1") || name.includes("workflow.v1") || description.includes("workflow.v1")) {
        return false;
      }
      return true;
    });
  },
  get: (id: number) => api.get<SOPTemplate>(`/sop/${id}`),
  create: (data: Partial<SOPTemplate>) => api.post<SOPTemplate>("/sop/", data),
  update: (id: number, data: Partial<SOPTemplate>) => api.put<SOPTemplate>(`/sop/${id}`, data),
  publish: (id: number, data: SOPPublishPayload) => api.post<SOPTemplate>(`/sop/${id}/publish`, data),
  delete: (id: number) => api.delete(`/sop/${id}`),
};
