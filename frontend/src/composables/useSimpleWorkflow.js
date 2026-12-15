import {computed} from 'vue'
export function toSimpleSummary(store){
  const s=store.status,detected=!!s.has_data&&!!s.has_detection&&!s.detection_outdated
  return {hasData:!!s.has_data,records:Number(s.rows||0),hasDetection:detected,
    warningPoints:detected?Number(s.black_spot_count||0):null,
    clusters:detected?(store.blackSpots?.result?.['聚类热点数']??store.blackSpots?.result?.['聚类详情']?.length??null):null,
    identity:s.data_identity?.kind==='synthetic'?'仿真示例':'来源待核验',
    detection:s.detection_outdated?'stale':store.loading?'loading':detected?'ready':'idle',
    ai:store.chatRunning?'loading':s.analysis_done?'ready':s.analysis_status==='partial'?'partial':s.analysis_status==='failed'?'failed':'idle'}
}
export const useSimpleWorkflow=store=>computed(()=>toSimpleSummary(store))
export function simpleStepTip(summary,step,{chatRunning=false,loading=false,hasKey=false}={}){
  if(chatRunning)return 'AI 正在核对本次作业。可在第 3 步查看进度，结束后再切换项目。'
  if(loading)return '正在处理本次数据，请稍候。'
  if(!summary.hasData)return step===0
    ?'第一次体验建议选 S04，点「载入样例并检测」。没有自己的监测表也可以先用仿真样例体验。'
    :'请回到第 1 步，先载入样例或上传监测表。'
  if(step===0)return `已载入 ${summary.records} 条记录。点击上方第 2 步查看检测，无需重复导入。`
  if(!summary.hasDetection)return (summary.detection==='stale'?'原检测已过期。':'')+'请在第 2 步运行基础筛查，再判断是否需要复测。'
  if(step===1)return (summary.warningPoints?'先选一个预警点，核对采样时间和原值。':'本次没有筛查预警。先检查缺测和趋势，不能据此断定全河达标。')+
    (hasKey?'可在第 3 步请 AI 解释。':'可跳过 AI，直接进入第 4 步。')
  if(step===2)return hasKey
    ?'点「让 AI 解释本次检测」准备问题，确认后发送。核对证据后再进入第 4 步。'
    :'未配置模型密钥，仍可在第 4 步手动安排复测。'
  return '先写下要验证的判断和可能推翻它的证据。保存计划后，展开下方项目管理保存本次作业。'
}
