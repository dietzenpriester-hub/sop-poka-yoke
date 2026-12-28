<script setup lang="ts">
import { ref } from "vue";

defineProps<{ disabled: boolean }>();
const mode = ref("single");
const cuts = ref("");
const region = ref("");
const product = ref("");
const material = ref("");
const quantity = ref<number>();
const actions = ref("");
const focus = ref("");
const scan = ref(false);
const standard = ref<HTMLInputElement>();

function numbers(value: string) {
  return value.trim().split(/[，,\s]+/).filter(Boolean).map(Number);
}

function appendTo(data: FormData): string {
  const cycle_cuts = mode.value === "manual" ? numbers(cuts.value) : [];
  const tray_roi = mode.value === "auto" ? numbers(region.value) : undefined;
  if (mode.value === "manual" && (!cycle_cuts.length || cycle_cuts.length > 19 ||
      cycle_cuts.some((t, i) => !Number.isFinite(t) || t - (cycle_cuts[i - 1] || 0) < 1))) {
    return "请按时间递增填写 1～19 个分界秒数，间隔至少 1 秒";
  }
  if (tray_roi && (tray_roi.length !== 4 || tray_roi.some(n => !Number.isFinite(n) || n < 0 || n > 100)
      || tray_roi[0] >= tray_roi[2] || tray_roi[1] >= tray_roi[3])) {
    return "托盘区域请按左、上、右、下填写四个百分比，范围为 0～100";
  }
  if (quantity.value && !material.value.trim()) return "请填写数量对应的关键物料";
  const image = standard.value?.files?.[0];
  if (image && (!["image/jpeg", "image/png"].includes(image.type) || !image.size || image.size > 1000 * 1024))
    return "请选择 1000 KB 以内的 JPEG 或 PNG 标准图";
  if (image) data.append("standard", image);
  const required_actions = actions.value.split(/[，,、\n]/).map(v => v.trim()).filter(Boolean);
  if (required_actions.length > 30 || required_actions.some(name => name.length > 40))
    return "最多填写 30 个必做动作，每项不超过 40 字";
  data.append("guide", JSON.stringify({
    product_type: product.value.trim(), material: material.value.trim(), quantity: quantity.value,
    required_actions, scan_required: scan.value, focus: focus.value.trim(), cycle_cuts, tray_roi,
  }));
  return "";
}

defineExpose({ appendTo });
</script>

<template>
  <el-form-item label="作业周期">
    <el-radio-group v-model="mode" aria-label="作业周期">
      <el-radio-button label="single">单件</el-radio-button>
      <el-radio-button label="auto">托盘识别</el-radio-button>
      <el-radio-button label="manual">手动分界</el-radio-button>
    </el-radio-group>
    <div class="hint" v-if="mode === 'single'">同一视频有多件产品时，请选择托盘识别或手动分界。</div>
  </el-form-item>
  <el-form-item v-if="mode === 'manual'" label="分界秒数">
    <el-input v-model="cuts" placeholder="如 51.8，113.3" />
    <div class="hint">只填下一件开始的时间，不填 0 或视频结束时间。</div>
  </el-form-item>
  <el-form-item v-if="mode === 'auto'" label="托盘区域">
    <el-input v-model="region" placeholder="左、上、右、下，如 37.5, 58.3, 63, 74.5" />
    <div class="hint">按画面宽高百分比填写。仅适用于固定机位、浅色台面和深色托盘，须复核分界。</div>
  </el-form-item>
  <el-collapse class="guide-options">
    <el-collapse-item name="guide" title="工艺引导（可选）">
      <el-form-item label="产品类型">
        <el-input v-model="product" maxlength="60" placeholder="如 眼镜组件" />
      </el-form-item>
      <el-form-item label="关键物料">
        <el-input v-model="material" maxlength="60" placeholder="如 小片" />
      </el-form-item>
      <el-form-item label="每件数量">
        <el-input-number v-model="quantity" :min="1" :max="999" :precision="0" placeholder="未指定" />
      </el-form-item>
      <el-form-item label="必做动作">
        <el-input v-model="actions" type="textarea" :rows="2" placeholder="如 左侧安装，右侧安装，扫码，装盘" />
        <div class="hint">按顺序填写，用逗号分隔。逐件核对动作原名，缺少或顺序不符将阻止生成。</div>
      </el-form-item>
      <el-form-item label="要求扫码">
        <el-switch v-model="scan" aria-label="要求扫码" />
        <div class="hint">只核对扫码动作，扫码成功仍需设备回执。</div>
      </el-form-item>
      <el-form-item label="重点区域">
        <el-input v-model="focus" maxlength="120" placeholder="如 左右镜腿内侧、贴片边缘" />
      </el-form-item>
      <el-form-item label="成品标准图">
        <input ref="standard" type="file" accept="image/jpeg,image/png" :disabled="disabled" aria-label="成品标准图" />
        <div class="hint">JPEG / PNG，最大 1000 KB。图片和数量仅作识别提示，不作合格证据。</div>
      </el-form-item>
    </el-collapse-item>
  </el-collapse>
</template>

<style scoped>
.guide-options { margin: 0 0 18px; }
.hint { width: 100%; font-size: 13px; line-height: 1.6; margin-top: 5px; color: var(--el-text-color-regular); }
input[type="file"] { max-width: 100%; }
</style>
