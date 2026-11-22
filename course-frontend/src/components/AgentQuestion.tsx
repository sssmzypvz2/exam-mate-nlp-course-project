import { useState } from 'react';
import type { AnswerOption, QuestionDraft, Questions, ScopeAnswer, ScopeDraft, Syllabus, TopicAnswer } from '../types';
import { options } from '../types';
import { continueQuestion, currentQuestionDraft, explicitQuestionTopics, fillGroupAnswers, groupTopicAnswers, questionSelectionReason } from '../questionPresentation';
import { ScopeQuestionCard } from './ScopeQuestionCard';

const messages:Record<Questions['reason'],string>={
  AWAITING_ANSWER:'等待你的确认。',ANALYSIS_PENDING:'资料正在分析。已有候选范围会保留，新的问题准备好后将自动出现。',
  ANALYSIS_REQUIRED:'先分析已上传的资料，再开始确认。',ANALYSIS_FAILED:'资料分析未完成，可以查看资料并重试。',
  NO_TOPICS:'带上一份课件或课堂笔记，从第一条线索开始。',COOLDOWN:'记不清的内容已保留待核实，暂时不重复问。你可以先查看当前大纲。',
  ZERO_PRIORITY:'当前没有需要继续优先确认的内容。',CURRENT_TOPICS_RESOLVED:'当前已识别的候选范围均已确认。新资料仍可能带来新的候选。',
  SOURCE_CONTEXT:'先说明资料来自课件、教材还是个人笔记。',NEEDS_MATERIAL:'现有线索不足，可以补充清晰资料后继续。',
  QUESTION_BUDGET:'这一轮已暂缓提问。你可以选择继续，或带走当前大纲。',PLANNING_REQUIRED:'课程信息已变化，需要重新检查待确认的问题。',
  PAUSED:'已为你保留当前进度。准备好时，点击上方“继续确认”。',PLANNING:'正在准备一批问题，准备好后自动继续。',
  PLANNING_FAILED:'AI 暂时未能准备好问题，当前进度已保留。可以重试。',
  SCOPE_OUTLINE_READY:'范围已初步定位，建议先查看当前大纲。需要核对其余内容时，可选择继续逐项细查；范围推定仍与逐项确认分开保留。',
};
export function AgentQuestion({questions,data,busy,onAnswer,onAnswerGroup,draft,onDraftChange,onAnswerScope,scopeDraft,onScopeDraftChange,onContinueDetails,onPractice,onSyllabus,onPlan,onResume,onMaterials}: {
  questions:Questions|null;data:Syllabus|null;busy:boolean;onAnswer:(option:AnswerOption,selectedTopicIds?:string[])=>void;
  onAnswerGroup?:(answers:TopicAnswer[])=>void;draft?:QuestionDraft;onDraftChange?:(questionId:string,answers:QuestionDraft['answers'])=>void;
  onAnswerScope?:(answer:ScopeAnswer)=>void;scopeDraft?:ScopeDraft;onScopeDraftChange?:(questionId:string,answer:ScopeDraft['answer'])=>void;onContinueDetails?:()=>void;
  onPractice?:()=>void;onSyllabus:()=>void;onPlan:()=>void;onResume?:()=>void;onMaterials:()=>void;
}) {
  const question=questions?.session_paused?null:questions?.question;
  const items=question?explicitQuestionTopics(question,data):[];
  const [localDraft,setLocalDraft]=useState<QuestionDraft>({questionId:'',answers:{}});
  const answers=currentQuestionDraft(question?.id||'',draft||localDraft);
  const grouped=items.length>1;
  const chapters=[...new Set(items.map(item=>item.chapter.trim()).filter(Boolean))];
  const commonChapter=chapters.length===1&&items.every(item=>item.chapter.trim())&&!/unknown|未知|未识别|未分类|未分章/i.test(chapters[0])?chapters[0]:'';
  const paused=questions?.session_paused||questions?.reason==='PAUSED';
  const reason=paused?'PAUSED':questions?.reason;
  const ids=items.map(item=>item.id);
  const complete=groupTopicAnswers(ids,answers);
  const filled=ids.filter(id=>answers[id]).length;
  const changeDraft=(next:QuestionDraft['answers'])=>{if(!question)return;if(onDraftChange)onDraftChange(question.id,next);else setLocalDraft({questionId:question.id,answers:next});};
  if(question?.kind==='ASK_SCOPE')return question.payload.scope_target?<ScopeQuestionCard key={question.id} question={question} data={data} busy={busy} onAnswer={onAnswerScope} draft={scopeDraft} onDraftChange={onScopeDraftChange}/>:<p role="alert" className="rounded-xl border border-amber-100 bg-amber-50 p-5 text-xs text-amber-800">当前范围信息尚未准备好，请稍后刷新。</p>;
  return <section className="scope-question-card no-print rounded-2xl border border-slate-200 bg-white px-5 py-6 shadow-[0_12px_40px_-35px_rgba(15,23,42,.4)] sm:px-8 sm:py-7" aria-label="当前范围确认问题">
    {question?<>
      <p className="text-[11px] font-medium tracking-wider text-blue-600">{question.kind==='CLARIFY_CONFLICT'?'核实一处冲突':'本次确认'}</p>
      <h2 className="mt-3 whitespace-pre-wrap break-words text-xl font-semibold leading-8 tracking-tight text-slate-900 sm:text-2xl">{grouped?'这些内容分别讲到什么程度？':question.payload.question}</h2>
      <p className={`mt-2 text-[11px] leading-5 ${question.selection_method==='RULE_FALLBACK'?'text-amber-700':'text-slate-400'}`}>{question.selection_method==='AI'?'AI 优先选择':question.selection_method==='RULE_FALLBACK'?'AI 暂不可用 · 已切换规则':'按当前线索选择'}</p>
      {grouped?<>
        <p className="mt-4 text-xs leading-6 text-slate-500">逐项选择，最后一起提交；不同项目可以有不同答案。</p>
        <div className="mt-3 space-y-3">{commonChapter&&<p className="text-[11px] text-slate-400">{commonChapter}</p>}<div className="flex flex-wrap items-center gap-2" role="group" aria-label="整组统一设为"><span className="mr-1 text-[11px] text-slate-400">整组快捷选择</span>{options.map(option=><button key={option} type="button" disabled={busy} aria-pressed={ids.every(id=>answers[id]===option)} className={`min-h-10 rounded-lg border px-3 py-2 text-xs transition focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-500 disabled:opacity-40 ${ids.every(id=>answers[id]===option)?'border-blue-500 bg-blue-50 text-blue-700':'border-slate-200 bg-white text-slate-600 hover:border-blue-300 hover:bg-blue-50'}`} onClick={()=>changeDraft(fillGroupAnswers(ids,answers,option))}>{option}</button>)}</div></div>
        <fieldset disabled={busy} className="mt-3 divide-y divide-slate-100 rounded-xl border border-slate-200 px-4"><legend className="sr-only">逐项选择讲授状态</legend>{items.map(item=><div key={item.id} className="flex flex-col gap-3 py-4"><p className="min-w-0 break-words text-sm text-slate-800">{item.name}{!commonChapter&&item.chapter&&!/unknown|未知|未识别|未分类|未分章/i.test(item.chapter)&&<span className="mt-1 block text-[10px] text-slate-400">{item.chapter}</span>}</p><div className="flex flex-wrap gap-2" role="group" aria-label={`${item.name}的讲授情况`}>{options.map(option=><button key={option} type="button" disabled={busy} aria-pressed={answers[item.id]===option} className={`min-h-10 whitespace-nowrap rounded-lg border px-3 py-2 text-xs transition focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-500 disabled:opacity-40 ${answers[item.id]===option?'border-blue-500 bg-blue-50 font-medium text-blue-700':'border-slate-200 bg-white text-slate-600 hover:border-blue-300 hover:bg-blue-50'}`} onClick={()=>changeDraft({...answers,[item.id]:option})}>{option}</button>)}</div></div>)}</fieldset>
        <div className="mt-4 flex flex-wrap items-center justify-between gap-2"><p className="text-[11px] text-slate-400" aria-live="polite">已填 {filled} / {items.length}</p><button type="button" className="button-quiet !px-2 !py-1.5 !text-[11px]" disabled={busy||filled===items.length} onClick={()=>changeDraft(fillGroupAnswers(ids,answers,'不确定',true))}>其余设为不确定</button></div>
        <button className="button-primary mt-3 min-h-12 w-full !rounded-xl !text-sm" disabled={busy||!complete||!onAnswerGroup} onClick={()=>{if(complete)onAnswerGroup?.(complete);}}>{busy?'正在保存…':'提交本组回答'}</button>
      </>:<>
        {items[0]&&<p className="mt-4 text-xs text-slate-500">本次仅确认：<span className="font-medium text-slate-700">{items[0].name}</span></p>}
        <p className="mt-4 text-[11px] leading-5 text-slate-500">仅确认这个知识点，不连带确认子知识点。</p>
        <div className="mt-4 flex flex-wrap gap-2" role="group" aria-label="确认讲授状态">{options.map(option=><button key={option} type="button" disabled={busy} className={`min-h-12 min-w-28 flex-1 whitespace-nowrap rounded-xl px-3 py-3 text-sm transition disabled:opacity-40 ${option==='不确定'?'bg-slate-100 text-slate-600 hover:bg-slate-200':'border border-slate-200 bg-white font-medium text-slate-700 hover:border-blue-400 hover:bg-blue-50'}`} onClick={()=>onAnswer(option,[question.payload.related_topics[0]])}>{option==='不确定'?'不确定，先保留':option}</button>)}</div>
        {busy&&<p className="mt-4 text-center text-xs text-blue-600" role="status">正在保存…</p>}
      </>}
      <details className="mt-5 border-t border-slate-100 pt-3"><summary className="cursor-pointer text-xs text-slate-500">查看选择依据与资料引文</summary><div className="mt-4 max-h-72 space-y-4 overflow-y-auto"><div><h3 className="text-xs font-medium text-slate-700">选择依据</h3><p className="mt-2 text-xs leading-6 text-slate-500">{questionSelectionReason(question)}</p>{grouped&&<p className="mt-2 whitespace-pre-wrap text-xs leading-6 text-slate-400">原始问句：{question.payload.question}</p>}</div>{items.map(item=><div key={item.id}><h3 className="text-xs font-medium text-slate-700">{item.name}</h3>{item.topic?.source.length?item.topic.source.slice(0,2).map((source,index)=><blockquote key={index} className="mt-2 border-l-2 border-slate-200 pl-3 text-xs leading-6 text-slate-500"><p className="whitespace-pre-wrap break-words">{source.quote||'请对照原资料核实。'}</p><p className="mt-1 break-words text-[10px] text-slate-400">{source.filename||'课程资料'}{source.page?` · 第 ${source.page} 页`:source.slide?` · 第 ${source.slide} 张`:''}</p></blockquote>):<p className="mt-2 text-xs text-slate-400">目前没有可显示的原文片段，记不清时可以先保留。</p>}</div>)}</div><p className="mt-4 text-[10px] leading-6 text-slate-400">教材出现不代表老师讲过；这里确认授课范围，考试范围需另行核实。</p></details>
    </>:<div className="py-5 text-center"><span aria-hidden="true" className={`mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-blue-50 text-xl text-blue-600 ${reason==='PLANNING'?'animate-pulse':''}`}>{paused?'Ⅱ':reason==='CURRENT_TOPICS_RESOLVED'?'✓':'◇'}</span><h2 className="mt-5 text-xl font-semibold text-slate-900">{paused?'先停在这里':reason==='PLANNING'?'正在准备一批问题':reason==='CURRENT_TOPICS_RESOLVED'?'当前候选范围已确认':reason==='SCOPE_OUTLINE_READY'?'范围已初步定位':'下一步，继续收拢范围'}</h2><p className="mx-auto mt-3 max-w-lg text-sm leading-7 text-slate-500">{reason?messages[reason]:'从一份课程资料开始，助手会逐步找出需要你确认的内容。'}</p><div className="mt-6 flex flex-wrap justify-center gap-3">{reason==='SCOPE_OUTLINE_READY'&&<>{data&&<button className="button-primary" onClick={onSyllabus}>查看当前大纲</button>}<button className="button-secondary" disabled={busy||!onContinueDetails} onClick={onContinueDetails}>继续逐项细查</button></>}{reason&&['PLANNING_REQUIRED','PLANNING_FAILED','QUESTION_BUDGET'].includes(reason)&&<button className="button-primary" disabled={busy} onClick={()=>continueQuestion(reason,onPlan,onResume)}>{reason==='QUESTION_BUDGET'?'继续确认':'重新选择问题'}</button>}{reason&&['SOURCE_CONTEXT','NEEDS_MATERIAL','ANALYSIS_REQUIRED','ANALYSIS_FAILED','ANALYSIS_PENDING','NO_TOPICS'].includes(reason)&&<button className="button-primary" disabled={busy} onClick={onMaterials}>{reason==='ANALYSIS_PENDING'?'查看分析进度':'查看课程资料'}</button>}{data&&reason!=='SCOPE_OUTLINE_READY'&&<button className="button-secondary" onClick={onSyllabus}>查看当前大纲</button>}{data&&onPractice&&<button type="button" className="button-secondary" disabled={busy} onClick={onPractice}>生成练习 / 模拟卷</button>}</div></div>}
  </section>;
}



