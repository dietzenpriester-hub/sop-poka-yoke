<script setup lang="ts">
import { ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { User, Lock } from "@element-plus/icons-vue";
import axios from "axios";
import api from "@/api/index";
import { useAuthStore } from "@/stores/auth";
import { parseErrorMsg } from "@/utils/httpError";

const router = useRouter();
const route = useRoute();
const authStore = useAuthStore();
const form = ref({ username: "", password: "" });
const loading = ref(false);

function safeRedirect(raw: unknown): string {
  if (typeof raw !== "string") return "/";
  if (!raw.startsWith("/") || raw.startsWith("//") || raw.includes("://")) return "/";
  if (raw.startsWith("/login")) return "/";
  return raw;
}

async function handleLogin() {
  if (loading.value) return;
  if (!form.value.username || !form.value.password) {
    ElMessage.warning("请输入用户名和密码");
    return;
  }
  loading.value = true;
  try {
    const { data } = await api.post("/auth/login", form.value);
    if (!data?.access_token) {
      ElMessage.error("登录响应异常");
      return;
    }
    authStore.setToken(data.access_token);
    ElMessage.success("登录成功");
    await router.replace(safeRedirect(route.query.redirect));
  } catch (e) {
    if (axios.isAxiosError(e) && !e.response) {
      ElMessage.error("网络连接失败，请检查后端服务");
    } else {
      ElMessage.error(parseErrorMsg(e, "用户名或密码错误"));
    }
  } finally {
    loading.value = false;
  }
}
</script>

<template>
  <div class="login-page">
    <section class="login-stage" aria-hidden="true">
      <div class="login-logo-text">
        <span class="logo-thunder">Thunder</span><span class="logo-comm">comm</span>
      </div>
      <h1>SOP 防呆系统</h1>
      <p>四层防呆架构 · 现场核对与质量追溯</p>
      <ol class="login-layers">
        <li>
          <span class="sop-num">01</span>
          <div>
            <strong>产线现场</strong>
            <small>传感采集与工位画面</small>
          </div>
        </li>
        <li>
          <span class="sop-num">02</span>
          <div>
            <strong>边缘计算</strong>
            <small>AI 推理与业务判定</small>
          </div>
        </li>
        <li>
          <span class="sop-num">03</span>
          <div>
            <strong>服务端</strong>
            <small>数据持久化与系统集成</small>
          </div>
        </li>
        <li>
          <span class="sop-num">04</span>
          <div>
            <strong>管理端</strong>
            <small>可视化配置与质量追溯</small>
          </div>
        </li>
      </ol>
      <div class="login-geometry">
        <span /><span /><span /><span />
      </div>
    </section>

    <section class="login-panel">
      <el-card class="login-card" shadow="never">
        <h2 class="login-card-title">登录工作台</h2>
        <el-form :model="form" size="large" @submit.prevent="handleLogin">
          <el-form-item>
            <label class="sr-only" for="login-username">用户名</label>
            <el-input
              id="login-username"
              v-model="form.username"
              placeholder="用户名"
              :prefix-icon="User"
              autocomplete="username"
              aria-label="用户名"
              clearable
            />
          </el-form-item>
          <el-form-item>
            <label class="sr-only" for="login-password">密码</label>
            <el-input
              id="login-password"
              v-model="form.password"
              type="password"
              placeholder="密码"
              :prefix-icon="Lock"
              autocomplete="current-password"
              aria-label="密码"
              show-password
            />
          </el-form-item>
          <el-form-item class="login-submit">
            <el-button
              type="primary"
              class="login-btn"
              :loading="loading"
              :disabled="loading"
              native-type="submit"
            >
              {{ loading ? "登录中…" : "登 录" }}
            </el-button>
          </el-form-item>
        </el-form>
      </el-card>
    </section>
  </div>
</template>

<style scoped>
.login-page {
  min-height: 100vh;
  display: grid;
  grid-template-columns: minmax(320px, 1.1fr) minmax(320px, 0.9fr);
  background: var(--sop-rail-bg);
}

.login-stage {
  position: relative;
  overflow: hidden;
  padding: 56px 48px;
  color: #fff;
  background:
    radial-gradient(circle at 18% 20%, rgba(32, 84, 196, 0.28), transparent 42%),
    linear-gradient(160deg, #0b121c 0%, #131f2e 100%);
}

.login-logo-text {
  font-size: 28px;
  margin-bottom: 18px;
}

.logo-thunder,
.logo-comm {
  color: var(--sop-brand-crimson);
}

.logo-thunder {
  font-weight: 700;
  font-style: italic;
}

.login-stage h1 {
  margin: 0;
  font-size: 32px;
}

.login-stage p {
  margin: 10px 0 28px;
  color: rgba(255, 255, 255, 0.62);
}

.login-layers {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 12px;
  max-width: 420px;
}

.login-layers li {
  display: grid;
  grid-template-columns: 48px minmax(0, 1fr);
  gap: 12px;
  align-items: center;
  padding: 12px 14px;
  border: 1px solid var(--sop-rail-border);
  border-radius: var(--sop-radius-panel);
  background: rgba(255, 255, 255, 0.03);
}

.login-layers small {
  display: block;
  margin-top: 4px;
  color: rgba(255, 255, 255, 0.56);
}

.login-geometry {
  position: absolute;
  right: 36px;
  bottom: 36px;
  display: grid;
  grid-template-columns: repeat(2, 56px);
  gap: 10px;
}

.login-geometry span {
  width: 56px;
  height: 56px;
  border: 1px solid rgba(121, 223, 255, 0.28);
  background: rgba(32, 84, 196, 0.12);
}

.login-geometry span:nth-child(2),
.login-geometry span:nth-child(3) {
  transform: rotate(12deg);
}

.login-panel {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 32px 24px;
  background: var(--sop-bg-page);
}

.login-card {
  width: min(420px, 100%);
  border-radius: var(--sop-radius-lg) !important;
  border: 1px solid var(--sop-border) !important;
}

.login-card-title {
  margin: 0 0 20px;
  text-align: center;
  font-size: 18px;
}

.login-submit {
  margin-bottom: 0;
}

.login-btn {
  width: 100%;
  height: 44px;
  letter-spacing: 4px;
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
}

@media (max-width: 900px) {
  .login-page {
    grid-template-columns: 1fr;
  }

  .login-stage {
    padding: 32px 24px 24px;
  }

  .login-geometry {
    display: none;
  }
}
</style>
