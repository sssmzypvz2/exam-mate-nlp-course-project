import type { PracticePaper,PracticeSelection } from './practiceTypes';
import { restoreMathTextEscapes } from './mathFormatting';

export const questionTypeNames={SINGLE_CHOICE:'单选题',SHORT_ANSWER:'简答题',CALCULATION:'计算题',PROOF:'证明题'};
export const difficultyNames={BASIC:'基础',STANDARD:'标准',CHALLENGE:'挑战'};
export const modeNames={PRACTICE:'专项练习',MOCK:'模拟卷'};
export const courseLevelNames={INTRODUCTORY:'入门课程',UNDERGRADUATE:'本科常规',ADVANCED:'高阶课程'};
export const examStyleNames={MIXED:'综合',CONCEPTUAL:'概念理解',CALCULATION:'计算应用',PROOF:'推导证明'};
export const referenceDifficultyNames={BASIC:'更基础',STANDARD:'接近参考',CHALLENGE:'更难'};
export const weakModelNotice='当前模型能力有限，建议换用更强模型。';
export function paperHasQualityWarnings(paper:PracticePaper){return paper.status==='SUCCEEDED'&&(paper.quality?.delivery_status==='COMPLETED_WITH_WARNINGS'||!!paper.quality?.issues.length);}
export function paperQualityNotices(paper:PracticePaper){
  return paper.status==='SUCCEEDED'&&(paper.quality?.selection?.weak_model_recommended||paperHasQualityWarnings(paper))?[weakModelNotice]:[];
}
export function yuan(cents:number){return `¥${(cents/100).toFixed(2)}`;}
export function selectionFingerprint(selection:PracticeSelection){return JSON.stringify({...selection,question_types:[...selection.question_types].sort(),...(selection.reference_ids?{reference_ids:[...selection.reference_ids].sort()}:{})});}
export function draftKey(userId:string,courseId:string,paperId:string){return `practice-draft:v1:${encodeURIComponent(userId)}:${encodeURIComponent(courseId)}:${encodeURIComponent(paperId)}`;}
export function sanitizeDraft(paper:PracticePaper,value:unknown):Record<string,string>{
  if(!value||typeof value!=='object'||Array.isArray(value))return {};
  const input=value as Record<string,unknown>;
  return Object.fromEntries(paper.questions.flatMap(question=>{
    const answer=input[question.id];if(typeof answer!=='string')return [];
    if(question.type==='SINGLE_CHOICE'&&!question.options.some(option=>option.key===answer))return [];
    return [[question.id,answer.slice(0,12000)]];
  }));
}
export function submissionAnswers(paper:PracticePaper,draft:Record<string,string>){return paper.questions.map(question=>({question_id:question.id,answer:draft[question.id]||''}));}
export function paperExport(paper:PracticePaper,draft:Record<string,string>){
  const {quality,progress,...visiblePaper}=paper;
  void quality;void progress;
  const copy={...visiblePaper,quality_notices:paperQualityNotices(paper),questions:paper.questions.map(question=>{
    const {id,type,stem,options,topic_ids,sources,scope_basis,answer,explanation,conditions,solution_steps}=question;
    const visible={id,type,stem,options,topic_ids,sources,scope_basis};
    return {...visible,...(paper.answers_revealed?{answer,explanation,conditions,solution_steps}:{}),your_answer:draft[question.id]||''};
  })};
  return copy;
}
export function paperMarkdown(paper:PracticePaper,draft:Record<string,string>){
  const hasReferences=!!paper.reference_ids?.length;
  const lines=[`# ${paper.title}`,'',`${modeNames[paper.mode]} · ${(hasReferences?referenceDifficultyNames:difficultyNames)[paper.difficulty]} · ${paper.model||'未配置模型'}`,'','练习依据当前课程资料与讲授范围生成，不代表官方考试范围。',''];
  paperQualityNotices(paper).forEach(notice=>lines.push(`> ${notice}`,''));
  if(hasReferences)lines.push(`参考 ${paper.reference_ids!.length} 份真题/样题，仅用于形式与难度，不扩大当前授课范围。`,'');
  if(paper.profile?.institution_context)lines.push(`课程背景：${paper.profile.institution_context}`,'');
  if(paper.profile?.instructor_requirements)lines.push(`老师要求：${paper.profile.instructor_requirements}`,'');
  if(paper.profile?.duration_minutes)lines.push(`考试时长：${paper.profile.duration_minutes} 分钟`,'');
  paperExport(paper,draft).questions.forEach((question,index)=>{
    lines.push(`## ${index+1}. ${questionTypeNames[question.type]}`,'',question.stem,'');
    question.options.forEach(option=>lines.push(`${option.key}. ${option.text}`));
    if(question.scope_basis.includes('INFERRED')||question.scope_basis.includes('RANGE'))lines.push('','范围依据：章节范围推定，尚未逐项确认。');
    lines.push('',`我的回答：${question.your_answer||'未作答'}`);
    if(paper.answers_revealed){
      lines.push('',`参考答案：${question.answer||'见解析'}`,'',`解析：${question.explanation||'暂无补充解析'}`);
      if(question.conditions?.length)lines.push('','条件核对：',...question.conditions.map(value=>`- ${value}`));
      if(question.solution_steps?.length)lines.push('','解答步骤：',...question.solution_steps.map((value,index)=>`${index+1}. ${value}`));
    }
    lines.push('','资料出处：');question.sources.forEach(source=>lines.push(`- ${source.filename||'课程资料'}${source.page?` 第 ${source.page} 页`:source.slide?` 第 ${source.slide} 张`:''}${source.quote?`：${source.quote}`:''}`));lines.push('');
  });
  return restoreMathTextEscapes(lines.join('\n'));
}
