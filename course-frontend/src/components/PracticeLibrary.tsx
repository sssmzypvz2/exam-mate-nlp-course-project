import { useEffect,useRef,useState } from 'react';
import { practiceApi } from '../practiceApi';
import { ApiError } from '../api';
import type { PracticeLibrary as LibraryData,PracticeLibraryItem,PracticeStatus } from '../practiceTypes';
import { difficultyNames,modeNames,weakModelNotice } from '../practice';
import type { CourseSelection } from '../types';
import './practice-experience.css';

export interface LibraryFilters {q:string;status:PracticeStatus|'';offset:number}
const limit=12;
const statuses:{value:PracticeStatus|'';label:string}[]=[{value:'',label:'全部'},{value:'QUEUED',label:'排队中'},{value:'RUNNING',label:'生成中'},{value:'SUCCEEDED',label:'已生成'},{value:'FAILED',label:'未完成'},{value:'CANCELLED',label:'已取消'}];
const tiers={basic:'基础',advanced:'进阶',expert:'高阶推理'};
const isPending=(paper:PracticeLibraryItem)=>paper.status==='QUEUED'||paper.status==='RUNNING';
const hasWarnings=(paper:PracticeLibraryItem)=>paper.status==='SUCCEEDED'&&paper.progress?.stage==='COMPLETED_WITH_WARNINGS';
function status(paper:PracticeLibraryItem){return paper.status==='SUCCEEDED'?(paper.answers_revealed?'已提交':'待作答'):statuses.find(item=>item.value===paper.status)?.label||paper.status;}
function action(paper:PracticeLibraryItem){return isPending(paper)?'查看进度':paper.status==='SUCCEEDED'?(paper.answers_revealed?'查看答卷':'开始作答'):'查看详情';}

