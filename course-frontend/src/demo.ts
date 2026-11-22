import type { AnswerOption, Correction, Gateway, Questions, Syllabus, Topic, TopicAnswer } from './types';
import { syllabusSchema } from './types';
import { ApiError } from './api';

export const demoCourseId = '30000000-0000-4000-8000-000000000001';
let serial = 0;
function topic(name: string, status: Topic['status'], importance = 0.7, confidence = 0.2): Topic {
  serial += 1;
  return {id: `30000000-0000-4000-8000-${String(serial + 10).padStart(12, '0')}`, name, standard_name: name,
    importance, confidence: ['CONFIRMED', 'NOT_COVERED'].includes(status) ? 1 : confidence,
    status, teaching_depth: status === 'CONFIRMED' ? 'DETAILED' : status === 'NOT_COVERED' ? 'NOT_COVERED' : 'UNKNOWN',
    revision: 0, retry_after: null,
    has_conflict: false, uncertainty_reasons: name === '红黑树' ? ['TEXTBOOK_ONLY', 'CLASSROOM_ABSENCE'] : [],
    score_basis: {}, active_confirmation_id: ['CONFIRMED', 'NOT_COVERED'].includes(status) ? crypto.randomUUID() : null, needs_materials: false,
    source: name === '红黑树' ? [{filename: '数据结构教材.pdf', page: 218, source_type: 'TEXTBOOK', content_role: 'EXPLANATION', extraction_quality: 0.95,
      quote: '红黑树是一种自平衡二叉搜索树。（教材片段，不能据此判断课堂讲过。）'}]
      : [{filename: '数据结构课堂笔记.pdf', page: serial + 1, slide: null, source_type: 'PERSONAL_NOTES', quote: `课堂资料中出现了${name}。`}],
  };
}

export function sampleSyllabus(): Syllabus {
  serial = 0;
  const chapters = [
    {name: '01 · 算法分析', topics: [topic('时间复杂度', 'CONFIRMED'), topic('空间复杂度', 'CONFIRMED')]},
    {name: '02 · 线性结构', topics: [topic('链表', 'CONFIRMED'), topic('栈与队列', 'CONFIRMED'),
      topic('单调栈', 'UNCERTAIN', 0.6, 0.3)]},
    {name: '03 · 树与搜索', topics: [topic('二叉搜索树', 'CONFIRMED'), topic('AVL 树', 'UNCERTAIN', 0.75, 0.3),
      topic('红黑树', 'UNCERTAIN', 0.9, 0.2), topic('B 树', 'NOT_COVERED')]},
    {name: '04 · 图与最短路径', topics: [topic('广度优先搜索', 'CONFIRMED'),
      topic('Dijkstra 算法', 'UNCERTAIN', 0.85, 0.4), topic('Bellman-Ford 算法', 'NOT_COVERED')]},
  ].map(chapter => ({...chapter, coverage: counts(chapter.topics)}));
  return syllabusSchema.parse({course_id: demoCourseId, course: '数据结构与算法', revision: 3,
    material_completeness: 'COMPLETE', completion_status: 'PARTIAL', completion_basis: 'IDENTIFIED_CANDIDATE_TOPICS',
    exam_scope_status: 'UNKNOWN', chapters, unresolved_topic_ids: chapters.flatMap(chapter => chapter.topics)
      .filter(item => ['UNKNOWN', 'UNCERTAIN'].includes(item.status)).map(item => item.id),
    documents: [{document_id: '30000000-0000-4000-8000-000000000002', filename: '数据结构课堂笔记.pdf',
      latest_job: {id: '30000000-0000-4000-8000-000000000003', document_id: '30000000-0000-4000-8000-000000000002',
        status: 'SUCCEEDED', attempts: 1, warnings: [], error_code: null,
        created_at: '2026-10-11T00:00:00Z', updated_at: '2026-10-11T00:00:00Z'}}]});
}

function counts(topics: Topic[]) {
  const count = (status: Topic['status']) => topics.filter(item => item.status === status).length;
  return {candidate_count: topics.length, confirmed_count: count('CONFIRMED'), not_covered_count: count('NOT_COVERED'), conflict_count: topics.filter(topic => topic.has_conflict).length,
    unknown_count: count('UNKNOWN'), uncertain_count: count('UNCERTAIN'),
    resolved_ratio: topics.length ? (count('CONFIRMED') + count('NOT_COVERED')) / topics.length : null};
}

