<script setup>
import { onBeforeUnmount, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import WorkspaceShell from './WorkspaceShell.vue'
import { TEXT_SIZE_KEY, applyTextSize, normalizeTextSize } from './utils/textSize'

const route = useRoute()
// 大字模式跨外壳记忆：简易版/专业版切换头重建时也按已保存偏好显示。
const onStorage = (event) => {
  if (event.key === TEXT_SIZE_KEY && event.newValue) applyTextSize(normalizeTextSize(event.newValue), { storage: null })
}
onMounted(() => {
  applyTextSize(normalizeTextSize(window.localStorage.getItem(TEXT_SIZE_KEY)), { storage: null })
  window.addEventListener('storage', onStorage)
})
onBeforeUnmount(() => window.removeEventListener('storage', onStorage))
</script>

<template>
  <RouterView v-if="route.name === 'welcome'" />
  <WorkspaceShell v-else-if="route.name" />
</template>
