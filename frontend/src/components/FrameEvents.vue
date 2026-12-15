<script setup lang="ts">
import {computed, ref} from 'vue'

interface FrameEvent {
  frame: number
  seconds: number
  aligned: string
  nearest: number
  count: number
  kind: '两者均触发' | '仅暗色线索' | '仅传感器预警'
  ammonia: number | null
  oxygen: number | null
}
interface Props { events: FrameEvent[] }
const props: Readonly<Props> = defineProps<Props>()
const onlyConflicts = ref(false)
const conflicts = computed(() => props.events.filter(item => item.kind !== '两者均触发'))
const visible = computed(() => onlyConflicts.value ? conflicts.value : props.events)
</script>

<template>
  <details class="events">
    <summary>定位暗色线索与传感器预警（{{ events.length }} 帧）</summary>
    <p class="interp">按帧号在上方抽帧列表回看。浓度为窗口均值，时间差取最近有效采样的绝对值。重叠窗口可能重复使用同一记录，帧数不代表独立事件数。</p>
    <label><input type="checkbox" v-model="onlyConflicts" /> 只看不一致（{{ conflicts.length }} 帧）</label>
    <p v-if="!visible.length">当前没有不一致的帧。</p>
    <div v-else class="event-scroll" tabindex="0" role="region" aria-label="异常帧时间对照">
      <table>
        <thead><tr><th>视频位置</th><th>对照结果</th><th>对齐时间</th><th>最近时差</th><th>记录数</th><th>氨氮 mg/L</th><th>DO mg/L</th></tr></thead>
        <tbody><tr v-for="item in visible" :key="item.frame">
          <td>#{{ item.frame }} · {{ item.seconds }} s</td><td>{{ item.kind }}</td>
          <td>{{ item.aligned }}</td><td>{{ item.nearest }} s</td><td>{{ item.count }}</td>
          <td>{{ item.ammonia?.toFixed(3) ?? '—' }}</td><td>{{ item.oxygen?.toFixed(3) ?? '—' }}</td>
        </tr></tbody>
      </table>
    </div>
  </details>
</template>

<style scoped>
.events { margin: 16px 0; font-size: var(--font-label); }
.events summary { cursor: pointer; color: var(--c-accent); font-weight: 600; }
.event-scroll { max-height: 320px; overflow: auto; }
.events table { width: 100%; border-spacing: 0; white-space: nowrap; text-align: left; }
.events th, .events td { padding: 8px 10px; border-bottom: 1px solid var(--c-border); }
.events th { position: sticky; top: 0; background: var(--c-surface-2); }
</style>
