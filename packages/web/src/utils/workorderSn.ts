export const WORKORDER_SN_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/;

export const WORKORDER_SN_ERROR =
  "产品 SN 须以字母或数字开头，仅含字母、数字、下划线和短横，最长 64 位，并保留大小写与前导零";

export function isValidWorkorderSn(sn: string): boolean {
  return WORKORDER_SN_PATTERN.test(sn);
}
