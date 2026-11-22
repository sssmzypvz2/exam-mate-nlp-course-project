import { useEffect, useState, useSyncExternalStore } from 'react';
import { sampleSyllabus } from './demo';
import { topicStats, decisionLabel } from './model';
import { syllabusSchema, sourceTypes } from './types';
import type { AnswerOption, Correction, Questions, SourceType, Syllabus, Topic, TopicAnswer } from './types';
import type { PreviewCourse, PreviewDocument, PreviewEvent } from './previewTypes';

const STORAGE_KEY = 'course-scope.local-preview.v2';
const DAY = 86_400_000;
interface SavedState {version: 2; courses: PreviewCourse[]; selectedId: string | null; rounds: Record<string, number>; signatures: Record<string, string>;paused:Record<string,boolean>}
interface StorageLike {getItem(key: string): string | null; setItem(key: string, value: string): void}
const uid = () => crypto.randomUUID();
const now = () => new Date().toISOString();
const clone = <T,>(value: T): T => structuredClone(value);
function event(course: PreviewCourse, kind: PreviewEvent['kind'], title: string, detail: string, extra: Partial<PreviewEvent> = {}) {
  course.history.unshift({id:uid(), at:now(), kind, title, detail, ...extra});
}
function sync(course: PreviewCourse) {
  const data = course.syllabus; data.course = course.name; data.course_id = course.id;
  for (const chapter of data.chapters) {
    const totals = topicStats(chapter.topics);
    chapter.coverage = {candidate_count:totals.total, confirmed_count:totals.taught, not_covered_count:totals.excluded,
      unknown_count:chapter.topics.filter(t => t.status === 'UNKNOWN').length,
      uncertain_count:chapter.topics.filter(t => t.status === 'UNCERTAIN').length,
      conflict_count:totals.conflicts, resolved_ratio:totals.total ? totals.resolved : null};
  }
  data.unresolved_topic_ids = data.chapters.flatMap(c => c.topics).filter(t => t.has_conflict || ['UNKNOWN','UNCERTAIN'].includes(t.status)).map(t => t.id);
  const active = course.documents.filter(document => document.isActive);
  data.completion_status = data.chapters.length && !data.unresolved_topic_ids.length && data.material_completeness === 'COMPLETE'
    && active.length > 0 && active.every(document => document.status === 'SUCCEEDED')
    && (!course.task || course.task.status === 'SUCCEEDED') ? 'COMPLETE' : 'PARTIAL';
  data.documents = course.documents.filter(d => d.isActive).map(d => ({document_id:d.id, filename:d.filename, source_type:d.sourceType, revision:0,
    latest_job:d.status === 'PENDING' ? null : {id:`job-${d.id}`, document_id:d.id,
      status:d.status === 'RUNNING' ? 'RUNNING' : d.status === 'FAILED' ? 'FAILED' : 'SUCCEEDED', attempts:1,
      warnings:[], error_code:d.status === 'FAILED' ? 'SIMULATED_FAILURE' : null, created_at:course.createdAt, updated_at:now()}}));
}
function documents(): PreviewDocument[] {
  return ['lecture1-线性表.pdf','lecture2-树.pdf','lecture3-图.pdf','数据结构教材.pdf'].map((filename,index) => ({
    id:uid(), filename, sourceType:index === 3 ? 'TEXTBOOK' : 'TEACHER_SLIDES', size:0,
    isActive:true, isSample:true, status:'SUCCEEDED',
  }));
}
function sampleFor(course: PreviewCourse): Syllabus {
  const data = sampleSyllabus(); data.course = course.name; data.course_id = course.id;
  const prototype = clone(data.chapters[0].topics[0]);
  const parent = (name: string): Topic => ({...clone(prototype), name, standard_name:name, status:'UNKNOWN',confidence:0.2,
    teaching_depth:'UNKNOWN',active_confirmation_id:null,importance:0.55,revision:0,source:[],uncertainty_reasons:[]});
  data.chapters[1].topics.unshift(parent('线性表'));
  data.chapters[2].topics.unshift(parent('树'));
  data.chapters[3].topics.unshift(parent('图'));
  for (const chapter of data.chapters) for (const topic of chapter.topics) {
    topic.id = `${course.id}:${topic.standard_name}`;
    const filename = topic.name === '红黑树' ? '数据结构教材.pdf' : chapter.name.includes('图') ? 'lecture3-图.pdf'
      : chapter.name.includes('树') ? 'lecture2-树.pdf' : 'lecture1-线性表.pdf';
    const document = course.documents.find(d => d.isSample && d.filename === filename && d.isActive);
    topic.source = [{document_id:document?.id,filename, page:topic.name === '红黑树' ? 218 : 1,
      source_type:topic.name === '红黑树' ? 'TEXTBOOK' : 'TEACHER_SLIDES',content_role:'EXPLANATION', extraction_quality:0.95,
      quote:topic.name === '红黑树' ? '红黑树是一种自平衡二叉搜索树。（预置教材片段，不能据此判断老师讲过。）'
        : `本讲介绍${topic.name}的基本概念与方法。（预置课堂片段）`}];
  }
  return data;
}
function makeCourse(name: string, semester: string, seeded = false): PreviewCourse {
  const id = uid();
  const course: PreviewCourse = {id,name,semester,archived:false,createdAt:now(),documents:seeded ? documents() : [], history:[],task:null,
    syllabus:{course_id:id,course:name,revision:0,material_completeness:seeded ? 'COMPLETE' : 'UNKNOWN',completion_status:'PARTIAL',
      completion_basis:'IDENTIFIED_CANDIDATE_TOPICS',exam_scope_status:'UNKNOWN',chapters:[],unresolved_topic_ids:[],documents:[]}};
  if (seeded) course.syllabus = sampleFor(course);
  event(course,'COURSE',seeded ? '示例课程已准备' : '创建课程',seeded ? '资料片段与初始确认均为预置演示，可更正、撤销或恢复。' : '这是一门本地课程，尚未解析任何文件。');
  sync(course); return course;
}
function plan(course: PreviewCourse | null, paused=false): Questions | null {
  if (!course) return null;
  const response: Questions = {course_id:course.id, revision:course.syllabus.revision,question:null,reason:'NO_TOPICS',plan_action:'WAIT',plan_reason:'',session_paused:false};
  if(paused)return {...response,reason:'PAUSED',session_paused:true};
  if (course.task?.status === 'RUNNING') return {...response,reason:'ANALYSIS_PENDING'};
  if (!course.syllabus.chapters.length) return {...response,reason:course.task?.status === 'FAILED' ? 'ANALYSIS_FAILED' : course.documents.some(d => d.isActive) ? 'ANALYSIS_REQUIRED' : 'NO_TOPICS'};
  const pending = course.syllabus.chapters.flatMap(c => c.topics).filter(t => t.has_conflict || ['UNKNOWN','UNCERTAIN'].includes(t.status));
  const candidates = pending.filter(t => !t.retry_after || Date.parse(t.retry_after) <= Date.now()).sort((a,b) => Number(b.has_conflict)-Number(a.has_conflict) || b.importance*(1-b.confidence)-a.importance*(1-a.confidence));
  const topic = candidates[0];
  if (!topic) return {...response,reason:pending.length ? 'COOLDOWN' : 'CURRENT_TOPICS_RESOLVED'};
  return {...response,reason:'AWAITING_ANSWER',plan_action:'ASK_TOPIC',question:{id:`${course.id}:${course.syllabus.revision}:${topic.id}`,
    kind:topic.has_conflict ? 'CLARIFY_CONFLICT' : 'ASK_TOPIC',reason:topic.has_conflict ? 'CONFLICT' : topic.uncertainty_reasons[0] || 'SCOPE_UNCERTAIN',priority:topic.importance*(1-topic.confidence),
    payload:{question:topic.has_conflict ? `新课堂片段与原决定有冲突：老师是否讲过${topic.name}？` : `老师是否讲过${topic.name}？`,options:['详细讲过','简单提过','没有讲','不确定'],related_topics:[topic.id],topic_summaries:[]}}};
}

