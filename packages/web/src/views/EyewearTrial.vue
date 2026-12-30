<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { ElMessage } from "element-plus";
import { trialApi, type StepObservation, type TrialIndex, type TrialReport, type TrialSettings } from "@/api/eyewearTrial";
import EyewearSteps from "@/components/EyewearSteps.vue";
import { learningApi } from "@/api/learning";
import { parseErrorMsg } from "@/utils/httpError";
import EyewearCalibration from "./EyewearCalibration.vue";

const catalog = ref<TrialIndex>({ sources: [], stations: [], trials: [] });
const report = ref<TrialReport>();
const selected = ref(0);
const cycle = computed(() => report.value?.cycles[selected.value]);
const busy = ref(false);
const message = ref("");
const error = ref("");
const editing = ref(false);
const calibration = ref<InstanceType<typeof EyewearCalibration>>();
const useImages = ref(false);
const upload = ref<HTMLInputElement>();
const model = ref("");
const orders = ref<HTMLInputElement>();
const capture = ref<HTMLInputElement>();
const settings = ref<TrialSettings>({
  source_id: "", reference_id: "", station: "", order: "either", revision: "",
  regions: {}, independent: false, min_correlation: 0.9, max_mean_difference: 18,
});
const sides = ["left", "right"] as const;
const orderNames = { either: "不限定左右先后", left_first: "先左后右", right_first: "先右后左" };
const checks = { REVIEW: "待复核", NG: "疑似异常", MATCH: "旁路匹配" };
const states: Record<string, string> = { empty: "空位", single: "单片匹配", double: "多片匹配", unknown: "待确认" };
const events: Record<string, string> = { patch: "夹料候选", scanner: "扫码枪候选", tray: "托盘变化", final: "装盘前复检", tape: "双侧贴胶", sample: "过程抽帧" };
const readLabel = (seen?: boolean) => seen == null ? "待核对" : seen ? "已读到" : "未匹配";
const time = (sec: number | null | undefined) => sec == null ? "待确认" : `${sec.toFixed(1)} 秒`;
function sourceName(id: string) {
  const item = catalog.value.sources.find(v => v.task_id === id);
  return item ? `${item.product_model} · ${item.process_name} #${item.id}` : "来源已移除";
}
async function load(id: number) {
  report.value = (await trialApi.detail(id)).data;
  selected.value = 0;
  editing.value = false;
}
async function refresh(id?: number) {
  busy.value = true;
  error.value = "";
  try {
    catalog.value = (await trialApi.list()).data;
    const key = id ?? catalog.value.trials[0]?.id;
    if (key) await load(key);
    else begin();
  } catch (e) {
    error.value = parseErrorMsg(e, "暂时无法读取验证记录，请检查服务和数据库迁移");
  } finally { busy.value = false; }
}
function begin() {
  const previous = report.value?.config;
  settings.value = {
    ...settings.value, ...previous, source_id: previous?.source_id ?? catalog.value.sources[0]?.task_id ?? "",
    revision: report.value?.sop ? report.value.config.revision : "AI-112 工序9 MP",
    station: previous?.station || catalog.value.stations[0] || "", independent: false, regions: {},
  };
  useImages.value = false;
  model.value = "";
  error.value = "";
  editing.value = true;
}
async function submit() {
  if (busy.value) return;
  error.value = "";
  busy.value = true;
  try {
    const config = { ...settings.value };
    const file = upload.value?.files?.[0];
    if (!config.station || !config.revision.trim()) throw new Error("请选择工位并填写工艺版本");
    if (!config.source_id && !file) throw new Error("请选择待测录像或上传新录像");
    if (!config.reference_id && !file) throw new Error("请选择冻结的标定片");
    const body = new FormData();
    if (useImages.value) calibration.value?.appendTo(body);
    else config.regions = {};
    const binding = orders.value?.files?.[0], receipt = capture.value?.files?.[0];
    if (!!binding !== !!receipt) throw new Error("工单绑定和设备回执需要一起提供");
    if (binding && receipt) {
      body.append("orders", binding);
      body.append("capture", receipt);
    }
    if (file) {
      if (!model.value.trim() || !file.size || file.size > 5 * 1024 ** 3) throw new Error("请填写产品型号，选择不超过 5 GB 的有效录像");
      const data = new FormData();
      data.append("source_only", "true");
      data.append("video", file);
      message.value = "上传录像并准备回放…";
      const saved = await learningApi.uploadVideo(data, model.value.trim(), "工位验证", p => {
        message.value = p < 100 ? `正在上传 ${p}%` : "正在准备回放文件…";
      });
      config.source_id = saved.data.task_id;
      if (!config.reference_id) config.reference_id = config.source_id;
      Object.assign(settings.value, config);
      if (upload.value) upload.value.value = "";
      catalog.value = (await trialApi.list()).data;
    }
    body.append("config", JSON.stringify(config));
    message.value = "正在逐件检测小片、扫码枪和托盘，请勿关闭页面…";
    const run = (await trialApi.run(body)).data;
    await refresh(run.id);
    if (!error.value) ElMessage.success(run.created ? "旁路验证完成" : "证据和配置未变，已打开原报告");
  } catch (e) {
    error.value = parseErrorMsg(e, e instanceof Error ? e.message : "工位回放失败");
  } finally {
    busy.value = false;
    message.value = "";
  }
}
async function saveReview(evidence: Record<string, StepObservation>) {
  if (!report.value || !cycle.value || busy.value) return;
  busy.value = true;
  error.value = "";
  const index = selected.value;
  try {
    const saved = await trialApi.review(report.value.id, cycle.value.id, evidence);
    await refresh(saved.data.id);
    selected.value = index;
    if (!error.value) ElMessage.success("已保存本件复核，原报告保留");
  } catch (e) {
    error.value = parseErrorMsg(e, "保存复核失败");
    ElMessage.error(error.value);
  } finally { busy.value = false; }
}
function download() {
  if (!report.value) return;
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([JSON.stringify(report.value.order_template, null, 2)], { type: "application/json" }));
  link.download = `工单绑定-${report.value.id}.json`;
  link.click();
  URL.revokeObjectURL(link.href);
}
onMounted(() => { void refresh(); });
</script>

