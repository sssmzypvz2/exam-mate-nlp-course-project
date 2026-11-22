import type { AnswerOption, Questions, Syllabus, TopicAnswer } from './types';
export function explicitQuestionTopics(question:NonNullable<Questions['question']>,data:Syllabus|null) {
  const topics=data?.chapters.flatMap(chapter=>chapter.topics.map(topic=>({...topic,chapter:chapter.name})))||[];
  const summaries=question.payload.topic_summaries||[];
  return [...new Set(question.payload.related_topics)].map(id=>{
    const summary=summaries.find(item=>item.id===id);
    const topic=topics.find(item=>item.id===id);
    return {id,name:summary?.name||topic?.name||'本次候选知识点',chapter:summary?.chapter||topic?.chapter||'',topic};
  });
}
export function selectedQuestionTopics(related:string[],selected:string[]) {
  const allowed=new Set(related); return [...new Set(selected)].filter(id=>allowed.has(id));
}
export function answerTopicIds(related:string[],selected:string[],unsure:boolean) {
  const explicit=selectedQuestionTopics(related,selected);
  return !explicit.length&&unsure?[...new Set(related)]:explicit;
}
export function groupTopicAnswers(ids:string[],draft:Record<string,AnswerOption>):TopicAnswer[]|null {
  const unique=[...new Set(ids)];
  if(unique.length!==ids.length||unique.some(id=>!['详细讲过','简单提过','没有讲','不确定'].includes(draft[id])))return null;
  return unique.map(id=>({topic_id:id,option:draft[id]}));
}
export function fillGroupAnswers(ids:string[],draft:Record<string,AnswerOption>,option:AnswerOption,remainingOnly=false) {
  return Object.fromEntries(ids.map(id=>[id,remainingOnly&&draft[id]?draft[id]:option])) as Record<string,AnswerOption>;
}
export function currentQuestionDraft(questionId:string,draft:{questionId:string;answers:Record<string,AnswerOption>}) {
  return draft.questionId===questionId?draft.answers:{};
}
export function groupAnswerFingerprint(questionId:string,answers:TopicAnswer[]) {
  return `${questionId}:${JSON.stringify([...answers].sort((left,right)=>left.topic_id.localeCompare(right.topic_id)))}`;
}
export function continueQuestion(reason:Questions['reason'],onPlan:()=>void,onResume?:()=>void) {
  if(reason==='QUESTION_BUDGET'&&onResume)onResume();else onPlan();
}
export function scopeCertainty(data:Syllabus|null) {
  if(data?.scope_progress?.certainty_ratio!==undefined&&data.scope_progress.certainty_ratio!==null)return data.scope_progress.certainty_ratio;
  const topics=data?.chapters.flatMap(chapter=>chapter.topics)||[];
  return topics.length?topics.reduce((sum,topic)=>sum+(topic.has_conflict?0:topic.status==='NOT_COVERED'?1:topic.confidence),0)/topics.length:0;
}
export function questionSelectionReason(question:NonNullable<Questions['question']>) {
  if(question.selection_method==='RULE_FALLBACK')return 'AI 选择暂不可用，本次按现有线索继续提问。';
  if(/[\u3400-\u9fff]/.test(question.reason))return question.reason.slice(0,180);
  if(question.kind==='CLARIFY_CONFLICT')return '新资料与原先确认存在冲突，先核实这一处。';
  if(question.reason==='TEXTBOOK_ONLY')return '教材出现了这部分内容，课堂资料尚缺少支持。';
  return question.selection_method==='AI' ? 'AI 优先选择了对当前候选考纲更有帮助、仍需你确认的内容。' : '先确认现有资料中仍不明确的讲授范围。';
}
