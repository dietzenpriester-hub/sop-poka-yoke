<script setup lang="ts">
import { ref, onMounted, watch } from "vue";
import { ElMessage } from "element-plus";
import { useECharts } from "@/composables/useECharts";
import { reportApi, type ReportSummary } from "@/api/report";
import PageShell from "@/components/system/PageShell.vue";
import MetricStrip from "@/components/system/MetricStrip.vue";
import DataPanel from "@/components/system/DataPanel.vue";

const days = ref(7);
const summary = ref<ReportSummary | null>(null);
const loading = ref(false);
const trendError = ref("");
const alertError = ref("");
const stationError = ref("");
const sampleEmpty = ref(false);
let requestSeq = 0;

const { chartRef: trendChartRef, setOption: setTrendOption } = useECharts();
const { chartRef: alertChartRef, setOption: setAlertOption } = useECharts();
const { chartRef: stationChartRef, setOption: setStationOption } = useECharts();

function sopToken(name: string, fallback: string): string {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return value || fallback;
}

async function loadData() {
  const seq = ++requestSeq;
  loading.value = true;
  trendError.value = "";
  alertError.value = "";
  stationError.value = "";
  try {
    const results = await Promise.allSettled([
      reportApi.summary(days.value),
      reportApi.dailyTrend(days.value),
      reportApi.alertDistribution(days.value),
      reportApi.stationComparison(days.value),
    ]);
    if (seq !== requestSeq) return;

    const [sumRes, trendRes, alertRes, stationRes] = results;

    if (sumRes.status === "fulfilled") {
      summary.value = sumRes.value.data;
      sampleEmpty.value = (sumRes.value.data.ok_count + sumRes.value.data.ng_count) === 0;
    }

    if (trendRes.status === "rejected") trendError.value = "趋势图加载失败";
    if (alertRes.status === "rejected") alertError.value = "报警分布加载失败";
    if (stationRes.status === "rejected") stationError.value = "工位对比加载失败";

    if (trendRes.status === "fulfilled") {
      const td = trendRes.value.data;
      const samples = [...td.ok, ...td.ng, ...td.skip, ...td.override].reduce((sum, n) => sum + n, 0);
      sampleEmpty.value = samples === 0;
      setTrendOption({
      title: { text: `步骤结果趋势（近 ${days.value} 天）`, left: "center" },
      tooltip: { trigger: "axis" },
      legend: { bottom: 0 },
      grid: { left: 60, right: 30, bottom: 40 },
      xAxis: { type: "category", data: td.dates },
      yAxis: { type: "value", name: "次数" },
      series: [
        { name: "OK", type: "bar", stack: "total", data: td.ok, color: sopToken("--sop-ok", "#056951") },
        { name: "NG", type: "bar", stack: "total", data: td.ng, color: sopToken("--sop-ng", "#b5273d") },
        { name: "SKIP", type: "bar", stack: "total", data: td.skip, color: sopToken("--sop-neutral", "#475569") },
        { name: "OVERRIDE", type: "bar", stack: "total", data: td.override, color: sopToken("--sop-review", "#924500") },
      ],
    });
    }

    if (alertRes.status === "fulfilled") {
      setAlertOption({
        title: { text: "报警类型分布", left: "center" },
        tooltip: { trigger: "item", formatter: "{b}: {c} ({d}%)" },
        legend: { bottom: 0 },
        series: [{
          type: "pie",
          radius: ["40%", "70%"],
          data: alertRes.value.data.items,
          emphasis: { itemStyle: { shadowBlur: 10, shadowOffsetX: 0, shadowColor: "rgba(21, 35, 52, 0.28)" } },
        }],
      });
    }

    if (stationRes.status === "fulfilled") {
      const sd = stationRes.value.data;
      setStationOption({
        title: { text: "工位报警对比", left: "center" },
        tooltip: { trigger: "axis" },
        grid: { left: 80, right: 30, bottom: 40 },
        xAxis: { type: "category", data: sd.stations, axisLabel: { rotate: 30 } },
        yAxis: { type: "value", name: "报警数" },
        series: [
          { name: "报警数", type: "bar", data: sd.alert_counts, color: sopToken("--sop-ng", "#b5273d") },
        ],
      });
    }

    const failed = results.filter((r) => r.status === "rejected").length;
    if (failed > 0) ElMessage.warning(`${failed} 个报表接口加载失败`);
  } finally {
    if (seq === requestSeq) loading.value = false;
  }
}

onMounted(() => loadData());
watch(days, () => loadData());
</script>

<template>
  <PageShell title="统计报表" scope-label="步骤结果含 OK / NG / SKIP / OVERRIDE">
    <template #actions>
      <el-radio-group v-model="days" size="small">
        <el-radio-button :value="7">近 7 天</el-radio-button>
        <el-radio-button :value="14">近 14 天</el-radio-button>
        <el-radio-button :value="30">近 30 天</el-radio-button>
      </el-radio-group>
    </template>
    <MetricStrip
      :items="[
        { key: 'rate', label: '合格率', value: !summary ? '未获取' : sampleEmpty ? '暂无样本' : `${summary.ok_rate}%` },
        { key: 'orders', label: '工单数', value: summary ? String(summary.total_orders) : '未获取', hint: summary ? `完成 ${summary.done_orders}` : '' },
        { key: 'ng', label: 'NG 次数', value: summary ? String(summary.ng_count) : '未获取', tone: 'ng' },
        { key: 'alert', label: '报警数', value: summary ? String(summary.alert_count) : '未获取', tone: 'review' },
      ]"
    />
    <p>文字摘要：OK {{ summary?.ok_count ?? "未获取" }} · NG {{ summary?.ng_count ?? "未获取" }} · 合格率 {{ !summary ? "未获取" : sampleEmpty ? "暂无样本" : `${summary.ok_rate}%` }}</p>
    <DataPanel title="合格率趋势">
      <p v-if="trendError">{{ trendError }} <el-button @click="loadData">重试</el-button></p>
      <div ref="trendChartRef" class="chart chart-lg" />
    </DataPanel>
    <div class="report-grid">
      <DataPanel title="报警分布">
        <p v-if="alertError">{{ alertError }} <el-button @click="loadData">重试</el-button></p>
        <div ref="alertChartRef" class="chart" />
      </DataPanel>
      <DataPanel title="工位对比">
        <p v-if="stationError">{{ stationError }} <el-button @click="loadData">重试</el-button></p>
        <div ref="stationChartRef" class="chart" />
      </DataPanel>
    </div>
  </PageShell>
</template>

<style scoped>
.report-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px;
}
.chart { width: 100%; height: 340px; }
.chart-lg { height: 360px; }
@media (max-width: 900px) {
  .report-grid { grid-template-columns: 1fr; }
}
</style>
