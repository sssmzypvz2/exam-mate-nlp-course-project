import { lazy,Suspense,useEffect, useState } from 'react';
import { useCourse } from './useCourse';
import { useSession } from './useSession';
import { UploadPanel } from './components/UploadPanel';
import { CourseMap } from './components/CourseMap';
import { AgentQuestion } from './components/AgentQuestion';
import { SyllabusView } from './components/SyllabusView';
import { Home } from './components/Home';
import { WorkspaceShell } from './components/WorkspaceShell';
import type { WorkspaceNavGroup } from './components/WorkspaceShell';
import { AccountPanel } from './components/AccountPanel';
import { AdminPanel } from './components/AdminPanel';
import { CourseManager } from './components/CourseManager';
import { CourseHistory } from './components/CourseHistory';
import { DocumentLibrary } from './components/DocumentLibrary';
import { AnalysisProgress } from './components/AnalysisProgress';
import { ScopeProgress } from './components/ScopeProgress';
import { EmailActionPage } from './components/EmailActionPage';
import { PracticeLibrary } from './components/PracticeLibrary';
import type { LibraryFilters } from './components/PracticeLibrary';
import { useWorkspaceNavigation } from './workspaceNavigation';
import type { WorkspaceView as View } from './workspaceNavigation';
const PracticePanel=lazy(()=>import('./components/PracticePanel').then(module=>({default:module.PracticePanel})));
const PracticePaperPage=lazy(()=>import('./components/PracticePaperPage').then(module=>({default:module.PracticePaperPage})));