export function PracticeLibrary({courses,courseId,filters,onFilters,onCourse,onOpen,onCreate}:{courses:CourseSelection[];courseId?:string;filters:LibraryFilters;onFilters:(filters:LibraryFilters)=>void;onCourse:(courseId?:string)=>void;onOpen:(id:string)=>void;onCreate:()=>void}){
  const [data,setData]=useState<LibraryData|null>(null);
  const [search,setSearch]=useState(filters.q);
  const [loading,setLoading]=useState(true);
  const [refreshing,setRefreshing]=useState(false);
  const [error,setError]=useState('');
  const [revision,setRevision]=useState(0);
  const latest=useRef(onFilters);latest.current=onFilters;
  useEffect(()=>setSearch(filters.q),[filters.q]);
  useEffect(()=>{
    const controller=new AbortController();let timer:ReturnType<typeof setTimeout>|undefined;
    setLoading(true);setData(null);setError('');
    const read=async(initial=false)=>{
      if(!initial)setRefreshing(true);
      try{
        const result=await practiceApi.library({course_id:courseId,q:filters.q,status:filters.status||undefined,offset:filters.offset,limit},controller.signal);
        if(controller.signal.aborted)return;
        if(result.offset!==filters.offset||result.limit!==limit||result.papers.some(paper=>courseId&&paper.course_id!==courseId))throw new Error('试卷记录与查询条件不一致，请刷新后重试。');
        if(filters.offset>0&&filters.offset>=result.total){latest.current({...filters,offset:result.total?Math.floor((result.total-1)/limit)*limit:0});return;}
        setData(result);setError('');
        if(result.papers.some(isPending))timer=setTimeout(()=>void read(),4000);
      }catch(cause){if(!controller.signal.aborted){setError(cause instanceof Error?cause.message:'暂时无法查询试卷，请重试。');if(!(cause instanceof ApiError&&cause.status>=400&&cause.status<500&&cause.status!==429))timer=setTimeout(()=>void read(),8000);}}
      finally{if(!controller.signal.aborted){setLoading(false);setRefreshing(false);}}
    };
    void read(true);return()=>{controller.abort();clearTimeout(timer);};
  },[courseId,filters.q,filters.status,filters.offset,revision]);
  const filtered=!!(filters.q||filters.status||courseId);
  const selectedCourse=courses.find(course=>course.id===courseId);
  return <section aria-label="我的试卷" className="practice-experience practice-library">
    <header className="practice-page-heading"><div><p className="practice-kicker">PAPER COLLECTION · 我的练习收藏</p><h1>每一份练习，都在这里。</h1><p>生成中可以离开，回来时继续查看进度、作答与参考解析。</p></div><button type="button" className="button-primary practice-new-paper" onClick={onCreate}><span aria-hidden="true">＋</span> 新建试卷</button></header>
    <div className="practice-surface practice-library-filters">
      <form className="practice-library-search" onSubmit={event=>{event.preventDefault();onFilters({...filters,q:search.trim(),offset:0});}}><label><span className="practice-search-symbol" aria-hidden="true">⌕</span><span className="sr-only">搜索试卷标题</span><input className="field" aria-label="搜索试卷标题" placeholder="找一份试卷，输入名称即可…" maxLength={120} value={search} onChange={event=>setSearch(event.target.value)}/></label><button type="submit" className="button-primary">查询</button><button type="button" className="button-quiet" disabled={loading||refreshing} onClick={()=>setRevision(value=>value+1)}>{refreshing?'更新中…':'刷新'}</button></form>
      <fieldset className="practice-status-filter"><legend className="sr-only">试卷状态</legend><div className="practice-status-tabs">{statuses.map(item=><button type="button" key={item.value} aria-pressed={filters.status===item.value} onClick={()=>onFilters({...filters,status:item.value,offset:0})}>{item.value&&<span className={`practice-status-dot status-${item.value.toLowerCase()}`} aria-hidden="true"/>}{item.label}</button>)}</div></fieldset>
      {courses.length>0&&<fieldset className="practice-course-filter"><legend>课程</legend><div className="practice-course-options"><button type="button" aria-pressed={!courseId} onClick={()=>onCourse()}>全部课程</button>{courses.map(course=><button type="button" key={course.id} aria-pressed={courseId===course.id} title={course.name} onClick={()=>onCourse(course.id)}>{course.name}{course.archived?' · 已归档':''}</button>)}</div></fieldset>}
    </div>
    {error&&<div role="alert" className="practice-alert practice-alert-error">{error}<button type="button" className="ml-3 underline" onClick={()=>setRevision(value=>value+1)}>重新查询</button></div>}
    {loading?<div role="status" className="practice-surface practice-library-loading"><span className="practice-loading-orbit" aria-hidden="true">✦</span><p>正在查询你的试卷…</p></div>:data&&<>
      <div className="practice-result-heading"><div><p>共 <strong>{data.total}</strong> 份试卷</p>{filtered&&<span>{selectedCourse?.name||'全部课程'} · {statuses.find(item=>item.value===filters.status)?.label}{filters.q?` · “${filters.q}”`:''}</span>}</div>{filtered&&<button type="button" className="button-quiet" onClick={()=>{setSearch('');onFilters({q:'',status:'',offset:0});onCourse();}}>清除筛选</button>}</div>
      {data.papers.length===0?<div className="practice-surface practice-empty"><span className="practice-empty-mark" aria-hidden="true">▤</span><h2>{filtered?'没有符合条件的试卷':'还没有出题记录'}</h2><p>{filtered?'换个名称或筛选条件再查找。':'先选择课程和范围，创建第一份练习或模拟卷。'}</p>{!filtered&&<button type="button" className="button-primary" onClick={onCreate}>创建第一份试卷</button>}</div>:<div className="practice-library-grid" aria-label="试卷查询结果">{data.papers.map(paper=><article key={paper.id} className={`practice-paper-card ${isPending(paper)?'is-pending':''}`}>
        <div className="practice-card-top"><span className={`practice-paper-icon ${paper.mode==='MOCK'?'is-mock':''}`} aria-hidden="true">{paper.mode==='MOCK'?'▦':'▤'}</span><span className={`practice-status-badge status-${paper.status.toLowerCase()}`}><span aria-hidden="true"/>{status(paper)}</span></div>
        <p className="practice-card-course" title={paper.course_name}>{paper.course_name}</p><h2><button type="button" onClick={()=>onOpen(paper.id)}>{paper.title}</button></h2>
        <p className="practice-card-tags">{modeNames[paper.mode]} · {paper.question_count} 题 · {tiers[paper.tier_id]} · {difficultyNames[paper.difficulty]}</p>
        <div className="practice-card-message">{isPending(paper)&&<span className="practice-pending-dots" aria-hidden="true"><i/><i/><i/></span>}<p>{isPending(paper)?paper.progress?.message||'任务已保存，正在准备出题。':paper.status==='SUCCEEDED'?(hasWarnings(paper)?weakModelNotice:paper.answers_revealed?'答卷与参考解析已保存，可随时查看。':'试卷已准备好，可以开始作答。'):paper.status==='FAILED'?'本次出题未完成，进入详情查看情况。':'本次出题已取消，记录继续保留。'}</p></div>
        <div className="practice-card-footer"><time dateTime={paper.created_at}>{new Date(paper.created_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'})}</time><button type="button" onClick={()=>onOpen(paper.id)}>{action(paper)} <span aria-hidden="true">↗</span></button></div>
      </article>)}</div>}
      {data.total>limit&&<nav aria-label="试卷分页" className="practice-pagination"><button type="button" className="button-secondary" disabled={!filters.offset} onClick={()=>onFilters({...filters,offset:Math.max(0,filters.offset-limit)})}>上一页</button><span>第 {Math.floor(filters.offset/limit)+1} / {Math.ceil(data.total/limit)} 页</span><button type="button" className="button-secondary" disabled={filters.offset+limit>=data.total} onClick={()=>onFilters({...filters,offset:filters.offset+limit})}>下一页</button></nav>}
    </>}
  </section>;
}
