import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe,expect,it,vi } from 'vitest';
import { AgentQuestion } from './components/AgentQuestion';
import { ScopeClaims } from './components/ScopeClaims';
import { ScopeProgress } from './components/ScopeProgress';
import { TopicDetail } from './components/TopicDetail';
import { sampleSyllabus } from './demo';
import { markdown,stats,syllabusSnapshot } from './model';
import { currentScopeDraft,scopeAnswerFingerprint,scopeAssessmentLabel,scopeMembers,scopeSubmission,validScopeCutoff } from './scopePresentation';
import { questionSchema,questionsSchema,syllabusSchema } from './types';
import type { ScopeClaim,ScopeDraft } from './types';

function fixture() {
  const data=sampleSyllabus();const base=data.chapters[0].topics[0];
  data.chapters=[{...data.chapters[0],topics:[
    {...base,id:'anchor',name:'旧协议锚点',status:'UNKNOWN',confidence:0.1},
    {...base,id:'member1',name:'本范围甲',status:'UNCERTAIN',confidence:0.2},
    {...base,id:'member2',name:'本范围乙',status:'UNKNOWN',confidence:0.1},
    {...base,id:'unrelated',name:'同章但不在本范围',status:'UNKNOWN',confidence:0.1},
  ]}];
  const question=questionSchema.parse({id:'scope-q1',priority:0.9,kind:'ASK_SCOPE',selection_method:'AI',payload:{
    question:'旧协议锚点不作为用户主标题',options:['详细讲过','简单提过','没有讲','不确定'],related_topics:['anchor'],
    scope_target:{unit_id:'unit1',label:'树结构专题',summary:'搜索树与平衡操作的课堂范围',document_id:'doc1',chapter:'树结构',member_count:2,member_topic_ids:['member1','member2'],locator_kind:'slide',start:3,end:18},
  }});
  const claim:ScopeClaim={id:'claim1',unit_id:'unit1',label:'树结构专题',coverage:'PARTIAL',cutoff_position:12,exception_topic_ids:['member2'],note:'最后一部分自学',status:'ACTIVE',supersedes_id:null,created_at:'2026-10-17T10:00:00Z'};
  return {data,question,target:question.payload.scope_target!,claim};
}
const handlers={onAnswer:vi.fn(),onSyllabus:vi.fn(),onPlan:vi.fn(),onMaterials:vi.fn(),onAnswerScope:vi.fn(),onContinueDetails:vi.fn()};

