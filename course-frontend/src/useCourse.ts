import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ApiClient, ApiError } from './api';
import { DemoClient, demoCourseId } from './demo';
import { startPolling } from './polling';
import { answerTopicIds,groupAnswerFingerprint } from './questionPresentation';
import { scopeAnswerFingerprint } from './scopePresentation';
import type { AnswerOption, Correction, CourseSelection, Gateway, QuestionDraft, Questions, ScopeAnswer, ScopeDraft, SourceType, Syllabus, Topic, TopicAnswer } from './types';

const storageKey = 'course-scope.selection.v1';
function restored(identity: string): CourseSelection | null {
  try {const raw: unknown = JSON.parse(localStorage.getItem(`${storageKey}:${identity}`) || 'null');
    if (raw && typeof raw === 'object' && 'id' in raw && 'name' in raw && typeof raw.id === 'string' && typeof raw.name === 'string') return {id: raw.id, name: raw.name, archived: false};
  } catch { /* Optional browser storage. */ } return null;
}
function rememberFor(identity: string, course: CourseSelection | null) {
  try {if (course) localStorage.setItem(`${storageKey}:${identity}`, JSON.stringify({id: course.id, name: course.name})); else localStorage.removeItem(`${storageKey}:${identity}`);} catch { /* Optional. */ }
}
const message = (cause: unknown) => cause instanceof Error ? cause.message : '操作失败，请稍后再试。';
export function useCourse(authenticated: boolean, identity = 'anonymous') {
  const [mode, setMode] = useState<'live' | 'demo'>(() => new URLSearchParams(location.search).get('demo') === '1' ? 'demo' : 'live');
  const [selection, setSelection] = useState<CourseSelection | null>(() => restored(identity));
  const remember = useCallback((course: CourseSelection | null) => rememberFor(identity, course), [identity]);
  const [courses, setCourses] = useState<CourseSelection[]>([]);
  const [coursesLoading, setCoursesLoading] = useState(false);
  const [data, setData] = useState<Syllabus | null>(null);
  const [questions, setQuestions] = useState<Questions | null>(null);
  const [answerDraft,setAnswerDraft]=useState<QuestionDraft>({questionId:'',answers:{}});
  const [scopeDraft,setScopeDraft]=useState<ScopeDraft>({questionId:'',answer:{}});
  const [busy, setBusy] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [readError, setReadError] = useState('');
  const [notice, setNotice] = useState('');
  const [activity, setActivity] = useState<string[]>([]);
  const [uploadProgress, setUploadProgress] = useState({done: 0, total: 0});
  const busyRef = useRef<string | null>(null);
  const reading = useRef(false);
  const requestNumber = useRef(0);
  const readController = useRef<AbortController | null>(null);
  const activityContext = useRef('');
  const mutationKey = useRef<{fingerprint: string; key: string} | null>(null);
  const mounted = useRef(true);
  useEffect(() => {mounted.current = true; return () => {mounted.current = false;};}, []);
  const [demo, setDemo] = useState(() => new DemoClient());
  const live = useMemo(() => new ApiClient(), []);
  const gateway:Gateway = mode === 'demo' ? demo : live;
  const courseId = mode === 'demo' ? demoCourseId : selection?.id || null;
  const enabled = mode === 'demo' || authenticated;

  useEffect(() => {
    const url = new URL(location.href);
    if (mode === 'demo') url.searchParams.set('demo', '1'); else url.searchParams.delete('demo');
    history.replaceState(null, '', url);
  }, [mode]);

  const loadCourses = useCallback(async (signal?: AbortSignal) => {
    const result = await live.courses(signal);
    if (signal?.aborted) return;
    setCourses(result.courses);
    setSelection(current => {
      const next = result.courses.find(course => course.id === current?.id && !course.archived) || null;
      remember(next); return next;
    });
  }, [live, remember]);
  useEffect(() => {
    if (!authenticated) {setCourses([]); return;}
    const controller = new AbortController(); setCoursesLoading(true);
    void loadCourses(controller.signal).catch(cause => {if (!controller.signal.aborted) setError(message(cause));})
      .finally(() => {if (!controller.signal.aborted) setCoursesLoading(false);});
    return () => controller.abort();
  }, [authenticated, loadCourses]);

  const refresh = useCallback(async (overrideId?: string | null, silent = false) => {
    const id = overrideId || courseId;
    if (!id || !enabled || !mounted.current) return;
    if (silent && reading.current) return;
    readController.current?.abort();
    const controller = new AbortController(); readController.current = controller;
    const request = ++requestNumber.current;
    reading.current = true;
    if (!silent) setLoading(true);
    try {
      let syllabus = await gateway.syllabus(id, controller.signal);
      const next = await gateway.questions(id, controller.signal);
      if (next.revision > syllabus.revision) syllabus = await gateway.syllabus(id, controller.signal);
      if (controller.signal.aborted || request !== requestNumber.current) return;
      setData(syllabus); setQuestions(next); setReadError('');
      if (mode === 'live') {const selected = {id, name: syllabus.course, archived: false}; setSelection(selected); remember(selected);}
    } catch (cause) {
      if (controller.signal.aborted || request !== requestNumber.current) return;
      setReadError(`${message(cause)} 页面会继续尝试更新，后台任务不受影响。`);
    } finally {if (request === requestNumber.current) {reading.current = false; setLoading(false);}}
  }, [gateway, courseId, mode, enabled, remember]);

  useEffect(() => {
    setData(null); setQuestions(null); setError(''); setReadError(''); setLoading(false); mutationKey.current = null;
    const context = `${mode}:${courseId}:${enabled}`;
    if (activityContext.current !== context) {setActivity([]); activityContext.current = context;}
    void refresh();
    const stop = startPolling(() => refresh(undefined, true), () => !busyRef.current && !reading.current && document.visibilityState === 'visible');
    return () => {stop(); requestNumber.current += 1; reading.current = false; readController.current?.abort();};
  }, [refresh]);

  const start = (action: string) => {
    if (busyRef.current || !enabled || !mounted.current) return false;
    busyRef.current = action; setBusy(action); setError(''); setReadError(''); setNotice(''); return true;
  };
  const finish = () => {busyRef.current = null; if (mounted.current) setBusy(null);};
  const keyFor = (fingerprint: string) => {
    if (mutationKey.current?.fingerprint !== fingerprint) mutationKey.current = {fingerprint, key: crypto.randomUUID()};
    return mutationKey.current.key;
  };
  async function perform(action: string, task: () => Promise<unknown>, success: string) {
    if (!start(action)) return false;
    try {await task(); if (!mounted.current) return false; setNotice(success); setActivity(current => [success, ...current].slice(0, 12)); mutationKey.current = null; await refresh(); return true;}
    catch (cause) {if (!mounted.current) return false; if (cause instanceof ApiError && cause.status === 409) {mutationKey.current = null; await refresh();}
      setError(message(cause)); return false;
    } finally {finish();}
  }

  async function upload(files: File[], courseName: string, sourceType: SourceType, supersedesId?: string) {
    if (mode === 'demo') {setNotice('演示不上传文件。进入开发者工作台后可使用真实资料。'); return false;}
    if (!authenticated) {setError('请先登录你的账号。'); return false;}
    if (!selection && !courseName.trim()) {setError('请先填写课程名称。'); return false;}
    if (files.some(file => /\.ppt$/i.test(file.name))) {setError('旧版PPT转换暂未启用，请先另存为PPTX再上传。'); return false;}
    const invalid = files.find(file => file.size === 0 || file.size > 30 * 1024 * 1024 || !/\.(pdf|pptx?|png|jpe?g|webp|tiff?)$/i.test(file.name));
    if (invalid) {setError(`“${invalid.name}”为空、超过 30 MB 或格式不支持。`); return false;}
    if (supersedesId && files.length !== 1) {setError('替换资料时请选择一份文件。'); return false;}
    if (!files.length || !start('upload')) return false;
    let id = selection?.id || null; let uploaded = 0;
    setUploadProgress({done: 0, total: files.length});
    try {
      for (const file of files) {
        if (!mounted.current) return false;
        const result = await gateway.upload(file, id, courseName, sourceType, supersedesId);
        if (!mounted.current) return false;
        id = result.course_id; uploaded += 1; setUploadProgress({done: uploaded, total: files.length});
        const selected = {id, name: selection?.name || courseName.trim(), archived: false};
        setSelection(selected); remember(selected);
        setCourses(current => current.some(course => course.id === id) ? current : [...current, selected]);
      }
      setNotice(`已保存 ${uploaded} 份资料。点击“开始分析”提取候选知识点。`);
      await refresh(id);
      return true;
    } catch (cause) {
      if (!mounted.current) return false;
      setError(`${message(cause)}${uploaded ? ` 已保存的 ${uploaded} 份资料会保留。` : ''}`);
      if (id) {try {setData(await gateway.syllabus(id));} catch { /* Preserve original error. */ }}
      return false;
    } finally {finish();}
  }
  async function analyze(complete: boolean, force = false) {
    if (!courseId || mode === 'demo') return false;
    return perform('analyze', () => gateway.analyze(courseId, complete ? 'COMPLETE' : 'PARTIAL', force), '分析任务已提交，处理完成后会自动更新。');
  }
  async function answer(option: AnswerOption, selectedTopicIds?:string[]) {
    const pending = questions?.question;
    if (!pending || !courseId) return false;
    const requested=selectedTopicIds ?? pending.payload.related_topics;
    if(requested.some(id => !pending.payload.related_topics.includes(id))) {setError('问题已更新，请重新核对本次列出的知识点。'); return false;}
    const ids=answerTopicIds(pending.payload.related_topics,requested,option==='不确定');
    if(!ids.length){setError('请先选择这次回答对应的知识点。');return false;}
    const key = keyFor(`answer:${courseId}:${pending.id}:${option}:${[...ids].sort().join(',')}`);
    return perform('answer', () => gateway.answer(courseId, pending.id, option, key, ids), option === '不确定' ? '已暂缓本次确认，已有决定保留。' : '这次回答已保存。');
  }
  async function answerTopics(answers:TopicAnswer[]) {
    const pending=questions?.question;
    if(!pending||!courseId||!gateway.answerTopics)return false;
    const ids=answers.map(item=>item.topic_id);
    if(ids.length!==pending.payload.related_topics.length||new Set(ids).size!==ids.length||ids.some(id=>!pending.payload.related_topics.includes(id))){setError('请为本组每一项明确选择讲授状态后再提交。');return false;}
    const key=keyFor(`topic_answers:${courseId}:${groupAnswerFingerprint(pending.id,answers)}`);
    return perform('answer',()=>gateway.answerTopics!(courseId,pending.id,answers,key),`本组 ${answers.length} 项回答已一起保存。`);
  }
  function updateAnswerDraft(questionId:string,answers:QuestionDraft['answers']) {
    setAnswerDraft({questionId,answers});
  }
  function updateScopeDraft(questionId:string,answer:ScopeDraft['answer']) {setScopeDraft({questionId,answer});}
  async function answerScope(answer:ScopeAnswer) {
    const pending=questions?.question;const target=pending?.payload.scope_target;
    if(!courseId||pending?.kind!=='ASK_SCOPE'||!target||!gateway.answerScope)return false;
    if(answer.exception_topic_ids?.some(id=>!target.member_topic_ids.includes(id))){setError('例外项必须属于本次范围。');return false;}
    return perform('answer',()=>gateway.answerScope!(courseId,pending.id,answer,keyFor(`scope_answer:${courseId}:${scopeAnswerFingerprint(pending.id,answer)}`)),'范围回答已保存；范围推定与逐项确认分开保留。');
  }
  async function continueDetails() {if(!courseId||!gateway.continueDetails)return false;return perform('plan',()=>gateway.continueDetails!(courseId),'已进入逐项细查，已有范围回答保留。');}
  async function changeScopeClaim(claimId:string,action:'correct'|'revoke',answer?:ScopeAnswer) {
    if(!courseId||!gateway.changeScopeClaim)return false;
    const payload={claimId,action,answer:answer?{...answer,exception_topic_ids:[...(answer.exception_topic_ids||[])].sort()}:null};
    return perform('scope-claim',()=>gateway.changeScopeClaim!(courseId,claimId,action,keyFor(`scope_claim:${JSON.stringify(payload)}`),answer),action==='revoke'?'已撤销范围回答，原记录与逐项确认保留。':'范围回答已更正，已重新计算范围推定。');
  }
  async function correct(topic: Topic, action: Correction['action'], option?: Correction['option'], reason = '') {
    if (!courseId) return false;
    const body = {topic_id: topic.id, expected_revision: topic.revision, action, ...(option ? {option} : {}), reason};
    return perform('correction', () => gateway.correct(courseId, {...body, idempotency_key: keyFor(JSON.stringify(body))}),
      action === 'REVOKE' ? `已撤销“${topic.name}”的确认，保留待核实状态与操作记录。` : `已将“${topic.name}”更正为“${option}”。`);
  }
  async function updateDocument(documentId: string, revision: number, change: {source_type?: SourceType; is_active?: boolean}) {
    if (!courseId || mode === 'demo') return false;
    return perform('document', () => gateway.updateDocument(courseId, documentId, revision, change),
      change.is_active === false ? '资料已移出当前范围分析，既有用户确认会保留。' : '资料来源已更新，候选范围将重新规划。');
  }
  async function plan() {
    if (!courseId) return false;
    return perform('plan', () => gateway.plan(courseId), '已重新检查资料与待确认内容。');
  }
  async function pause() {if(!courseId || !gateway.pause)return false; return perform('pause',()=>gateway.pause!(courseId),'已暂停提问，你可以随时继续。');}
  async function resume() {if(!courseId || !gateway.resume)return false; return perform('resume',()=>gateway.resume!(courseId),'已继续确认。');}
  function selectCourse(id: string) {
    if (busyRef.current) return;
    const selected = courses.find(course => course.id === id && !course.archived) || null;
    setSelection(selected); remember(selected); setMode('live'); setNotice('');
  }
  function newCourse() {
    if (busyRef.current) return;
    setSelection(null); remember(null); setMode('live'); setNotice('填写课程名称，选择资料来源后上传。');
  }
  function setDemoMode(value: boolean) {if (!busyRef.current) {setMode(value ? 'demo' : 'live'); setNotice('');}}
  async function createCourse(name: string) {
    if (!name.trim() || !start('course')) return false;
    try {const course = await live.createCourse(name.trim()); if (!mounted.current) return false; setCourses(current => [course, ...current]); setSelection(course); remember(course); setNotice('课程已创建，可以上传第一份资料。'); return true;}
    catch (cause) {if (mounted.current) setError(message(cause)); return false;} finally {finish();}
  }
  async function updateCourse(id: string, change: {name?: string; archived?: boolean}) {
    if (!start('course')) return false;
    try {const course = await live.updateCourse(id, change); if (!mounted.current) return false; setCourses(current => current.map(item => item.id === id ? course : item));
      if (selection?.id === id) {if (course.archived) {setSelection(null); remember(null);} else {setSelection(course); remember(course); if (data) setData({...data, course: course.name});}}
      setNotice(change.archived === true ? '课程已归档，资料与确认记录会保留。' : change.archived === false ? '课程已恢复。' : '课程名称已更新。'); return true;
    } catch (cause) {if (mounted.current) setError(message(cause)); return false;} finally {finish();}
  }
  return {mode, selection, courses, coursesLoading, data, questions, busy, loading, error: error || readError, notice, activity, uploadProgress,
    courseId, refresh: () => refresh(), upload, analyze, answer,answerTopics,answerDraft,updateAnswerDraft,answerScope,scopeDraft,updateScopeDraft,continueDetails,changeScopeClaim,correct, updateDocument, plan, pause,resume,newCourse, selectCourse, setDemoMode, createCourse, updateCourse,
    resetDemo: () => {if (!busyRef.current) {setActivity([]); setDemo(new DemoClient()); setNotice('示例已重置，可重新体验红黑树的范围确认。');}},
    revealDemoConflict: async () => {if (mode === 'demo') return perform('demo', async () => demo.revealConflict(), '演示：新增课堂片段与原确认冲突，请核对后澄清。'); return false;},
  };
}


