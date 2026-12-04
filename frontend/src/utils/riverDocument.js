/** 导出河道分析报告时的安全文件名；不把用户输入直接带进下载路径。 */
export function riverDocumentFilename(name, date = new Date()) {
  const raw = String(name || '河道').normalize('NFC')
  const clean = raw
    .replace(/[\\/:*?"<>|\r\n\t]+/g, '_')
    .replace(/^[ ._]+|[ ._]+$/g, '')
    .slice(0, 40) || '河道'
  const pad = (value) => String(value).padStart(2, '0')
  const stamp = `${date.getFullYear()}${pad(date.getMonth() + 1)}${pad(date.getDate())}`
  return `河道分析报告_${clean}_${stamp}.docx`
}
