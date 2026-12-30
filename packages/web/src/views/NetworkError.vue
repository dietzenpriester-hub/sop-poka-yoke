<script setup lang="ts">
import { useRouter } from "vue-router";

const router = useRouter();

function handleRetry() {
  void router.replace("/");
}
</script>

<template>
  <div class="error-page">
    <div class="error-content">
      <h1 class="error-title">服务连接异常</h1>
      <p class="error-desc">无法连接到服务器。重新连接只会回到只读首页，不会重放任何写请求。</p>
      <div class="error-actions">
        <el-button type="primary" size="large" @click="handleRetry">重新连接</el-button>
        <el-button size="large" @click="router.replace('/login')">返回登录</el-button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.error-page {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 80vh;
  text-align: center;
}

.error-title {
  font-size: 24px;
  color: var(--sop-text-primary);
  margin: 0 0 12px;
}

.error-desc {
  font-size: 15px;
  color: var(--sop-text-secondary);
  margin: 0 0 32px;
  max-width: 420px;
}

.error-actions {
  display: flex;
  gap: 12px;
  justify-content: center;
}
</style>