describe('hierarchical range confirmation',()=>{
  it('uses explicit scope members rather than the legacy anchor or other same-chapter topics',()=>{
    const {data,target,question}=fixture();
    expect(scopeMembers(target,data).map(topic=>topic.id)).toEqual(['member1','member2']);
    expect(question.payload.related_topics).toEqual(['anchor']);
    question.payload.scope_target!.member_topic_ids=Array.from({length:90},(_,i)=>`range-member-${i}`);
    question.payload.scope_target!.member_count=90;
    expect(questionSchema.parse(question).payload.scope_target?.member_count).toBe(90);
  });
  it('renders one chapter/topic range without listing all members or falling back to per-item confirmation',()=>{
    const {data,question}=fixture();
    const html=renderToStaticMarkup(createElement(AgentQuestion,{...handlers,questions:questionsSchema.parse({course_id:'c1',revision:1,question,reason:'AWAITING_ANSWER'}),data,busy:false}));
    for(const label of ['树结构专题','老师对这段内容讲到了哪里？','搜索树与平衡操作','2 个候选内容','基本讲完','只讲部分','这一范围没讲','记不清','搜索本范围例外'])expect(html).toContain(label);
    for(const hidden of ['旧协议锚点','本范围甲','本范围乙','同章但不在本范围','提交本组回答','<select'])expect(html).not.toContain(hidden);
    expect(html).toContain('不会把所有子知识点改成已确认');
    expect(html).toContain('仅当老师只讲到这里、之后未讲时填写');expect(html).toContain('跳着讲或不能确定截止位置，请留空');
  });
  it('keeps fallback selection honest and rejects malformed scope payloads instead of answering the anchor',()=>{
    const {data,question}=fixture();question.selection_method='RULE_FALLBACK';
    const props={...handlers,questions:questionsSchema.parse({course_id:'c1',revision:1,question,reason:'AWAITING_ANSWER'}),data,busy:false};
    expect(renderToStaticMarkup(createElement(AgentQuestion,props))).toContain('AI 暂不可用 · 已切换规则');
    props.questions.question!.payload.scope_target=null;
    const html=renderToStaticMarkup(createElement(AgentQuestion,props));
    expect(html).toContain('当前范围信息尚未准备好');expect(html).not.toContain('详细讲过');
  });
  it('retains same-question optional details through retry/refresh and starts another question empty',()=>{
    const draft:ScopeDraft={questionId:'scope-q1',answer:{cutoff_position:12,exception_topic_ids:['member2'],note:'最后一部分自学'}};
    expect(currentScopeDraft('scope-q1',draft)).toBe(draft.answer);
    expect(currentScopeDraft('scope-q2',draft)).toEqual({});
    const {data,question}=fixture();
    const html=renderToStaticMarkup(createElement(AgentQuestion,{...handlers,questions:questionsSchema.parse({course_id:'c1',revision:1,question,reason:'AWAITING_ANSWER'}),data,busy:false,scopeDraft:draft}));
    expect(html).toContain('value="12"');expect(html).toContain('最后一部分自学');expect(html).toContain('本范围乙');expect(html).not.toContain('本范围甲');
  });
  it('only submits a cutoff for partial coverage and allows no-position partial/unsure without inventing item answers',()=>{
    const draft={cutoff_position:12,exception_topic_ids:['member2','member2'],note:'  最后自学  '};
    expect(scopeSubmission('PARTIAL',draft)).toEqual({coverage:'PARTIAL',cutoff_position:12,exception_topic_ids:['member2'],note:'最后自学'});
    expect(scopeSubmission('NONE',draft)).toEqual({coverage:'NONE',exception_topic_ids:['member2'],note:'最后自学'});
    expect(scopeSubmission('UNSURE',draft)).toEqual({coverage:'UNSURE',note:'最后自学'});
    expect(scopeSubmission('PARTIAL',{})).toEqual({coverage:'PARTIAL'});
    const {target}=fixture();
    for(const cutoff_position of [3,18])expect(validScopeCutoff(target,{coverage:'PARTIAL',cutoff_position})).toBe(true);
    for(const cutoff_position of [2,19,12.5,NaN])expect(validScopeCutoff(target,{coverage:'PARTIAL',cutoff_position})).toBe(false);
    expect(validScopeCutoff({...target,start:null},{coverage:'PARTIAL',cutoff_position:12})).toBe(false);
  });
  it('canonicalizes exception ordering for retry keys but distinguishes changed answers and questions',()=>{
    const answer={coverage:'ALL' as const,exception_topic_ids:['member2','member1']};
    expect(scopeAnswerFingerprint('q1',answer)).toBe(scopeAnswerFingerprint('q1',{...answer,exception_topic_ids:['member1','member2']}));
    expect(scopeAnswerFingerprint('q1',answer)).not.toBe(scopeAnswerFingerprint('q1',{...answer,coverage:'NONE'}));
    expect(scopeAnswerFingerprint('q1',answer)).not.toBe(scopeAnswerFingerprint('q2',answer));
  });
  it('uses server range-location certainty while keeping direct confirmation statistics separate',()=>{
    const {data}=fixture();
    data.scope_progress={candidate_count:4,resolved_count:0,unresolved_count:4,conflict_count:0,resolved_ratio:0,certainty_ratio:0.125,range_certainty_ratio:0.85,inferred_count:2};
    const before=structuredClone(data);
    const html=renderToStaticMarkup(createElement(ScopeProgress,{data,paused:false,busy:false,onPause:vi.fn(),onResume:vi.fn()}));
    expect(html).toContain('范围定位程度');expect(html).toContain('85.0%');expect(html).not.toContain('12.5%');
    expect(stats(data)).toMatchObject({taught:0,excluded:0,pending:4});expect(data).toEqual(before);
  });
  it('prioritizes viewing the outline and offers optional per-item checking without claiming complete confirmation',()=>{
    const {data}=fixture();
    const html=renderToStaticMarkup(createElement(AgentQuestion,{...handlers,questions:questionsSchema.parse({course_id:'c1',revision:1,question:null,reason:'SCOPE_OUTLINE_READY'}),data,busy:false}));
    expect(html).toContain('范围已初步定位');expect(html).toContain('建议先查看当前大纲');expect(html).toContain('核对其余内容');expect(html).toContain('继续逐项细查');expect(html).toContain('查看当前大纲');expect(html).not.toContain('候选范围均已确认');
    const buttons=html.slice(html.indexOf('<button'));
    expect(buttons.indexOf('查看当前大纲')).toBeLessThan(buttons.indexOf('继续逐项细查'));
  });
  it('keeps inferred labels, sources and history in exports without promoting direct state or confidence',()=>{
    const {data,claim}=fixture();data.scope_claims=[claim];
    const topic=data.chapters[0].topics[1];topic.scope_assessment={claim_id:claim.id,unit_id:claim.unit_id,label:claim.label,inferred_status:'LIKELY_COVERED',confidence:0.85,basis:'RANGE_CLAIM'};
    const before=structuredClone(data);const snapshot=syllabusSnapshot(data);
    expect(snapshot.chapters[0].topics[1]).toMatchObject({status:'UNCERTAIN',confidence:0.2,inferred_label:'范围推定讲过',scope_assessment:{claim_id:'claim1'}});
    expect(syllabusSchema.parse(snapshot).scope_claims?.[0].id).toBe('claim1');
    const text=markdown(data);expect(text).toContain('范围回答ID claim1');expect(text).toContain('尚未逐项确认，不计作直接确认或考试结论');expect(text).toContain('最后一部分自学');
    const detail=renderToStaticMarkup(createElement(TopicDetail,{topic,onClose:vi.fn(),onScopeClaim:vi.fn()}));
    expect(detail).toContain('查看或修正来源范围回答');expect(detail).toContain('尚未逐项确认');
    expect(scopeAssessmentLabel({...topic,status:'CONFIRMED'})).toBe('');expect(scopeAssessmentLabel({...topic,status:'NOT_COVERED'})).toBe('');expect(scopeAssessmentLabel({...topic,has_conflict:true})).toBe('');
    expect(data).toEqual(before);
  });
  it('keeps range history collapsed by default and includes it for complete printing',()=>{
    const {data,claim}=fixture();data.scope_claims=[claim];
    const html=renderToStaticMarkup(createElement(ScopeClaims,{data,busy:false,onChange:vi.fn()}));expect(html).not.toContain('最后一部分自学');
    const printed=renderToStaticMarkup(createElement(ScopeClaims,{data,busy:false,onChange:vi.fn(),printing:true}));
    expect(printed).toContain('最后一部分自学');expect(printed).toContain('修正范围回答');expect(printed).toContain('撤销范围回答');expect(printed).toContain('未替代逐项确认');
    data.scope_claims=[{...claim,status:'STALE'}];
    const stale=renderToStaticMarkup(createElement(ScopeClaims,{data,busy:false,onChange:vi.fn(),printing:true}));
    expect(stale).toContain('资料变化后旧推定已失效');expect(stale).not.toContain('修正范围回答');expect(stale).not.toContain('撤销范围回答');
  });
});
