import { init, use, type ComposeOption, type ECharts } from "echarts/core";
import { BarChart, LineChart, PieChart } from "echarts/charts";
import {
  GridComponent,
  LegendComponent,
  TitleComponent,
  TooltipComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import type { BarSeriesOption, LineSeriesOption, PieSeriesOption } from "echarts/charts";
import type {
  GridComponentOption,
  LegendComponentOption,
  TitleComponentOption,
  TooltipComponentOption,
} from "echarts/components";
import { onUnmounted, ref, type Ref } from "vue";

use([
  LineChart,
  BarChart,
  PieChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  TitleComponent,
  CanvasRenderer,
]);

export type ChartOption = ComposeOption<
  | LineSeriesOption
  | BarSeriesOption
  | PieSeriesOption
  | GridComponentOption
  | TooltipComponentOption
  | LegendComponentOption
  | TitleComponentOption
>;

export function useECharts(): {
  chartRef: Ref<HTMLDivElement | undefined>;
  setOption: (option: ChartOption | Record<string, unknown>) => void;
  resize: () => void;
} {
  const chartRef = ref<HTMLDivElement>();
  let chart: ECharts | null = null;
  let observer: ResizeObserver | null = null;
  let frame = 0;

  const resize = () => {
    chart?.resize();
  };

  const scheduleResize = () => {
    if (frame) cancelAnimationFrame(frame);
    frame = requestAnimationFrame(() => {
      frame = 0;
      resize();
    });
  };

  const ensure = () => {
    if (!chartRef.value) return;
    if (!chart) {
      chart = init(chartRef.value);
    }
    if (!observer && typeof ResizeObserver !== "undefined") {
      observer = new ResizeObserver(() => scheduleResize());
      observer.observe(chartRef.value);
    }
  };

  const setOption = (option: ChartOption | Record<string, unknown>) => {
    ensure();
    chart?.setOption(option, true);
  };

  onUnmounted(() => {
    if (frame) cancelAnimationFrame(frame);
    observer?.disconnect();
    observer = null;
    chart?.dispose();
    chart = null;
  });

  return { chartRef, setOption, resize };
}
