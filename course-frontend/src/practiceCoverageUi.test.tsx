// @vitest-environment jsdom
import { cleanup,fireEvent,render,screen,waitFor,within } from '@testing-library/react';
import { afterEach,beforeEach,describe,expect,it,vi } from 'vitest';
import { PracticePanel } from './components/PracticePanel';
import { PracticePaperView,PracticeProcess } from './components/PracticePaperView';
import { practiceApi } from './practiceApi';
import { practiceCoverageSchema,practicePaperSchema,practiceQuoteSchema } from './practiceTypes';

const coverage={chapter_count:7,covered_chapter_count:5,topic_count:81,selected_topic_count:15,uncovered_chapters:['网络安全','网络管理']};
const legacyQuote={quote_id:'quote1',expires_at:'2099-01-01T00:00:00Z',price_cents:100,payable_cents:0,billing_mode:'TRIAL' as const,topic_count:81,warnings:[]};
const legacyPaper={id:'p1',course_id:'c1',title:'网络模拟卷',status:'SUCCEEDED',tier_id:'basic',model:'configured-model',mode:'MOCK',difficulty:'STANDARD',question_count:1,price_cents:20,payable_cents:0,billing_mode:'TRIAL',created_at:'2026-10-23T10:00:00Z',answers_revealed:false,questions:[{id:'q1',type:'SHORT_ANSWER',stem:'说明 TCP 流量控制的目的。',options:[],topic_ids:['t1'],sources:[],scope_basis:'CONFIRMED'}]};
const handlers={onChange:vi.fn(),onSubmit:vi.fn(),onCancel:vi.fn()};
beforeEach(()=>{
  vi.spyOn(practiceApi,'tiers').mockResolvedValue({billing_mode:'TRIAL',currency:'CNY',tiers:[{id:'basic',name:'基础',description:'日常复习',model:'configured-model',available:true,thinking:false,review_enabled:true,price_per_question_cents:20,max_questions:20}]});
  vi.spyOn(practiceApi,'quote').mockResolvedValue({...legacyQuote,coverage});
  vi.spyOn(practiceApi,'references').mockResolvedValue({references:[]});
});
afterEach(()=>{cleanup();vi.restoreAllMocks();});

describe('paper coverage plan protocol',()=>{
  it('accepts new plans and keeps historical quotes and papers with absent or null plans compatible',()=>{
    expect(practiceQuoteSchema.parse({...legacyQuote,coverage}).coverage).toEqual(coverage);
    expect(practicePaperSchema.parse({...legacyPaper,coverage}).coverage).toEqual(coverage);
    for(const value of [undefined,null]){
      expect(practiceQuoteSchema.parse({...legacyQuote,coverage:value}).coverage).toBe(value);
      expect(practicePaperSchema.parse({...legacyPaper,coverage:value}).coverage).toBe(value);
    }
  });
  it('rejects malformed totals rather than displaying a misleading plan',()=>{
    for(const changes of [{chapter_count:-1},{covered_chapter_count:8},{selected_topic_count:82},{topic_count:1.5},{uncovered_chapters:[123]}])expect(practiceCoverageSchema.safeParse({...coverage,...changes}).success).toBe(false);
  });
});

describe('paper coverage plan presentation',()=>{
  it('shows the server plan before generation and folds unallocated chapters by default',async()=>{
    const create=vi.spyOn(practiceApi,'create');
    render(<PracticePanel courseId="c1" userId="u1" onCreated={vi.fn()} onLibrary={vi.fn()}/>);
    const plan=await screen.findByLabelText('命题覆盖计划');
    expect(within(plan).getByText('计划覆盖 5 / 7 个章节')).toBeTruthy();
    expect(within(plan).getByText('本次选取 15 个知识点（可用 81）')).toBeTruthy();
    const details=plan.querySelector('details')!;expect(details.open).toBe(false);
    fireEvent.click(within(plan).getByText('本次未安排：2 个章节'));expect(details.open).toBe(true);
    expect(within(plan).getByText('网络安全')).toBeTruthy();expect(within(plan).getByText('网络管理')).toBeTruthy();
    expect(create).not.toHaveBeenCalled();expect(within(plan).queryByRole('progressbar')).toBeNull();
  });
  it('replaces a stale plan when changing question count and hides plans absent from old responses',async()=>{
    vi.mocked(practiceApi.quote).mockResolvedValueOnce({...legacyQuote,coverage}).mockResolvedValueOnce({...legacyQuote,quote_id:'quote2',coverage:{...coverage,covered_chapter_count:1,selected_topic_count:3,uncovered_chapters:['数据链路层','网络层','运输层','应用层','网络安全','网络管理']}}).mockResolvedValueOnce(legacyQuote);
    render(<PracticePanel courseId="c1" userId="u1" onCreated={vi.fn()} onLibrary={vi.fn()}/>);
    await screen.findByText('计划覆盖 5 / 7 个章节');fireEvent.click(screen.getByRole('button',{name:'1 题试出'}));
    expect(screen.queryByLabelText('命题覆盖计划')).toBeNull();
    await screen.findByText('计划覆盖 1 / 7 个章节');expect(screen.queryByText('计划覆盖 5 / 7 个章节')).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'10 题'}));
    await waitFor(()=>expect(practiceApi.quote).toHaveBeenCalledTimes(3));await screen.findByText('可用 81 项内容 · 拟售合计 ¥1.00');
    expect(screen.queryByLabelText('命题覆盖计划')).toBeNull();
  });
  it('shows the saved plan while generating and after completion without claiming every topic is covered',()=>{
    const paper=practicePaperSchema.parse({...legacyPaper,coverage});
    const pending=render(<PracticeProcess paper={{...paper,status:'RUNNING',questions:[]}}/>);
    expect(screen.getByLabelText('本次命题计划').textContent).toContain('按提交出题时的范围保存，仅表示命题安排。');
    expect(screen.getByText('计划覆盖 5 / 7 个章节')).toBeTruthy();
    pending.unmount();
    render(<PracticePaperView paper={paper} draft={{}} busy={false} {...handlers}/>);
    expect(screen.getAllByLabelText('本次命题计划')).toHaveLength(1);
    expect(screen.getByText('本次选取 15 个知识点（可用 81）')).toBeTruthy();
    expect(screen.queryByText(/掌握率|全部知识点已覆盖|正确率/)).toBeNull();
    expect(screen.queryByText('参考答案')).toBeNull();
  });
  it('does not invent a plan for a historical paper or show an empty omitted-chapters control',()=>{
    const paper=practicePaperSchema.parse(legacyPaper);
    const view=render(<PracticePaperView paper={paper} draft={{}} busy={false} {...handlers}/>);
    expect(screen.queryByLabelText('本次命题计划')).toBeNull();
    view.rerender(<PracticePaperView paper={{...paper,coverage:{...coverage,covered_chapter_count:7,uncovered_chapters:[]}}} draft={{}} busy={false} {...handlers}/>);
    expect(screen.getByText('计划覆盖 7 / 7 个章节')).toBeTruthy();expect(screen.queryByText(/^本次未安排/)).toBeNull();
  });
});