const names:Record<View,string>={courses:'我的课程',map:'确认范围',materials:'资料',syllabus:'当前大纲',practice:'新建试卷',papers:'我的试卷',paper:'试卷详情',details:'知识点明细',history:'确认历史',account:'账号与安全',admin:'网站管理'};
const descriptions:Record<View,string>={courses:'把课件、教材和课堂线索，整理成属于自己的复习空间。',map:'先确认章节与专题，再核实关键细节；随时停下，保留当前进度。',materials:'资料放在一起，来源分别保留。先整理线索，再开始分析。',syllabus:'查看已确认、范围推定与待核实内容，每个决定都有来处。',practice:'以当前课程范围为依据，设置题量、难度与出题档次。',papers:'查找你的练习与模拟卷，继续作答，或查看生成进度。',paper:'生成进度、作答草稿和参考解答，都保留在这张试卷中。',details:'按需查看知识点与资料依据，纠正或撤销时保留历史。',history:'决定可以更新，每一次确认、更正与撤销都有迹可循。',account:'管理登录密码与找回邮箱，保护你的个人课程空间。',admin:'查看服务运行与账号状态，管理已授权的网站设置。'};
export default function RealApp() {
  const session=useSession();
  const [loginRequested,setLoginRequested]=useState(false);
  const [emailLink,setEmailLink]=useState(()=>{
    const params=new URLSearchParams(location.search);const requested=params.get('auth_action');
    const tokens=[...params.getAll('token'),...new URLSearchParams(location.hash.slice(1)).getAll('token')];
    if(!params.has('auth_action')&&!tokens.length)return null;
    const action=params.getAll('auth_action').length===1&&(requested==='verify-email'||requested==='reset-password')?requested:'invalid';
    return {action,token:tokens.length===1?tokens[0]:''} as {action:'verify-email'|'reset-password'|'invalid';token:string};
  });
  const [workspace,setWorkspace]=useState(()=>new URLSearchParams(location.search).get('workspace')==='1');
  useEffect(()=>{const pop=()=>setWorkspace(new URLSearchParams(location.search).get('workspace')==='1');window.addEventListener('popstate',pop);return()=>window.removeEventListener('popstate',pop);},[]);
  useEffect(()=>{const url=new URL(location.href);if(workspace)url.searchParams.set('workspace','1');else url.searchParams.delete('workspace');history.replaceState(null,'',url);},[workspace]);
  if(emailLink)return <EmailActionPage action={emailLink.action} token={emailLink.token} onComplete={()=>void session.check()} onBack={()=>{setEmailLink(null);setLoginRequested(true);setWorkspace(false);void session.check();}}/>;
  if(!workspace||!session.authenticated||!session.user)return <Home initialLoginOpen={loginRequested} demoOnly={false} session={session} onDemo={()=>{const url=new URL(location.href);url.searchParams.delete('workspace');url.searchParams.set('demo','1');url.searchParams.set('view','courses');location.assign(url.pathname+url.search);}} onWorkspace={()=>setWorkspace(true)}/>;
  return <Workspace key={session.user.id} session={session} onHome={()=>setWorkspace(false)}/>;
}
function Workspace({session,onHome}:{session:ReturnType<typeof useSession>;onHome:()=>void}) {
  const user=session.user!;
  const state=useCourse(!user.must_change_password,user.id);
  const {route,navigate}=useWorkspaceNavigation();
  const [libraryFilters,setLibraryFilters]=useState<LibraryFilters>({q:'',status:'',offset:0});
  const current=user.must_change_password?'account':route.view==='admin'&&user.role!=='ADMIN'?'courses':route.view;
  const activeCourses=state.courses.filter(course=>!course.archived);
  const courseName=state.data?.course||state.selection?.name||'';
  const isCourse=['map','materials','syllabus','practice','details','history'].includes(current);
  const go=(next:View,courseId?:string)=>{navigate({view:next,courseId});window.scrollTo({top:0,behavior:'smooth'});};
  const open=(id:string)=>{state.selectCourse(id);go(current==='practice'?'practice':'map',id);};
  const openPaper=(paperId:string,courseId?:string)=>{navigate({view:'paper',paperId,courseId});window.scrollTo({top:0,behavior:'smooth'});};
  const requestedCourse=isCourse&&route.courseId?state.courses.find(course=>course.id===route.courseId):undefined;
  useEffect(()=>{if(isCourse&&route.courseId&&requestedCourse&&!requestedCourse.archived&&state.courseId!==route.courseId)state.selectCourse(route.courseId);},[isCourse,route.courseId,requestedCourse,state.courseId,state.selectCourse]);
  const unavailableCourse=isCourse&&!!route.courseId&&!state.coursesLoading&&(!requestedCourse||requestedCourse.archived);
  const waitingCourse=isCourse&&!!route.courseId&&!unavailableCourse&&state.courseId!==route.courseId;
  const noCourse=isCourse&&!state.courseId&&!route.courseId;
  const groups:WorkspaceNavGroup[]=[
    {label:'课程工作流',items:(['courses','materials','map','syllabus'] as const).map(id=>({id,label:names[id],icon:id,disabled:user.must_change_password}))},
    {label:'练习与记录',items:(['practice','papers','details','history'] as const).map(id=>({id,label:names[id],icon:id,disabled:user.must_change_password}))},
    {label:'个人空间',items:[{id:'account',label:names.account,icon:'account'},...(user.role==='ADMIN'?[{id:'admin',label:names.admin,icon:'admin' as const,disabled:user.must_change_password}]:[])]},
  ];
  const displayView=noCourse?'courses':current;
  const courseControl=isCourse&&state.courseId&&!unavailableCourse&&!waitingCourse?<label>当前课程<select className="field" aria-label="切换课程" value={state.selection?.id||''} disabled={!!state.busy||state.coursesLoading} onChange={event=>open(event.target.value)}>{activeCourses.map(course=><option key={course.id} value={course.id}>{course.name}</option>)}</select></label>:undefined;
  return <WorkspaceShell current={current} groups={groups} onNavigate={id=>go(id as View)} onHome={onHome} busy={!!state.busy} title={names[displayView]} subtitle={isCourse&&courseName&&!noCourse&&!unavailableCourse&&!waitingCourse?`${courseName} · ${descriptions[displayView]}`:descriptions[displayView]} eyebrow={current==='map'?'FIND YOUR COURSE SCOPE':current==='practice'||current==='paper'||current==='papers'?'MAKE ROOM FOR PRACTICE':'YOUR STUDY SPACE'} userName={user.display_name} onLogout={()=>void session.logout()} logoutDisabled={session.busy} compact={current==='map'&&!noCourse} courseControl={courseControl} footer="考前搭子 · 以资料为线索，以确认定边界。">
      {state.error&&current!=='paper'&&current!=='papers'&&<div role="alert" className="no-print mb-4 rounded-xl border border-red-100 bg-red-50 px-4 py-3 text-xs leading-6 text-red-700">{state.error}<button className="ml-2 underline" disabled={!!state.busy||state.loading} onClick={()=>void state.refresh()}>刷新</button></div>}
      {state.notice&&current!=='paper'&&current!=='papers'&&<p role="status" className="no-print mb-4 text-xs leading-6 text-blue-700">{state.notice}</p>}
      {(current==='courses'||noCourse)&&<CourseManager courses={state.courses} loading={state.coursesLoading} busy={!!state.busy} onCreate={async name=>{const ok=await state.createCourse(name);if(ok)go('materials');return ok;}} onUpdate={state.updateCourse} onOpen={open}/>}
      {current==='account'&&<AccountPanel session={session}/>}
      {current==='admin'&&user.role==='ADMIN'&&<AdminPanel currentUser={user} onSessionRefresh={session.check}/>}
      {current==='papers'&&<PracticeLibrary key={user.id} courses={state.courses} courseId={route.courseId} filters={libraryFilters} onFilters={setLibraryFilters} onCourse={id=>{setLibraryFilters(value=>({...value,offset:0}));go('papers',id);}} onOpen={id=>openPaper(id,route.courseId)} onCreate={()=>go('practice')}/>}
      {current==='paper'&&route.paperId&&<Suspense fallback={<p className="py-10 text-center text-xs text-slate-400">正在打开试卷…</p>}><PracticePaperPage paperId={route.paperId} userId={user.id} onLibrary={()=>go('papers',route.courseId)} onCreate={id=>{state.selectCourse(id);go('practice',id);}}/></Suspense>}
      {unavailableCourse&&<div role="alert" className="rounded-2xl border border-slate-200 bg-white p-8 text-center"><h1 className="text-lg font-semibold text-slate-800">{requestedCourse?.archived?'这门课程已归档':'当前账号无法打开这门课程'}</h1><p className="mt-3 text-xs leading-6 text-slate-500">{requestedCourse?.archived?'历史试卷仍可从“我的试卷”查看。恢复课程后，可以继续新建试卷。':'请从自己的课程列表重新选择。'}</p><button type="button" className="button-primary mt-5" onClick={()=>go('courses')}>我的课程</button></div>}
      {waitingCourse&&<p role="status" className="py-10 text-center text-sm text-slate-400">正在打开课程…</p>}
      {state.courseId&&!unavailableCourse&&!waitingCourse&&<>
        {current==='map'&&<>
          <ScopeProgress data={state.data} paused={!!state.questions?.session_paused||state.questions?.reason==='QUESTION_BUDGET'} busy={!!state.busy} onPause={()=>void state.pause()} onResume={()=>void state.resume()}/>
          <AnalysisProgress data={state.data} compact/>
          <AgentQuestion key={state.courseId} data={state.data} questions={state.questions} busy={!!state.busy} onAnswer={(option,ids)=>void state.answer(option,ids)} onAnswerGroup={answers=>void state.answerTopics(answers)} draft={state.answerDraft} onDraftChange={state.updateAnswerDraft} onAnswerScope={answer=>void state.answerScope(answer)} scopeDraft={state.scopeDraft} onScopeDraftChange={state.updateScopeDraft} onContinueDetails={()=>void state.continueDetails()} onPractice={()=>go('practice')} onSyllabus={()=>go('syllabus')} onPlan={()=>void state.plan()} onResume={()=>void state.resume()} onMaterials={()=>go('materials')}/>
        </>}
        {current==='materials'&&<><AnalysisProgress data={state.data}/><UploadPanel key={state.courseId} data={state.data} demo={false} busy={state.busy} progress={state.uploadProgress} onUpload={state.upload} onAnalyze={(complete,force)=>void state.analyze(complete,force)} onUpdate={state.updateDocument}/><DocumentLibrary courseId={state.courseId} revision={state.data?.revision||0} busy={!!state.busy} onUpdate={state.updateDocument}/></>}
        {current==='syllabus'&&<SyllabusView data={state.data} busy={!!state.busy} onCorrect={state.correct} onChangeScopeClaim={state.changeScopeClaim} onPractice={()=>go('practice')}/>}
        {current==='practice'&&<Suspense fallback={<p className="py-10 text-center text-xs text-slate-400">正在打开出题设置…</p>}><PracticePanel key={`${user.id}:${state.courseId}`} userId={user.id} courseId={state.courseId} onCreated={paper=>openPaper(paper.id,paper.course_id)} onLibrary={()=>go('papers')}/></Suspense>}
        {current==='details'&&<CourseMap key={state.courseId} data={state.data} focusedIds={state.questions?.question?.payload.related_topics} busy={!!state.busy} onCorrect={state.correct}/>}
        {current==='history'&&<CourseHistory key={state.courseId} courseId={state.courseId}/>}
      </>}
  </WorkspaceShell>;
}