export class DemoClient implements Gateway {
  private data = sampleSyllabus();
  private pending: Questions['question'] = null;
  private answers = new Map<string, string>();
  private paused=false;
  async syllabus() { return structuredClone(this.data); }
  async questions(): Promise<Questions> {
    if(this.paused)return {course_id:demoCourseId,revision:this.data.revision,question:null,reason:'PAUSED',session_paused:true,plan_action:'WAIT',plan_reason:''};
    if (!this.pending) {
      const candidates = this.data.chapters.flatMap(chapter => chapter.topics).filter(item =>
        (item.has_conflict || ['UNKNOWN', 'UNCERTAIN'].includes(item.status)) && (!item.retry_after || Date.parse(item.retry_after) <= Date.now()))
        .sort((a, b) => Number(b.has_conflict) - Number(a.has_conflict) || b.importance * (1 - b.confidence) - a.importance * (1 - a.confidence));
      if (candidates[0]) this.pending = {id: crypto.randomUUID(), priority: candidates[0].importance * (1 - candidates[0].confidence),
        kind: candidates[0].has_conflict ? 'CLARIFY_CONFLICT' : 'ASK_TOPIC', reason: candidates[0].has_conflict ? 'CONFLICT' : 'TEXTBOOK_ONLY',
        payload: {question: candidates[0].has_conflict ? `新课堂片段与之前的确认不同：老师是否讲过${candidates[0].name}？` : `老师是否讲过${candidates[0].name}？`,
          options: ['详细讲过', '简单提过', '没有讲', '不确定'], related_topics: [candidates[0].id],topic_summaries:[]}};
    }
    return {course_id: demoCourseId, revision: this.data.revision, question: structuredClone(this.pending),
      plan_action: this.pending ? 'ASK_TOPIC' : 'WAIT', plan_reason: '',session_paused:false,
      reason: this.pending ? 'AWAITING_ANSWER' : this.data.unresolved_topic_ids.length ? 'COOLDOWN' : 'CURRENT_TOPICS_RESOLVED'};
  }
  async upload(): Promise<never> { throw new ApiError('示例模式不上传资料，请切换到真实课程。'); }
  async analyze(): Promise<never> { throw new ApiError('示例模式不调用分析服务。'); }
  async answer(_course: string, questionId: string, option: AnswerOption, key: string) {
    const fingerprint = `${questionId}:${option}`;
    if (this.answers.has(key)) {
      if (this.answers.get(key) !== fingerprint) throw new ApiError('幂等键冲突。', 409);
      return;
    }
    if (!this.pending || this.pending.id !== questionId) throw new ApiError('问题已经更新。', 409);
    const selected = this.data.chapters.flatMap(chapter => chapter.topics)
      .find(item => item.id === this.pending?.payload.related_topics[0]);
    if (!selected) throw new ApiError('示例知识点不存在。');
    if (option === '不确定') selected.retry_after = new Date(Date.now() + 86400000).toISOString();
    else {
      selected.status = option === '没有讲' ? 'NOT_COVERED' : 'CONFIRMED'; selected.confidence = 1;
      selected.teaching_depth = option === '没有讲' ? 'NOT_COVERED' : option === '简单提过' ? 'BRIEF' : 'DETAILED';
      selected.active_confirmation_id = crypto.randomUUID(); selected.has_conflict = false;
      selected.uncertainty_reasons = selected.uncertainty_reasons.filter(reason => reason !== 'CONFLICT');
    }
    selected.revision += 1; this.data.revision += 1;
    this.recount();
    this.answers.set(key, fingerprint); this.pending = null;
  }
  async answerTopics(_course:string,questionId:string,answers:TopicAnswer[],key:string) {
    const fingerprint=JSON.stringify({questionId,topic_answers:[...answers].sort((left,right)=>left.topic_id.localeCompare(right.topic_id))});
    if(this.answers.has(key)){if(this.answers.get(key)!==fingerprint)throw new ApiError('幂等键冲突。',409);return;}
    if(this.paused||!this.pending||this.pending.id!==questionId)throw new ApiError('问题已经更新或确认已暂停。',409);
    const expected=this.pending.payload.related_topics;
    if(answers.length!==expected.length||new Set(answers.map(item=>item.topic_id)).size!==expected.length||answers.some(item=>!expected.includes(item.topic_id)))throw new ApiError('请完整回答本组所有项目。',422);
    const topics=this.data.chapters.flatMap(chapter=>chapter.topics);
    if(answers.some(item=>!topics.some(topic=>topic.id===item.topic_id)))throw new ApiError('示例知识点不存在。',422);
    for(const answer of answers){
      const topic=topics.find(item=>item.id===answer.topic_id)!;
      if(answer.option==='不确定')topic.retry_after=new Date(Date.now()+86400000).toISOString();
      else{topic.status=answer.option==='没有讲'?'NOT_COVERED':'CONFIRMED';topic.confidence=1;topic.teaching_depth=answer.option==='没有讲'?'NOT_COVERED':answer.option==='简单提过'?'BRIEF':'DETAILED';topic.active_confirmation_id=crypto.randomUUID();topic.has_conflict=false;topic.retry_after=null;topic.uncertainty_reasons=topic.uncertainty_reasons.filter(reason=>reason!=='CONFLICT');}
      topic.revision+=1;
    }
    this.data.revision+=1;this.recount();this.answers.set(key,fingerprint);this.pending=null;
  }
  async correct(_course: string, body: Correction) {
    const fingerprint = JSON.stringify(body);
    if (this.answers.has(body.idempotency_key)) {
      if (this.answers.get(body.idempotency_key) !== fingerprint) throw new ApiError('幂等键冲突。', 409);
      return;
    }
    const selected = this.data.chapters.flatMap(chapter => chapter.topics).find(item => item.id === body.topic_id);
    if (!selected || selected.revision !== body.expected_revision) throw new ApiError('知识点状态已变化，请重新检查。', 409);
    if (body.action === 'REVOKE') {
      selected.status = 'UNCERTAIN'; selected.confidence = 0.2; selected.teaching_depth = 'UNKNOWN';
      selected.active_confirmation_id = null; selected.retry_after = new Date(Date.now() + 86400000).toISOString();
    } else {
      selected.status = body.option === '没有讲' ? 'NOT_COVERED' : 'CONFIRMED'; selected.confidence = 1;
      selected.teaching_depth = body.option === '没有讲' ? 'NOT_COVERED' : body.option === '简单提过' ? 'BRIEF' : 'DETAILED';
      selected.active_confirmation_id = crypto.randomUUID(); selected.retry_after = null;
    }
    selected.has_conflict = false; selected.uncertainty_reasons = selected.uncertainty_reasons.filter(reason => reason !== 'CONFLICT');
    selected.revision += 1; this.data.revision += 1; this.pending = null;
    this.recount(); this.answers.set(body.idempotency_key, fingerprint);
  }
  async updateDocument(): Promise<never> {throw new ApiError('演示资料不能修改，请在真实工作台操作。');}
  async plan() {return this.questions();}
  async pause() {this.paused=true;return this.questions();}
  async resume() {this.paused=false;return this.questions();}
  revealConflict() {
    const selected = this.data.chapters.flatMap(chapter => chapter.topics).find(item => item.name === '红黑树')!;
    if (!selected.active_confirmation_id) throw new ApiError('请先确认红黑树是否讲过，再体验新证据冲突。');
    selected.has_conflict = true; selected.retry_after = null;
    selected.uncertainty_reasons = ['CONFLICT'];
    selected.source = [...selected.source.filter(source => source.filename !== '新增课堂片段.pdf'),
      {filename: '新增课堂片段.pdf', page: 4, source_type: 'TEACHER_SLIDES', content_role: selected.status === 'NOT_COVERED' ? 'EXPLANATION' : 'EXPLICIT_SKIP',
        quote: selected.status === 'NOT_COVERED' ? '本节通过插入例题介绍红黑树的旋转与颜色调整。（演示片段）' : '红黑树只作拓展阅读，本学期课堂不展开。（演示片段）'}];
    this.data.revision += 1; this.pending = null; this.recount();
  }
  private recount() {
    this.data.chapters.forEach(chapter => {chapter.coverage = counts(chapter.topics);});
    this.data.unresolved_topic_ids = this.data.chapters.flatMap(chapter => chapter.topics)
      .filter(item => item.has_conflict || ['UNKNOWN', 'UNCERTAIN'].includes(item.status)).map(item => item.id);
    this.data.completion_status = this.data.unresolved_topic_ids.length ? 'PARTIAL' : 'COMPLETE';
  }
}
