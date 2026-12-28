import type { ReleasePolicy } from "@/api/sop";

export interface SOPStep extends Record<string, unknown> {
  clientKey: string;
  name: string;
  description: string;
  required_objects: string[];
  action_type: string;
  timeout_seconds: number;
  is_optional: boolean;
  evidence_mode: "vlm" | "hybrid" | "geometry";
  object_class: string;
  detection_classes: string[];
  source_roi: number[];
  target_roi: number[];
  source_roi_text: string;
  target_roi_text: string;
  min_displacement: number;
  stable_frames: number;
  allow_disappearance: boolean;
}

function normalizeRoi(value: unknown): number[] {
  if (!Array.isArray(value) || value.length !== 4) return [];
  const values = value.map(Number);
  return values.every(Number.isFinite) ? values : [];
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

export function normalizeStep(raw: Record<string, unknown>): SOPStep {
  const sourceRoi = normalizeRoi(raw.source_roi);
  const targetRoi = normalizeRoi(raw.target_roi);
  return {
    // 完整保留学习端证据及未来扩展字段，只对编辑页可见字段做归一化。
    ...raw,
    clientKey: crypto.randomUUID(),
    name: typeof raw.name === "string" ? raw.name : "",
    description: typeof raw.description === "string" ? raw.description : "",
    required_objects: strings(raw.required_objects),
    action_type: typeof raw.action_type === "string" ? raw.action_type : "",
    timeout_seconds: typeof raw.timeout_seconds === "number" && Number.isFinite(raw.timeout_seconds)
      ? raw.timeout_seconds : 60,
    is_optional: raw.is_optional === true,
    evidence_mode: ["vlm", "hybrid", "geometry"].includes(String(raw.evidence_mode))
      ? raw.evidence_mode as SOPStep["evidence_mode"] : "vlm",
    object_class: typeof raw.object_class === "string" ? raw.object_class : "",
    detection_classes: strings(raw.detection_classes),
    source_roi: sourceRoi,
    target_roi: targetRoi,
    source_roi_text: sourceRoi.join(", "),
    target_roi_text: targetRoi.join(", "),
    min_displacement: typeof raw.min_displacement === "number" ? raw.min_displacement : 0.06,
    stable_frames: typeof raw.stable_frames === "number" ? raw.stable_frames : 3,
    allow_disappearance: raw.allow_disappearance === true,
  };
}

export function emptyStep(): SOPStep {
  return normalizeStep({});
}

export function serializeStep(step: SOPStep): Record<string, unknown> {
  const temporaryFields = new Set(["clientKey", "source_roi_text", "target_roi_text"]);
  return {
    ...Object.fromEntries(Object.entries(step).filter(([key]) => !temporaryFields.has(key))),
    object_class: step.object_class.trim(),
  };
}

export function normalizeReleasePolicy(value?: Partial<ReleasePolicy> | null): ReleasePolicy {
  return {
    // 旧模板未配置也须检查；只有显式 false 才表示“不适用”。
    material_check_required: value?.material_check_required !== false,
    required_bom_items: value?.material_check_required === false ? []
      : [...new Set(strings(value?.required_bom_items).map((item) => item.trim()).filter(Boolean))],
    completion_check_required: value?.completion_check_required !== false,
    ...(value?.pilot ? { pilot: { ...value.pilot, items: [...value.pilot.items] } } : {}),
  };
}

const UNPUBLISHED_DRAFT_VERSION = /^draft(?:-r\d+)?$/;

export function isUnpublishedDraft(template: { version?: string; is_active?: boolean } | null | undefined): boolean {
  return Boolean(template && template.is_active === false && UNPUBLISHED_DRAFT_VERSION.test(String(template.version || "")));
}

export function isHistoricalOrDisabled(template: { version?: string; is_active?: boolean } | null | undefined): boolean {
  return Boolean(template && template.is_active === false && !isUnpublishedDraft(template));
}

export function collectPublishBlockers(template: {
  steps?: Record<string, unknown>[] | null;
  release_policy?: Partial<ReleasePolicy> | null;
}): string[] {
  const blockers: string[] = [];
  const policy = template.release_policy;
  if (!policy || typeof policy.material_check_required !== "boolean" || typeof policy.completion_check_required !== "boolean") {
    blockers.push("启用前必须明确物料核对与完工检查是否适用");
  } else {
    const items = [...new Set(strings(policy.required_bom_items).map((item) => item.trim()).filter(Boolean))];
    if (policy.material_check_required && items.length === 0) {
      blockers.push("物料检查适用时必须配置必查 BOM 项目");
    }
    if (!policy.material_check_required && items.length > 0) {
      blockers.push("物料检查不适用时不能保留必检 BOM 项");
    }
  }

  const steps = Array.isArray(template.steps) ? template.steps : [];
  if (policy?.pilot && (steps.length < 3 || steps.length > 5 || steps.some((step) => step?.is_optional)
      || !policy.material_check_required || !policy.completion_check_required)) {
    blockers.push("旁路试点只允许 3–5 个必做步骤，且须检查物料和成品");
  }
  if (steps.length === 0) {
    blockers.push("SOP 没有步骤，禁止启用");
  } else if (!steps.some((step) => step && step.is_optional !== true)) {
    blockers.push("SOP 至少需要一个必做步骤");
  }
  if (steps.some((step) => {
    const status = step?.review_status;
    return (typeof status === "string" && status !== "" && status !== "confirmed") || step?.human_reviewed === false;
  })) {
    blockers.push("存在未完成人工复核的步骤，不能绕过学习复核直接启用");
  }
  return blockers;
}