<template>
  <section class="trial">
    <div class="toolbar">
      <div>
        <h3>AI-112 · 镜框 FPC 装配与摄像头绑定</h3>
        <p>RS64211201PZ01 · 工序 9 · MP　前道检查 → 左右贴胶 → 排扣理线 → 撕膜入槽 → 双码过站</p>
      </div>
      <el-button v-if="!editing" type="primary" :disabled="busy" @click="begin">新建验证</el-button>
      <el-button v-else-if="report" :disabled="busy" @click="editing = false; error = ''">返回报告</el-button>
    </div>
    <el-alert v-if="error" :title="error" :closable="false" type="error" show-icon />
    <p>流程：标准与待测资料 → 三区框选标定 → 工单与双码回执 → 逐件证据与步骤复核。原始判定与人工复核意见分开显示。</p>
    <el-card v-if="editing" shadow="never">
      <template #header>验证配置 · 固定机位 9821</template>
      <el-form :disabled="busy" label-position="top" @submit.prevent="submit">
        <fieldset :disabled="busy">
          <div class="fields">
            <el-form-item label="验收工位">
              <el-select v-model="settings.station" placeholder="请先登记工位">
                <el-option v-for="s in catalog.stations" :key="s" :value="s" />
              </el-select>
            </el-form-item>
            <el-form-item label="试验版本"><el-input v-model="settings.revision" maxlength="60" placeholder="如 AI-112 工序9 MP" /></el-form-item>
            <el-form-item label="标定录像 · 9821 预览片">
              <el-select v-model="settings.reference_id" clearable placeholder="首次可上传标定片">
                <el-option v-for="s in catalog.sources" :key="s.task_id" :value="s.task_id" :label="sourceName(s.task_id)" />
              </el-select>
            </el-form-item>
            <el-form-item label="待测录像">
              <el-select v-model="settings.source_id" clearable placeholder="选择已上传的录像">
                <el-option v-for="s in catalog.sources" :key="s.task_id" :value="s.task_id" :label="sourceName(s.task_id)" />
              </el-select>
            </el-form-item>
          </div>
          <el-collapse>
            <el-collapse-item title="上传新录像（替代上方待测录像，不调用大模型）" name="video">
              <div class="fields">
                <el-input v-model="model" placeholder="产品型号" aria-label="产品型号" />
                <input ref="upload" aria-label="新录像" type="file" accept="video/*" />
              </div>
              <p>仅适配 9821 固定机位，回放文件须为竖屏 1080 × 1920、30 fps，最长 5 分钟。首次请上传已标定的预览片。</p>
            </el-collapse-item>
          </el-collapse>
          <el-form-item label="贴胶顺序（SOP 不限定左右先后）" class="spaced">
            <el-radio-group v-model="settings.order">
              <el-radio v-for="(name, key) in orderNames" :key="key" :label="key">{{ name }}</el-radio>
            </el-radio-group>
          </el-form-item>
          <el-checkbox v-model="settings.independent">已核实为独立采集的待测录像</el-checkbox>
          <div class="section-title">
            <strong>左右 FPC 高温胶纸标定 · E16090964 × 2</strong>
            <el-switch v-model="useImages" aria-label="左右区域标定" />
          </div>
          <p v-if="!useImages">未启用时只提取夹料、过程抽帧和扫码枪画面，不能确认贴胶到位。</p>
          <template v-else>
            <EyewearCalibration ref="calibration" :regions="settings.regions" @change="settings.regions = $event" />
            <div class="fields spaced">
              <el-form-item label="最低相关性"><el-input-number v-model="settings.min_correlation" :min="0.8" :max="1" :step="0.01" /></el-form-item>
              <el-form-item label="最大灰度差"><el-input-number v-model="settings.max_mean_difference" :min="0" :max="30" /></el-form-item>
            </div>
          </template>
          <el-collapse class="spaced">
            <el-collapse-item title="双码过站 · 工单、读码与绑定回执" name="receipt">
              <p>先回放并下载双码工单表。逐件填写预期流水码 work_order_sn、摄像头码 camera_sn 和同步信息。采集 JSON 包含读码 events 和绑定系统返回的 bindings。缺少成功回执不能确认过站。</p>
              <div class="fields spaced">
                <label>工单绑定 JSON<input ref="orders" type="file" accept=".json" /></label>
                <label>读码与绑定回执 JSON<input ref="capture" type="file" accept=".json" /></label>
              </div>
            </el-collapse-item>
          </el-collapse>
          <div class="submit">
            <el-button type="primary" native-type="submit" :loading="busy">开始旁路验证</el-button>
            <span role="status">{{ message || "只保存验证报告，不下发设备指令。" }}</span>
          </div>
        </fieldset>
      </el-form>
    </el-card>
    <template v-else-if="report && cycle">
      <div class="report-picker">
        <el-select :model-value="report.id" aria-label="验证历史" :disabled="busy" @change="refresh">
          <el-option v-for="r in catalog.trials" :key="r.id" :value="r.id" :label="`报告 ${r.id} · ${r.reviewed ? '复核' : r.engine ? '回放' : '旧版单码'} · ${sourceName(r.source_id)} · ${r.revision}`" />
        </el-select>
        <el-button v-if="report.sop" @click="download">下载双码工单表</el-button>
      </div>
      <el-alert v-if="!report.sop" type="warning" :closable="false" title="历史单码报告，不符合工序 9 双码规则。请新建验证。" />
      <el-alert v-if="report.segmentation_warning" type="warning" :closable="false" :title="report.segmentation_warning" />
      <p v-if="report.review">复核来源：报告 {{ report.review.parent_id }} · {{ report.review.cycle }} · 复核人 ID {{ report.review.user_id }}</p>
      <p>{{ report.config.station }} · {{ report.duration_sec.toFixed(1) }} 秒 · {{ report.sample_hz }} Hz · {{ report.sampled_frames }} 次采样 · {{ orderNames[report.config.order] }}</p>
      <div class="context">
        <strong>仅旁路，不放行。</strong>
        {{ report.same_as_reference ? "标定片或同源录像，不能作为独立验收样本。" : report.config.independent ? "独立性由提交人声明。" : "未确认样本独立性。" }}
        {{ report.standard_sha256 ? "已使用固定区域标准图。" : "未提供标准图，不能确认左右贴胶。" }}
        <span v-if="report.tail_sec > 0.11">末尾 {{ report.tail_sec.toFixed(1) }} 秒未归入完整周期。</span>
      </div>
      <div class="cycles" aria-label="选择产品周期">
        <button v-for="(item, idx) in report.cycles" :key="item.id" type="button" :disabled="busy" :aria-pressed="selected === idx" @click="selected = idx">
          候选 {{ item.id }} <span>{{ item.start.toFixed(1) }}–{{ item.end.toFixed(1) }} s</span>
        </button>
      </div>
      <el-card shadow="never">
        <template #header>
          <div class="row"><strong>{{ cycle.id }} · 逐项核对</strong>
            <el-tag :type="cycle.result === 'NG' ? 'danger' : cycle.result === 'MATCH' ? 'success' : 'warning'">{{ checks[cycle.result] }}</el-tag>
          </div>
        </template>
        <div class="facts">
          <div><span>产品定位</span><strong>{{ time(cycle.positioned_at) }}</strong></div>
          <div v-for="side in sides" :key="side">
            <span>{{ side === "left" ? "左侧" : "右侧" }}{{ report.sop ? "高温胶纸" : "贴片" }}</span>
            <strong>{{ states[cycle.sides[side].final] }}</strong>
            <small v-if="cycle.sides[side].installed_at != null">到位 {{ time(cycle.sides[side].installed_at) }}</small>
          </div>
          <template v-if="report.sop">
            <div><span>流水码</span><strong>{{ readLabel(cycle.receipt.product_seen) }}</strong></div>
            <div><span>摄像头码</span><strong>{{ readLabel(cycle.receipt.camera_seen) }}</strong></div>
          </template>
          <div><span>{{ report.sop ? "绑定过站" : "旧版单码" }}</span><strong>{{ cycle.receipt.result === "MATCH" ? "回执匹配" : cycle.receipt.result === "MISMATCH" ? "异常" : "待核对" }}</strong></div>
          <div v-if="!report.sop"><span>装盘前复检</span><strong>{{ cycle.final_match ? "三帧匹配" : "待确认" }}</strong></div>
        </div>
        <div class="row evidence-title"><strong>局部画面证据</strong><span>托盘移入：{{ time(cycle.cutoff) }}</span></div>
        <div class="images">
          <figure v-for="(im, idx) in cycle.images" :key="`${cycle.id}-${idx}`">
            <el-image :src="`data:image/jpeg;base64,${im.jpeg}`" :alt="events[im.kind]" fit="contain"
              :preview-src-list="cycle.images.map(v => `data:image/jpeg;base64,${v.jpeg}`)" :initial-index="idx" preview-teleported />
            <figcaption>{{ events[im.kind] }}<br />{{ time(im.sec) }}</figcaption>
          </figure>
        </div>
        <p v-if="!cycle.images.length">没有捕获足够的候选画面，请核对机位。</p>
        <p class="note">托盘只辅助分件。夹料不代表贴合到位，过程抽帧不代表已扣合或撕膜，扫码枪出现次数不代表读码次数。</p>
        <KeepAlive>
          <EyewearSteps v-if="cycle.steps" :key="`${report.id}-${cycle.id}`" :cycle="cycle" :busy="busy" @save="saveReview" />
        </KeepAlive>
        <ul v-if="cycle.defects.length" class="defects"><li v-for="item in cycle.defects" :key="item">{{ item }}</li></ul>
        <ul v-if="cycle.pending.length"><li v-for="item in cycle.pending" :key="item">{{ item }}</li></ul>
        <el-collapse>
          <el-collapse-item title="查看状态变化与标定信息" name="checks">
            <p v-for="side in sides" :key="side">{{ side === "left" ? "左侧" : "右侧" }}：{{ cycle.sides[side].transitions.map(t => `${time(t.sec)} ${states[t.state]}`).join(" → ") || "没有稳定状态" }}</p>
            <p>标定来源：{{ sourceName(report.config.reference_id) }} · 最低相关性 {{ report.config.min_correlation }} · 最大灰度差 {{ report.config.max_mean_difference }}</p>
            <p v-for="(box, key) in report.config.regions" :key="key">{{ key }}：{{ box?.join(", ") }}</p>
            <p v-if="report.standard_sha256">标准指纹：{{ report.standard_sha256 }}</p>
          </el-collapse-item>
        </el-collapse>
      </el-card>
    </template>
    <el-skeleton v-else-if="busy" :rows="5" animated />
    <el-button v-else-if="error" @click="refresh()">重新加载</el-button>
  </section>
