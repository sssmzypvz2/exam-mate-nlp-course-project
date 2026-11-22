import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe,expect,it,vi } from 'vitest';
import { AgentQuestion } from './components/AgentQuestion';
import { SyllabusView } from './components/SyllabusView';
import { ScopeProgress } from './components/ScopeProgress';
import { sampleSyllabus } from './demo';
import { answerTopicIds,continueQuestion,currentQuestionDraft,explicitQuestionTopics,fillGroupAnswers,groupAnswerFingerprint,groupTopicAnswers,questionSelectionReason,scopeCertainty,selectedQuestionTopics } from './questionPresentation';
import { questionSchema,questionsSchema } from './types';

function grouped() {return questionSchema.parse({id:'group1',priority:0.8,kind:'ASK_TOPIC',reason:'先确认这两个明确范围',selection_method:'AI',payload:{question:'以下两项老师讲到什么程度？',options:['详细讲过','简单提过','没有讲','不确定'],related_topics:['tree','redblack'],topic_summaries:[{id:'tree',name:'树',chapter:'树结构'},{id:'redblack',name:'红黑树',chapter:'树结构'},{id:'not-in-question',name:'不得自动加入',chapter:'树结构'}]}});}
describe('focused scope confirmation interface',()=>{
  it('lists only the explicit question items, without expanding parents or unrelated summaries',()=>{
    const question=grouped();const data=sampleSyllabus();
    expect(explicitQuestionTopics(question,data).map(item=>item.name)).toEqual(['树','红黑树']);
    expect(selectedQuestionTopics(question.payload.related_topics,['tree','child-not-listed','tree'])).toEqual(['tree']);
    expect(selectedQuestionTopics(question.payload.related_topics,[])).toEqual([]);
  });
  it('renders direct options for each listed item and a single atomic submit',()=>{
    const questions=questionsSchema.parse({course_id:'c1',revision:1,question:grouped(),reason:'AWAITING_ANSWER'});
    const html=renderToStaticMarkup(createElement(AgentQuestion,{questions,data:sampleSyllabus(),busy:false,onAnswer:vi.fn(),onAnswerGroup:vi.fn(),onSyllabus:vi.fn(),onPlan:vi.fn(),onMaterials:vi.fn()}));
    expect(html).not.toContain('type="checkbox"');expect(html).not.toContain('不得自动加入');
    expect(html).not.toContain('<select');
    expect((html.match(/aria-pressed="false"/g)||[]).length).toBe(12);
    expect(html).not.toContain('aria-pressed="true"');
    expect(html).toContain('树的讲授情况');expect(html).toContain('红黑树的讲授情况');
    expect(html).toContain('这些内容分别讲到什么程度？');
    expect(html).toContain('已填 0 / 2');expect(html).toContain('其余设为不确定');
    expect(html).toMatch(/disabled="">提交本组回答/);expect(html).toContain('原始问句：');
    const visible=html.slice(0,html.indexOf('<details'));
    expect((visible.match(/树结构/g)||[]).length).toBe(1);
    expect(visible).not.toContain('先确认这两个明确范围');
    questions.question!.payload.topic_summaries.forEach(item=>{item.chapter='未识别章节';});
    const unknown=renderToStaticMarkup(createElement(AgentQuestion,{questions,data:sampleSyllabus(),busy:false,onAnswer:vi.fn(),onAnswerGroup:vi.fn(),onSyllabus:vi.fn(),onPlan:vi.fn(),onMaterials:vi.fn()}));
    expect(unknown).not.toContain('未识别章节');
  });
  it('keeps different per-item states and requires every explicit item before submission',()=>{
    const ids=['a','b','c'];const partial={a:'详细讲过' as const,b:'没有讲' as const};
    expect(groupTopicAnswers(ids,partial)).toBeNull();
    const complete=fillGroupAnswers(ids,partial,'不确定',true);
    expect(groupTopicAnswers(ids,complete)).toEqual([{topic_id:'a',option:'详细讲过'},{topic_id:'b',option:'没有讲'},{topic_id:'c',option:'不确定'}]);
    expect(fillGroupAnswers(ids,complete,'简单提过')).toEqual({a:'简单提过',b:'简单提过',c:'简单提过'});
  });
  it('retains the same question draft through refresh or retry and starts blank only for another question',()=>{
    const draft={questionId:'q1',answers:{a:'详细讲过' as const,b:'没有讲' as const}};
    expect(currentQuestionDraft('q1',draft)).toBe(draft.answers);
    expect(currentQuestionDraft('',draft)).toEqual({});
    expect(currentQuestionDraft('q1',draft)).toEqual({a:'详细讲过',b:'没有讲'});
    expect(currentQuestionDraft('q2',draft)).toEqual({});
    const answers=groupTopicAnswers(['a','b'],draft.answers)!;
    expect(groupAnswerFingerprint('q1',answers)).toBe(groupAnswerFingerprint('q1',[...answers].reverse()));
    expect(groupAnswerFingerprint('q1',answers)).not.toBe(groupAnswerFingerprint('q1',[{topic_id:'a',option:'不确定'},answers[1]]));
  });
  it('keeps hundreds of candidate buttons out of the default outline and preserves explicit export controls',()=>{
    const data=sampleSyllabus();const first=data.chapters[0].topics[0];
    data.chapters=[{...data.chapters[0],topics:Array.from({length:473},(_,index)=>({...first,id:`t${index}`,name:`候选项目${index}`}))}];
    const html=renderToStaticMarkup(createElement(SyllabusView,{data}));
    expect(html).toContain('搜索大纲知识点');expect(html).toContain('打印完整大纲');
    expect(html).not.toContain('候选项目0');expect(html).not.toContain('候选项目472');
    expect(html).toContain('473 项');
  });
  it('shows only average certainty, progress bar and pause control at the top',()=>{
    const data=sampleSyllabus();data.scope_progress={candidate_count:20,resolved_count:6,unresolved_count:14,conflict_count:1,resolved_ratio:0.3,certainty_ratio:0.742};
    const html=renderToStaticMarkup(createElement(ScopeProgress,{data,paused:true,busy:false,onPause:vi.fn(),onResume:vi.fn()}));
    expect(html).toContain('范围定位程度');expect(html).toContain('74.2%');expect(html).toContain('继续确认');expect(html).toContain('aria-valuenow="74.2"');expect(html).not.toContain('20 项');expect(html).not.toContain('计算');
  });
  it('shows small certainty changes to one decimal without changing the mean or adding a top explanation',()=>{
    const data=sampleSyllabus();data.scope_progress={candidate_count:473,resolved_count:1,unresolved_count:472,conflict_count:0,resolved_ratio:1/473,certainty_ratio:0.0034};
    const props={data,paused:false,busy:false,onPause:vi.fn(),onResume:vi.fn()};
    expect(renderToStaticMarkup(createElement(ScopeProgress,props))).toContain('0.3%');
    data.scope_progress.certainty_ratio=0.0041;
    expect(renderToStaticMarkup(createElement(ScopeProgress,props))).toContain('0.4%');
    data.scope_progress.certainty_ratio=1;
    expect(renderToStaticMarkup(createElement(ScopeProgress,props))).toContain('100.0%');
  });
  it('averages every candidate certainty in legacy responses, with conflicts zero and explicit exclusions fully certain',()=>{
    const data=sampleSyllabus();const base=data.chapters[0].topics[0];data.scope_progress=undefined;
    data.chapters=[{...data.chapters[0],topics:[{...base,confidence:0.6,status:'UNCERTAIN'},{...base,id:'conflict',confidence:1,has_conflict:true},{...base,id:'excluded',confidence:0.2,status:'NOT_COVERED'}]}];
    expect(scopeCertainty(data)).toBeCloseTo(1.6/3);
  });
  it('sends all explicitly listed items when an empty selection chooses unsure, and preserves partial selections',()=>{
    expect(answerTopicIds(['a','b'],[],true)).toEqual(['a','b']);
    expect(answerTopicIds(['a','b'],['b'],true)).toEqual(['b']);
    expect(answerTopicIds(['a','b'],[],false)).toEqual([]);
  });
  it('opens another round through resume when the question budget is reached, instead of repeating plan',()=>{
    const plan=vi.fn();const resume=vi.fn();
    continueQuestion('QUESTION_BUDGET',plan,resume);
    expect(resume).toHaveBeenCalledOnce();expect(plan).not.toHaveBeenCalled();
    continueQuestion('PLANNING_FAILED',plan,resume);
    expect(plan).toHaveBeenCalledOnce();expect(resume).toHaveBeenCalledOnce();
    continueQuestion('QUESTION_BUDGET',plan);
    expect(plan).toHaveBeenCalledTimes(2);
  });
  it('does not pretend an AI fallback came from a successful AI selection',()=>{
    const question=grouped();question.selection_method='RULE_FALLBACK';
    expect(questionSelectionReason(question)).toContain('AI 选择暂不可用');
  });
  it('describes queue preparation as a batch while answering only says saving',()=>{
    const handlers={onAnswer:vi.fn(),onSyllabus:vi.fn(),onPlan:vi.fn(),onMaterials:vi.fn()};
    const planning=questionsSchema.parse({course_id:'c1',revision:1,question:null,reason:'PLANNING',question_batch:{batch_id:'b1',position:1,total:12,remaining:11}});
    const waiting=renderToStaticMarkup(createElement(AgentQuestion,{...handlers,questions:planning,data:sampleSyllabus(),busy:false}));
    expect(waiting).toContain('正在准备一批问题');expect(waiting).toContain('准备好后自动继续');expect(waiting.replace(/<[^>]*>/g,'')).not.toContain('12');
    const answering=renderToStaticMarkup(createElement(AgentQuestion,{...handlers,questions:questionsSchema.parse({course_id:'c1',revision:1,question:grouped(),reason:'AWAITING_ANSWER'}),data:sampleSyllabus(),busy:true}));
    expect(answering).toContain('正在保存…');expect(answering).not.toContain('保存并准备');
  });
});