export class PreviewStore {
  private state: SavedState;
  private storage: StorageLike | null;
  private listeners = new Set<() => void>();
  private timer: ReturnType<typeof setInterval> | null = null;
  private urls = new Set<string>();
  private notice = '';
  private error = '';
  private storageWarning = '';
  private view: ReturnType<PreviewStore['makeView']>;
  constructor(storage: StorageLike | null = typeof localStorage === 'undefined' ? null : localStorage) {
    this.storage = storage;
    if (!storage) this.storageWarning='浏览器存储不可用。当前操作只在内存保留，请导出后再关闭页面。';
    this.state = {version:2,courses:[],selectedId:null,rounds:{},signatures:{},paused:{}};
    let restored = false;
    try {
      const raw = storage?.getItem(STORAGE_KEY);
      if (raw) {
        const parsed: SavedState = JSON.parse(raw);
        if (parsed.version !== 2 || !Array.isArray(parsed.courses)) throw new Error('Unsupported snapshot');
        for (const course of parsed.courses) {
          syllabusSchema.parse(course.syllabus);
          if (!Array.isArray(course.documents) || !Array.isArray(course.history) || typeof course.id !== 'string' || typeof course.name !== 'string') throw new Error('Invalid course');
          for (const document of course.documents) {
            delete document.previewUrl;
            if (!sourceTypes.includes(document.sourceType)) document.sourceType = 'UNKNOWN';
            if (document.status === 'RUNNING') document.status = 'FAILED';
          }
          if (course.task?.status === 'RUNNING') {
            course.task.status = 'FAILED';course.task.message = '页面关闭中断了演示，可重新运行。';
            event(course,'ANALYSIS','演示分析已中断','刷新或关闭页面使演示中断，没有后台模型调用；可安全重试。');
          }
          sync(course);
        }
        this.state = {...parsed,rounds:parsed.rounds || {},signatures:parsed.signatures || {},paused:parsed.paused||{}}; restored = true;
      }
    } catch {this.storageWarning = '无法恢复部分本地记录，已准备新的示例。原存储不会在你操作前被覆盖。';}
    if (!restored) {const first=makeCourse('数据结构与算法','2026 秋季',true);this.state.courses=[first];this.state.selectedId=first.id;}
    if (!this.state.courses.some(c => c.id === this.state.selectedId)) this.state.selectedId=this.state.courses.find(c => !c.archived)?.id || null;
    this.view = this.makeView();
  }
  private makeView() {
    const course = this.state.courses.find(c => c.id === this.state.selectedId) || null;
    return {courses:this.state.courses,course,data:course?.syllabus || null,questions:plan(course,!!this.state.paused[course?.id || '']),
      busy:this.state.courses.some(c => c.task?.status === 'RUNNING'),notice:this.notice,error:this.error,storageWarning:this.storageWarning};
  }
  getSnapshot = () => this.view;
  subscribe = (listener: () => void) => {this.listeners.add(listener);return () => {this.listeners.delete(listener);};};
  private publish(save = true) {
    if (save) try {
      const safe = {...this.state,courses:this.state.courses.map(c => ({...c,documents:c.documents.map(({previewUrl: _url,...d}) => d)}))};
      this.storage?.setItem(STORAGE_KEY,JSON.stringify(safe));
    } catch {this.storageWarning='浏览器存储不可用或已满。当前操作仍可试用，请及时导出；刷新可能丢失最新记录。';}
    this.view=this.makeView(); this.listeners.forEach(listener => listener());
  }
  private selected(writable = true) {
    const course=this.state.courses.find(c => c.id === this.state.selectedId);
    if (!course || (writable && (course.archived || this.view.busy))) {
      this.error=!course ? '请先选择课程。' : course.archived ? '请恢复归档课程后再修改。' : '请等待演示分析结束，或先取消。';this.publish(false);return null;
    }
    return course;
  }
  private change(message: string) {this.error='';this.notice=message;this.publish();}
  dismiss = () => {this.error='';this.notice='';this.publish(false);};
  createCourse = (name: string, semester: string) => {
    if(this.view.busy || !name.trim()) return;
    const course=makeCourse(name.trim().slice(0,100),semester.slice(0,50));this.state.courses.unshift(course);this.state.selectedId=course.id;this.change('课程已创建。可以添加本机文件，体验演示分析。');
  };
  selectCourse = (id: string) => {if(this.view.busy) return;this.state.selectedId=this.state.courses.some(c => c.id===id) ? id : null;this.dismiss();this.publish();};
  renameCourse = (id: string, name: string, semester: string) => {
    if(this.view.busy) return;const course=this.state.courses.find(c => c.id===id);if(!course || course.archived || !name.trim())return;
    const previous=course.name;course.name=name.trim().slice(0,100);course.semester=semester.slice(0,50);course.syllabus.revision++;sync(course);
    event(course,'COURSE','更新课程信息',`${previous} → ${course.name}`);this.change('课程信息已保存。');
  };
  archiveCourse = (id: string, archived: boolean) => {
    if(this.view.busy)return;const course=this.state.courses.find(c => c.id===id);if(!course)return;
    course.archived=archived;event(course,'COURSE',archived?'归档课程':'恢复课程','范围决定与资料历史保留。');this.change(archived?'课程已归档，可从已归档列表恢复。':'课程已恢复。');
  };
  addFiles = (items: {file:File;sourceType:SourceType}[], replacementId?: string) => {
    const course=this.selected();if(!course)return;
    if (!items.length || (replacementId && items.length!==1)) {this.error='替换时请选择一份文件。';this.publish(false);return;}
    if(items.some(({file}) => file.size<=0 || file.size>30*1024*1024 || !/\.(pdf|pptx?|png|jpe?g|webp|tiff?)$/i.test(file.name))) {this.error='文件为空、格式不支持或超过30MB。';this.publish(false);return;}
    const old=replacementId ? course.documents.find(d => d.id===replacementId && d.isActive) : null;
    if(replacementId && !old) {this.error='待替换资料已经变化，请重新选择。';this.publish(false);return;}
    let added=0;
    for(const {file,sourceType} of items) {
      const signature=`${file.name}:${file.size}:${file.lastModified}`;
      if(old && this.state.signatures[old.id]===signature && old.sourceType===sourceType)continue;
      const duplicate=course.documents.find(d => d.isActive && this.state.signatures[d.id]===signature);
      if(duplicate && !replacementId) continue;
      const id=uid();let previewUrl: string | undefined;
      if(typeof URL.createObjectURL==='function') {previewUrl=URL.createObjectURL(file);this.urls.add(previewUrl);}
      course.documents.push({id,filename:file.name,sourceType,size:file.size,isActive:true,isSample:false,status:'PENDING',...(old?{supersedesId:old.id}:{}),...(previewUrl?{previewUrl}:{})});
      this.state.signatures[id]=signature;added++;
    }
    if(old && added)old.isActive=false;
    if(added) {course.syllabus.revision++;this.state.rounds[course.id]=0;sync(course);event(course,'MATERIAL',old?'替换资料':'加入本机文件',`${added}份文件信息已保存；文件未上传，未读取内容。既有确认保留。`);}
    this.change(added ? `已加入${added}份文件信息。演示分析将使用固定候选，与文件内容无关。` : '相同文件已在资料列表中，没有重复加入。');
  };
  updateDocument = (id: string, change: {sourceType?:SourceType;isActive?:boolean}) => {
    const course=this.selected();const document=course?.documents.find(d => d.id===id);if(!course || !document)return;
    if((change.sourceType===undefined || change.sourceType===document.sourceType) && (change.isActive===undefined || change.isActive===document.isActive)){
      this.change('资料信息没有变化，版本和确认进度保持不变。');return;
    }
    if(change.sourceType)document.sourceType=change.sourceType;if(change.isActive!==undefined)document.isActive=change.isActive;
    course.syllabus.revision++;this.state.rounds[course.id]=0;
    for(const topic of course.syllabus.chapters.flatMap(c => c.topics)) for(const source of topic.source) if(source.document_id===id && change.sourceType)source.source_type=change.sourceType;
    sync(course);event(course,'MATERIAL',change.isActive===false?'归档资料':change.isActive===true?'恢复资料':'修改资料来源',`${document.filename}；用户既有范围决定保留。示例候选不会重新理解文件内容。`);this.change('资料信息已更新，既有确认保留。');
  };
  deleteDocument = (id: string) => {
    const course=this.selected();const document=course?.documents.find(d => d.id===id);if(!course || !document)return;
    if(document.previewUrl){URL.revokeObjectURL(document.previewUrl);this.urls.delete(document.previewUrl);}
    course.documents=course.documents.filter(d => d.id!==id);delete this.state.signatures[id];course.syllabus.revision++;sync(course);
    event(course,'MATERIAL','删除本地文件信息',`${document.filename}；原件未上传。历史中的示例证据与用户决定保留。`);this.change('已移除文件信息，决定历史保留。');
  };
  analyze = (complete: boolean, fail = false) => {
    const course=this.selected();if(!course)return;
    const active=course.documents.filter(d => d.isActive);if(!active.length){this.error='请先加入有效资料。';this.publish(false);return;}
    const id=course.id;const stages=['检查本地资料','模拟读取页面','整理示例候选','生成演示提问','更新范围大纲'];
    course.task={status:'RUNNING',stage:0,progress:0,message:stages[0],startedAt:now()};active.forEach(d => {d.status='RUNNING';});
    event(course,'ANALYSIS','开始演示分析','使用固定数据结构候选，不读取所选文件，不请求模型。');this.change('演示分析已开始，可以取消。');
    let step=0;
    this.timer=setInterval(() => {
      const current=this.state.courses.find(c => c.id===id);if(!current || current.task?.status!=='RUNNING'){this.stopTimer();return;}
      step++;
      if(fail && step===2){current.task={...current.task,status:'FAILED',stage:1,progress:30,message:'模拟分析失败。文件信息与既有决定已保留，可以重试。'};current.documents.filter(d => d.isActive).forEach(d=>{d.status='FAILED';});event(current,'ANALYSIS','演示分析失败','这是主动选择的失败场景，没有产生模型费用。');sync(current);this.stopTimer();this.change('演示失败场景已呈现，可在资料页重试。');return;}
      if(step<5){current.task.stage=step;current.task.progress=step*20;current.task.message=stages[Math.min(step,4)];this.publish();return;}
      if(!current.syllabus.chapters.length){
        current.syllabus=sampleFor(current);
        for(const topic of current.syllabus.chapters.flatMap(chapter=>chapter.topics)){
          topic.status=topic.name==='红黑树'?'UNCERTAIN':'UNKNOWN';topic.confidence=0.2;
          topic.teaching_depth='UNKNOWN';topic.active_confirmation_id=null;topic.retry_after=null;
        }
      }
      current.syllabus.material_completeness=complete?'COMPLETE':'PARTIAL';current.syllabus.revision++;
      current.documents.filter(d=>d.isActive).forEach(d=>{d.status='SUCCEEDED';});current.task={...current.task,status:'SUCCEEDED',stage:4,progress:100,message:'演示分析完成：已准备固定候选，等待你确认。'};
      sync(current);event(current,'ANALYSIS','演示分析完成','固定候选已准备。重新演示保留原有决定、稳定知识点编号和手动暂停状态。');this.stopTimer();this.change('示例候选已准备，可以前往“范围确认”。');
    },650);
  };
  private stopTimer(){if(this.timer){clearInterval(this.timer);this.timer=null;}}
  cancelAnalysis = () => {
    const course=this.state.courses.find(c=>c.task?.status==='RUNNING');if(!course?.task)return;
    this.stopTimer();course.task={...course.task,status:'CANCELLED',message:'演示已取消，可重新开始。'};course.documents.filter(d=>d.status==='RUNNING').forEach(d=>{d.status='PENDING';});sync(course);
    event(course,'ANALYSIS','取消演示分析','保留资料信息与已有决定，没有模型调用。');this.change('演示分析已取消。');
  };
  private decide(course: PreviewCourse, topic: Topic, option: AnswerOption, kind: PreviewEvent['kind'], reason='') {
    const before=decisionLabel(topic);
    if(option==='不确定'){
      topic.retry_after=new Date(Date.now()+DAY).toISOString();
      if(!topic.has_conflict){topic.status='UNCERTAIN';topic.confidence=0.3;topic.teaching_depth='UNKNOWN';}
    }
    else {topic.status=option==='没有讲'?'NOT_COVERED':'CONFIRMED';topic.confidence=1;topic.teaching_depth=option==='没有讲'?'NOT_COVERED':option==='简单提过'?'BRIEF':'DETAILED';topic.active_confirmation_id=uid();topic.has_conflict=false;topic.retry_after=null;topic.uncertainty_reasons=[];}
    topic.revision++;course.syllabus.revision++;sync(course);event(course,kind,`${kind==='CORRECTION'?'更正':'回答'}：${topic.name}`,reason || (option==='不确定'?'保留不确定，暂停本轮追问。':'只更新此知识点，未传播到其他知识点。'),{topicId:topic.id,before,after:option==='不确定' ? topic.has_conflict ? '暂不确定，保留冲突与原决定' : '待确认（已暂停追问）' : decisionLabel(topic)});
  }
  answer = (option: AnswerOption) => {
    const course=this.selected();if(!course)return;const question=plan(course,!!this.state.paused[course.id])?.question;
    const topic=course.syllabus.chapters.flatMap(c=>c.topics).find(t=>t.id===question?.payload.related_topics[0]);if(!topic)return;
    this.decide(course,topic,option,'ANSWER');this.state.rounds[course.id]=(this.state.rounds[course.id]||0)+1;this.change(option==='不确定'?'已保留不确定，暂不重复询问。':'决定已保存，历史与大纲已更新。');
  };
  answerTopics = (answers:TopicAnswer[]) => {
    const course=this.selected();if(!course)return;
    const question=plan(course,!!this.state.paused[course.id])?.question;if(!question)return;
    const expected=question.payload.related_topics;
    const topics=course.syllabus.chapters.flatMap(chapter=>chapter.topics);
    if(answers.length!==expected.length||new Set(answers.map(item=>item.topic_id)).size!==expected.length||answers.some(item=>!expected.includes(item.topic_id)||!topics.some(topic=>topic.id===item.topic_id))){this.error='请完整回答本组所有项目。';this.publish(false);return;}
    for(const answer of answers)this.decide(course,topics.find(topic=>topic.id===answer.topic_id)!,answer.option,'ANSWER');
    this.state.rounds[course.id]=(this.state.rounds[course.id]||0)+1;this.change('本组回答已一起保存。');
  };
  correct = async (input: Topic, action: Correction['action'], option?: Correction['option'], reason=''): Promise<boolean> => {
    const course=this.selected();const topic=course?.syllabus.chapters.flatMap(c=>c.topics).find(t=>t.id===input.id);if(!course || !topic)return false;
    if(topic.revision!==input.revision){this.error='这条决定已更新，请根据最新内容再试。';this.publish(false);return false;}
    if(action==='REVOKE'){
      const before=decisionLabel(topic);topic.status='UNCERTAIN';topic.confidence=0.3;topic.teaching_depth='UNKNOWN';topic.active_confirmation_id=null;topic.retry_after=new Date(Date.now()+DAY).toISOString();topic.revision++;course.syllabus.revision++;
      sync(course);event(course,'REVOKE',`撤销：${topic.name}`,reason || '恢复待核实并暂停追问，原确认仍保留在历史中。',{topicId:topic.id,before,after:'待核实'});
    }else if(option)this.decide(course,topic,option,'CORRECTION',reason);else return false;
    this.change(action==='REVOKE'?'已撤销确认，历史保留。':'更正已保存。');return true;
  };
  revealConflict = () => {
    const course=this.selected();const topic=course?.syllabus.chapters.flatMap(c=>c.topics).find(t=>t.name==='红黑树');if(!course || !topic?.active_confirmation_id || topic.has_conflict)return;
    topic.has_conflict=true;topic.retry_after=null;topic.uncertainty_reasons=['CONFLICT'];topic.source.push({filename:'新增课堂片段（模拟）',page:8,source_type:'TEACHER_SLIDES',content_role:'EXPLANATION',extraction_quality:0.95,
      quote:topic.status==='NOT_COVERED'?'本讲补充红黑树的平衡调整。（预置冲突片段）':'本课跳过红黑树，不作课堂讲解。（预置冲突片段）'});
    topic.revision++;course.syllabus.revision++;sync(course);event(course,'CONFLICT','模拟新证据冲突','红黑树原决定保留；新片段与其不同，需要专门澄清。',{topicId:topic.id,before:decisionLabel(topic),after:'待澄清'});this.change('已加入模拟冲突，请核对新旧依据。');
  };
  plan = () => {const course=this.selected(false);if(course)this.change(this.state.paused[course.id]?'当前已暂停，点击“继续确认”后恢复；已有决定保留。':'已检查下一步，仍保留暂缓确认的项目。');};
  pause = () => {const course=this.selected();if(!course)return;this.state.paused[course.id]=true;event(course,'COURSE','暂停范围确认','当前问题与既有决定保留，可以随时继续。');this.change('已暂停确认，刷新后仍会保留。');};
  resume = () => {const course=this.selected();if(!course)return;this.state.paused[course.id]=false;event(course,'COURSE','继续范围确认','恢复之前的候选问题，已有决定与暂缓项保持。');this.change('已继续确认。');};
  resetCourse = () => {
    const current=this.selected();if(!current)return;this.releaseCourse(current);
    const replacement=makeCourse(current.name,current.semester,true);replacement.id=current.id;replacement.createdAt=current.createdAt;replacement.syllabus=sampleFor(replacement);sync(replacement);
    this.state.courses=this.state.courses.map(c=>c.id===current.id?replacement:c);this.state.rounds[current.id]=0;this.state.paused[current.id]=false;this.change('当前课程已恢复为初始示例，其他课程不受影响。');
  };
  clearAll = () => {if(this.view.busy)return;this.state.courses.forEach(c=>this.releaseCourse(c));this.state={version:2,courses:[],selectedId:null,rounds:{},signatures:{},paused:{}};this.change('本地试用数据已清空，可以新建课程。');};
  private releaseCourse(course: PreviewCourse){course.documents.forEach(d=>{if(d.previewUrl){URL.revokeObjectURL(d.previewUrl);this.urls.delete(d.previewUrl);}});}
  dispose = () => {this.stopTimer();this.urls.forEach(url=>URL.revokeObjectURL(url));this.urls.clear();};
}

export function usePreview() {
  const [store] = useState(() => {try{return new PreviewStore(localStorage);}catch{return new PreviewStore(null);}});
  const state=useSyncExternalStore(store.subscribe,store.getSnapshot);
  useEffect(() => () => store.dispose(),[store]);
  return {...state,createCourse:store.createCourse,selectCourse:store.selectCourse,renameCourse:store.renameCourse,archiveCourse:store.archiveCourse,
    addFiles:store.addFiles,updateDocument:store.updateDocument,deleteDocument:store.deleteDocument,analyze:store.analyze,cancelAnalysis:store.cancelAnalysis,
    answer:store.answer,answerTopics:store.answerTopics,correct:store.correct,revealConflict:store.revealConflict,plan:store.plan,pause:store.pause,resume:store.resume,resetCourse:store.resetCourse,clearAll:store.clearAll,dismiss:store.dismiss};
}
