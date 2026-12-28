<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { shadowApi, type ShadowDetail, type ShadowReview } from "@/api/completionCheck";
import { parseErrorMsg } from "@/utils/httpError";

const station = ref("");
const result = ref("");
const page = ref(1);
const size = 20;
const rows = ref<ShadowReview[]>([]);
const total = ref(0);
const loading = ref(false);
const failure = ref("");
const dialog = ref(false);
const detail = ref<ShadowDetail | null>(null);
const detailError = ref("");
const images = computed(() => detail.value?.images.map(s => `data:image/jpeg;base64,${s}`) ?? []);
const results = { PASS: "旁路通过", REVIEW: "待复核", NG: "异常" };
const receipts = { MATCH: "读码匹配", MISMATCH: "错码", REVIEW: "待核对" };
const sides: Record<string, string> = {
  verified: "已确认到位", unknown: "待确认", wrong_count: "数量异常", misplaced: "未到位",
};
let request = 0;
let selected = 0;

function times(values: number[]) {
  return values.length ? `${values.map(v => v.toFixed(1)).join("、")} 秒` : "未观察到";
}

function check(row: ShadowReview) {
  if (!row.standard_sha256 || !row.frames.some(f => f.left != null && f.right != null)) return "未评分";
  return row.final_check === "MATCH" ? "三帧一致" : "需复核";
}

async function query(next = 1) {
  const id = ++request;
  loading.value = true;
  failure.value = "";
  try {
    const { data } = await shadowApi.list({
      skip: (next - 1) * size, limit: size,
      station_code: station.value.trim() || undefined, result: result.value || undefined,
    });
    if (id !== request) return;
    rows.value = data.items;
    total.value = data.total;
    page.value = next;
  } catch (error) {
    if (id === request) failure.value = parseErrorMsg(error, "无法读取旁路记录");
  } finally {
    if (id === request) loading.value = false;
  }
}

async function open(id: number) {
  selected = id;
  detail.value = null;
  detailError.value = "";
  dialog.value = true;
  try {
    const { data } = await shadowApi.detail(id);
    if (selected === id) detail.value = data;
  } catch (error) {
    if (selected === id) detailError.value = parseErrorMsg(error, "无法加载复核证据");
  }
}

onMounted(() => query());
</script>

