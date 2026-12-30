<script setup lang="ts">
import { ref, onMounted } from "vue";
import { useRoute } from "vue-router";
import { ElMessage } from "element-plus";
import { replayApi, type VideoClip } from "@/api/replay";
import VideoPlayer from "@/components/VideoPlayer.vue";
import { parseErrorMsg } from "@/utils/httpError";
import { formatDateTime } from "@/utils/date";
import PageShell from "@/components/system/PageShell.vue";
import MediaStage from "@/components/system/MediaStage.vue";
import FilterToolbar from "@/components/system/FilterToolbar.vue";
import DataPanel from "@/components/system/DataPanel.vue";

const clips = ref<VideoClip[]>([]);
const total = ref(0);
const failure = ref("");
let request = 0;
const loading = ref(false);
const selectedClip = ref<VideoClip | null>(null);
const showPlayer = ref(false);
const alertLookup = ref("");
const route = useRoute();

const filters = ref({
  sn: "",
  station_code: "",
  event_type: "",
  dateRange: null as [string, string] | null,
});
const pagination = ref({ skip: 0, limit: 20 });

async function loadClips() {
  const current = ++request;
  failure.value = "";
  loading.value = true;
  try {
    const params: Record<string, unknown> = { ...pagination.value };
    if (filters.value.sn) params.sn = filters.value.sn;
    if (filters.value.station_code.trim()) params.station_code = filters.value.station_code.trim();
    if (filters.value.event_type) params.event_type = filters.value.event_type;
    if (filters.value.dateRange?.length === 2) {
      params.date_from = filters.value.dateRange[0];
      params.date_to = filters.value.dateRange[1];
    }
    const { data } = await replayApi.listClips(params as Parameters<typeof replayApi.listClips>[0]);
    if (current !== request) return;
    clips.value = data.items;
    total.value = data.total;
    locateAlertClip();
  } catch (e: unknown) {
    if (current !== request) return;
    clips.value = [];
    total.value = 0;
    failure.value = parseErrorMsg(e, "加载视频列表失败");
  } finally {
    if (current === request) loading.value = false;
  }
}

function playClip(clip: VideoClip) {
  if (!clip.video_url) {
    ElMessage.warning("该记录无视频文件");
    return;
  }
  selectedClip.value = clip;
  showPlayer.value = true;
}

function locateAlertClip() {
  const raw = typeof route.query.alert === "string" ? route.query.alert : "";
  if (!raw) {
    alertLookup.value = "";
    return;
  }
  const target = `alert-${raw}`;
  const found = clips.value.find((clip) => clip.id === target);
  if (found) {
    alertLookup.value = "";
    playClip(found);
    return;
  }
  alertLookup.value = pagination.value.skip + pagination.value.limit < total.value
    ? "本页未找到对应报警录像"
    : "本页未找到对应报警录像，且已到最后一页";
}

function continueAlertLookup() {
  if (pagination.value.skip + pagination.value.limit >= total.value) return;
  pagination.value.skip += pagination.value.limit;
  void loadClips();
}

function clipTypeLabel(clip: VideoClip): string {
  if (clip.type === "step") return `步骤 ${clip.step_index}: ${clip.step_name || ""}`;
  return `报警 ${clip.alert_type}: ${clip.message || ""}`;
}

function resultTagType(result: string | undefined): "" | "success" | "warning" | "danger" | "info" {
  switch (result) {
    case "OK": return "success";
    case "NG": return "danger";
    case "SKIP": return "warning";
    case "OVERRIDE": return "info";
    default: return "";
  }
}

function handleSearch() {
  pagination.value.skip = 0;
  loadClips();
}

function handleReset() {
  filters.value = { sn: "", station_code: "", event_type: "", dateRange: null };
  pagination.value = { skip: 0, limit: 20 };
  loadClips();
}

onMounted(() => {
  if (typeof route.query.alert === "string") filters.value.event_type = "alert";
  void loadClips();
});
</script>

