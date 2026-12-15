<script setup>
import {computed,ref,watch} from 'vue'
import {useRoute} from 'vue-router'
import {useSessionStore} from '../stores/session'
import {guides,nextAction} from '../utils/jobGuide'
const store=useSessionStore(), route=useRoute(), panel=ref(null)
const emit=defineEmits(['go'])
const action=computed(()=>nextAction(store.status,store.chatRunning,store.config.keys.deepseek))
const here=computed(()=>guides.find(([,path])=>path===route.path+route.hash))
const blocked=computed(()=>!store.ready||store.loading||store.switchingProject)
const groups=[
  ['查一处异常',guides.slice(0,3)],
  ['追查来源与推演扩散',guides.slice(3,7)],
  ['复核、复测与交付',guides.slice(7,10)],
  ['视频、资料与模型验证',guides.slice(10)]
]
watch(()=>store.workspaceRevision,()=>panel.value?.close())
function go(target){panel.value?.close();emit('go',target)}
</script>
<template>
  <button type="button" class="launch" aria-haspopup="dialog" @click="panel.showModal()">操作指引</button>
  <dialog ref="panel" aria-labelledby="job-title" @click.self="panel.close()">
    <div class="sheet">
      <header><h2 id="job-title">本次作业</h2><button autofocus @click="panel.close()">关闭</button></header>
      <p>{{store.projectState.current?.name || '临时会话'}} · {{store.status.rows || 0}} 条记录
        <span v-if="store.status.has_data"> · {{store.status.data_identity?.kind==='synthetic'?'仿真示例':'来源待核验'}}</span></p>
      <section v-if="here"><strong>当前页 · {{here[0]}}</strong><p>{{here[2]}}</p></section>
      <section class="next" aria-live="polite">
        <strong>{{blocked?'正在同步本次作业…':action[0]}}</strong>
        <template v-if="!blocked"><p>{{action[1]}}</p><button @click="go(action[3])">{{action[2]}} →</button></template>
      </section>
      <p>初次体验可先完成导入、筛查和地图查证。其他步骤按需选择。</p>
      <details v-for="[title,entries] in groups" :key="title">
        <summary>{{title}}</summary>
        <div v-for="[name,path,hint] in entries" :key="path">
          <button :disabled="blocked" @click="go(path)">{{name}} →</button><p>{{hint}}</p>
        </div>
      </details>
    </div>
  </dialog>
</template>
<style scoped>
button{color:var(--c-accent);background:transparent;border:1px solid var(--c-border);border-radius:8px;padding:7px 11px;font:inherit;cursor:pointer}
.launch{white-space:nowrap;font-size:var(--font-label);min-height:38px}
dialog{margin:auto;padding:0;width:min(520px,94vw);max-height:85dvh;background:var(--c-surface);color:var(--c-ink);border:1px solid var(--c-border);border-radius:16px;line-height:1.65;overscroll-behavior:contain}
dialog::backdrop{background:#04121baf}
.sheet{padding:0 20px 20px}
header{position:sticky;top:0;display:flex;justify-content:space-between;align-items:center;background:var(--c-surface);padding:14px 0}
h2{margin:0;font-size:20px}p{margin:6px 0 12px;color:var(--c-sub)}
.next{background:var(--c-surface-2);padding:15px;border-radius:10px;margin:12px 0}
.next button{background:var(--c-accent);color:#092330;font-weight:600}
details{border-top:1px solid var(--c-border);padding:10px 0}summary{cursor:pointer}
details>div{margin-top:12px}
@media(max-width:600px){.launch{padding:5px 7px}}
</style>
