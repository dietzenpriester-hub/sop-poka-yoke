export interface CanvasPoint {
  x: number;
  y: number;
}

export function pointerToNormalized(
  event: PointerEvent,
  canvas: HTMLCanvasElement,
): CanvasPoint | null {
  const rect = canvas.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0 || canvas.width <= 0 || canvas.height <= 0) return null;

  const canvasAspect = canvas.width / canvas.height;
  const boxAspect = rect.width / rect.height;
  let contentW = rect.width;
  let contentH = rect.height;
  let offsetX = 0;
  let offsetY = 0;

  // object-fit: contain 会在画布盒内留下上下或左右留白，坐标必须落在真实图像内容框内。
  if (boxAspect > canvasAspect) {
    contentH = rect.height;
    contentW = contentH * canvasAspect;
    offsetX = (rect.width - contentW) / 2;
  } else if (boxAspect < canvasAspect) {
    contentW = rect.width;
    contentH = contentW / canvasAspect;
    offsetY = (rect.height - contentH) / 2;
  }

  const cssX = event.clientX - rect.left - offsetX;
  const cssY = event.clientY - rect.top - offsetY;
  if (cssX < 0 || cssY < 0 || cssX > contentW || cssY > contentH) return null;
  return {
    x: Math.max(0, Math.min(1, cssX / contentW)),
    y: Math.max(0, Math.min(1, cssY / contentH)),
  };
}

export function stepSlotId(step: Record<string, unknown> | undefined): string {
  return typeof step?.slot_id === "string" ? step.slot_id : "";
}