<template>
  <section class="shadow">
    <p class="note">仅用于离线复核，不参与生产统计或放行。所有时间从录像开始计算。</p>
    <el-form inline @submit.prevent="query()">
      <el-form-item label="工位">
        <el-input v-model="station" placeholder="工位编号" clearable style="width: 164px" />
      </el-form-item>
      <el-form-item label="结果">
        <el-select v-model="result" placeholder="全部" clearable style="width: 128px">
          <el-option v-for="(label, key) in results" :key="key" :value="key" :label="label" />
        </el-select>
      </el-form-item>
      <el-form-item>
        <el-button type="primary" native-type="submit" :loading="loading">查询</el-button>
        <el-button @click="station = ''; result = ''; query()">重置</el-button>
      </el-form-item>
    </el-form>
    <el-alert v-if="failure" :title="failure" type="error" :closable="false" />
    <template v-else>
      <el-table v-loading="loading" :data="rows" row-key="id" empty-text="没有匹配的旁路记录">
        <el-table-column label="工位 / 周期" min-width="146">
          <template #default="{ row }">{{ row.station_code }} · {{ row.cycle }}</template>
        </el-table-column>
        <el-table-column label="录像区间（秒）" min-width="130">
          <template #default="{ row }">{{ row.start.toFixed(1) }} – {{ row.end.toFixed(1) }}</template>
        </el-table-column>
        <el-table-column label="左侧 / 右侧" min-width="148">
          <template #default="{ row }">{{ sides[row.left] }} / {{ sides[row.right] }}</template>
        </el-table-column>
        <el-table-column label="成品比对" width="98">
          <template #default="{ row }">{{ check(row) }}</template>
        </el-table-column>
        <el-table-column label="扫码回执" width="98">
          <template #default="{ row }">{{ receipts[row.receipt as ShadowReview["receipt"]] }}</template>
        </el-table-column>
        <el-table-column label="结果" width="104">
          <template #default="{ row }">
            <el-tag :type="row.result === 'PASS' ? 'success' : row.result === 'NG' ? 'danger' : 'warning'">
              {{ results[row.result as ShadowReview["result"]] }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column fixed="right" width="86" label="操作">
          <template #default="{ row }"><el-button link type="primary" @click="open(row.id)">查看证据</el-button></template>
        </el-table-column>
      </el-table>
      <el-pagination class="pagination-bar" layout="total, prev, pager, next" :page-size="size"
        :total="total" :current-page="page" @current-change="query" />
    </template>

    <el-dialog v-model="dialog" title="装盘前复核" width="min(880px, 94vw)" top="5vh" destroy-on-close>
      <el-alert v-if="detailError" :title="detailError" type="error" :closable="false" />
      <div v-else-if="detail" class="evidence">
        <header>
          <strong>{{ detail.station_code }} · {{ detail.cycle }}</strong>
          <span>{{ detail.start }} – {{ detail.end }} 秒</span>
          <span v-if="detail.workorder_id">工单 {{ detail.workorder_id }}</span>
          <span>{{ results[detail.result] }} · 不放行</span>
        </header>
        <dl>
          <div><dt>左侧贴附</dt><dd>{{ sides[detail.left] }}</dd></div>
          <div><dt>右侧贴附</dt><dd>{{ sides[detail.right] }}</dd></div>
          <div><dt>成品比对</dt><dd>{{ check(detail) }}</dd></div>
          <div><dt>扫码回执</dt><dd>{{ receipts[detail.receipt] }}</dd></div>
        </dl>
        <p>夹料候选：{{ times(detail.patch_times) }}　 扫码枪动作：{{ times(detail.scan_times) }}
          <span v-if="detail.receipt_sec != null">　 回执：{{ detail.receipt_sec }} 秒</span>
        </p>
        <div class="photos" v-if="images.length">
          <figure v-for="(frame, index) in detail.frames" :key="frame.sec">
            <el-image :src="images[index]" :preview-src-list="images" :initial-index="index"
              preview-teleported fit="contain" :alt="`装盘前 ${frame.sec} 秒`" />
            <figcaption>{{ frame.sec.toFixed(1) }} 秒
              <span v-if="frame.left != null && frame.right != null">
                · 相关性 左 {{ frame.left.toFixed(2) }} / 右 {{ frame.right.toFixed(2) }}
              </span>
            </figcaption>
          </figure>
        </div>
        <p v-else>未取得装盘前画面</p>
        <ul v-if="detail.defects.length || detail.warnings.length">
          <li v-for="text in detail.defects" :key="text" class="defect">{{ text }}</li>
          <li v-for="text in detail.warnings" :key="text">{{ text }}</li>
        </ul>
        <video v-if="detail.video_url" :src="detail.video_url" controls muted playsinline preload="metadata" />
        <p v-else-if="detail.has_clip">视频暂时不可用，请检查存储服务。</p>
        <small>来源：{{ detail.same_as_reference ? "标定录像" : "回放录像" }} · SHA256 {{ detail.video_sha256.slice(0, 16) }}…</small>
      </div>
      <el-skeleton v-else :rows="5" animated />
    </el-dialog>
  </section>
</template>

<style scoped>
.note, small, dt, figcaption { color: var(--el-text-color-regular); }
.note { margin: 0 0 20px; line-height: 1.6; }
.evidence { display: grid; gap: 16px; line-height: 1.55; }
header { display: flex; flex-wrap: wrap; gap: 8px 20px; align-items: center; }
header strong { font-size: 17px; }
header span:last-child { margin-left: auto; font-weight: 600; }
dl, .photos { display: grid; gap: 12px; grid-template-columns: repeat(4, minmax(0, 1fr)); }
dl, dd, p, figure, ul { margin: 0; }
dl { padding: 14px 18px; background: var(--el-fill-color-light); border-radius: 6px; }
dd { font-size: 16px; font-weight: 600; margin-top: 4px; color: var(--el-text-color-primary); }
.photos { grid-template-columns: repeat(3, minmax(0, 1fr)); }
.el-image { width: 100%; aspect-ratio: 1.35; background: #131b26; border-radius: 4px; }
figcaption { font-size: 13px; text-align: center; }
ul { padding-left: 20px; }
.defect { color: var(--el-color-danger); }
video { width: 100%; max-height: 320px; background: #101720; border-radius: 4px; }
@media (max-width: 580px) {
  dl { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .photos { gap: 6px; }
  header span:last-child { margin-left: 0; }
}
</style>
