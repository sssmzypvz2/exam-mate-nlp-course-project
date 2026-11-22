import type { AnalysisJob } from './types';
const stages: Record<string,string> = {PARSING:'读取文件内容',OCR:'识别图片文字',CHUNKING:'准备分析片段',EXTRACTING:'提取候选知识点',EMBEDDING:'建立证据索引',PUBLISHING:'整理课程范围',COMPLETE:'分析完成',FAILED:'分析未完成'};
const units: Record<string,string> = {page:'页',pages:'页',slide:'张幻灯片',slides:'张幻灯片',chunk:'个片段',chunks:'个片段',image:'张图片',images:'张图片',request:'次识别请求',requests:'次识别请求',batch:'批',batches:'批'};
type ProgressEvent = NonNullable<AnalysisJob['progress']>['events'][number];
export function describeProgressEvent(progress: ProgressEvent) {
  const unit = progress.unit ? units[progress.unit] || progress.unit : '';
  const hasCurrent = progress.current !== null && Number.isFinite(progress.current) && progress.current >= 0;
  const hasTotal = progress.total !== null && Number.isFinite(progress.total) && progress.total > 0;
  const count = hasCurrent ? hasTotal ? `${progress.current} / ${progress.total} ${unit}`.trim() : `当前计数 ${progress.current} ${unit}`.trim() : '';
  return {label:stages[progress.stage] || '正在处理', detail:progress.message, count, updatedAt:progress.updated_at};
}
export function progressEntries(job: AnalysisJob) {
  return (job.progress?.events || []).map((event,index) => ({event,index}))
    .sort((left,right) => Date.parse(left.event.updated_at) - Date.parse(right.event.updated_at) || left.index - right.index)
    .slice(-30).map(item => item.event);
}
export function describeJob(job: AnalysisJob) {
  if (job.status === 'QUEUED') return {label:'等待分析', detail:'已进入队列，等待后台处理。', count:'', updatedAt:job.updated_at};
  if (job.status === 'SUCCEEDED') return {label:'分析完成', detail:job.warnings.length ? '候选知识点已更新，部分内容需要对照原文核实。' : '候选知识点与来源已更新。', count:'', updatedAt:job.updated_at};
  if (job.status === 'FAILED') return {label:'分析未完成', detail:'请查看提取提醒，或重试分析。', count:'', updatedAt:job.updated_at};
  const progress = job.progress;
  if (!progress) return {label:'正在分析', detail:'后台正在处理。这项较早开始的任务暂未记录细分进度。', count:'', updatedAt:job.updated_at};
  const result = describeProgressEvent(progress);
  return {...result, detail:result.detail || '后台正在处理，页面会自动更新。', updatedAt:result.updatedAt || job.updated_at};
}
