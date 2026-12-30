<script setup lang="ts">
import { useRouter } from "vue-router";

const router = useRouter();
</script>

<template>
  <div class="error-page">
    <div class="error-content">
      <div class="error-code">404</div>
      <h1 class="error-title">页面未找到</h1>
      <p class="error-desc">该地址没有对应页面。返回操作不会重放任何写请求。</p>
      <div class="error-actions">
        <el-button type="primary" size="large" @click="router.replace('/')">返回首页</el-button>
        <el-button size="large" @click="router.back()">返回上页</el-button>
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

.error-code {
  font-size: 72px;
  font-weight: 800;
  line-height: 1;
  color: var(--sop-primary);
  margin-bottom: 12px;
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
}

.error-actions {
  display: flex;
  gap: 12px;
  justify-content: center;
}
</style>
