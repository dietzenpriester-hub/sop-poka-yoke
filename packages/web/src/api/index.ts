import axios, { type AxiosInstance, type InternalAxiosRequestConfig } from "axios";
import {
  STORAGE_TOKEN_KEY,
  API_TIMEOUT_MS,
  UPLOAD_TIMEOUT_MS,
} from "@/utils/constants";
import { getAuthSessionSeq, isCurrentSession } from "@/utils/session";

type SessionAwareConfig = InternalAxiosRequestConfig & { authSessionSeq?: number };

let unauthorizedHandler: ((seq: number) => void) | null = null;

export function setUnauthorizedHandler(handler: (seq: number) => void): void {
  unauthorizedHandler = handler;
}

function attachInterceptors(instance: AxiosInstance): void {
  instance.interceptors.request.use((config) => {
    const next = config as SessionAwareConfig;
    next.authSessionSeq = getAuthSessionSeq();
    const token = sessionStorage.getItem(STORAGE_TOKEN_KEY);
    if (token) {
      next.headers.Authorization = `Bearer ${token}`;
    }
    return next;
  });

  instance.interceptors.response.use(
    (response) => {
      const seq = (response.config as SessionAwareConfig).authSessionSeq ?? getAuthSessionSeq();
      if (!isCurrentSession(seq)) {
        return Promise.reject(new axios.CanceledError("stale-session"));
      }
      return response;
    },
    (error) => {
      const seq = (error.config as SessionAwareConfig | undefined)?.authSessionSeq ?? getAuthSessionSeq();
      if (!isCurrentSession(seq)) {
        return Promise.reject(error);
      }
      if (error.response?.status === 401) {
        unauthorizedHandler?.(seq);
      }
      if (import.meta.env.DEV && error.code !== "ERR_CANCELED") {
        console.error("API Error:", error.response?.status, error.config?.url);
      }
      return Promise.reject(error);
    }
  );
}

const api = axios.create({
  baseURL: import.meta.env.VITE_API_BASE || "/api",
  timeout: API_TIMEOUT_MS,
});
attachInterceptors(api);

const apiUpload = axios.create({
  baseURL: import.meta.env.VITE_API_BASE || "/api",
  timeout: UPLOAD_TIMEOUT_MS,
});
attachInterceptors(apiUpload);

export { apiUpload };
export default api;
