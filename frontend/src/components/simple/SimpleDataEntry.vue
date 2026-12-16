<script setup>
import {ref,onMounted,watch} from 'vue'
import {useRoute} from 'vue-router'
import {useSessionStore} from '../../stores/session'
const store=useSessionStore(),file=ref(null),sample=ref(''),error=ref(''),note=ref('')
// 首页“用 S04 仿真样例体验”只预选，不自动载入、不覆盖现有作业。
const route=useRoute()
const preselect=typeof route?.query?.sample==='string'&&/^S\d{2}$/.test(route.query.sample)?route.query.sample:''
if(preselect)note.value=`已预选 ${preselect} 仿真样例（尚未载入）；点击“载入样例并检测”后会在新演示项目中载入，当前已保存作业不受影响。`

const emit=defineEmits(['done'])
function applyPreselect(){if(preselect&&store.sampleCatalog.some(s=>s.id===preselect)&&!sample.value)sample.value=preselect}
onMounted(()=>{store.loadSamples().then(applyPreselect).catch(e=>{error.value=e.message})})
watch(()=>store.sampleCatalog,applyPreselect)
async function run(action){error.value='';try{await action();emit('done')}catch(e){error.value=e.message}}
</script>
<template><div><h2>从一张监测表开始</h2><p>上传走航监测表，或载入仿真样例开始。样例由模拟生成，不代表现实河道污染事实。</p><p v-if="preselect && !store.status.hasData" class="preselect-note" role="status">已预选 {{preselect}} 仿真样例（尚未自动载入）：点击“载入样例并检测”后在新演示项目中载入，不会覆盖已保存作业；也可改为上传自己的数据。</p><label>仿真样例<select v-model="sample"><option value="" disabled>请选择样例</option><option v-for="s in store.sampleCatalog" :key="s.id" :value="s.id">{{s.title}}</option></select></label><button class="simple-primary" :disabled="!sample||store.loading||store.chatRunning" @click="run(()=>store.loadSample(sample,true))">载入样例并检测</button><details><summary>上传自己的 CSV / Excel</summary><label>监测数据文件<input type="file" accept=".csv,.xlsx,.xls" @change="file=$event.target.files?.[0]||null" /></label><button :disabled="!file||store.loading||store.chatRunning" @click="run(()=>store.uploadData(file))">上传并读取</button></details><p v-if="store.loading" role="status">正在读取和处理数据…</p><p v-if="error" role="alert">{{error}}</p><p v-if="store.status.has_data">已加载：{{store.status.data_filename}} · {{store.status.rows}} 条</p></div></template>
<style scoped>.preselect-note{border-left:3px solid var(--c-accent);padding:4px 12px;color:var(--c-ink)}</style>
