import { useEffect,useRef,useState } from 'react';
import { ApiError } from '../api';
import { practiceApi } from '../practiceApi';
import type { PracticePaper } from '../practiceTypes';
import { draftKey,sanitizeDraft,submissionAnswers } from '../practice';
import { PracticeFailure,PracticePaperView,PracticeProcess,practiceIsAdjusting } from './PracticePaperView';

interface PracticePaperPageProps {paperId:string;userId:string;onLibrary:()=>void;onCreate:(courseId:string)=>void}
const pending=(paper:PracticePaper)=>paper.status==='QUEUED'||paper.status==='RUNNING';
const message=(error:unknown)=>error instanceof Error?error.message:'暂时无法读取试卷，请重试。';
export function PracticePaperPage(props:PracticePaperPageProps){return <PaperWorkspace key={`${props.userId}:${props.paperId}`} {...props}/>;}
function PaperWorkspace({paperId,userId,onLibrary,onCreate}:PracticePaperPageProps){
  const [paper,setPaper]=useState<PracticePaper|null>(null);const [loading,setLoading]=useState(true);
  const [error,setError]=useState('');const [actionError,setActionError]=useState('');const [notFound,setNotFound]=useState(false);const [busy,setBusy]=useState(false);const [refresh,setRefresh]=useState(0);
  const [draft,setDraft]=useState<Record<string,string>>({});const loadedDraft=useRef(false);
  const actionController=useRef<AbortController|null>(null);const readController=useRef<AbortController|null>(null);
  const submitKey=useRef<{fingerprint:string;key:string}|null>(null);const cancelKey=useRef<string|null>(null);
  useEffect(()=>()=>{actionController.current?.abort();readController.current?.abort();},[]);
  useEffect(()=>{
    const controller=new AbortController();readController.current=controller;let timer:ReturnType<typeof setTimeout>|undefined;
    setLoading(true);setError('');setNotFound(false);
    const poll=async()=>{
      if(controller.signal.aborted)return;
      try{
        const value=await practiceApi.read(paperId,controller.signal);if(controller.signal.aborted)return;
        if(value.id!==paperId)throw new ApiError('返回的试卷与当前链接不一致，请从我的试卷重新打开。');
        setPaper(value);setError('');if(pending(value))timer=setTimeout(()=>void poll(),2000);
      }catch(error){
        if(controller.signal.aborted)return;
        if(error instanceof ApiError&&error.status===404){setNotFound(true);setPaper(null);}
        else {setError(message(error));if(error instanceof ApiError&&error.status>=400&&error.status<500&&error.status!==429)setPaper(null);else timer=setTimeout(()=>void poll(),5000);}
      }finally{if(!controller.signal.aborted)setLoading(false);}
    };void poll();
    return()=>{clearTimeout(timer);controller.abort();};
  },[paperId,refresh]);
  useEffect(()=>{
    if(!paper||paper.status!=='SUCCEEDED'||loadedDraft.current)return;loadedDraft.current=true;
    let stored:unknown={};try{stored=JSON.parse(localStorage.getItem(draftKey(userId,paper.course_id,paper.id))||'{}');}catch{/* Browser storage may be unavailable. */}
    const saved=paper.submission?.answers;
    if(paper.answers_revealed&&Array.isArray(saved))stored=Object.fromEntries(saved.flatMap(value=>value&&typeof value==='object'&&'question_id' in value&&'answer' in value?[[String(value.question_id),String(value.answer)]]:[]));
    setDraft(sanitizeDraft(paper,stored));
  },[paper,userId]);
  const changeDraft=(id:string,answer:string)=>{
    if(!paper||paper.answers_revealed)return;const next={...draft,[id]:answer};setDraft(next);
    try{localStorage.setItem(draftKey(userId,paper.course_id,paper.id),JSON.stringify(next));}catch{/* The draft remains in this page until it is closed. */}
  };
  const act=async(task:(signal:AbortSignal)=>Promise<PracticePaper>)=>{
    readController.current?.abort();actionController.current?.abort();const controller=new AbortController();actionController.current=controller;setBusy(true);setActionError('');let resumePolling=false;
    try{
      const value=await task(controller.signal);if(controller.signal.aborted)return;
      if(value.id!==paperId||paper&&value.course_id!==paper.course_id)throw new ApiError('返回的试卷与当前答卷不一致，请重新打开。');
      setPaper(value);resumePolling=pending(value);
    }catch(error){if(!controller.signal.aborted){setActionError(message(error));resumePolling=!!paper&&pending(paper);}}
    finally{if(!controller.signal.aborted){setBusy(false);if(resumePolling)setRefresh(value=>value+1);}}
  };
  const submit=()=>{
    if(!paper)return;const answers=submissionAnswers(paper,draft);const fingerprint=JSON.stringify({id:paper.id,answers});
    if(submitKey.current?.fingerprint!==fingerprint)submitKey.current={fingerprint,key:crypto.randomUUID()};
    void act(signal=>practiceApi.submit(paper.id,answers,submitKey.current!.key,signal));
  };
  const cancel=()=>{
    if(!paper)return;if(!cancelKey.current)cancelKey.current=crypto.randomUUID();
    void act(signal=>practiceApi.cancel(paper.id,cancelKey.current!,signal));
  };
  return <div className="practice-experience practice-paper-page space-y-5" aria-label="独立试卷页">
    <div className="practice-paper-breadcrumb no-print"><button type="button" className="button-secondary" onClick={onLibrary}>← 我的试卷</button><span className="practice-kicker" aria-hidden="true">YOUR PAPER · 专属练习空间</span>{paper&&<button type="button" className="button-quiet" disabled={busy} onClick={()=>onCreate(paper.course_id)}>新建练习 / 模拟卷</button>}</div>
    {(actionError||error)&&<div role="alert" className="no-print rounded-xl bg-red-50 p-4 text-xs leading-6 text-red-700">{actionError||error}<button type="button" className="ml-2 underline" disabled={busy||loading} onClick={()=>{setActionError('');setRefresh(value=>value+1);}}>重新读取</button></div>}
    {notFound?<section className="practice-surface practice-empty"><span className="practice-empty-mark" aria-hidden="true">?</span><h1>没有找到这份试卷</h1><p>链接可能已失效，或当前账号无法访问这份试卷。</p><button type="button" className="button-primary" onClick={onLibrary}>返回我的试卷</button></section>:!paper?<div role="status" className="practice-surface practice-library-loading"><span className="practice-loading-orbit" aria-hidden="true">✦</span><p>{loading?'正在读取试卷…':'可以返回我的试卷，重新选择需要打开的记录。'}</p></div>:pending(paper)?<section className="practice-surface practice-generation" aria-label="试卷生成进度"><div className="practice-generation-heading"><div className="practice-generation-symbol" aria-hidden="true"><span>✦</span></div><div><p className="practice-kicker">{paper.status==='QUEUED'?'IN THE QUEUE':'A GOOD PAPER TAKES SHAPE'}</p><h1>{paper.status==='QUEUED'?'试卷已排队':practiceIsAdjusting(paper)?'正在完善试卷':'正在生成试卷'}</h1><p className="practice-generation-title">{paper.title} · {paper.question_count} 题</p></div><span className="practice-live-badge"><span aria-hidden="true"/>自动更新</span></div><p className="practice-generation-note">任务已保存，可以离开本页，稍后从“我的试卷”继续查看。</p><PracticeProcess paper={paper}/><div className="practice-generation-footer"><p>页面展示的是后台实际处理记录。</p><button type="button" className="button-secondary" disabled={busy} onClick={cancel}>{busy?'正在保存…':'取消本次生成'}</button></div></section>:paper.status==='SUCCEEDED'?<PracticePaperView paper={paper} draft={draft} busy={busy} onChange={changeDraft} onSubmit={submit} onCancel={cancel}/>:<section className="practice-surface practice-empty"><span className="practice-empty-mark" aria-hidden="true">{paper.status==='CANCELLED'?'−':'!'}</span><h1>{paper.status==='CANCELLED'?'本次生成已取消':'试卷暂未生成完成'}</h1><div className="mt-3">{paper.status==='CANCELLED'?<p>这次任务已结束，记录仍保留在“我的试卷”。</p>:<PracticeFailure paper={paper}/>}</div><button type="button" className="button-primary" onClick={()=>onCreate(paper.course_id)}>重新出题</button></section>}
  </div>;
}