<template>
  <PageShell title="视频回放" scope-label="按片段编号精确匹配，不按相近时间盲配">
    <template #actions>
      <router-link to="/completion-check?view=shadow" class="shadow-link">查看眼镜旁路短片 →</router-link>
      <router-link to="/workflow" class="shadow-link">通用工艺旁路回放 →</router-link>
    </template>
    <p v-if="alertLookup">
      {{ alertLookup }}
      <el-button v-if="pagination.skip + pagination.limit < total" @click="continueAlertLookup">继续查询下一页</el-button>
      <router-link to="/alerts">返回报警列表</router-link>
    </p>

    <FilterToolbar
      :active-count="[filters.sn, filters.station_code, filters.event_type, filters.dateRange].filter(Boolean).length"
      @search="handleSearch"
      @clear="handleReset"
    >
      <el-input v-model="filters.sn" placeholder="工单 SN" clearable class="filter-sn" />
      <el-input v-model="filters.station_code" placeholder="工位编号" clearable class="filter-station" />
      <el-select v-model="filters.event_type" clearable placeholder="类型" class="filter-type">
        <el-option label="步骤视频" value="step" />
        <el-option label="报警视频" value="alert" />
      </el-select>
      <el-date-picker
        v-model="filters.dateRange"
        type="daterange"
        range-separator="至"
        start-placeholder="开始"
        end-placeholder="结束"
        value-format="YYYY-MM-DDTHH:mm:ss"
        class="filter-range"
      />
    </FilterToolbar>

    <DataPanel title="回放片段" :loading="loading" :empty="!loading && clips.length === 0 && !failure" empty-title="暂无视频记录">
      <div class="clip-grid">
        <button v-for="clip in clips" :key="clip.id" type="button" class="clip-card" @click="playClip(clip)">
          <div class="clip-thumb">
            <img
              v-if="clip.snapshot_url"
              :src="clip.snapshot_url"
              :alt="`${clipTypeLabel(clip)} 缩略图`"
              loading="lazy"
            />
            <div v-else class="clip-thumb__empty" aria-hidden="true">▶</div>
            <el-tag :type="clip.type === 'alert' ? 'danger' : 'primary'" size="small" class="clip-tag is-left">
              {{ clip.type === "step" ? "步骤" : "报警" }}
            </el-tag>
            <el-tag v-if="clip.result" :type="resultTagType(clip.result)" size="small" class="clip-tag is-right">
              {{ clip.result }}
            </el-tag>
          </div>
          <div class="clip-meta">
            <div class="clip-title">{{ clipTypeLabel(clip) }}</div>
            <div class="clip-sub">
              <span v-if="clip.sn">SN: {{ clip.sn }}</span>
              <span v-if="clip.station_code"> | {{ clip.station_code }}</span>
            </div>
            <div class="clip-time">{{ formatDateTime(clip.created_at) }}</div>
          </div>
        </button>
      </div>
    </DataPanel>

    <el-alert v-if="failure" :title="failure" type="error" :closable="false" />

    <!-- 分页 -->
    <div v-if="clips.length > 0" class="pagination-bar">
      <el-button :disabled="pagination.skip === 0" @click="pagination.skip = Math.max(0, pagination.skip - pagination.limit); loadClips()">
        上一页
      </el-button>
      <span class="page-info">
        第 {{ Math.floor(pagination.skip / pagination.limit) + 1 }} 页 · 共 {{ total }} 条
      </span>
      <el-button :disabled="pagination.skip + pagination.limit >= total" @click="pagination.skip += pagination.limit; loadClips()">
        下一页
      </el-button>
    </div>

    <!-- 视频播放对话框 -->
    <el-dialog v-model="showPlayer" :title="selectedClip ? clipTypeLabel(selectedClip) : '视频回放'" width="720px" destroy-on-close>
      <MediaStage source-label="画面来源待核对">
        <VideoPlayer v-if="selectedClip?.video_url" :src="selectedClip.video_url" />
      </MediaStage>
      <div class="player-meta">
        <p v-if="selectedClip?.sn"><strong>工单:</strong> {{ selectedClip.sn }}</p>
        <p v-if="selectedClip?.station_code"><strong>工位:</strong> {{ selectedClip.station_code }}</p>
        <p><strong>时间:</strong> {{ formatDateTime(selectedClip?.created_at) }}</p>
        <p v-if="selectedClip?.type === 'alert'">
          <strong>报警:</strong> {{ selectedClip.alert_type }} / {{ selectedClip.severity }} — {{ selectedClip.message }}
        </p>
      </div>
    </el-dialog>
  </PageShell>
</template>

<style scoped>
.shadow-link { color: var(--sop-primary); font-size: 14px; text-underline-offset: 4px; }
.shadow-link:hover { text-decoration: underline; }
.filter-sn { width: 160px; }
.filter-station, .filter-type { width: 120px; }
.filter-range { width: 280px; }
.clip-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 16px; padding: 16px; }
.clip-card { padding: 0; border: 1px solid var(--sop-border); border-radius: var(--sop-radius-panel); background: var(--sop-bg-panel); text-align: left; cursor: pointer; overflow: hidden; }
.clip-thumb { position: relative; height: 160px; background: var(--sop-stage-bg); display: flex; align-items: center; justify-content: center; color: var(--sop-bg-panel); }
.clip-thumb img { width: 100%; height: 100%; object-fit: cover; }
.clip-thumb__empty { font-size: 48px; opacity: 0.3; }
.clip-tag { position: absolute; top: 8px; }
.clip-tag.is-left { left: 8px; }
.clip-tag.is-right { right: 8px; }
.clip-meta { padding: 12px; }
.clip-title { font-size: 14px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.clip-sub, .clip-time, .player-meta { font-size: 12px; color: var(--sop-text-secondary); margin-top: 4px; }
.player-meta { margin-top: 12px; font-size: 13px; }
</style>
