import { useEffect, useState, type ReactNode } from 'react';
import { usePreview } from './usePreview';
import { useSession } from './useSession';
import { Home } from './components/Home';
import { WorkspaceShell } from './components/WorkspaceShell';
import type { WorkspaceIcon, WorkspaceNavGroup } from './components/WorkspaceShell';
import { PreviewMaterials } from './components/PreviewMaterials';
import { CourseMap } from './components/CourseMap';
import { AgentQuestion } from './components/AgentQuestion';
import { ScopeProgress } from './components/ScopeProgress';
import { SyllabusView } from './components/SyllabusView';
import { stats, download } from './model';
import type { QuestionDraft } from './types';

type View = 'courses' | 'map' | 'materials' | 'syllabus' | 'history' | 'usage';
const views: {id: View; icon: WorkspaceIcon; label: string; subtitle: string}[] = [
  {id: 'courses', icon: 'courses', label: '我的课程', subtitle: '从一门课开始，把零散线索放在一起。'},
  {id: 'materials', icon: 'materials', label: '课程资料', subtitle: '分清资料来源，再逐步核实课堂范围。'},
  {id: 'map', icon: 'map', label: '确认范围', subtitle: '看证据，做决定；不确定的内容继续保留。'},
  {id: 'syllabus', icon: 'syllabus', label: '当前大纲', subtitle: '带走有依据、能追溯的阶段性大纲。'},
  {id: 'history', icon: 'history', label: '确认历史', subtitle: '每一次确认、更正与撤销，都有迹可循。'},
  {id: 'usage', icon: 'usage', label: '本地数据与帮助', subtitle: '了解记录保存在何处，以及可以怎样试用。'},
];
const eventLabels: Record<string, string> = {COURSE:'课程', MATERIAL:'资料', ANALYSIS:'演示分析', ANSWER:'确认', CORRECTION:'更正', REVOKE:'撤销', CONFLICT:'冲突'};
const date = (value: string) => new Date(value).toLocaleString('zh-CN', {month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit'});

function Modal({title, children, onClose}: {title: string; children: ReactNode; onClose: () => void}) {
  useEffect(() => {
    const old = document.body.style.overflow; document.body.style.overflow = 'hidden';
    const previous = document.activeElement as HTMLElement | null;
    const timer = setTimeout(() => document.querySelector<HTMLElement>('[role="dialog"] input, [role="dialog"] button')?.focus(), 0);
    const keyboard = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
      if (event.key === 'Tab') {
        const elements = Array.from(document.querySelectorAll<HTMLElement>('[role="dialog"] button:not(:disabled), [role="dialog"] input, [role="dialog"] select'));
        const first = elements[0], last = elements.at(-1);
        if (event.shiftKey && document.activeElement === first) {event.preventDefault(); last?.focus();}
        else if (!event.shiftKey && document.activeElement === last) {event.preventDefault(); first?.focus();}
      }
    };
    window.addEventListener('keydown', keyboard);
    return () => {clearTimeout(timer); document.body.style.overflow = old; window.removeEventListener('keydown', keyboard); previous?.focus();};
  }, []);
  return <div className="no-print fixed inset-0 z-50 flex items-center justify-center overflow-y-auto bg-slate-950/35 p-5 backdrop-blur-sm" onMouseDown={event => {if (event.target === event.currentTarget) onClose();}}>
    <section role="dialog" aria-modal="true" aria-labelledby="preview-dialog-title" className="my-auto w-full max-w-md rounded-2xl bg-white p-6 shadow-xl">
      <h2 id="preview-dialog-title" className="text-xl font-semibold text-slate-900">{title}</h2>{children}
    </section>
  </div>;
}

export default function PreviewApp() {
  const [answerDraft,setAnswerDraft]=useState<QuestionDraft>({questionId:'',answers:{}});
  const state = usePreview();
  const session = useSession(false);
  const [entered, setEntered] = useState(() => new URLSearchParams(location.search).get('demo') === '1');
  const [view, setView] = useState<View>(() => {
    const value = new URLSearchParams(location.search).get('view'); return views.some(item => item.id === value) ? value as View : 'courses';
  });
  const [showArchived, setShowArchived] = useState(false);
  const [courseForm, setCourseForm] = useState<{id?: string; name: string; semester: string} | null>(null);
  const [formError, setFormError] = useState('');
  const [confirmation, setConfirmation] = useState<'reset' | 'clear' | null>(null);
  const [historyKind, setHistoryKind] = useState('ALL');
  const [historyQuery, setHistoryQuery] = useState('');
  const [courseQuery, setCourseQuery] = useState('');
  const course = state.course;
  const readOnly = state.busy || !!course?.archived;
  const currentView = views.find(item => item.id === view)!;
  const redBlack = state.data?.chapters.flatMap(chapter => chapter.topics).find(topic => topic.name === '红黑树');
  useEffect(() => {
    const url = new URL(location.href);
    if (entered) {url.searchParams.set('demo', '1'); url.searchParams.set('view', view);} else {url.searchParams.delete('demo'); url.searchParams.delete('view');}
    history.replaceState(null, '', url);
  }, [entered, view]);
  const go = (next: View) => {setView(next); window.scrollTo({top:0, behavior:'smooth'});};
  const enter = () => {setEntered(true); go('courses');};
  const newCourse = () => {setFormError(''); setCourseForm({name:'', semester:'2026 秋季'});};
  const exportLocal = () => {
    const courses = state.courses.map(item => ({...item, documents:item.documents.map(({previewUrl: _url, ...document}) => document)}));
    download('考前搭子-本地试用记录.json', JSON.stringify({format:'course-scope-local-export-v1', exportedAt:new Date().toISOString(), note:'本地模拟记录，不包含原文件或模型结果', courses}, null, 2), 'application/json;charset=utf-8');
  };
  if (!entered) return <Home onDemo={enter} onWorkspace={enter} demoOnly session={session} />;
  const filteredHistory = (course?.history || []).filter(item => (historyKind === 'ALL' || item.kind === historyKind) && `${item.title} ${item.detail}`.includes(historyQuery));
  const visibleCourses = state.courses.filter(item => item.archived === showArchived && item.name.includes(courseQuery.trim()));
  const groups:WorkspaceNavGroup[]=[{label:'课程工作流',items:views.filter(item=>['courses','materials','map','syllabus'].includes(item.id))},{label:'记录与帮助',items:views.filter(item=>['history','usage'].includes(item.id))}];
  const courseControl=view!=='courses'&&course?<label>当前课程<select className="field" aria-label="切换课程" value={course.id} disabled={state.busy} onChange={event=>state.selectCourse(event.target.value)}>{state.courses.filter(item=>!item.archived||item.id===course.id).map(item=><option key={item.id} value={item.id}>{item.name}{item.archived?'（已归档）':''}</option>)}</select></label>:undefined;
  return <>
    <WorkspaceShell current={view} groups={groups} onNavigate={id=>go(id as View)} onHome={()=>setEntered(false)} busy={state.busy} title={currentView.label} subtitle={currentView.subtitle} userName="本地体验者" mode="demo" mainId="preview-main" eyebrow={view==='courses'?'A CLEARER START':'YOUR COURSE, IN CONTEXT'} courseControl={courseControl} headerAction={import.meta.env.VITE_DEMO_ONLY!=='1'?<a href={location.pathname} className="button-secondary">进入真实分析 →</a>:undefined} footer="考前搭子 · 本地功能试用 · 仅定位已识别候选的授课范围，考试范围独立确认。">
      <div className="no-print workspace-demo-banner"><span aria-hidden="true">◇</span><p>交互演示：记录仅保存在当前浏览器。文件不会上传；演示分析使用预置示例，不解析文件或调用模型。</p></div>
      {course?.archived && view !== 'courses' && <p role="status" className="mb-4 rounded-xl bg-amber-50 p-4 text-xs leading-6 text-amber-800">当前课程已归档，可以查看记录与大纲。请在“我的课程 → 已归档”恢复后继续修改。</p>}
      {state.storageWarning && <p role="alert" className="mb-4 rounded-xl bg-amber-50 p-4 text-xs leading-6 text-amber-800">{state.storageWarning}</p>}
      {(state.error || state.notice) && <div role={state.error ? 'alert' : 'status'} className={`no-print mb-4 flex items-start justify-between gap-3 rounded-xl border p-4 text-xs leading-6 ${state.error ? 'border-red-200 bg-red-50 text-red-700' : 'border-emerald-100 bg-emerald-50 text-emerald-800'}`}><span>{state.error || state.notice}</span><button onClick={state.dismiss} aria-label="关闭操作提示" className="shrink-0 px-1">×</button></div>}
      {view === 'courses' ? <>
        <div className="mb-5 flex flex-wrap items-center justify-between gap-3"><div className="flex flex-wrap gap-2"><button className={!showArchived ? 'button-primary' : 'button-secondary'} onClick={() => setShowArchived(false)}>使用中 · {state.courses.filter(item => !item.archived).length}</button><button className={showArchived ? 'button-primary' : 'button-secondary'} onClick={() => setShowArchived(true)}>已归档 · {state.courses.filter(item => item.archived).length}</button></div><button className="button-primary" disabled={state.busy} onClick={newCourse}>＋ 新建课程</button></div>
        <input className="field mb-5 max-w-sm" aria-label="搜索课程" placeholder="搜索课程名称" value={courseQuery} onChange={event => setCourseQuery(event.target.value)} />
        <div className="grid gap-5 md:grid-cols-2 xl:grid-cols-3">{visibleCourses.map(item => {const summary = stats(item.syllabus);return <article key={item.id} className={`rounded-2xl border bg-white p-5 shadow-sm ${course?.id === item.id ? 'border-blue-200' : 'border-slate-200'}`}>
          <div className="flex items-start justify-between gap-3"><span className="flex h-11 w-11 items-center justify-center rounded-xl bg-[#edf3fa] text-lg font-semibold text-[#426aa0]">{item.name.slice(0,1)}</span><span className="rounded-full bg-slate-50 px-2 py-1 text-[10px] text-slate-500">{item.archived ? '已归档' : '本地课程'}</span></div>
          <h2 className="mt-4 break-words text-lg font-semibold text-slate-800">{item.name}</h2><p className="mt-1 text-xs text-slate-400">{item.semester || '未设置学期'}</p><div className="mt-5 grid grid-cols-3 divide-x divide-slate-100 text-center"><div><p className="text-lg font-semibold text-slate-700">{item.documents.filter(document => document.isActive).length}</p><p className="mt-1 text-[10px] text-slate-400">份有效资料</p></div><div><p className="text-lg font-semibold text-slate-700">{summary.total}</p><p className="mt-1 text-[10px] text-slate-400">个候选</p></div><div><p className="text-lg font-semibold text-amber-600">{summary.pending}</p><p className="mt-1 text-[10px] text-slate-400">个待确认</p></div></div>
          <div className="mt-5 flex flex-wrap gap-2 border-t border-slate-100 pt-4"><button className="button-primary" disabled={state.busy} onClick={() => {state.selectCourse(item.id); go(item.syllabus.chapters.length ? 'map' : 'materials');}}>打开课程 →</button><button className="button-quiet" disabled={state.busy || item.archived} onClick={() => {setFormError('');setCourseForm({id:item.id,name:item.name,semester:item.semester});}}>编辑</button><button className="button-quiet" disabled={state.busy} onClick={() => state.archiveCourse(item.id,!item.archived)}>{item.archived ? '恢复' : '归档'}</button></div>
        </article>;})}</div>
        {!visibleCourses.length && <div className="rounded-2xl border border-dashed border-slate-300 bg-white p-12 text-center"><h2 className="font-medium text-slate-700">{courseQuery ? '没有找到这门课程' : showArchived ? '还没有归档课程' : '这里准备好迎接你的第一门课'}</h2><p className="mt-3 text-xs leading-6 text-slate-500">{courseQuery ? '换个关键词，或查看另一组课程。' : '可以新建一门课程，用自己的文件体验资料管理和示例分析。'}</p></div>}
        <div className="mt-7 grid gap-4 sm:grid-cols-3">{[['01','整理资料','先打开示例，或新建课程添加本地文件。'],['02','逐个确认','从教材独有的红黑树开始，试试回答与更正。'],['03','保留依据','模拟新证据冲突，再导出当前大纲。']].map(([n,title,body]) => <div key={n} className="rounded-xl border border-slate-200/70 p-4"><span className="text-xs font-semibold text-blue-400">{n}</span><h3 className="mt-2 text-sm font-medium text-slate-700">{title}</h3><p className="mt-2 text-xs leading-6 text-slate-500">{body}</p></div>)}</div>
      </> : view === 'usage' ? <>
        <div className="grid gap-4 sm:grid-cols-3">{[['模型调用','0 次','本地预览不请求模型'],['模型费用','¥0','没有产生API用量'],['本地课程',`${state.courses.length} 门`,'仅保存在当前浏览器']].map(([label,value,note]) => <div key={label} className="rounded-2xl border border-slate-200 bg-white p-6"><p className="text-xs text-slate-500">{label}</p><p className="mt-3 text-3xl font-semibold text-[#223e5e]">{value}</p><p className="mt-3 text-[11px] text-slate-400">{note}</p></div>)}</div>
        <section className="mt-6 rounded-2xl border border-slate-200 bg-white p-6"><h2 className="text-lg font-semibold text-slate-800">你的记录保存在这里</h2><p className="mt-3 text-sm leading-7 text-slate-500">课程信息、示例候选和操作历史保存在此浏览器。刷新可以继续；更换浏览器或清除网站数据后不会同步。原文件不会上传，也不写入浏览器存储，刷新后查看原件需要重新选择文件。</p><div className="mt-4 flex flex-wrap gap-3"><button className="button-secondary" onClick={exportLocal}>导出本地试用记录</button><button className="button-secondary !text-red-600" disabled={state.busy} onClick={() => setConfirmation('clear')}>清空本地试用数据</button></div><p className="mt-3 text-[11px] text-slate-400">导出JSON用于查看和留存，本版暂不支持从文件恢复。</p></section>
        <section className="mt-6 rounded-2xl border border-slate-200 bg-white p-6"><h2 className="text-lg font-semibold text-slate-800">可以这样试一遍</h2><div className="mt-4 space-y-3">{[
          ['我自己的文件会被分析吗？','不会。本版只记录文件信息并支持本页查看，演示分析载入固定示例候选，与文件内容无关。'],
          ['怎样体验冲突？','进入范围确认，对红黑树明确回答，再点击“模拟新证据冲突”；原决定保留，等待专门澄清。'],
          ['为什么回答不确定后不继续问？','系统保留待确认并暂停追问。可以查看大纲，或在知识点详情中主动更正。'],
          ['确定度100%表示会考吗？','表示你对讲过或没讲的决定很明确。考试范围仍需独立确认。'],
        ].map(([q,a]) => <details key={q} className="rounded-xl bg-slate-50 p-4"><summary className="cursor-pointer text-sm font-medium text-slate-700">{q}</summary><p className="mt-3 text-xs leading-7 text-slate-500">{a}</p></details>)}</div></section>
      </> : !course ? <div className="rounded-2xl border border-slate-200 bg-white p-12 text-center"><h2 className="text-lg font-semibold text-slate-800">先选择一门课程</h2><p className="mt-3 text-sm text-slate-500">新建课程后，可以体验资料管理和范围确认。</p><button className="button-primary mt-5" onClick={newCourse}>新建课程</button><button className="button-secondary ml-2 mt-5" onClick={() => go('courses')}>查看课程</button></div> : view === 'materials' ? <PreviewMaterials key={course.id} course={course} busy={state.busy} onAdd={state.addFiles} onUpdate={state.updateDocument} onDelete={state.deleteDocument} onAnalyze={state.analyze} onCancel={state.cancelAnalysis} /> : view === 'syllabus' ? <SyllabusView key={course.id} data={state.data} busy={readOnly} onCorrect={state.correct} /> : view === 'history' ? <section className="rounded-2xl border border-slate-200 bg-white p-5 sm:p-6">
        <div className="flex flex-wrap items-center justify-between gap-3"><div><h2 className="text-lg font-semibold text-slate-800">决定会更新，历史会保留。</h2><p className="mt-2 text-xs leading-6 text-slate-500">当前课程共 {course.history.length} 条本地记录，包含资料与范围决定。</p></div><button className="button-secondary" onClick={() => download(`${course.name}-决定历史.json`,JSON.stringify(course.history,null,2),'application/json;charset=utf-8')}>导出历史</button></div>
        <div className="mt-5 flex flex-wrap gap-3"><input className="field max-w-xs" aria-label="搜索历史" placeholder="搜索知识点或原因" value={historyQuery} onChange={event => setHistoryQuery(event.target.value)} /><select className="field max-w-40" aria-label="筛选历史类型" value={historyKind} onChange={event => setHistoryKind(event.target.value)}><option value="ALL">全部操作</option>{Object.entries(eventLabels).map(([key,label]) => <option key={key} value={key}>{label}</option>)}</select></div>
        <ol className="mt-5 divide-y divide-slate-100">{filteredHistory.map(item => <li key={item.id} className="flex gap-4 py-5"><span aria-hidden="true" className={`mt-1 h-2.5 w-2.5 shrink-0 rounded-full ${item.kind === 'CONFLICT' ? 'bg-rose-400' : 'bg-blue-300'}`} /><div className="min-w-0 flex-1"><div className="flex flex-wrap items-center justify-between gap-2"><h3 className="break-words text-sm font-medium text-slate-800">{item.title}</h3><time dateTime={item.at} className="text-[10px] text-slate-400">{date(item.at)}</time></div><p className="mt-2 break-words text-xs leading-6 text-slate-500">{item.detail}</p>{(item.before || item.after) && <p className="mt-2 rounded-lg bg-slate-50 px-3 py-2 text-xs leading-6 text-slate-600">{item.before || '未确认'} <span className="mx-2 text-slate-300">→</span> {item.after || '待核实'}</p>}<span className="mt-2 inline-block text-[10px] text-blue-500">{eventLabels[item.kind] || item.kind} · 本地试用</span></div></li>)}</ol>
        {!filteredHistory.length && <p className="py-10 text-center text-sm text-slate-400">{historyQuery || historyKind !== 'ALL' ? '没有匹配的记录。' : '还没有操作记录，确认一次知识点就会留在这里。'}</p>}
      </section> : <>
        <div className="mx-auto max-w-4xl space-y-5">
          <ScopeProgress data={state.data} paused={!!state.questions?.session_paused} busy={readOnly} onPause={state.pause} onResume={state.resume}/>
          <AgentQuestion data={state.data} questions={state.questions} busy={readOnly} onAnswer={state.answer} onAnswerGroup={state.answerTopics} draft={answerDraft} onDraftChange={(questionId,answers)=>setAnswerDraft({questionId,answers})} onSyllabus={() => go('syllabus')} onPlan={state.plan} onResume={state.resume} onMaterials={() => go('materials')} />
          <details className="rounded-2xl border border-slate-200 bg-white p-5 sm:p-6"><summary className="cursor-pointer text-sm font-medium text-slate-700">查看知识点地图（可选）</summary><div className="mt-5"><CourseMap key={course.id} data={state.data} focusedIds={state.questions?.question?.payload.related_topics} busy={readOnly} onCorrect={state.correct}/></div></details>
          <section className="no-print flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-slate-200 bg-white p-5"><div><h2 className="text-sm font-medium text-slate-700">更多演示操作</h2><p className="mt-2 text-[11px] leading-6 text-slate-500">确认红黑树后，可模拟新证据冲突；更正与撤销可在知识点地图中体验。</p></div><div className="flex flex-wrap gap-2"><button className="button-secondary" disabled={readOnly || !redBlack?.active_confirmation_id || redBlack.has_conflict} onClick={state.revealConflict}>模拟新证据冲突</button><button className="button-secondary" onClick={()=>go('history')}>查看确认历史</button><button className="button-quiet" disabled={readOnly} onClick={() => setConfirmation('reset')}>恢复当前示例</button></div></section>
        </div>
      </>}
    </WorkspaceShell>
    {courseForm && <Modal title={courseForm.id ? '编辑课程' : '新建一门课程'} onClose={() => setCourseForm(null)}><form className="mt-5 space-y-4" onSubmit={event => {event.preventDefault(); if(!courseForm.name.trim()) {setFormError('请输入课程名称。'); return;} if(courseForm.id) state.renameCourse(courseForm.id,courseForm.name.trim(),courseForm.semester.trim()); else {state.createCourse(courseForm.name.trim(),courseForm.semester.trim());go('materials');} setCourseForm(null);}}><label className="block text-xs text-slate-600">课程名称<input className="field mt-2" maxLength={100} placeholder="例如：数据结构与算法" value={courseForm.name} onChange={event => setCourseForm({...courseForm,name:event.target.value})} /></label><label className="block text-xs text-slate-600">学期（可选）<input className="field mt-2" maxLength={50} placeholder="例如：2026 秋季" value={courseForm.semester} onChange={event => setCourseForm({...courseForm,semester:event.target.value})} /></label>{formError && <p role="alert" className="text-xs text-red-600">{formError}</p>}<p className="text-[11px] leading-6 text-slate-400">保存在当前浏览器，无需账号。新课程的演示分析会载入固定的数据结构示例。</p><div className="flex justify-end gap-2"><button type="button" className="button-secondary" onClick={() => setCourseForm(null)}>取消</button><button className="button-primary" disabled={state.busy}>保存课程</button></div></form></Modal>}
    {confirmation && <Modal title={confirmation === 'clear' ? '清空本地试用数据？' : '恢复当前课程示例？'} onClose={() => setConfirmation(null)}><p className="mt-4 text-sm leading-7 text-slate-500">{confirmation === 'clear' ? '将移除此浏览器中的全部课程与操作记录。建议先导出留存，此操作无法撤销。' : '将重置当前课程的示例候选、资料和操作记录。其他课程不受影响；你可以先导出当前大纲或历史。'}</p><div className="mt-6 flex justify-end gap-2"><button className="button-secondary" onClick={() => setConfirmation(null)}>取消</button><button className="button-primary !bg-red-600" onClick={() => {if(confirmation === 'clear') {state.clearAll();go('courses');} else state.resetCourse();setConfirmation(null);}}>确认{confirmation === 'clear' ? '清空' : '恢复'}</button></div></Modal>}
  </>;
}


