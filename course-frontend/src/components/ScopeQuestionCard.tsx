import { useState } from 'react';
import type { Questions,ScopeAnswer,ScopeDraft,Syllabus } from '../types';
import { currentScopeDraft,scopeLabels,scopeLocator,scopeMembers,scopeSubmission,validScopeCutoff } from '../scopePresentation';
export function ScopeQuestionCard({question,data,busy,onAnswer,draft,onDraftChange}:{question:NonNullable<Questions['question']>;data:Syllabus|null;busy:boolean;onAnswer?:(answer:ScopeAnswer)=>void;draft?:ScopeDraft;onDraftChange?:(questionId:string,answer:ScopeDraft['answer'])=>void}) {
  const [local,setLocal]=useState<ScopeDraft>({questionId:'',answer:{}});
  const [query,setQuery]=useState('');
  const [error,setError]=useState('');
  const target=question.payload.scope_target;
  if(!target)return null;
  const stored=draft||local;
  const answer=currentScopeDraft(question.id,stored);
  const members=scopeMembers(target,data);
  const exceptions=answer.exception_topic_ids||[];
  const matches=query.trim()?members.filter(topic=>topic.name.toLowerCase().includes(query.trim().toLowerCase())&&!exceptions.includes(topic.id)).slice(0,8):[];
  const change=(next:ScopeDraft['answer'])=>{setError('');if(onDraftChange)onDraftChange(question.id,next);else setLocal({questionId:question.id,answer:next});};
  const send=(coverage:ScopeAnswer['coverage'])=>{
    const submission=scopeSubmission(coverage,answer);
    if(!validScopeCutoff(target,submission)){setError('截止位置应在本次显示的页码或幻灯片范围内。');return;}
    setError('');onAnswer?.(submission);
  };
  return <section className="scope-question-card no-print rounded-2xl border border-slate-200 bg-white px-5 py-6 sm:px-8 sm:py-7" aria-label="章节专题范围确认">
    <div className="flex flex-wrap items-center justify-between gap-2"><p className="text-[11px] font-medium text-blue-600">先定位这一段范围</p><span className={`text-[10px] ${question.selection_method==='RULE_FALLBACK'?'text-amber-700':'text-slate-400'}`}>{question.selection_method==='AI'?'AI 优先选择':question.selection_method==='RULE_FALLBACK'?'AI 暂不可用 · 已切换规则':'按当前线索选择'}</span></div><h2 className="mt-3 break-words text-xl font-semibold leading-8 text-slate-900">{target.label}</h2>
    <p className="mt-3 text-base font-medium leading-7 text-slate-800">老师对这段内容讲到了哪里？</p>
    <p className="mt-2 whitespace-pre-wrap text-sm leading-7 text-slate-500">{target.summary||'回想老师对这一章或课件专题的整体讲授情况。'}</p>
    <p className="mt-2 text-[11px] text-slate-400">{scopeLocator(target)}{scopeLocator(target)?' · ':''}{target.member_count} 个候选内容</p>
    <details className="mt-5 border-t border-slate-100 pt-3"><summary className="cursor-pointer text-xs text-slate-500">补充截止位置或例外（可选）</summary><div className="mt-4 space-y-4">
      {target.locator_kind&&target.start!==null&&target.end!==null&&<label className="block text-xs text-slate-500">如果只讲部分：截止到第几{target.locator_kind==='slide'?'张幻灯片':'页'}<input className="field mt-2 max-w-44" type="number" min={target.start} max={target.end} step={1} value={answer.cutoff_position??''} disabled={busy} placeholder="可留空" onChange={event=>change({...answer,cutoff_position:event.target.value===''?undefined:Number(event.target.value)})}/><span className="mt-2 block text-[10px] leading-5 text-slate-400">仅当老师只讲到这里、之后未讲时填写。跳着讲或不能确定截止位置，请留空并补充例外；留空只记录部分讲过，不推定具体项目。</span></label>}
      <div><label className="block text-xs text-slate-500">哪些是例外，仍需单独核实？<input className="field mt-2" aria-label="搜索本范围例外" value={query} disabled={busy} onChange={event=>setQuery(event.target.value)} placeholder="输入本范围中的知识点名称"/></label>
        {!!matches.length&&<ul className="mt-2 max-h-44 overflow-auto rounded-lg border border-slate-200">{matches.map(topic=><li key={topic.id}><button className="w-full px-3 py-2 text-left text-xs text-slate-600 hover:bg-blue-50" disabled={busy} onClick={()=>{change({...answer,exception_topic_ids:[...exceptions,topic.id]});setQuery('');}}>＋ {topic.name}</button></li>)}</ul>}
        {query.trim()&&!matches.length&&<p className="mt-2 text-[10px] text-slate-400">没有匹配的本范围项目。</p>}
        {!!exceptions.length&&<ul className="mt-3 flex flex-wrap gap-2">{exceptions.map(id=><li key={id} className="rounded-lg bg-slate-100 px-2 py-1 text-[11px] text-slate-600">{members.find(topic=>topic.id===id)?.name||'已选择的例外项目'}<button className="ml-2 text-slate-400" aria-label={`移除例外${members.find(topic=>topic.id===id)?.name||''}`} disabled={busy} onClick={()=>change({...answer,exception_topic_ids:exceptions.filter(value=>value!==id)})}>×</button></li>)}</ul>}
      </div>
      <label className="block text-xs text-slate-500">补充说明<textarea className="field mt-2 min-h-16" value={answer.note||''} maxLength={1000} disabled={busy} onChange={event=>change({...answer,note:event.target.value})} placeholder="例如：最后一节作为自学内容"/></label>
    </div></details>
    <div className="mt-6 flex flex-wrap gap-2" role="group" aria-label="回答整体讲授范围">{(['ALL','PARTIAL','NONE','UNSURE'] as const).map(coverage=><button key={coverage} type="button" className="min-h-12 min-w-28 flex-1 whitespace-nowrap rounded-xl border border-slate-200 px-3 py-3 text-xs font-medium text-slate-700 hover:border-blue-300 hover:bg-blue-50 disabled:opacity-40" disabled={busy||!onAnswer} onClick={()=>send(coverage)}>{scopeLabels[coverage]}</button>)}</div>
    {error&&<p role="alert" className="mt-3 text-xs text-red-700">{error}</p>}{busy&&<p role="status" className="mt-3 text-center text-xs text-blue-600">正在保存…</p>}
    <p className="mt-4 text-[10px] leading-6 text-slate-400">这次保存的是范围回答，仅形成可追溯的范围推定；不会把所有子知识点改成已确认，也不代表考试范围。</p>
  </section>;
}
