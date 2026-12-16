<script setup>
import { onBeforeUnmount, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import WorkspaceShell from './WorkspaceShell.vue'
import { TEXT_SIZE_KEY, applyTextSize, normalizeTextSize } from './utils/textSize'
import { useSessionStore } from './stores/session'

const route = useRoute()
const session = useSessionStore()
// 大字模式跨外壳记忆：简易版/专业版切换头重建时也按已保存偏好显示。
const onStorage = (event) => {
  if (event.key === TEXT_SIZE_KEY && event.newValue) applyTextSize(normalizeTextSize(event.newValue), { storage: null })
}
onMounted(() => {
  applyTextSize(normalizeTextSize(window.localStorage.getItem(TEXT_SIZE_KEY)), { storage: null })
  // 页面刷新/重新进入：内存中的同批对照令牌已不可复用，仅标记失效供第4步提示；不改数据、不自动计算。
  session.markComparisonExpired()
  window.addEventListener('storage', onStorage)
})
onBeforeUnmount(() => window.removeEventListener('storage', onStorage))
</script>

<template>
  <RouterView v-if="route.name === 'welcome'" />
  <WorkspaceShell v-else-if="route.name" />
</template>
