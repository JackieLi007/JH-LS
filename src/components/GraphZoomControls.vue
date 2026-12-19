<script setup lang="ts">
import type GraphCanvas from './GraphCanvas.vue'

defineProps<{ canvas?: InstanceType<typeof GraphCanvas>; fullscreen?: boolean }>()
defineEmits<{ close: [] }>()
</script>

<template>
  <span :class="fullscreen ? 'zoom-actions' : 'graph-zoom-tools'" role="group" aria-label="画布缩放">
    <button type="button" class="graph-zoom-btn" aria-label="缩小" @click.stop="canvas?.zoom(-1)">−</button>
    <button type="button" class="graph-zoom-value" title="居中并恢复 100%" @click.stop="canvas?.resetZoom()">
      {{ canvas?.zoomLabel ?? '100%' }}
    </button>
    <button type="button" class="graph-zoom-btn" aria-label="放大" @click.stop="canvas?.zoom(1)">+</button>
    <button type="button" class="graph-zoom-btn" :disabled="!canvas" @click="canvas?.centerGraph(true)">
      {{ fullscreen ? '适应窗口' : '全图' }}
    </button>
    <button v-if="fullscreen" type="button" class="zoom-close" autofocus @click="$emit('close')">关闭</button>
  </span>
</template>

<style scoped>
.graph-zoom-tools{padding:2px 6px;border-radius:999px;background:#eef5ff;border:1px solid #d7e3f2}
.graph-zoom-btn,.graph-zoom-value{border:0;border-radius:999px;background:#fff;color:#275aaf;font:inherit;font-weight:900;min-width:28px;height:26px;padding:0 9px;cursor:pointer;box-shadow:0 4px 12px rgba(33,83,174,.12)}
.graph-zoom-value{min-width:58px;color:#17355e}
.graph-zoom-btn:hover,.graph-zoom-value:hover{background:#dfeaff}
.zoom-actions {
  position: absolute;
  top: 12px;
  right: 12px;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px;
  border: 1px solid #d7e3f2;
  border-radius: 28px;
  background: #f4f8ff;
  box-shadow: 0 4px 16px rgba(28, 55, 102, .12);
}
.zoom-actions .graph-zoom-btn, .zoom-actions .graph-zoom-value { height: 36px; min-width: 36px; }
.zoom-close{border:0;border-radius:999px;background:linear-gradient(135deg,#2d82ff,#134db7);color:#fff;font-weight:900;padding:0 16px;min-height:38px;cursor:pointer;box-shadow:0 12px 24px rgba(29,89,193,.22)}
</style>
