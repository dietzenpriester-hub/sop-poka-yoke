import { defineStore } from "pinia";
import { computed, ref } from "vue";
import { STORAGE_TOKEN_KEY } from "@/utils/constants";
import { getJwtRole, getJwtStationScope, getJwtUserId, isTokenExpired } from "@/utils/jwt";
import { bumpAuthSession, getAuthSessionSeq } from "@/utils/session";
import { isAdminRole, normalizeRole, roleLabel, type AppRole } from "@/utils/roles";

export const useAuthStore = defineStore("auth", () => {
  const token = ref<string | null>(sessionStorage.getItem(STORAGE_TOKEN_KEY));
  const sessionSeq = ref(getAuthSessionSeq());

  const role = computed<AppRole>(() => normalizeRole(token.value ? getJwtRole(token.value) : null));
  const roleName = computed(() => roleLabel(role.value));
  const isAdmin = computed(() => isAdminRole(role.value));
  const stationScope = computed(() => (token.value ? getJwtStationScope(token.value) : null));
  const userId = computed(() => (token.value ? getJwtUserId(token.value) : null));
  const isAuthenticated = computed(() => Boolean(token.value && !isTokenExpired(token.value)));

  function setToken(next: string) {
    bumpAuthSession();
    sessionSeq.value = getAuthSessionSeq();
    token.value = next;
    sessionStorage.setItem(STORAGE_TOKEN_KEY, next);
  }

  function logout() {
    bumpAuthSession();
    sessionSeq.value = getAuthSessionSeq();
    token.value = null;
    sessionStorage.removeItem(STORAGE_TOKEN_KEY);
  }

  function handleUnauthorized(requestSeq: number) {
    if (requestSeq !== getAuthSessionSeq()) return false;
    logout();
    return true;
  }

  return {
    token,
    sessionSeq,
    role,
    roleName,
    isAdmin,
    stationScope,
    userId,
    isAuthenticated,
    setToken,
    logout,
    handleUnauthorized,
  };
});
