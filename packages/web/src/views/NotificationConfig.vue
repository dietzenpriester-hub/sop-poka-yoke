<script setup lang="ts">
import { ref, onMounted } from "vue";
import { ElMessage } from "element-plus";
import api from "@/api/index";
import { parseErrorMsg } from "@/utils/httpError";
import PageShell from "@/components/system/PageShell.vue";

const loading = ref(false);
const testing = ref(false);
const savedMaskedUrl = ref("");

const config = ref({
  webhook_url: "",
  enabled: true,
  min_severity: "WARN",
});

function isMasked(url: string): boolean {
  return url.includes("*") || url.includes("…") || url.includes("...");
}

async function loadConfig() {
  loading.value = true;
  try {
    const { data } = await api.get("/notification/config");
    config.value = data;
    savedMaskedUrl.value = typeof data.webhook_url === "string" ? data.webhook_url : "";
  } catch (e) {
    ElMessage.error(parseErrorMsg(e, "加载配置失败"));
  } finally {
    loading.value = false;
  }
}

async function saveConfig() {
  loading.value = true;
  try {
    const payload = {
      enabled: config.value.enabled,
      min_severity: config.value.min_severity,
      webhook_url: config.value.webhook_url,
    };
    if (!payload.webhook_url || payload.webhook_url === savedMaskedUrl.value || isMasked(payload.webhook_url)) {
      delete (payload as { webhook_url?: string }).webhook_url;
    }
    await api.put("/notification/config", payload);
    ElMessage.success("通知配置已保存");
    await loadConfig();
  } catch (e) {
    ElMessage.error(parseErrorMsg(e, "保存失败"));
  } finally {
    loading.value = false;
  }
}

async function testNotification() {
  testing.value = true;
  try {
    ElMessage.info("将使用已保存的通知目标发送测试，不会使用未保存的输入。");
    const { data } = await api.post("/notification/test");
    if (data.success) {
      ElMessage.success("测试消息发送成功，请在飞书查看");
    } else {
      ElMessage.error(data.error || "发送失败");
    }
  } catch (e) {
    ElMessage.error(parseErrorMsg(e, "测试失败"));
  } finally {
    testing.value = false;
  }
}

onMounted(loadConfig);
</script>

<template>
  <PageShell title="通知配置" scope-label="Webhook 掩码未改动时不回写">
    <el-card v-loading="loading">
      <template #header>
        <span style="font-weight: 600">飞书机器人通知</span>
      </template>

      <el-form label-width="120px" style="max-width: 600px">
        <el-form-item label="启用通知">
          <el-switch v-model="config.enabled" />
        </el-form-item>

        <el-form-item label="Webhook URL">
          <el-input
            v-model="config.webhook_url"
            placeholder="未改动请保持掩码；填写新地址才会覆盖"
            clearable
          />
          <div style="color: #909399; font-size: 12px; margin-top: 4px; line-height: 1.6">
            已保存地址以掩码展示。未改动保存时不会把掩码写回服务器。
          </div>
        </el-form-item>

        <el-form-item label="最低推送级别">
          <el-radio-group v-model="config.min_severity">
            <el-radio value="INFO">全部（含信息）</el-radio>
            <el-radio value="WARN">警告及以上</el-radio>
            <el-radio value="CRITICAL">仅严重</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-form-item>
          <el-button type="primary" @click="saveConfig" :loading="loading">
            保存配置
          </el-button>
          <el-button
            @click="testNotification"
            :loading="testing"
            :disabled="!savedMaskedUrl"
          >
            发送测试消息
          </el-button>
        </el-form-item>
      </el-form>
    </el-card>
  </PageShell>
</template>
