import { useEffect, useRef, useState } from 'react';
import type { ScopeAnswer,Syllabus } from '../types';
import { appearance, decisionLabel, download, markdown, stats, syllabusSnapshot, topicStats } from '../model';
import { TopicDetail } from './TopicDetail';
import type { TopicDetailProps } from './TopicDetail';
import { scopeAssessmentLabel } from '../scopePresentation';
import { ScopeClaims } from './ScopeClaims';
import './material-experience.css';

const tones={green:'text-emerald-700',gray:'text-slate-500',yellow:'text-amber-700',red:'text-rose-700'};
export function SyllabusView({data,busy=false,onCorrect,onChangeScopeClaim,onPractice}:{data:Syllabus|null;busy?:boolean;onCorrect?:TopicDetailProps['onCorrect'];onChangeScopeClaim?:(id:string,action:'correct'|'revoke',answer?:ScopeAnswer)=>Promise<boolean>;onPractice?:()=>void}) {
  const [selectedId,setSelectedId]=useState<string|null>(null);
  const [query,setQuery]=useState('');
  const [expanded,setExpanded]=useState<Set<string>>(()=>new Set());
  const [printAll,setPrintAll]=useState(false);
  const [focusedClaim,setFocusedClaim]=useState<string|null>(null);
  const trigger=useRef<HTMLButtonElement|null>(null);
  useEffect(()=>{if(!printAll)return;const restore=()=>setPrintAll(false);window.addEventListener('afterprint',restore);const frame=requestAnimationFrame(()=>window.print());return()=>{cancelAnimationFrame(frame);window.removeEventListener('afterprint',restore);};},[printAll]);
  const current=data?.chapters.flatMap(chapter=>chapter.topics).find(topic=>topic.id===selectedId);
  const choose=(id:string,button:HTMLButtonElement)=>{trigger.current=button;setSelectedId(id);requestAnimationFrame(()=>{const detail=document.getElementById('topic-detail');detail?.focus({preventScroll:true});detail?.scrollIntoView({behavior:'smooth',block:'nearest'});});};
  const close=()=>{setSelectedId(null);trigger.current?.focus({preventScroll:true});};
  if(!data?.chapters.length)return <section className="material-panel syllabus-empty"><span aria-hidden="true">≡</span><h2>课程的大纲，会从这里长出来</h2><p>先上传并分析资料，再逐步确认章节与专题范围。</p></section>;
  const overview=stats(data);
  const complete=data.completion_status==='COMPLETE'&&overview.total>0&&overview.pending===0;
  const search=query.trim().toLowerCase();
  const chapters=data.chapters.map(chapter=>({...chapter,visible:printAll?chapter.topics:chapter.topics.filter(topic=>!search||`${chapter.name} ${topic.name} ${topic.standard_name}`.toLowerCase().includes(search))})).filter(chapter=>chapter.visible.length>0);
  return <section className="syllabus-sheet material-panel" aria-label="课程考纲">
    <div className="syllabus-cover"><div><span className={`syllabus-state ${complete?'is-complete':''}`}><i aria-hidden="true"/>{complete?'当前候选范围已确认':'阶段性大纲'}</span><h2>{data.course}</h2><p>课程讲授范围 <span aria-hidden="true">/</span> 版本 {data.revision}</p></div><span className="syllabus-cover-mark" aria-hidden="true"><svg width="32" height="32" viewBox="0 0 32 32" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" strokeLinejoin="round"><path d="M9 4h11l5 5v18a1 1 0 0 1-1 1H9a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM19 4v6h6M11 15h10M11 20h10M11 25h6"/></svg></span></div>
    <div className="syllabus-stat-strip"><div><span>已识别候选</span><strong>{overview.total}<small>项</small></strong></div><div><span>逐项已确定</span><strong>{overview.total-overview.pending}<small>项</small></strong></div><div className={overview.pending?'has-pending':''}><span>待核实内容</span><strong>{overview.pending}<small>项</small></strong></div></div>
    <p className="syllabus-scope-note">逐项已确定 {overview.total-overview.pending} / {overview.total} 个候选，其中讲过 {overview.taught}、未讲 {overview.excluded}；待核实 {overview.pending}{overview.conflicts?`（含 ${overview.conflicts} 处冲突）`:''}{data.scope_progress?.inferred_count?`；另有 ${data.scope_progress.inferred_count} 项范围推定，尚未逐项确认`:''}。考试范围尚未单独确认。</p>
    <div className="syllabus-export-bar no-print"><div><span aria-hidden="true">↓</span><p>带走当前大纲<small>导出始终包含完整候选范围</small></p></div><div><button type="button" className="button-secondary" onClick={()=>download(`${data.course}-考纲.md`,markdown(data),'text/markdown;charset=utf-8')}>导出 Markdown</button><button type="button" className="button-secondary" onClick={()=>download(`${data.course}-考纲.json`,JSON.stringify(syllabusSnapshot(data),null,2),'application/json;charset=utf-8')}>导出 JSON</button><button type="button" className="button-secondary" onClick={()=>setPrintAll(true)}>打印完整大纲</button></div></div>
    {onPractice&&<div className="syllabus-practice-action no-print"><div><span aria-hidden="true">✦</span><p>把当前范围，用起来<small>可先用已确定内容和有效范围推定开始练习。</small></p></div><button type="button" className="button-primary" disabled={busy} onClick={onPractice}>生成练习 / 模拟卷 <span aria-hidden="true">↗</span></button></div>}
    <details className="no-print mt-3 text-xs text-slate-500"><summary className="cursor-pointer">进度说明</summary><p className="mt-2 rounded-lg bg-slate-50 px-3 py-3 leading-6">直接确认来自逐项回答；范围推定来自章节或专题回答，有独立标签和可追溯依据，不会把子知识点改成已确认。范围定位程度综合这两类依据，新资料可能改变当前范围。它不是学生掌握程度，也不是考试预测准确率。</p></details>
    <ScopeClaims data={data} busy={busy} onChange={onChangeScopeClaim} focusId={focusedClaim} printing={printAll}/>
    <div className="syllabus-chapter-heading no-print"><div><span className="material-eyebrow">CHAPTER OUTLINE</span><h3>按章节，理清每一处边界</h3></div><span>{data.chapters.length} 个章节</span></div><label className="syllabus-search no-print"><svg aria-hidden="true" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"><circle cx="10" cy="10" r="6.5"/><path d="m15 15 5 5"/></svg><span className="sr-only">查找知识点</span><input className="field" aria-label="搜索大纲知识点" placeholder="搜索知识点或章节名称" value={query} onChange={event=>setQuery(event.target.value)}/></label><p className="syllabus-chapter-help no-print">按章展开查看，点击具体项目可更正或撤销。未知、未讲与冲突均会保留。</p>
    <div className="syllabus-chapter-list">{chapters.map((chapter,index)=>{
      const counted=topicStats(chapter.topics);
      const open=printAll||!!search||expanded.has(chapter.name);
      return <details key={chapter.name} open={open} className="syllabus-chapter break-inside-avoid" data-chapter={chapter.name}>
        <summary onClick={event=>{event.preventDefault();if(search||printAll)return;setExpanded(current=>{const next=new Set(current);if(next.has(chapter.name))next.delete(chapter.name);else next.add(chapter.name);return next;});}}><span className="syllabus-chapter-number" aria-hidden="true">{String(index+1).padStart(2,'0')}</span><span className="syllabus-chapter-name">{chapter.name}</span><span className="syllabus-chapter-count">{counted.total} 项 · 已确定 {counted.total-counted.pending} · 待核实 {counted.pending}</span><span className="syllabus-chapter-toggle no-print" aria-hidden="true">{open?'−':'+'}</span></summary>
        {open&&<ul className="divide-y divide-slate-100 border-t border-slate-100 px-3">{chapter.visible.map(topic=>{const style=appearance(topic);return <li key={topic.id}><button type="button" className="flex w-full flex-wrap items-start justify-between gap-x-4 gap-y-2 rounded-lg px-2 py-3 text-left hover:bg-slate-50" aria-label={`查看${topic.name}，${style.label}`} aria-expanded={current?.id===topic.id} onClick={event=>choose(topic.id,event.currentTarget)}><span className="min-w-0"><span className={`break-words text-sm ${topic.status==='NOT_COVERED'&&!topic.has_conflict?'text-slate-500 line-through':'text-slate-700'}`}>{topic.name}</span>{topic.has_conflict&&<span className="mt-1 block text-[10px] leading-6 text-slate-400">保留原决定：{decisionLabel(topic)}</span>}</span><span className={`text-xs leading-6 ${tones[style.tone]}`}>{scopeAssessmentLabel(topic)&&<span className="mr-2 rounded bg-blue-50 px-2 py-1 text-[10px] text-blue-700">{scopeAssessmentLabel(topic)}</span>}{style.label}{!topic.has_conflict&&topic.status==='CONFIRMED'?topic.teaching_depth==='BRIEF'?' · 简单提过':topic.teaching_depth==='DETAILED'?' · 详细讲过':'':''}</span></button></li>;})}</ul>}
      </details>;
    })}</div>
    {!chapters.length&&<p className="py-8 text-center text-xs text-slate-400">没有匹配的知识点。</p>}
    {current&&<div className="no-print"><TopicDetail key={current.id} topic={current} busy={busy} onClose={close} onCorrect={onCorrect} onScopeClaim={id=>setFocusedClaim(id)}/></div>}
    <p className="mt-7 border-t border-slate-100 pt-4 text-[10px] leading-6 text-slate-400">未知、未讲与冲突均保留。统计只覆盖当前已识别候选，即使确认完成也不代表获得官方考试范围。</p>
  </section>;
}



