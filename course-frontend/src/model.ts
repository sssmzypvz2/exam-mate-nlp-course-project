import type { Syllabus, Topic } from './types';
import { claimDescription,scopeAssessmentLabel } from './scopePresentation';

export const answerLabels = {
  '详细讲过': {title: '详细讲过', description: '讲解过概念、方法或例题'},
  '简单提过': {title: '简单介绍', description: '只提到过，讲得不深入'},
  '没有讲': {title: '没讲', description: '老师跳过了这部分内容'},
  '不确定': {title: '不确定', description: '记不清，先保留待确认'},
} as const;

type ScopeState = Pick<Topic, 'status' | 'confidence'> & Partial<Pick<Topic, 'has_conflict'>>;
export type ScopeFilter = 'all' | 'pending' | 'taught' | 'excluded' | 'conflict';

export function appearance(topic: ScopeState) {
  if (topic.has_conflict) return {tone: 'red' as const, label: '证据冲突 · 待澄清'};
  // NOT_COVERED has confidence=1, but must never look like confirmed taught coverage.
  if (topic.status === 'CONFIRMED') return {tone: 'green' as const, label: '已确认讲过'};
  if (topic.status === 'NOT_COVERED') return {tone: 'gray' as const, label: '老师未讲'};
  return {tone: 'yellow' as const, label: topic.status === 'UNKNOWN' ? '尚未确认' : '待确认'};
}

export function matchesScopeFilter(topic: ScopeState, filter: ScopeFilter) {
  if (filter === 'pending') return !!topic.has_conflict || ['UNKNOWN', 'UNCERTAIN'].includes(topic.status);
  if (filter === 'taught') return !topic.has_conflict && topic.status === 'CONFIRMED';
  if (filter === 'excluded') return !topic.has_conflict && topic.status === 'NOT_COVERED';
  return filter === 'conflict' ? !!topic.has_conflict : true;
}

export function topicStats(topics: readonly Topic[]) {
  const taught = topics.filter(topic => topic.status === 'CONFIRMED' && !topic.has_conflict).length;
  const excluded = topics.filter(topic => topic.status === 'NOT_COVERED' && !topic.has_conflict).length;
  const conflicts = topics.filter(topic => topic.has_conflict).length;
  const pending = topics.filter(topic => topic.has_conflict || ['UNKNOWN', 'UNCERTAIN'].includes(topic.status)).length;
  return {total: topics.length, taught, excluded, pending, conflicts,
    resolved: topics.length ? (topics.length - pending) / topics.length : 0};
}

export function stats(data: Syllabus | null) {
  return topicStats(data?.chapters.flatMap(chapter => chapter.topics) || []);
}

export function decisionLabel(topic: Pick<Topic, 'status' | 'teaching_depth'>) {
  if (topic.status === 'NOT_COVERED') return '老师未讲';
  if (topic.status === 'CONFIRMED') return topic.teaching_depth === 'BRIEF' ? '简单提过' : topic.teaching_depth === 'DETAILED' ? '详细讲过' : '已确认讲过';
  return topic.status === 'UNKNOWN' ? '未知' : '待确认';
}

export function syllabusSnapshot(data: Syllabus) {
  const overview = stats(data);
  return {...data, completion_status: overview.pending > 0 ? 'PARTIAL' : data.completion_status,
    display_summary: overview,
    chapters: data.chapters.map(chapter => ({...chapter, display_summary: topicStats(chapter.topics),
      topics: chapter.topics.map(topic => ({...topic,
        display_status: topic.has_conflict ? 'NEEDS_CLARIFICATION' : topic.status,
        display_label: appearance(topic).label,
        inferred_label:scopeAssessmentLabel(topic)||null,
        ...(topic.has_conflict ? {original_decision: {status: topic.status, teaching_depth: topic.teaching_depth,
          confidence: topic.confidence, confirmation_id: topic.active_confirmation_id}} : {}),
      })),
    })),
  };
}

export function markdown(data: Syllabus) {
  const overview = stats(data);
  const heading = data.completion_status === 'COMPLETE' && overview.total > 0 && overview.pending === 0 ? '当前课程考纲' : '课程考纲（待确认）';
  const lines = [`# ${data.course} · ${heading}`, '',
    '本大纲描述已识别知识点的实际授课范围，考试范围尚未单独确认。',
    `课程版本：${data.revision}；资料完整性：${data.material_completeness}`, ''];
  if(data.scope_claims?.length){
    lines.push('## 范围回答与推定依据','','范围推定与逐项确认分开；整体回答不会自动确认所有子知识点。','');
    for(const claim of data.scope_claims)lines.push(`- ${claim.label}：${claimDescription(claim)}；记录状态 ${claim.status}；范围回答ID ${claim.id}${claim.note?`；说明：${claim.note}`:''}`);
    lines.push('');
  }
  for (const chapter of data.chapters) {
    const overview = topicStats(chapter.topics);
    lines.push(`## ${chapter.name}`, '', `稳定讲过 ${overview.taught}；稳定未讲 ${overview.excluded}；待确认 ${overview.pending}（其中冲突 ${overview.conflicts}）；候选总数 ${overview.total}`, '');
    for (const topic of chapter.topics) {
      const depth = topic.teaching_depth === 'BRIEF' ? '（简单介绍）'
        : topic.teaching_depth === 'DETAILED' ? '（详细讲过）' : '';
      lines.push(`- ${topic.name}：${appearance(topic).label}${topic.has_conflict ? '' : depth}`);
      if(scopeAssessmentLabel(topic)&&topic.scope_assessment)lines.push(`  - ${scopeAssessmentLabel(topic)}；来源“${topic.scope_assessment.label}”（范围回答ID ${topic.scope_assessment.claim_id}）。尚未逐项确认，不计作直接确认或考试结论。`);
      if (topic.has_conflict) {
        lines.push(`  - 保留的原决定：${decisionLabel(topic)}；原判断确定度 ${Math.round(topic.confidence * 100)}%。`);
        lines.push('  - 新资料与既有确认存在冲突，待澄清。原决定保留，不计入当前稳定确认范围。');
      }
      for (const source of topic.source) lines.push(`  - 线索：${source.filename || '课程资料'}${source.page ? ` 第 ${source.page} 页` : source.slide ? ` 第 ${source.slide} 张幻灯片` : ''}${source.quote ? `；${source.quote}` : ''}`);
    }
    lines.push('');
  }
  return lines.join('\n');
}

export function download(filename: string, body: string, type: string) {
  const blob = new Blob([body], {type}); const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a'); anchor.href = url; anchor.download = filename;
  document.body.append(anchor); anchor.click(); anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
