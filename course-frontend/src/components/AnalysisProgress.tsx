import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { AnalysisJob, Syllabus } from '../types';
import { describeJob, describeProgressEvent, progressEntries } from '../analysisProgress';
import { LogFollow } from '../logFollow';
import './material-experience.css';

function ProcessLog({job,filename}:{job:AnalysisJob;filename:string}) {
  const events=progressEntries(job);
  const view=useRef<HTMLOListElement>(null);
  const follow=useRef(new LogFollow());
  const [following,setFollowing]=useState(true);
  const [open,setOpen]=useState(job.status==='RUNNING');
  const manuallyToggled=useRef(false);
  const signature=events.map(event=>`${event.updated_at}:${event.message}`).join('|');
  useEffect(()=>{if(job.status==='RUNNING'&&!manuallyToggled.current)setOpen(true);},[job.status]);
  useLayoutEffect(()=>{if(open&&view.current)follow.current.appended(view.current);},[signature,open]);
  if(!events.length)return <p className="mt-3 text-[10px] leading-6 text-slate-400">{job.status==='QUEUED'?'尚在排队，暂时没有中间记录。':'当前任务尚无可显示的中间记录。'}</p>;
  return <details className="material-process-log" open={open}><summary onClick={event=>{event.preventDefault();manuallyToggled.current=true;setOpen(current=>!current);}}>处理中间过程 <span>最近 {events.length} 条 <span aria-hidden="true">⌄</span></span></summary>{open&&<><div className="material-log-toolbar"><span><i aria-hidden="true" className={following?'is-following':''}/>{following?'正在跟随最新记录':'已暂停跟随，可向上查看'}</span><button type="button" onClick={()=>{if(view.current)follow.current.latest(view.current);setFollowing(true);}}>回到最新 ↓</button></div><ol ref={view} tabIndex={0} role="log" aria-label={`${filename}的处理过程`} aria-live="polite" aria-relevant="additions" onScroll={()=>{if(view.current)setFollowing(follow.current.scrolled(view.current));}} className="material-process-entries">{events.map(event=>{const entry=describeProgressEvent(event);return <li key={`${event.updated_at}:${event.stage}:${event.current}:${event.message}`}><div className="material-log-entry-meta"><time dateTime={entry.updatedAt}>{new Date(entry.updatedAt).toLocaleTimeString('zh-CN')}</time><span>{entry.label}</span>{entry.count&&<small>{entry.count}</small>}</div><p>{entry.detail}</p></li>;})}</ol></>}</details>;
}
function ProgressCards({documents}:{documents:Syllabus['documents']}) {
  return <ul className="material-progress-cards">{documents.map(document=>{const job=document.latest_job!;const info=describeJob(job);return <li key={job.id} className={`material-progress-card is-${job.status.toLowerCase()}`}><div className="material-progress-card-head"><h3>{document.filename}</h3><span><i aria-hidden="true"/>{info.label}</span></div><div aria-live="polite" aria-atomic="true"><p className="material-progress-detail">{info.detail}</p><div className="material-progress-activity">{info.count&&<span>本步骤：{info.count}</span>}<time dateTime={info.updatedAt}>最近活动 {new Date(info.updatedAt).toLocaleTimeString('zh-CN')}</time></div></div><ProcessLog job={job} filename={document.filename}/></li>;})}</ul>;
}
export function AnalysisProgress({data,compact=false}:{data:Syllabus|null;compact?:boolean}) {
  const documents=data?.documents||[];
  const active=documents.filter(document=>document.latest_job&&['QUEUED','RUNNING'].includes(document.latest_job.status));
  const tracked=documents.filter(document=>document.latest_job&&(['QUEUED','RUNNING'].includes(document.latest_job.status)||progressEntries(document.latest_job).length>0));
  const [expanded,setExpanded]=useState(!compact);
  if(!tracked.length)return null;
  const finished=documents.filter(document=>document.latest_job?.status==='SUCCEEDED').length;
  const current=active.find(document=>document.latest_job?.status==='RUNNING')||active[0];
  const label=current?describeJob(current.latest_job!).label:'分析记录';
  if(compact)return <section className="material-progress-compact no-print" aria-label="真实分析进度"><details open={expanded}><summary onClick={event=>{event.preventDefault();setExpanded(current=>!current);}}><span className="material-compact-state"><i aria-hidden="true"/>{label}</span><span>已完成 {finished}/{documents.length} 份资料</span><small>查看过程 <span aria-hidden="true">⌄</span></small></summary>{expanded&&<ProgressCards documents={tracked}/>}</details></section>;
  return <section className="material-panel material-progress-panel no-print" aria-label="真实分析进度"><div className="material-section-heading"><div><span className="material-eyebrow">PROCESSING ACTIVITY</span><h2>{active.length?'正在处理资料':'资料分析记录'}</h2><p>{active.length?'处理中间过程会在这里自动更新。':'每一步处理都留有真实记录，可随时回看。'}</p></div><span className="material-count">已完成 {finished} / {documents.length} 份</span></div><ProgressCards documents={tracked}/><p className="material-progress-note">向上滚动暂停跟随，“回到最新”继续跟随；数量只描述当前步骤。</p></section>;
}

