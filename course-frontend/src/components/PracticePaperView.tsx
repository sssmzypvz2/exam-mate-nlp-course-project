import { useLayoutEffect,useRef,useState } from 'react';
import type { PracticePaper } from '../practiceTypes';
import { difficultyNames,modeNames,paperExport,paperMarkdown,paperQualityNotices,questionTypeNames,referenceDifficultyNames,weakModelNotice } from '../practice';
import { download } from '../model';
import { LogFollow } from '../logFollow';
import { MathText } from './MathText';
import { PracticeCoveragePlan } from './PracticeCoveragePlan';
import './practice-experience.css';

const statusNames={QUEUED:'正在排队',RUNNING:'正在出题',SUCCEEDED:'已生成',FAILED:'生成未完成',CANCELLED:'已取消'};
const pending=(paper:PracticePaper)=>paper.status==='QUEUED'||paper.status==='RUNNING';
const qualityFailureCodes=new Set(['PRACTICE_REPAIR_BUDGET_EXHAUSTED','PRACTICE_REVIEW_REJECTED','PRACTICE_REVIEW_INCOMPLETE','PRACTICE_OUTPUT_COUNT_MISMATCH','PRACTICE_OUTPUT_DUPLICATE_QUESTION','PRACTICE_OUTPUT_INVALID','PRACTICE_OUTPUT_SCHEMA_INVALID','PRACTICE_OUTPUT_SOURCE_INVALID','PRACTICE_OUTPUT_TOPIC_INVALID','PRACTICE_OUTPUT_TYPE_MISMATCH','PRACTICE_OUTPUT_UNFINISHED_DRAFT','PRACTICE_INVALID_CITATION','PRACTICE_INVALID_OPTIONS','PRACTICE_INVALID_QUESTION','PRACTICE_INVALID_QUESTION_COUNT']);
export function practiceFailureMessage(paper:PracticePaper){
  const code=paper.error_code;
  if(code==='PRACTICE_SCOPE_CHANGED')return '生成期间课程资料或范围发生变化，请按当前范围重新设置出题。';
  if(code==='PRACTICE_SCOPE_UNSUPPORTED')return '模型生成内容偏离课程资料，请重新出题或调整模型档次。';
  if(code==='PRACTICE_SCOPE_UNVERIFIED')return '模型未能核实题目与课程资料的对应，请重新出题或调整模型档次。';
  if(code==='PRACTICE_INTERRUPTED_NO_RETRY')return '生成任务中断，未获得完整试卷。可以重新设置后再生成。';
  if(code==='PRACTICE_PROVIDER_TIMEOUT')return '模型服务响应超时，本次未能完成试卷。题目质量尚未完成核对。';
  if(code==='PRACTICE_PROVIDER_RATE_LIMITED')return '模型服务的额度不足或请求过于频繁，本次未能继续出题。请联系管理员检查额度或稍后再试。';
  if(code==='PRACTICE_PROVIDER_AUTH_FAILED')return '模型服务的访问凭据未通过验证，请联系管理员检查 API 配置。';
  if(code==='PRACTICE_PROVIDER_CONFIG_REJECTED'||code==='PRACTICE_PROVIDER_UNCONFIGURED'||code==='PRACTICE_REVIEW_UNCONFIGURED'||code==='PRACTICE_TIER_UNAVAILABLE')return '当前模型或核对服务配置不可用，请联系管理员检查配置，或选择其他出题档次。';
  if(code==='PRACTICE_TIER_CHANGED'||code==='PRACTICE_REVIEW_REQUIRED_REQUOTE'||code==='PRACTICE_POLICY_CHANGED_REQUOTE')return '出题设置已更新，请按当前配置重新创建试卷。';
  if(code==='PRACTICE_PROVIDER_FAILED')return '模型服务连接或请求失败，本次未能完成试卷。请稍后再试。';
  if(code==='PRACTICE_REVIEW_SCHEMA_INVALID')return '核对服务未返回可读取的检查结果，本次未能完成试卷。';
  if(code==='PRACTICE_OUTPUT_TRUNCATED'||code==='PRACTICE_OUTPUT_TOO_LARGE'||code==='PRACTICE_CONTEXT_TOO_LARGE')return '本次内容超出模型可完成的长度，请减少题量或缩小出题范围。';
  if(code==='PRACTICE_REPAIR_BUDGET_EXHAUSTED')return `系统已自动调整${paper.quality?.round?` ${paper.quality.round} 轮`:''}，仍有题目未能确认可用，本次未形成完整试卷。`;
  if(code&&qualityFailureCodes.has(code))return '部分题目未通过核对，本次未形成完整试卷。';
  return '本次没有生成可用试卷，任务记录已保留。可以稍后重新设置出题。';
}
export function PracticeFailure({paper}:{paper:PracticePaper}){
  return <p className="mx-auto max-w-lg text-sm leading-7 text-slate-500">{practiceFailureMessage(paper)}</p>;
}
export function practiceIsAdjusting(paper:PracticePaper){return pending(paper)&&(!!paper.quality||/^(REPAIR|REVIEW)_[12]$/.test(paper.progress?.stage||''));}
export function PracticeProcess({paper}:{paper:PracticePaper}){
  const events=paper.progress?.events||[];
  const list=useRef<HTMLOListElement>(null);
  const follow=useRef(new LogFollow());const [following,setFollowing]=useState(true);
  const signature=events.map(event=>`${event.updated_at}:${event.message}`).join('|');
  const stage=paper.progress?.stage||paper.status;
  const stageIndex=paper.status==='QUEUED'||stage==='PREPARING'?0:/^COMPLETE/.test(stage)?3:/^(REVIEW|REPAIR|QUALITY)/.test(stage)?2:stage==='GENERATION'?1:-1;
  useLayoutEffect(()=>{if(list.current)follow.current.appended(list.current);},[signature]);
  return <div className="practice-process no-print" role="status">
    <PracticeCoveragePlan coverage={paper.coverage} saved/>
    <ol className="practice-process-stages" aria-label="出题处理阶段">{['排队','生成候选','筛选与调整','整理试卷'].map((label,index)=><li key={label} aria-current={index===stageIndex?'step':undefined} className={index===stageIndex?'is-current':index<stageIndex?'is-complete':''}><span aria-hidden="true">{index<stageIndex?'✓':String(index+1).padStart(2,'0')}</span>{label}</li>)}</ol>
    <div className="flex flex-wrap items-center justify-between gap-2"><p className="text-xs font-medium text-blue-700">{practiceIsAdjusting(paper)?'正在完善试卷':statusNames[paper.status]}{paper.progress?.message?` · ${paper.progress.message}`:''}</p>{!!events.length&&<button type="button" className="button-quiet !py-1 !text-[10px]" onClick={()=>{if(list.current)follow.current.latest(list.current);setFollowing(true);}}>{following?'跟随最新 ↓':'回到最新 ↓'}</button>}</div>
    {paper.quality&&pending(paper)&&<div className="mt-4" aria-label="试卷完善进度">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs"><p className="font-medium text-slate-700">已就绪 {paper.quality.accepted_count} / {paper.quality.total} 题</p>{paper.quality.round>0&&<p className="text-blue-700">正在调整第 {paper.quality.round} 轮</p>}</div>
      <div role="progressbar" aria-label="已就绪题目" aria-valuemin={0} aria-valuemax={paper.quality.total} aria-valuenow={paper.quality.accepted_count} aria-valuetext={`已就绪 ${paper.quality.accepted_count} / ${paper.quality.total} 题`} className="mt-2 h-1.5 overflow-hidden rounded-full bg-slate-200"><div className="h-full rounded-full bg-blue-500 transition-[width]" style={{width:`${paper.quality.accepted_count/paper.quality.total*100}%`}}/></div>
      {paper.quality.selection&&<p aria-label="候选筛选统计" className="mt-2 text-[11px] leading-6 text-slate-600">候选 {paper.quality.selection.candidate_count} 题 · 已核对 {paper.quality.selection.reviewed_count} 题 · 初筛入选 {paper.quality.selection.selected_count} 题</p>}
      {!paper.error_code&&paper.quality.selection?.weak_model_recommended&&<p role="alert" aria-label="模型档次建议" className="mt-3 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs leading-6 text-amber-900">{weakModelNotice}</p>}
      <p className="mt-2 text-[11px] leading-6 text-slate-500">{paper.quality.accepted_count<paper.quality.total?(paper.quality.selection?'先从候选题中筛选，再调整不足部分，整卷完成后即可作答。':'已通过的题目会保留，其余题目由系统自动调整，整卷完成后即可作答。'):'全部题目已完成核对，正在整理试卷。'}</p>
    </div>}
    {events.length>0?<ol ref={list} role="log" aria-label="出题过程" aria-live="polite" tabIndex={0} onScroll={()=>{if(list.current)setFollowing(follow.current.scrolled(list.current));}} className="practice-event-log">{events.map((event,index)=><li key={`${event.updated_at}:${index}`}><time dateTime={event.updated_at}>{new Date(event.updated_at).toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',second:'2-digit'})}</time><span>{event.message}{event.current!=null&&event.total!=null?`（${event.current}/${event.total}）`:''}</span></li>)}</ol>:<p className="mt-2 text-xs leading-6 text-slate-400">{pending(paper)?'任务已保存，刷新后仍可查看。中间记录会自动更新。':'当前没有中间记录。'}</p>}
  </div>;
}
export function PracticePaperView({paper,draft,busy,onChange,onSubmit,onCancel}:{paper:PracticePaper;draft:Record<string,string>;busy:boolean;onChange:(id:string,answer:string)=>void;onSubmit:()=>void;onCancel:()=>void}){
  const answered=paper.questions.filter(question=>draft[question.id]?.trim()).length;
  const notices=paperQualityNotices(paper);
  const questionAnchor=(id:string)=>`practice-question-${paper.id}-${id}`;
  return <section className="practice-experience practice-paper practice-surface" aria-label="当前练习试卷">
    <div className="practice-sheet-heading"><div><p className="practice-kicker">{modeNames[paper.mode]} · {(paper.reference_ids?.length?referenceDifficultyNames:difficultyNames)[paper.difficulty]}</p><h2>{paper.title}</h2><p className="practice-sheet-meta">{paper.model||'模型准备中'} · {paper.question_count} 题 · {new Date(paper.created_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})}</p></div><span className="practice-sheet-seal"><span aria-hidden="true">✦</span>{paper.answers_revealed?'已提交':statusNames[paper.status]}</span></div>
    {!!paper.reference_ids?.length&&<p className="mt-3 text-[11px] leading-6 text-slate-400">参考 {paper.reference_ids.length} 份真题或样题的形式与难度，出题仍限于当时课程范围。</p>}
    {!pending(paper)&&<PracticeCoveragePlan coverage={paper.coverage} saved/>}
    {pending(paper)&&<><PracticeProcess paper={paper}/><button type="button" className="button-secondary no-print mt-4" disabled={busy} onClick={onCancel}>取消本次生成</button></>}
    {paper.status==='FAILED'&&<div role="alert" className="mt-5 rounded-xl border border-amber-100 p-4"><PracticeFailure paper={paper}/></div>}
    {paper.status==='SUCCEEDED'&&<>
      {notices.length>0&&<div role="alert" aria-label="试卷质量提示" className="mt-5 space-y-2 rounded-xl border border-amber-200 bg-amber-50 p-4 text-xs leading-7 text-amber-900">{notices.map(notice=><p key={notice}>{notice}</p>)}</div>}
      <p className="mt-4 text-xs leading-6 text-slate-500">{paper.answers_revealed?'已提交答卷。参考答案与解析已保存，可结合课程资料查看。':'先作答，再提交并查看参考答案。草稿保存在当前浏览器，刷新后可继续。'}</p>
      <div className="practice-paper-tools no-print"><span>保留这份练习</span><div><button type="button" className="button-secondary" onClick={()=>download(`${paper.title}.md`,paperMarkdown(paper,draft),'text/markdown;charset=utf-8')}>导出 Markdown</button><button type="button" className="button-secondary" onClick={()=>download(`${paper.title}.json`,JSON.stringify(paperExport(paper,draft),null,2),'application/json;charset=utf-8')}>导出 JSON</button><button type="button" className="button-secondary" onClick={()=>window.print()}>打印{paper.answers_revealed?'含答案试卷':'空白试卷'}</button></div></div>
      {paper.questions.length>0&&<nav className="practice-question-navigator no-print" aria-label="题目导航"><div><p>{paper.answers_revealed?'答卷导航':'作答进度'} <strong>{answered} / {paper.questions.length}</strong></p><span>{paper.answers_revealed?'点击题号查看题目与解析':'点击题号跳转；高亮表示已填写'}</span></div><div className="practice-question-numbers">{paper.questions.map((question,index)=><a key={question.id} href={`#${questionAnchor(question.id)}`} aria-label={`跳转到第 ${index+1} 题${draft[question.id]?.trim()?'，已填写':''}`} className={draft[question.id]?.trim()?'is-answered':''}>{String(index+1).padStart(2,'0')}</a>)}</div></nav>}
      <ol className="practice-question-list">{paper.questions.map((question,index)=>{const selfReview=paper.quality?.issues.some(issue=>issue.question_index===index+1)||question.verification?.status==='UNVERIFIED';return <li key={question.id} id={questionAnchor(question.id)} tabIndex={-1} className="practice-question break-inside-avoid"><div className="practice-question-heading"><span aria-hidden="true">{String(index+1).padStart(2,'0')}</span><h3>{index+1}. {questionTypeNames[question.type]}</h3>{/INFERRED|RANGE/i.test(question.scope_basis)&&<span className="practice-scope-tag">范围推定</span>}</div><MathText text={question.stem}/>
        {question.type==='SINGLE_CHOICE'?<div className="practice-answer-options" role="group" aria-label={`第 ${index+1} 题选项`}>{question.options.map(option=><button type="button" key={option.key} disabled={busy||paper.answers_revealed} aria-pressed={draft[question.id]===option.key} onClick={()=>onChange(question.id,option.key)}><span className="practice-answer-key">{option.key}.</span><span className="practice-answer-text"><MathText text={option.text}/></span><span className="practice-answer-check" aria-hidden="true">{draft[question.id]===option.key?'✓':''}</span></button>)}</div>:<label className="practice-written-answer no-print">你的回答<textarea className="field" aria-label={`第 ${index+1} 题回答`} placeholder="写下思路、计算过程或证明，可使用 LaTeX 公式。" maxLength={12000} readOnly={paper.answers_revealed} disabled={busy} value={draft[question.id]||''} onChange={event=>onChange(question.id,event.target.value)}/></label>}
        {paper.answers_revealed&&<div className="mt-5 rounded-xl bg-emerald-50/60 p-4"><p className="mb-2 text-xs font-medium text-emerald-800">{selfReview?'参考答案':question.type==='SINGLE_CHOICE'?(draft[question.id]===question.answer?'与参考答案一致':draft[question.id]?'与参考答案不同':'未作答'):'参考答案 · 自行核对'}</p><MathText text={question.answer||'见解析'}/>{question.explanation&&<div className="mt-3 border-t border-emerald-100 pt-3"><MathText text={question.explanation}/></div>}{!!question.conditions?.length&&<details className="mt-3 border-t border-emerald-100 pt-3"><summary className="cursor-pointer text-xs text-emerald-800">条件核对</summary><ul className="mt-2 space-y-2">{question.conditions.map((condition,index)=><li key={index}><MathText text={condition}/></li>)}</ul></details>}{!!question.solution_steps?.length&&<details className="mt-3 border-t border-emerald-100 pt-3"><summary className="cursor-pointer text-xs text-emerald-800">查看解答步骤</summary><ol className="mt-3 list-decimal space-y-3 pl-5">{question.solution_steps.map((step,index)=><li key={index}><MathText text={step}/></li>)}</ol></details>}</div>}
        {question.sources.length>0&&<details className="no-print mt-4 text-xs text-slate-400"><summary className="cursor-pointer">资料出处</summary>{question.sources.map((source,sourceIndex)=><blockquote key={sourceIndex} className="mt-3 border-l-2 border-slate-200 pl-3"><p>{source.filename||'课程资料'}{source.page?` · 第 ${source.page} 页`:source.slide?` · 第 ${source.slide} 张`:''}</p>{source.quote&&<p className="mt-1 whitespace-pre-wrap leading-6">{source.quote}</p>}</blockquote>)}</details>}
      </li>;})}</ol>
      {!paper.answers_revealed&&<div className="practice-submit-bar no-print"><div><strong>把思路留下，再看参考解答。</strong><p>已答 {answered} / {paper.questions.length}，空白题会按未作答保存。</p></div><button type="button" className="button-primary min-h-11" disabled={busy||!paper.questions.length} onClick={onSubmit}>{busy?'正在保存…':'提交并查看答案'}</button></div>}
      <p className="mt-6 text-[10px] leading-6 text-slate-400">题目依据当前课程资料与范围生成；范围推定已单独标注，不代表官方考试范围。</p>
    </>}
  </section>;
}
