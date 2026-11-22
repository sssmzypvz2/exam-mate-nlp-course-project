import { useEffect, useId, useState } from 'react';
import type { Correction, Topic } from '../types';
import { sourceLabels } from '../types';
import { appearance, decisionLabel } from '../model';
import { scopeAssessmentLabel } from '../scopePresentation';

const explanations: Record<string, string> = {
  TEXTBOOK_ONLY: '目前仅在教材中找到，缺少课堂资料支持，不能自动认定老师讲过。',
  CLASSROOM_ABSENCE: '同章节的课堂资料中未找到这个知识点；这是一条待核实线索，不代表老师没讲。',
  CLASSROOM_COVERAGE_GAP: '同章节的课堂资料中缺少这个知识点的支持；资料覆盖情况与本人确认分别记录，不能据此认定老师没讲。',
  USER_CONFIRMATION_REQUIRED: '资料只能提供线索，讲授范围以你的明确确认记录为准。',
  REFERENCE_OR_TITLE_ONLY: '当前片段主要是标题或参考内容，不能仅靠这些片段确定讲授情况。',
  SOURCE_CONTEXT_UNKNOWN: '资料的来源身份尚不清楚，请先说明它是课件、教材还是笔记。',
  LOW_EXTRACTION_QUALITY: '原文提取质量偏低，建议补充清晰页面。',
  REFERENCE_ONLY: '只出现在标题或参考内容中，缺少具体讲解证据。',
  CONFLICT: '当前资料与原确认存在冲突，需要再次澄清。',
  NO_EVIDENCE: '当前缺少可定位的资料片段。',
};
const roleLabels: Record<string, string> = {EXPLANATION: '讲解片段', WORKED_EXAMPLE: '例题片段', EXERCISE: '练习片段', EXPLICIT_SKIP: '明确跳过的线索', REFERENCE: '参考内容', TITLE: '标题出现'};
export interface TopicDetailProps {
  topic: Topic; busy?: boolean; onClose: () => void;
  onCorrect?: (topic: Topic, action: Correction['action'], option?: Correction['option'], reason?: string) => Promise<boolean>;
  onScopeClaim?:(id:string)=>void;
}
export function TopicDetail({topic, busy = false, onClose, onCorrect,onScopeClaim}: TopicDetailProps) {
  const formId = useId();
  const [action, setAction] = useState<Correction['action']>('SET');
  const [option, setOption] = useState<Correction['option'] | ''>('');
  const [reason, setReason] = useState('');
  const [feedback, setFeedback] = useState('');
  const [formError, setFormError] = useState('');
  const [submitting, setSubmitting] = useState(false);
  useEffect(() => {
    setAction('SET'); setReason(''); setFeedback(''); setFormError('');
    setOption(topic.status === 'NOT_COVERED' ? '没有讲' : topic.status === 'CONFIRMED' ? topic.teaching_depth === 'BRIEF' ? '简单提过' : '详细讲过' : '');
  }, [topic.id, topic.revision]);
  const canRevoke = !!topic.active_confirmation_id || ['CONFIRMED', 'NOT_COVERED'].includes(topic.status);
  const working = busy || submitting;
  const cooldown = topic.retry_after ? Date.parse(topic.retry_after) : NaN;
  const cooling = Number.isFinite(cooldown) && cooldown > Date.now();
  const uncertainty = topic.uncertainty_reasons.filter(code => code !== 'CONFLICT');
  const style = appearance(topic);
  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!onCorrect || working) return;
    setFeedback(''); setFormError('');
    if (action === 'SET' && !option) {setFormError('请先选择一个明确的讲授状态。记不清时可以先保留待核实。'); return;}
    if (action === 'REVOKE' && !canRevoke) {setFormError('当前没有可撤销的确认。'); return;}
    setSubmitting(true);
    try {
      const saved = await onCorrect(topic, action, action === 'SET' && option ? option : undefined, reason.trim());
      if (saved) {setReason(''); setFeedback(action === 'REVOKE' ? '已撤销确认，恢复待核实。原决定仍保留在记录中。' : '已保存本次决定。');}
      else setFormError('这次尚未保存。请核对页面的最新状态后重试，填写内容会保留。');
    } catch {setFormError('暂时未能保存，请稍后重试。');}
    finally {setSubmitting(false);}
  }
  return <section id="topic-detail" tabIndex={-1} className={`mt-5 scroll-mt-5 rounded-2xl border bg-white p-5 shadow-sm ${topic.has_conflict ? 'border-rose-200' : 'border-blue-200'}`} aria-label="知识点详情与纠正">
    <div className="flex items-start justify-between gap-4"><div className="min-w-0"><span className="eyebrow">EVIDENCE & DECISION</span><h3 className="mt-2 break-words text-lg font-semibold text-slate-900">{topic.name}</h3>
      <p className={`mt-2 text-xs leading-6 ${topic.has_conflict ? 'text-rose-700' : 'text-slate-500'}`}>{style.label} · 知识点版本 {topic.revision}{!topic.has_conflict ? ` · 范围确定度 ${Math.round(topic.confidence * 100)}%` : ''}</p></div>
      <button type="button" onClick={onClose} className="button-quiet shrink-0" aria-label="关闭知识点详情" disabled={working}>关闭</button></div>
    {scopeAssessmentLabel(topic)&&topic.scope_assessment&&<div className="mt-4 rounded-xl border border-blue-100 bg-blue-50 p-4"><h4 className="text-xs font-medium text-blue-800">{scopeAssessmentLabel(topic)} · 尚未逐项确认</h4><p className="mt-2 text-xs leading-6 text-blue-700">来源：“{topic.scope_assessment.label}”的整体范围回答。这个推定不改变本知识点原状态，不表示一定讲过或会考。</p>{onScopeClaim&&<button className="mt-2 text-xs text-blue-700 underline" onClick={()=>onScopeClaim(topic.scope_assessment!.claim_id)}>查看或修正来源范围回答</button>}</div>}
    {topic.has_conflict ? <div role="status" className="mt-4 rounded-xl border border-rose-200 bg-rose-50 p-4">
      <h4 className="text-sm font-semibold text-rose-800">先核对线索，再澄清这一次冲突</h4><p className="mt-2 text-xs leading-6 text-rose-700">新资料没有替换你的原决定。这个知识点现在计入待确认，澄清后才重新计入稳定范围。</p>
      <div className="mt-3 grid gap-3 sm:grid-cols-2"><div className="rounded-lg bg-white/80 p-3"><p className="text-[10px] text-slate-400">保留的原决定</p><p className="mt-1 text-sm font-semibold text-slate-700">{decisionLabel(topic)}</p><p className="mt-1 text-[11px] leading-5 text-slate-500">原判断确定度 {Math.round(topic.confidence * 100)}%，不表示新冲突已解决。</p></div>
        <div className="rounded-lg bg-white/80 p-3"><p className="text-[10px] text-slate-400">当前资料线索</p><p className="mt-1 text-sm font-semibold text-rose-700">{topic.source.length} 条片段 · 待对照</p><p className="mt-1 text-[11px] leading-5 text-slate-500">请逐条核对下方原文；列表顺序不代表资料新增时间。</p></div></div>
    </div> : topic.status === 'NOT_COVERED' && <p className="mt-4 rounded-xl bg-slate-50 p-3 text-xs leading-6 text-slate-600">“老师未讲”的确定度即使是 100%，也表示对“未讲”这个判断的确定程度。它不是讲授覆盖率，也不是会考的概率。</p>}
    {cooling && <p role="status" className="mt-3 rounded-xl border border-amber-100 bg-amber-50 p-3 text-xs leading-6 text-amber-800">已暂缓重复提问至 {new Date(cooldown).toLocaleString('zh-CN', {month: 'long', day: 'numeric', hour: '2-digit', minute: '2-digit'})}。{topic.has_conflict ? '冲突仍保留待澄清。' : '当前状态会保留，暂停不代表老师未讲。'}有了明确线索后，仍可主动更正。</p>}
    {!!uncertainty.length && <ul className="mt-4 space-y-2 text-xs leading-6 text-amber-800">{uncertainty.map(code => <li key={code} className="rounded-lg bg-amber-50 px-3 py-2">{explanations[code] || '资料支持仍不充分，需要结合课堂情况确认。'}</li>)}</ul>}
    <h4 className="mt-5 text-xs font-semibold text-slate-700">对照当前资料片段</h4>
    {topic.source.length ? <ul className="mt-3 space-y-3">{topic.source.map((source, index) => <li key={index} className="rounded-xl border border-slate-100 bg-slate-50 p-3 text-xs leading-6">
      <p className="break-words font-medium text-blue-700">{source.filename || '课程资料'}{source.page ? ` · 第 ${source.page} 页` : source.slide ? ` · 第 ${source.slide} 张幻灯片` : ''}</p>
      <div className="mt-1 flex flex-wrap gap-2 text-[10px] text-slate-500">{source.source_type && <span className="rounded bg-white px-2 py-0.5">{sourceLabels[source.source_type as keyof typeof sourceLabels] || '其他资料'}</span>}{source.content_role && roleLabels[source.content_role] && <span className="rounded bg-white px-2 py-0.5">{roleLabels[source.content_role]}</span>}</div>
      <blockquote className="mt-2 whitespace-pre-wrap break-words border-l-2 border-slate-200 pl-3 text-slate-600">{source.quote || '这条线索没有可显示的原文片段，请结合原资料核实。'}</blockquote>
      {typeof source.extraction_quality === 'number' && <p className="mt-2 text-[10px] text-slate-400">原文提取质量 {Math.round(source.extraction_quality * 100)}% · 与范围确定度分别计算</p>}
    </li>)}</ul> : <p className="mt-3 rounded-xl border border-dashed border-slate-200 p-4 text-xs leading-6 text-slate-500">暂无可定位的原文片段。这不代表老师未讲；可以补充课件或课堂笔记，再核实范围。已有的用户决定仍会保留。</p>}
    {onCorrect ? <details className="mt-5 border-t border-slate-100 pt-4" open={topic.has_conflict || undefined}>
      <summary className="cursor-pointer text-sm font-semibold text-blue-700">{topic.has_conflict ? '澄清冲突 / 修改决定' : canRevoke ? '更正或撤销我的确认' : '主动确认这个知识点'}</summary>
      <form className="mt-4 space-y-4" onSubmit={event => void submit(event)}>
        <fieldset disabled={working} className="space-y-2"><legend className="mb-2 text-xs font-medium text-slate-700">这次要如何处理？</legend>
          <label className="flex items-start gap-2 rounded-lg border border-slate-200 p-3 text-xs leading-5 text-slate-600"><input type="radio" name={`${formId}-action`} value="SET" className="mt-1 accent-blue-600" checked={action === 'SET'} onChange={() => {setAction('SET'); setFormError('');}} /><span>{topic.has_conflict ? '对照资料后确认讲授状态（也可维持原决定）' : '设为新的讲授状态'}</span></label>
          <label className={`flex items-start gap-2 rounded-lg border border-slate-200 p-3 text-xs leading-5 ${canRevoke ? 'text-slate-600' : 'text-slate-400'}`}><input type="radio" name={`${formId}-action`} value="REVOKE" className="mt-1 accent-blue-600" checked={action === 'REVOKE'} disabled={!canRevoke} onChange={() => {setAction('REVOKE'); setFormError('');}} /><span>撤销已有确认，恢复待核实{!canRevoke && <span className="mt-1 block text-[10px]">当前没有可撤销的确认。</span>}</span></label>
        </fieldset>
        {action === 'SET' && <fieldset disabled={working} className="space-y-2"><legend className="text-xs text-slate-600">老师是否讲过这个知识点</legend><div className="flex flex-wrap gap-2">{(['详细讲过', '简单提过', '没有讲'] as const).map(value => <button key={value} type="button" aria-pressed={option === value} disabled={working} className={`min-h-11 rounded-lg border px-4 py-2 text-xs font-medium transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-50 ${option === value ? 'border-blue-600 bg-blue-50 text-blue-800 ring-1 ring-blue-600' : 'border-slate-200 bg-white text-slate-600 hover:border-blue-300 hover:bg-blue-50/50'}`} onClick={() => {setOption(value); setFormError('');}}>{value}</button>)}</div></fieldset>}
        <label className="block text-xs text-slate-600" htmlFor={`${formId}-reason`}>补充原因（可选）<textarea id={`${formId}-reason`} className="field mt-2 min-h-20" maxLength={2000} value={reason} disabled={working} onChange={event => setReason(event.target.value)} placeholder="例如：回看课堂笔记，老师只作了简单介绍。" /></label>
        <p className="text-[11px] leading-6 text-slate-500">{action === 'REVOKE' ? '撤销后恢复待核实并暂缓重复提问。原确认与本次撤销都保留记录，不会删掉这个知识点。' : '只更新这个具体知识点，不连带确认整章或子知识点。本次决定会保留记录；记不清时无需提交新的明确判断。'}</p>
        {formError && <p role="alert" className="text-xs leading-6 text-red-700">{formError}</p>}{feedback && <p role="status" className="text-xs leading-6 text-emerald-700">{feedback}</p>}
        <button className="button-primary" disabled={working || (action === 'SET' && !option) || (action === 'REVOKE' && !canRevoke)}>{working ? '正在保存…' : action === 'REVOKE' ? '确认撤销，恢复待核实' : topic.has_conflict ? '保存澄清结果' : '保存这次决定'}</button>
      </form>
    </details> : <p className="mt-5 border-t border-slate-100 pt-4 text-xs leading-6 text-slate-500">此处可查看范围与证据。需要更正或撤销时，请在课程地图中打开这个知识点。</p>}
  </section>;
}
