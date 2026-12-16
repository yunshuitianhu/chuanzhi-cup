// 每次从当前会话读取进度。访问过页面不代表完成作业。
export function nextAction(status, running, hasKey) {
  if (running) return ['等待本轮分析', '可查看已调用的工具，结束前不要重复提交。', '查看进度', '/chat#agent-progress']
  if (!status.has_data) return ['先载入一份数据', '第一次体验可选 S04 仿真示例，点「载入并检测」。有自己的表格时选择 CSV 或 Excel。', '打开数据与示例', 'data']
  if (status.detection_outdated || !status.has_detection) return [
    status.detection_outdated ? '筛查依据已变化' : '先检查异常点',
    '运行黑臭筛查。完成后看预警数和缺测情况，零预警也是有效结果。', '去筛查', '/tech#black-spot-detect']
  if (status.analysis_status === 'failed' || status.analysis_status === 'partial')
    return ['分析未完整结束', '先核对失败提示和已完成的工具。已有筛查结果仍可在图表中查看。', '查看分析记录', '/chat']
  if (status.analysis_done && status.analysis_status !== 'stale')
    return ['把判断变成复测计划', '先核对报告证据，再写下支持与反对依据、上下游采样点和复测时间。', '打开排查任务', 'tasks']
  if (!status.black_spot_count)
    return ['本次没有筛查预警', '先看缺测、质控标记和时间趋势。无需强行寻找污染源。', '看时间趋势', '/charts#time-series']
  return ['核对预警位置与时间', '点地图上的采样记录，核对同一时间的氨氮、溶解氧和质控标记。' +
    (hasKey ? '可选中记录追问 AI。' : '没有模型密钥也能看原始记录。'), '查看采样地图', '/charts#trace-map']
}

/** 简易版把可在四步内完成的目标折叠到对应步骤；没有对应步骤时仍进入专业页。 */
export function simpleStepFor(target) {
  if (target === 'data') return 0
  if (['/tech#black-spot-detect', '/charts#time-series', '/charts#trace-map'].includes(target)) return 1
  if (['/chat', '/chat#agent-progress'].includes(target)) return 2
  if (target === 'tasks') return 3
  return null
}

export const guides = [
  ['导入与筛查','data','选择样例或上传监测表。确认记录数、起止时间和数据来源。'],
  ['异常筛查','/tech#black-spot-detect','运行筛查，区分预警点数和热点数。质控异常需另行核实。'],
  ['地图查证','/charts#trace-map','点选色带上的记录，重合位置按时间切换。没有坐标时改看时间趋势。'],
  ['排查来源','/tech#multi-source-trace','核对搜索中心和范围，再查周边。查看支持依据与缺口，确认排口连接后才能换算沿参考线位置。仿真不关联真实企业。'],
  ['配置河道','/river#river-parameters','先核对河道长度、流向与参数来源。没有实测参数时只做假设推演。'],
  ['计算水流','/river#river-hydrodynamics','依次初始化河道、运行恒定流。确认流量与下游水位，再设置排放。'],
  ['比较排放位置','/river#river-pollution','模拟一次排放，保存参考线与模拟开始时间。输入不同排放位置及误差容限，对比零负荷；多组符合就保留分歧。'],
  ['AI 复核','/chat','先选择一条记录或一组情景，再核对问题并发送。展开回答下方的证据，检查哪些是观测、哪些是假设。'],
  ['安排复测','tasks','填写待核实假设、反对依据和复测计划，保存任务。只有取得新观测后才做人工复核。'],
  ['导出分析','/tech#river-document','检查数据版本和情景参数，再导出文档。临时情景比较结果请单独记录。'],
  ['视频核证','/charts#video-quality','有视频时核实水面区域、时间偏移与窗口，运行交叉印证，优先回看不一致的帧。'],
  ['治理案例','/tech#rag-search','输入河段问题，展开原文片段核对对象和单位。历史案例仅供参考。'],
  ['国控站点','/tech#station-query','核实站点位置、数据日期和来源，再判断能否与走航时段对照。'],
  ['统计概览','/tech#data-overview','检查有效记录、均值和极值，再回到原始记录复查异常。'],
  ['正向试算验证','/tech#water-quality-grid','给定条件和源强推出浓度变化，查看网格细分与误差对照。这是离线数值验证。'],
  ['单源反推验证','/tech#single-source-validation','由观测反推可能的源位与负荷，对照受控案例的通过条件和拒绝原因，不能套用到当前河流。'],
]