</template>

<style scoped>
.trial { container-type: inline-size; font-size: 14px; color: var(--el-text-color-primary); line-height: 1.55; overflow-wrap: anywhere; }
.trial h3 { font-size: 19px; margin: 0 0 4px; }
.trial p { color: var(--el-text-color-regular); margin: 6px 0; }
.toolbar, .report-picker, .row, .section-title, .submit { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.toolbar, .row, .section-title { justify-content: space-between; }
.toolbar { margin: 4px 0 16px; }
.toolbar > div { flex: 1 1 310px; }
.report-picker { margin-bottom: 10px; }
.report-picker .el-select { flex: 1; min-width: min(220px, 100%); }
.context { margin-top: 12px; background: #fff7e8; color: #854d0e; border-radius: 6px; padding: 10px 14px; }
.cycles { display: flex; flex-wrap: wrap; gap: 10px; margin: 18px 0 12px; }
.cycles button { border: 1px solid var(--el-border-color); color: inherit; padding: 9px 14px; border-radius: 6px; background: white; cursor: pointer; font-size: inherit; }
.cycles button:hover, .cycles button[aria-pressed=true] { border-color: #2875ce; color: #155cae; background: #eff6ff; }
.cycles span { margin-left: 6px; font-variant-numeric: tabular-nums; }
.trial :deep(.el-card__header) { display: block; padding: 14px 18px; }
.facts { display: grid; grid-template-columns: repeat(auto-fit,minmax(88px,1fr)); gap: 12px; }
.facts span, .facts small, .submit span, .evidence-title span { display: block; color: var(--el-text-color-regular); }
.facts strong { font-size: 15px; }
.evidence-title { margin: 20px 0 10px; border-top: 1px solid var(--el-border-color-lighter); padding-top: 16px; }
.images { display: grid; grid-template-columns: repeat(auto-fit,minmax(132px,1fr)); gap: 10px; }
figure { margin: 0; min-width: 0; }
figcaption { text-align: center; font-size: 13px; line-height: 1.55; font-variant-numeric: tabular-nums; }
.el-image { width: 100%; height: 98px; background: #f2f4f7; border-radius: 4px; cursor: zoom-in; }
.trial .note { margin-top: 14px; }
ul { padding-left: 20px; margin: 10px 0 18px; }
.defects { color: #b42318; }
.trial :deep(.el-alert) { margin-bottom: 12px; }
fieldset { border: 0; margin: 0; padding: 0; min-width: 0; }
.fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(225px, 100%), 1fr)); gap: 0 18px; }
.fields label { display: grid; gap: 6px; }
input[type=file] { max-width: 100%; margin: 6px 0; }
.spaced, .submit, .section-title { margin-top: 18px; }
.section-title { border-top: 1px solid var(--el-border-color-lighter); padding-top: 12px; }
@container (min-width: 350px) and (max-width: 660px) {
  .facts { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@container (max-width: 349px) {
  .facts, .images { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
