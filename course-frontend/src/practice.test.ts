import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach,describe,expect,it,vi } from 'vitest';
import { PracticePaperView,PracticeProcess } from './components/PracticePaperView';
import { MathText,mathSegments,restoreKnownMathEscape } from './components/MathText';
import { difficultyNames,draftKey,paperExport,paperMarkdown,sanitizeDraft,selectionFingerprint,submissionAnswers,weakModelNotice,yuan } from './practice';
import { practicePaperSchema,practiceReferenceSchema } from './practiceTypes';
import { practiceApi } from './practiceApi';

export function examplePaper(revealed=false){return practicePaperSchema.parse({id:'p1',course_id:'c1',title:'计算机网络练习',status:'SUCCEEDED',tier_id:'basic',model:'current-model',mode:'PRACTICE',difficulty:'STANDARD',question_count:2,price_cents:40,payable_cents:0,billing_mode:'TRIAL',created_at:'2026-10-17T04:00:00Z',answers_revealed:revealed,questions:[{id:'q1',type:'SINGLE_CHOICE',stem:'计算 $1+1$。',options:[{key:'A',text:'2'},{key:'B',text:'3'}],topic_ids:['t1'],sources:[{filename:'课件.pdf',page:3,quote:'原资料说明'}],scope_basis:'CONFIRMED',...(revealed?{answer:'A',explanation:'唯一答案：2。'}:{})},{id:'q2',type:'PROOF',stem:'证明 $a^2\\ge 0$。',options:[],topic_ids:['t2'],sources:[],scope_basis:'RANGE_INFERRED',...(revealed?{answer:'一个实数的平方非负。',explanation:'由实数乘法可得。'}:{})}],submission:null});}
const handlers={onChange:vi.fn(),onSubmit:vi.fn(),onCancel:vi.fn()};
afterEach(()=>vi.unstubAllGlobals());
describe('practice answer privacy and rendering',()=>{
  it('accepts strict candidate selection statistics and a warning delivery without exposing verification before submission',()=>{
    const paper=examplePaper();const quality={round:2,max_repair_rounds:2,accepted_count:1,total:2,issues:[{question_index:2,categories:['ANSWER']}],delivery_status:'COMPLETED_WITH_WARNINGS',selection:{candidate_count:3,reviewed_count:3,rejected_count:2,selected_count:1,weak_model_recommended:true}};
    expect(practicePaperSchema.parse({...paper,quality}).quality?.selection?.selected_count).toBe(1);
    expect(practicePaperSchema.safeParse({...paper,quality:{...quality,selection:{...quality.selection,reason:'hidden answer'}}}).success).toBe(false);
    for(const changed of [{candidate_count:26},{reviewed_count:4},{rejected_count:4},{selected_count:3},{weak_model_recommended:'true'}])expect(practicePaperSchema.safeParse({...paper,quality:{...quality,selection:{...quality.selection,...changed}}}).success).toBe(false);
    expect(practicePaperSchema.safeParse({...paper,quality:{...quality,delivery_status:'ACCEPTED'}}).success).toBe(false);
    paper.questions[0].verification={status:'UNVERIFIED'};expect(practicePaperSchema.safeParse({...paper,quality}).success).toBe(false);
  });
  it('exports one global model notice without question-level diagnostics while keeping answer privacy',()=>{
    const paper=examplePaper(true);paper.answers_revealed=false;
    paper.quality={round:2,max_repair_rounds:2,accepted_count:1,total:2,issues:[{question_index:2,categories:['ANSWER','SOLUTION']}],delivery_status:'COMPLETED_WITH_WARNINGS',selection:{candidate_count:3,reviewed_count:3,rejected_count:2,selected_count:1,weak_model_recommended:false}};
    const html=renderToStaticMarkup(createElement(PracticePaperView,{paper,draft:{q1:'B'},busy:false,...handlers}));
    expect(html.split(weakModelNotice)).toHaveLength(2);expect(html).not.toContain('第 2 题疑点');expect(html).not.toContain('仍需核对');expect(html).not.toContain('已生成 · 含疑点');
    const snapshot=paperExport(paper,{q1:'B'});const json=JSON.stringify(snapshot);const markdown=paperMarkdown(paper,{q1:'B'});
    expect(snapshot.quality_notices).toEqual([weakModelNotice]);expect('quality' in snapshot).toBe(false);expect('progress' in snapshot).toBe(false);expect('quality_warning' in snapshot.questions[1]).toBe(false);
    for(const output of [json,markdown]){expect(output.split(weakModelNotice)).toHaveLength(2);expect(output).not.toContain('question_index');expect(output).not.toContain('quality_warning');expect(output).not.toContain('唯一答案');}
    expect(markdown).not.toContain('参考答案：');expect(json).not.toContain('"verification"');
    paper.answers_revealed=true;paper.questions[1].verification={status:'UNVERIFIED',reason:'private checker report'};Object.assign(paper.questions[1],{quality_warning:'legacy question warning'});
    expect(paperMarkdown(paper,{})).toContain('唯一答案：2。');const submitted=paperExport(paper,{});expect(JSON.stringify(submitted)).not.toContain('private checker report');expect('verification' in submitted.questions[1]).toBe(false);expect(submitted.quality_notices).toEqual([weakModelNotice]);
    expect(JSON.stringify(submitted)).not.toContain('legacy question warning');
  });
  it('does not infer a weak model recommendation from ratios or service failures',()=>{
    const paper=examplePaper();paper.quality={round:2,max_repair_rounds:2,accepted_count:2,total:2,issues:[],delivery_status:'COMPLETED',selection:{candidate_count:5,reviewed_count:5,rejected_count:4,selected_count:1,weak_model_recommended:false}};
    expect(paperMarkdown(paper,{})).not.toContain(weakModelNotice);
    paper.status='FAILED';paper.error_code='PRACTICE_PROVIDER_TIMEOUT';paper.quality.selection!.weak_model_recommended=true;
    expect(paperMarkdown(paper,{})).not.toContain(weakModelNotice);
  });
  it('accepts a safe repair summary while preserving absent or null historical summaries',()=>{
    const paper=examplePaper();expect(practicePaperSchema.parse(paper).quality).toBeUndefined();
    expect(practicePaperSchema.parse({...paper,quality:null}).quality).toBeNull();
    const quality={round:1,max_repair_rounds:2,accepted_count:1,total:2,issues:[{question_index:2,categories:['ANSWER','SOLUTION']}]};
    expect(practicePaperSchema.parse({...paper,quality}).quality).toEqual(quality);
  });
  it.each(['reason','answer','recomputed_answer','raw_report','report','events','model_api_key'])('rejects private repair field %s rather than silently dropping it',key=>{
    const paper=examplePaper();const quality={round:1,max_repair_rounds:2,accepted_count:1,total:2,issues:[{question_index:2,categories:['ANSWER']}]};
    expect(practicePaperSchema.safeParse({...paper,quality:{...quality,[key]:'private solution'}}).success).toBe(false);
    expect(practicePaperSchema.safeParse({...paper,quality:{...quality,issues:[{...quality.issues[0],[key]:'private solution'}]}}).success).toBe(false);
  });
  it('rejects inconsistent repair counts and non-allowlisted categories',()=>{
    const paper=examplePaper();const quality={round:1,max_repair_rounds:2,accepted_count:1,total:2,issues:[{question_index:2,categories:['ANSWER']}]};
    for(const change of [{round:3},{accepted_count:3},{total:1},{issues:[{question_index:0,categories:['ANSWER']}]},{issues:[{question_index:3,categories:['ANSWER']}]},{issues:[{question_index:2,categories:['The answer is A']}]},{issues:[quality.issues[0],quality.issues[0]]}])expect(practicePaperSchema.safeParse({...paper,quality:{...quality,...change}}).success).toBe(false);
  });
  it('strictly rejects protected answer data before explicit submission',()=>{
    const paper=examplePaper(true);paper.answers_revealed=false;
    expect(practicePaperSchema.safeParse(paper).success).toBe(false);
    const verification=examplePaper();verification.questions[0].verification={result:'correct'};
    expect(practicePaperSchema.safeParse(verification).success).toBe(false);
  });
  it('renders only stems and direct choice buttons before answers are unlocked',()=>{
    const html=renderToStaticMarkup(createElement(PracticePaperView,{paper:examplePaper(),draft:{q1:'B'},busy:false,...handlers}));
    expect(html).toContain('提交并查看答案');expect(html).toContain('第 1 题选项');expect(html).toContain('aria-pressed="true"');
    expect(html).toContain('范围推定');expect(html).toContain('原资料说明');expect(html).not.toContain('<select');
    expect(html).not.toContain('唯一答案');expect(html).not.toContain('参考答案 · 自行核对');expect(html).toContain('已答 1 / 2');
  });
  it('reveals reference solutions only after submission, with subjective self review',()=>{
    const html=renderToStaticMarkup(createElement(PracticePaperView,{paper:examplePaper(true),draft:{q1:'B',q2:'我的证明'},busy:false,...handlers}));
    expect(html).toContain('唯一答案：2。');expect(html).toContain('与参考答案不同');expect(html).toContain('参考答案 · 自行核对');
    expect(html).not.toContain('提交并查看答案');expect(html).not.toContain('掌握程度');
  });
  it('removes protected fields from both export formats even if a caller has a malformed unlocked object',()=>{
    const paper=examplePaper(true);paper.answers_revealed=false;
    const snapshot=JSON.stringify(paperExport(paper,{q1:'A'}));const markdown=paperMarkdown(paper,{q1:'A'});
    expect(snapshot).not.toContain('唯一答案');expect(snapshot).not.toContain('"answer"');
    expect(markdown).not.toContain('参考答案：');expect(markdown).not.toContain('解析：');expect(markdown).toContain('我的回答：A');
    paper.answers_revealed=true;expect(paperMarkdown(paper,{})).toContain('唯一答案：2。');
  });
  it('uses the same narrow math formatting repair for Markdown while preserving original JSON data',()=>{
    const paper=examplePaper(true);const original='公式 $n\times a$，普通文本\times 保留。';paper.questions[0].explanation=original;
    const markdown=paperMarkdown(paper,{});expect(markdown).toContain('公式 $n\\times a$');expect(markdown).toContain('普通文本\times 保留。');
    expect(paper.questions[0].explanation).toBe(original);expect(paperExport(paper,{}).questions[0].explanation).toBe(original);
  });
  it('shows persisted actual progress and counts, without simulated progress percentages',()=>{
    const paper=examplePaper();paper.status='RUNNING';paper.progress={stage:'GENERATION',message:'模型正在生成题目',updated_at:'2026-10-17T04:00:00Z',events:[{stage:'QUEUED',message:'任务已入队',updated_at:'2026-10-17T04:00:00Z'},{stage:'GENERATION',message:'真实模型请求已发出',current:1,total:1,updated_at:'2026-10-17T04:01:00Z'}]};
    const html=renderToStaticMarkup(createElement(PracticeProcess,{paper}));expect(html).toContain('任务已入队');expect(html).toContain('真实模型请求已发出');expect(html).toContain('role="log"');expect(html).toContain('1/1');expect(html).not.toContain('%');
  });
  it('retains reference provenance and nullable optional background fields in historical paper exports',()=>{
    const paper=examplePaper();paper.reference_ids=['reference-1'];paper.profile={course_level:'UNDERGRADUATE',exam_style:'MIXED',institution_context:null,instructor_requirements:null,duration_minutes:null};
    expect(practicePaperSchema.parse(paper).profile?.duration_minutes).toBeNull();
    const markdown=paperMarkdown(paper,{});expect(markdown).toContain('接近参考');expect(markdown).toContain('参考 1 份真题/样题');expect(markdown).not.toContain('null');expect(paperExport(paper,{}).reference_ids).toEqual(['reference-1']);
  });
});
describe('practice draft isolation',()=>{
  it('separates every user, course and paper without credential storage',()=>{
    expect(new Set([draftKey('u1','c1','p1'),draftKey('u2','c1','p1'),draftKey('u1','c2','p1'),draftKey('u1','c1','p2')]).size).toBe(4);
    expect(draftKey('u:1','c/1','p:1')).toContain('u%3A1');
  });
  it('loads only this paper question ids and valid single choice values',()=>{
    const paper=examplePaper();expect(sanitizeDraft(paper,{q1:'INVALID',q2:'我的证明',other:'别的课程'})).toEqual({q2:'我的证明'});
    expect(sanitizeDraft(paper,{q1:'A',q2:123})).toEqual({q1:'A'});expect(sanitizeDraft(paper,['invalid'])).toEqual({});
  });
  it('submits all explicit questions including blank answers, without adding hidden question ids',()=>{
    expect(submissionAnswers(examplePaper(),{q1:'A',other:'hidden'})).toEqual([{question_id:'q1',answer:'A'},{question_id:'q2',answer:''}]);
  });
  it('compares selection independent of type selection order while invalidating different prices or scopes',()=>{
    const selection={course_id:'c1',tier_id:'basic' as const,mode:'MOCK' as const,question_count:5,question_types:['SINGLE_CHOICE' as const,'PROOF' as const],difficulty:'CHALLENGE' as const,include_inferred:true};
    expect(selectionFingerprint(selection)).toBe(selectionFingerprint({...selection,question_types:[...selection.question_types].reverse()}));
    expect(selectionFingerprint(selection)).not.toBe(selectionFingerprint({...selection,tier_id:'expert'}));
    expect(selectionFingerprint(selection)).not.toBe(selectionFingerprint({...selection,include_inferred:false}));
    expect(yuan(150)).toBe('¥1.50');expect(difficultyNames.CHALLENGE).toBe('挑战');
  });
});
describe('safe math text',()=>{
  it('renders inline and display LaTex without accepting model HTML',()=>{
    const html=renderToStaticMarkup(createElement(MathText,{text:'<img src=x onerror=alert(1)> $x^2$ 与 \\[\\frac{1}{2}\\]'}));
    expect(html).toContain('&lt;img');expect(html).toContain('katex');expect(html).toContain('katex-display');expect(html).not.toContain('<img');
  });
  it('does not trust links or HTML extensions inside math',()=>{
    const html=renderToStaticMarkup(createElement(MathText,{text:'$\\href{javascript:alert(1)}{bad}$ $\\htmlClass{evil}{x}$'}));
    expect(html).not.toContain('href="javascript:');expect(html).not.toContain('class="evil"');
  });
  it('keeps unclosed math and normal text readable and separates backslash delimiters',()=>{
    expect(mathSegments('未闭合 $x')).toEqual([{text:'未闭合 $x',math:false,display:false}]);
    expect(mathSegments('\\(a+b\\) $$x^2$$').filter(segment=>segment.math).map(segment=>segment.display)).toEqual([false,true]);
  });
  it('repairs the observed JSON-decoded times command only within delimited math',()=>{
    const damaged='n\times a x^{n-1}';expect(restoreKnownMathEscape(damaged)).toBe('n\\times a x^{n-1}');
    const html=renderToStaticMarkup(createElement(MathText,{text:`普通文本\times 保留 $${damaged}$`}));
    expect(html).toContain('普通文本\times 保留');expect(html).toContain('<mo>×</mo>');
    expect(html).toContain('n\\times a x^{n-1}');expect(html).not.toContain('<mi>i</mi><mi>m</mi><mi>e</mi><mi>s</mi>');
  });
  it('preserves existing valid commands, mathematical values and unrecognized control sequences',()=>{
    expect(restoreKnownMathEscape('12\\times 3 - 6 + 5 = 35')).toBe('12\\times 3 - 6 + 5 = 35');
    expect(restoreKnownMathEscape('12\times 3 - 6 + 5 = 35')).toBe('12\\times 3 - 6 + 5 = 35');
    expect(restoreKnownMathEscape('12\timescale + imes + 6\t x')).toBe('12\timescale + imes + 6\t x');
    expect(restoreKnownMathEscape('\frac{1}{2}')).toBe('\frac{1}{2}');
  });
});
describe('practice authenticated HTTP protocol',()=>{
  it('quotes server prices without creating tasks, then uses the quote id and stable idempotency key',async()=>{
    const fetch=vi.fn().mockImplementation(async()=>new Response(JSON.stringify({quote_id:'quote1',expires_at:'2099-01-01T00:00:00Z',price_cents:100,payable_cents:0,billing_mode:'TRIAL',topic_count:10,warnings:[]}),{status:200}));vi.stubGlobal('fetch',fetch);
    const selection={course_id:'c1',tier_id:'basic' as const,mode:'PRACTICE' as const,question_count:5,question_types:['SINGLE_CHOICE' as const],difficulty:'STANDARD' as const,include_inferred:true};
    await practiceApi.quote(selection);expect(fetch.mock.calls[0][0]).toBe('/api/practice/quote');expect(fetch.mock.calls[0][1].credentials).toBe('include');expect(fetch).toHaveBeenCalledTimes(1);
    fetch.mockImplementation(async()=>new Response(JSON.stringify(examplePaper()),{status:200}));await practiceApi.create('c1','quote1','same-key');await practiceApi.create('c1','quote1','same-key');
    expect(fetch.mock.calls[1][1].body).toBe(fetch.mock.calls[2][1].body);expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual({course_id:'c1',quote_id:'quote1',idempotency_key:'same-key'});
  });
  it('requests answers only through explicit submit and rejects malformed responses',async()=>{
    const fetch=vi.fn().mockImplementation(async()=>new Response(JSON.stringify(examplePaper(true)),{status:200}));vi.stubGlobal('fetch',fetch);
    await practiceApi.submit('p/1',[{question_id:'q1',answer:'A'}],'submission-key');expect(fetch.mock.calls[0][0]).toBe('/api/practice/papers/p%2F1/submit');expect(JSON.parse(fetch.mock.calls[0][1].body).idempotency_key).toBe('submission-key');
    fetch.mockImplementation(async()=>new Response(JSON.stringify({papers:[{id:'broken'}]}),{status:200}));await expect(practiceApi.list('c1')).rejects.toThrow('格式不匹配');
  });
  it('explains lack of usable range and expired quotes without exposing an internal error code',async()=>{
    const fetch=vi.fn().mockImplementation(async()=>new Response(JSON.stringify({detail:'PRACTICE_NO_ELIGIBLE_TOPICS'}),{status:409}));vi.stubGlobal('fetch',fetch);
    await expect(practiceApi.list('c1')).rejects.toThrow('请先确认章节范围或部分知识点');
    fetch.mockImplementation(async()=>new Response(JSON.stringify({detail:'PRACTICE_QUOTE_EXPIRED'}),{status:409}));
    await expect(practiceApi.create('c1','expired','stable-key')).rejects.toThrow('报价已过期');
    fetch.mockImplementation(async()=>new Response(JSON.stringify({detail:'PRACTICE_SCOPE_UNSUPPORTED'}),{status:409}));
    await expect(practiceApi.read('outside-material')).rejects.toThrow('模型生成内容偏离课程资料，请重新出题或调整模型档次。');
    fetch.mockImplementation(async()=>new Response(JSON.stringify({detail:'PRACTICE_SCOPE_UNVERIFIED'}),{status:409}));
    await expect(practiceApi.read('unverified-material')).rejects.toThrow('模型未能核实题目与课程资料的对应，请重新出题或调整模型档次。');
  });
  it('uploads style references through their own authenticated multipart endpoint and archives explicitly',async()=>{
    const reference=practiceReferenceSchema.parse({id:'r1',course_id:'c1',filename:'真题.pdf',kind:'PAST_EXAM',status:'QUEUED',is_active:true,progress:{stage:'QUEUED',message:'排队解析',updated_at:'2026-10-17T04:00:00Z',events:[]},error_code:null,page_count:0,created_at:'2026-10-17T04:00:00Z',summary:null});
    const fetch=vi.fn().mockImplementation(async()=>new Response(JSON.stringify(reference),{status:202}));vi.stubGlobal('fetch',fetch);
    const file=new File(['example'],'真题.pdf',{type:'application/pdf'});await practiceApi.uploadReference('c1',file,'PAST_EXAM');
    expect(fetch.mock.calls[0][0]).toBe('/api/practice/references');expect(fetch.mock.calls[0][1].credentials).toBe('include');const form=fetch.mock.calls[0][1].body as FormData;
    expect(form.get('course_id')).toBe('c1');expect(form.get('kind')).toBe('PAST_EXAM');expect((form.get('file') as File).name).toBe('真题.pdf');expect(form.get('source_type')).toBeNull();
    await practiceApi.archiveReference('r1','same-archive-key');expect(fetch.mock.calls[1][0]).toBe('/api/practice/references/r1/archive');expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual({idempotency_key:'same-archive-key'});
  });
});
