<script setup lang="ts">
defineProps<{
  sourceLabel: "本站实时视频" | "本站快照（更新时间）" | "画面来源待核对" | "暂无本站画面" | string;
  updatedAt?: string;
}>();
</script>

<template>
  <figure class="media-stage">
    <figcaption class="media-stage__badge">
      {{ sourceLabel }}<template v-if="updatedAt"> · {{ updatedAt }}</template>
    </figcaption>
    <div class="media-stage__frame">
      <slot />
    </div>
  </figure>
</template>

<style scoped>
.media-stage {
  position: relative;
  margin: 0;
  background: var(--sop-stage-bg);
  border-radius: var(--sop-radius-panel);
  overflow: hidden;
  min-height: 240px;
}

.media-stage__badge {
  position: absolute;
  top: 10px;
  right: 10px;
  z-index: 2;
  padding: 4px 8px;
  border-radius: 4px;
  background: rgba(16, 25, 35, 0.82);
  color: #e8f1fb;
  font-size: 12px;
}

.media-stage__frame {
  display: grid;
  place-items: center;
  min-height: 240px;
  padding: 12px;
}

.media-stage__frame :deep(img),
.media-stage__frame :deep(video),
.media-stage__frame :deep(canvas) {
  max-width: 100%;
  max-height: 100%;
  width: auto;
  height: auto;
  object-fit: contain;
}
</style>
