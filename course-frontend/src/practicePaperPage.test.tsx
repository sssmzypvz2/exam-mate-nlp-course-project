// @vitest-environment jsdom
import { act,cleanup,fireEvent,render,screen,waitFor } from '@testing-library/react';
import { afterEach,beforeEach,describe,expect,it,vi } from 'vitest';
import { PracticePaperPage } from './components/PracticePaperPage';
import { practiceApi } from './practiceApi';
import { practicePaperSchema } from './practiceTypes';
import { draftKey,weakModelNotice } from './practice';
import * as model from './model';
import { ApiError } from './api';

function paper(id='paper-1',courseId='returned-course',revealed=false){return practicePaperSchema.parse({id,course_id:courseId,title:`${id} 试卷`,status:'SUCCEEDED',tier_id:'basic',model:'current-model',mode:'PRACTICE',difficulty:'STANDARD',question_count:1,price_cents:20,payable_cents:0,billing_mode:'TRIAL',created_at:'2026-10-17T04:00:00Z',answers_revealed:revealed,questions:[{id:`${id}-q1`,type:'SINGLE_CHOICE',stem:`${id} 的题干`,options:[{key:'A',text:'甲'},{key:'B',text:'乙'}],topic_ids:['t1'],sources:[],scope_basis:'CONFIRMED',...(revealed?{answer:'A',explanation:'提交后参考解析'}:{})}],submission:revealed?{answers:[{question_id:`${id}-q1`,answer:'A',is_correct:true,grading:'EXACT_CHOICE'}]}:null});}
function running(id='paper-1'){return {...paper(id),status:'RUNNING' as const,questions:[],progress:{stage:'GENERATION',message:'实际模型处理中',updated_at:'2026-10-17T04:01:00Z',events:[{stage:'GENERATION',message:'实际请求已发送',updated_at:'2026-10-17T04:01:00Z'}]}};}
function repairing(round=1){return practicePaperSchema.parse({...running(),question_count:2,quality:{round,max_repair_rounds:2,accepted_count:1,total:2,issues:[{question_index:2,categories:['ANSWER','SOLUTION']}]},progress:{stage:`REPAIR_${round}`,message:'正在自动调整未通过核对的题目',updated_at:'2026-10-17T04:02:00Z',events:[{stage:`REPAIR_${round}`,message:'已保留可用题目，正在完善其余题目',updated_at:'2026-10-17T04:02:00Z'}]}});}
function warningPaper(revealed=false){return practicePaperSchema.parse({...paper('paper-1','returned-course',revealed),quality:{round:2,max_repair_rounds:2,accepted_count:0,total:1,issues:[{question_index:1,categories:['ANSWER','SOLUTION']}],delivery_status:'COMPLETED_WITH_WARNINGS',selection:{candidate_count:2,reviewed_count:2,rejected_count:2,selected_count:0,weak_model_recommended:true}},...(revealed?{submission:{answers:[{question_id:'paper-1-q1',answer:'B',is_correct:null,grading:'SELF_REVIEW'}]}}:{})});}
const library=vi.fn();const create=vi.fn();
beforeEach(()=>{
  localStorage.clear();library.mockReset();create.mockReset();vi.spyOn(practiceApi,'read').mockResolvedValue(paper());
  vi.spyOn(practiceApi,'submit').mockResolvedValue(paper('paper-1','returned-course',true));
  vi.spyOn(practiceApi,'cancel').mockResolvedValue({...paper(),status:'CANCELLED'});
  vi.spyOn(practiceApi,'create');vi.spyOn(practiceApi,'quote');vi.spyOn(practiceApi,'list');
});
afterEach(()=>{cleanup();vi.useRealTimers();vi.restoreAllMocks();});
describe('independent paper page',()=>{
  it('immediately shows a server weak-model recommendation during filtering and lets the user cancel without another request',async()=>{
    vi.useFakeTimers();const filtering=practicePaperSchema.parse({...running(),quality:{round:0,max_repair_rounds:2,accepted_count:0,total:1,issues:[{question_index:1,categories:['ANSWER']}],delivery_status:null,selection:{candidate_count:2,reviewed_count:2,rejected_count:2,selected_count:0,weak_model_recommended:true}}});
    vi.mocked(practiceApi.read).mockResolvedValue(filtering);
    render(<PracticePaperPage paperId="paper-1" userId="u1" onLibrary={library} onCreate={create}/>);await act(async()=>{});
    expect(screen.getByLabelText('模型档次建议').textContent).toBe(weakModelNotice);expect(screen.queryByLabelText('当前练习试卷')).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'取消本次生成'}));await act(async()=>{});expect(screen.getByRole('heading',{name:'本次生成已取消'})).toBeTruthy();
    expect(screen.queryByLabelText('模型档次建议')).toBeNull();await act(async()=>{await vi.advanceTimersByTimeAsync(8000);});expect(practiceApi.read).toHaveBeenCalledTimes(1);expect(practiceApi.cancel).toHaveBeenCalledOnce();expect(practiceApi.create).not.toHaveBeenCalled();
  });
  it('does not display a model ability recommendation on a service failure even with earlier weak-model statistics',async()=>{
    vi.mocked(practiceApi.read).mockResolvedValue({...warningPaper(),status:'FAILED',questions:[],error_code:'PRACTICE_PROVIDER_TIMEOUT'});
    render(<PracticePaperPage paperId="paper-1" userId="u1" onLibrary={library} onCreate={create}/>);await screen.findByText(/模型服务响应超时/);
    expect(screen.queryByText(weakModelNotice)).toBeNull();expect(screen.queryByLabelText('模型档次建议')).toBeNull();
  });
  it('shows real candidate filtering progress then recommends a stronger model even when the final selected paper has no unresolved issues',async()=>{
    vi.useFakeTimers();const ready=practicePaperSchema.parse({...paper(),quality:{round:0,max_repair_rounds:2,accepted_count:1,total:1,issues:[],delivery_status:'COMPLETED',selection:{candidate_count:2,reviewed_count:2,rejected_count:1,selected_count:1,weak_model_recommended:true}}});
    const pending=practicePaperSchema.parse({...running(),quality:{...ready.quality,accepted_count:0,issues:[{question_index:1,categories:['UNVERIFIED']}],delivery_status:null,selection:{candidate_count:2,reviewed_count:0,rejected_count:0,selected_count:0,weak_model_recommended:false}}});
    vi.mocked(practiceApi.read).mockResolvedValueOnce(pending).mockResolvedValueOnce(ready);
    render(<PracticePaperPage paperId="paper-1" userId="u1" onLibrary={library} onCreate={create}/>);await act(async()=>{});
    expect(screen.getByLabelText('候选筛选统计').textContent).toBe('候选 2 题 · 已核对 0 题 · 初筛入选 0 题');expect(screen.queryByText('paper-1 的题干')).toBeNull();
    await act(async()=>{await vi.advanceTimersByTimeAsync(2000);});expect(screen.getByText('paper-1 的题干')).toBeTruthy();expect(screen.getByText(weakModelNotice)).toBeTruthy();
    expect(screen.getAllByText(weakModelNotice)).toHaveLength(1);expect(screen.queryByLabelText('第 1 题疑点')).toBeNull();expect(screen.queryByText('提交后参考解析')).toBeNull();
    await act(async()=>{await vi.advanceTimersByTimeAsync(8000);});expect(practiceApi.read).toHaveBeenCalledTimes(2);expect(practiceApi.create).not.toHaveBeenCalled();
  });
  it('keeps warning delivery usable with one global notice and no question diagnostics across draft, submission and export',async()=>{
    const download=vi.spyOn(model,'download').mockImplementation(()=>{});const print=vi.spyOn(window,'print').mockImplementation(()=>{});
    vi.mocked(practiceApi.read).mockResolvedValue(warningPaper());vi.mocked(practiceApi.submit).mockResolvedValue(warningPaper(true));
    localStorage.setItem(draftKey('u1','returned-course','paper-1'),JSON.stringify({'paper-1-q1':'B'}));
    render(<PracticePaperPage paperId="paper-1" userId="u1" onLibrary={library} onCreate={create}/>);await screen.findByText('paper-1 的题干');
    await waitFor(()=>expect(screen.getByRole('button',{name:/B\..*乙/}).getAttribute('aria-pressed')).toBe('true'));
    const alert=screen.getByLabelText('试卷质量提示');expect(alert.textContent).toBe(weakModelNotice);expect(alert.closest('.no-print')).toBeNull();
    expect(screen.queryByLabelText('第 1 题疑点')).toBeNull();expect(screen.queryByText(/仍需核对/)).toBeNull();expect(screen.queryByText('提交后参考解析')).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'导出 Markdown'}));const before=download.mock.calls[0][1];expect(before.split(weakModelNotice)).toHaveLength(2);expect(before).not.toContain('仍需核对');expect(before).not.toContain('提交后参考解析');
    fireEvent.click(screen.getByRole('button',{name:'提交并查看答案'}));await screen.findByText('提交后参考解析');
    expect(practiceApi.submit).toHaveBeenCalledWith('paper-1',[{question_id:'paper-1-q1',answer:'B'}],expect.any(String),expect.any(AbortSignal));expect(screen.getByText('参考答案')).toBeTruthy();
    expect(screen.queryByText('与参考答案不同')).toBeNull();expect(screen.queryByText('与参考答案一致')).toBeNull();expect(screen.queryByLabelText('第 1 题疑点')).toBeNull();expect(screen.getAllByText(weakModelNotice)).toHaveLength(1);
    fireEvent.click(screen.getByRole('button',{name:'导出 JSON'}));const exported=JSON.parse(download.mock.calls[1][1]);expect(exported.quality).toBeUndefined();expect(exported.questions[0].quality_warning).toBeUndefined();expect(exported.questions[0].verification).toBeUndefined();expect(exported.questions[0].explanation).toBe('提交后参考解析');expect(exported.quality_notices).toEqual([weakModelNotice]);
    fireEvent.click(screen.getByRole('button',{name:'打印含答案试卷'}));expect(print).toHaveBeenCalledOnce();expect(screen.getByLabelText('试卷质量提示').closest('.no-print')).toBeNull();
  });
  it('keeps automatically repaired rounds pending until the whole paper is ready, without making another user request',async()=>{
    vi.useFakeTimers();const ready=paper();ready.question_count=2;ready.questions.push({...ready.questions[0],id:'paper-1-q2',stem:'第二道可用题干'});
    vi.mocked(practiceApi.read).mockResolvedValueOnce(running()).mockResolvedValueOnce(repairing()).mockResolvedValueOnce(repairing(2)).mockResolvedValueOnce(ready);
    render(<PracticePaperPage paperId="paper-1" userId="u1" onLibrary={library} onCreate={create}/>);await act(async()=>{});
    await act(async()=>{await vi.advanceTimersByTimeAsync(2000);});
    expect(screen.getByRole('heading',{name:'正在完善试卷'})).toBeTruthy();expect(screen.getByText('正在调整第 1 轮')).toBeTruthy();
    expect(screen.getByRole('progressbar',{name:'已就绪题目'}).getAttribute('aria-valuenow')).toBe('1');expect(screen.getByText('已就绪 1 / 2 题')).toBeTruthy();
    expect(screen.queryByLabelText('当前练习试卷')).toBeNull();expect(screen.queryByLabelText('未完成题目说明')).toBeNull();expect(screen.queryByRole('button',{name:'重新出题'})).toBeNull();
    await act(async()=>{await vi.advanceTimersByTimeAsync(2000);});expect(screen.getByText('正在调整第 2 轮')).toBeTruthy();
    await act(async()=>{await vi.advanceTimersByTimeAsync(2000);});expect(screen.getByText('第二道可用题干')).toBeTruthy();expect(screen.queryByLabelText('试卷完善进度')).toBeNull();
    expect(screen.queryByText('提交后参考解析')).toBeNull();expect(practiceApi.create).not.toHaveBeenCalled();expect(practiceApi.quote).not.toHaveBeenCalled();
    await act(async()=>{await vi.advanceTimersByTimeAsync(8000);});expect(practiceApi.read).toHaveBeenCalledTimes(4);
  });
  it('keeps a failed historical generation readable without exposing per-question diagnostics',async()=>{
    vi.mocked(practiceApi.read).mockResolvedValue({...repairing(2),status:'FAILED',error_code:'PRACTICE_REPAIR_BUDGET_EXHAUSTED'});
    render(<PracticePaperPage paperId="paper-1" userId="u1" onLibrary={library} onCreate={create}/>);
    await screen.findByText('系统已自动调整 2 轮，仍有题目未能确认可用，本次未形成完整试卷。');
    expect(screen.queryByLabelText('未完成题目说明')).toBeNull();expect(screen.queryByText(/第 2 题：/)).toBeNull();
    expect(screen.queryByLabelText('当前练习试卷')).toBeNull();expect(screen.queryByText('提交后参考解析')).toBeNull();expect(practiceApi.create).not.toHaveBeenCalled();
  });
  it.each([
    ['PRACTICE_PROVIDER_TIMEOUT','模型服务响应超时'],['PRACTICE_PROVIDER_RATE_LIMITED','额度不足或请求过于频繁'],
    ['PRACTICE_PROVIDER_AUTH_FAILED','访问凭据未通过验证'],['PRACTICE_REVIEW_UNCONFIGURED','配置不可用'],
    ['PRACTICE_REVIEW_SCHEMA_INVALID','未返回可读取的检查结果'],['PRACTICE_POLICY_CHANGED_REQUOTE','出题设置已更新'],
    ['PRACTICE_SCOPE_UNSUPPORTED','模型生成内容偏离课程资料，请重新出题或调整模型档次'],
    ['PRACTICE_SCOPE_UNVERIFIED','模型未能核实题目与课程资料的对应，请重新出题或调整模型档次'],
    ['PRACTICE_CONTEXT_INVALID','任务记录已保留'],
  ])('distinguishes %s from a question quality rejection',async(code,expected)=>{
    vi.mocked(practiceApi.read).mockResolvedValue({...repairing(),status:'FAILED',error_code:code});
    render(<PracticePaperPage paperId="paper-1" userId="u1" onLibrary={library} onCreate={create}/>);
    await screen.findByText(new RegExp(expected));expect(screen.queryByLabelText('未完成题目说明')).toBeNull();
    expect(screen.queryByText(/部分题目未通过核对/)).toBeNull();expect(screen.queryByText(/仍有题目未能确认可用/)).toBeNull();
  });
  it('cancels during a repair round and discards a late repair poll result',async()=>{
    vi.useFakeTimers();let release!:(value:ReturnType<typeof repairing>)=>void;
    vi.mocked(practiceApi.read).mockResolvedValueOnce(repairing()).mockImplementationOnce(()=>new Promise(resolve=>{release=resolve;}));
    render(<PracticePaperPage paperId="paper-1" userId="u1" onLibrary={library} onCreate={create}/>);await act(async()=>{});
    await act(async()=>{await vi.advanceTimersByTimeAsync(2000);});const pollSignal=vi.mocked(practiceApi.read).mock.calls[1][1]!;
    fireEvent.click(screen.getByRole('button',{name:'取消本次生成'}));await act(async()=>{});expect(pollSignal.aborted).toBe(true);
    await act(async()=>{release(repairing(2));});expect(screen.getByRole('heading',{name:'本次生成已取消'})).toBeTruthy();expect(screen.queryByText('正在调整第 2 轮')).toBeNull();
    await act(async()=>{await vi.advanceTimersByTimeAsync(8000);});expect(practiceApi.read).toHaveBeenCalledTimes(2);
  });
  it('ignores repair progress from an old paper after opening another paper',async()=>{
    let release!:(value:ReturnType<typeof repairing>)=>void;
    vi.mocked(practiceApi.read).mockImplementationOnce(()=>new Promise(resolve=>{release=resolve;})).mockResolvedValueOnce(paper('paper-2'));
    const view=render(<PracticePaperPage paperId="paper-1" userId="u1" onLibrary={library} onCreate={create}/>);
    const oldSignal=vi.mocked(practiceApi.read).mock.calls[0][1]!;
    view.rerender(<PracticePaperPage paperId="paper-2" userId="u1" onLibrary={library} onCreate={create}/>);await screen.findByText('paper-2 的题干');
    await act(async()=>{release(repairing());});expect(oldSignal.aborted).toBe(true);expect(screen.queryByLabelText('试卷完善进度')).toBeNull();expect(screen.getByText('paper-2 的题干')).toBeTruthy();
  });
  it('reads only the URL paper and uses its returned course id to save and submit the private draft',async()=>{
    render(<PracticePaperPage paperId="paper-1" userId="u1" onLibrary={library} onCreate={create}/>);
    await screen.findByText('paper-1 的题干');expect(practiceApi.read).toHaveBeenCalledWith('paper-1',expect.any(AbortSignal));
    expect(practiceApi.quote).not.toHaveBeenCalled();expect(practiceApi.list).not.toHaveBeenCalled();expect(screen.queryByText('提交后参考解析')).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:/A\..*甲/}));
    expect(JSON.parse(localStorage.getItem(draftKey('u1','returned-course','paper-1'))||'{}')).toEqual({'paper-1-q1':'A'});
    fireEvent.click(screen.getByRole('button',{name:'提交并查看答案'}));await screen.findByText('提交后参考解析');
    expect(practiceApi.submit).toHaveBeenCalledWith('paper-1',[{question_id:'paper-1-q1',answer:'A'}],expect.any(String),expect.any(AbortSignal));
    expect(practiceApi.read).toHaveBeenCalledTimes(1);
  });
  it('restores an existing local draft and isolates another user opening the same paper',async()=>{
    localStorage.setItem(draftKey('u1','returned-course','paper-1'),JSON.stringify({'paper-1-q1':'B'}));
    const view=render(<PracticePaperPage paperId="paper-1" userId="u1" onLibrary={library} onCreate={create}/>);await screen.findByText('paper-1 的题干');
    await waitFor(()=>expect(screen.getByRole('button',{name:/B\..*乙/}).getAttribute('aria-pressed')).toBe('true'));
    view.rerender(<PracticePaperPage paperId="paper-1" userId="u2" onLibrary={library} onCreate={create}/>);await screen.findByText('paper-1 的题干');
    expect(screen.getByRole('button',{name:/B\..*乙/}).getAttribute('aria-pressed')).toBe('false');
  });
  it('restores the persisted submitted answer when reopening on a browser without a draft',async()=>{
    vi.mocked(practiceApi.read).mockResolvedValue(paper('paper-1','returned-course',true));
    render(<PracticePaperPage paperId="paper-1" userId="u1" onLibrary={library} onCreate={create}/>);await screen.findByText('提交后参考解析');
    await waitFor(()=>expect(screen.getByRole('button',{name:/A\..*甲/}).getAttribute('aria-pressed')).toBe('true'));
  });
  it('shows only progress while pending, then the completed paper, and stops polling at success',async()=>{
    vi.useFakeTimers();vi.mocked(practiceApi.read).mockResolvedValueOnce(running()).mockResolvedValueOnce(paper());
    render(<PracticePaperPage paperId="paper-1" userId="u1" onLibrary={library} onCreate={create}/>);await act(async()=>{});
    expect(screen.getByLabelText('试卷生成进度')).toBeTruthy();expect(screen.getByRole('log',{name:'出题过程'})).toBeTruthy();expect(screen.queryByLabelText('当前练习试卷')).toBeNull();
    expect(screen.queryByLabelText('出题设置')).toBeNull();
    await act(async()=>{await vi.advanceTimersByTimeAsync(2000);});expect(screen.getByText('paper-1 的题干')).toBeTruthy();
    await act(async()=>{await vi.advanceTimersByTimeAsync(6000);});expect(practiceApi.read).toHaveBeenCalledTimes(2);
  });
  it('offers navigation after a failed generation without automatically creating a new paid request',async()=>{
    vi.useFakeTimers();vi.mocked(practiceApi.read).mockResolvedValue({...paper(),status:'FAILED',questions:[],error_code:'PRACTICE_SCOPE_CHANGED'});
    render(<PracticePaperPage paperId="paper-1" userId="u1" onLibrary={library} onCreate={create}/>);await act(async()=>{});
    expect(screen.getByText('生成期间课程资料或范围发生变化，请按当前范围重新设置出题。')).toBeTruthy();fireEvent.click(screen.getByRole('button',{name:'重新出题'}));
    expect(create).toHaveBeenCalledWith('returned-course');expect(practiceApi.create).not.toHaveBeenCalled();
    await act(async()=>{await vi.advanceTimersByTimeAsync(10000);});expect(practiceApi.read).toHaveBeenCalledTimes(1);
  });
  it('cancels a pending generation and keeps its final result without more polls',async()=>{
    vi.useFakeTimers();vi.mocked(practiceApi.read).mockResolvedValue(running());
    render(<PracticePaperPage paperId="paper-1" userId="u1" onLibrary={library} onCreate={create}/>);await act(async()=>{});
    fireEvent.click(screen.getByRole('button',{name:'取消本次生成'}));await act(async()=>{});
    expect(screen.getByRole('heading',{name:'本次生成已取消'})).toBeTruthy();await act(async()=>{await vi.advanceTimersByTimeAsync(10000);});
    expect(practiceApi.read).toHaveBeenCalledTimes(1);expect(practiceApi.cancel).toHaveBeenCalledWith('paper-1',expect.any(String),expect.any(AbortSignal));
  });
  it('shows a useful missing-paper page with a library return and does not keep polling a 404',async()=>{
    vi.useFakeTimers();vi.mocked(practiceApi.read).mockRejectedValue(new ApiError('missing',404));
    render(<PracticePaperPage paperId="paper-1" userId="u1" onLibrary={library} onCreate={create}/>);await act(async()=>{});
    expect(screen.getByRole('heading',{name:'没有找到这份试卷'})).toBeTruthy();fireEvent.click(screen.getByRole('button',{name:'返回我的试卷'}));expect(library).toHaveBeenCalledOnce();
    await act(async()=>{await vi.advanceTimersByTimeAsync(10000);});expect(practiceApi.read).toHaveBeenCalledTimes(1);
  });
  it('discards a late previous paper response after following a different paper URL',async()=>{
    let release!:(value:ReturnType<typeof paper>)=>void;vi.mocked(practiceApi.read).mockImplementationOnce(()=>new Promise(resolve=>{release=resolve;})).mockResolvedValueOnce(paper('paper-2','course-2'));
    const view=render(<PracticePaperPage paperId="paper-1" userId="u1" onLibrary={library} onCreate={create}/>);
    view.rerender(<PracticePaperPage paperId="paper-2" userId="u1" onLibrary={library} onCreate={create}/>);await screen.findByText('paper-2 的题干');
    await act(async()=>{release(paper());});expect(screen.queryByText('paper-1 的题干')).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:/B\..*乙/}));expect(JSON.parse(localStorage.getItem(draftKey('u1','course-2','paper-2'))||'{}')).toEqual({'paper-2-q1':'B'});
  });
  it('discards a late previous user response and stops pending polls after leaving the page',async()=>{
    vi.useFakeTimers();let release!:(value:ReturnType<typeof paper>)=>void;
    vi.mocked(practiceApi.read).mockImplementationOnce(()=>new Promise(resolve=>{release=resolve;})).mockResolvedValueOnce(running());
    const view=render(<PracticePaperPage paperId="paper-1" userId="u1" onLibrary={library} onCreate={create}/>);
    view.rerender(<PracticePaperPage paperId="paper-1" userId="u2" onLibrary={library} onCreate={create}/>);await act(async()=>{});
    await act(async()=>{release(paper('paper-1','private-old-course',true));});expect(screen.queryByText('提交后参考解析')).toBeNull();
    view.unmount();await act(async()=>{await vi.advanceTimersByTimeAsync(10000);});expect(practiceApi.read).toHaveBeenCalledTimes(2);
  });
  it('preserves a failed submission and reuses the key for the same retry',async()=>{
    vi.mocked(practiceApi.submit).mockRejectedValueOnce(new Error('保存暂时失败'));
    render(<PracticePaperPage paperId="paper-1" userId="u1" onLibrary={library} onCreate={create}/>);await screen.findByText('paper-1 的题干');
    fireEvent.click(screen.getByRole('button',{name:/B\..*乙/}));fireEvent.click(screen.getByRole('button',{name:'提交并查看答案'}));await screen.findByText('保存暂时失败');
    expect(screen.getByRole('button',{name:/B\..*乙/}).getAttribute('aria-pressed')).toBe('true');
    fireEvent.click(screen.getByRole('button',{name:'提交并查看答案'}));await screen.findByText('提交后参考解析');
    expect(vi.mocked(practiceApi.submit).mock.calls[0][2]).toBe(vi.mocked(practiceApi.submit).mock.calls[1][2]);
  });
});
