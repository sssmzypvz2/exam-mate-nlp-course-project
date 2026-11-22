import type { Questions,ScopeAnswer,ScopeClaim,ScopeDraft,ScopeTarget,Syllabus,Topic } from './types';
export const scopeLabels:Record<ScopeAnswer['coverage'],string>={ALL:'基本讲完',PARTIAL:'只讲部分',NONE:'这一范围没讲',UNSURE:'记不清'};
export function scopeMembers(target:ScopeTarget,data:Syllabus|null) {
  const allowed=new Set(target.member_topic_ids);
  return (data?.chapters.flatMap(chapter=>chapter.topics)||[]).filter(topic=>allowed.has(topic.id));
}
export function scopeSubmission(coverage:ScopeAnswer['coverage'],draft:Omit<ScopeAnswer,'coverage'>):ScopeAnswer {
  return {coverage,...(coverage==='PARTIAL'&&draft.cutoff_position!==undefined?{cutoff_position:draft.cutoff_position}:{}),...(coverage!=='UNSURE'&&draft.exception_topic_ids?.length?{exception_topic_ids:[...new Set(draft.exception_topic_ids)]}:{}),...(draft.note?.trim()?{note:draft.note.trim()}:{})};
}
export function currentScopeDraft(questionId:string,draft:ScopeDraft):ScopeDraft['answer'] {return draft.questionId===questionId?draft.answer:{};}
export function validScopeCutoff(target:ScopeTarget,answer:ScopeAnswer) {
  const position=answer.cutoff_position;
  return position===undefined||(answer.coverage==='PARTIAL'&&target.locator_kind!==null&&target.start!==null&&target.end!==null&&Number.isInteger(position)&&position>=target.start&&position<=target.end);
}
export function scopeAnswerFingerprint(questionId:string,answer:ScopeAnswer) {
  return JSON.stringify({questionId,coverage:answer.coverage,cutoff_position:answer.cutoff_position??null,exception_topic_ids:[...new Set(answer.exception_topic_ids||[])].sort(),note:answer.note||''});
}
export function scopeLocator(target:ScopeTarget) {
  const unit=target.locator_kind==='slide'?'张幻灯片':target.locator_kind==='page'?'页':'';
  if(!unit||target.start===null||target.end===null)return '';
  return `第 ${target.start}–${target.end} ${unit}`;
}
export function scopeAssessmentLabel(topic:Topic) {
  if(!topic.scope_assessment||topic.has_conflict||['CONFIRMED','NOT_COVERED'].includes(topic.status))return '';
  return topic.scope_assessment.inferred_status==='LIKELY_COVERED'?'范围推定讲过':'范围推定未讲';
}
export function claimDescription(claim:ScopeClaim) {
  return `${scopeLabels[claim.coverage]}${claim.cutoff_position!==null?` · 讲到第 ${claim.cutoff_position} 页/张`:''}${claim.exception_topic_ids.length?` · ${claim.exception_topic_ids.length} 个例外另待核实`:''}`;
}
export function rangeCertainty(data:Syllabus|null,fallback:(data:Syllabus|null)=>number) {
  return data?.scope_progress?.range_certainty_ratio??fallback(data);
}
export function isScopeQuestion(question:Questions['question']) {return question?.kind==='ASK_SCOPE'&&!!question.payload.scope_target;}
