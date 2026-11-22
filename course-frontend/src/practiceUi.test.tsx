// @vitest-environment jsdom
import { cleanup,fireEvent,render,screen,waitFor,within } from '@testing-library/react';
import { afterEach,beforeEach,describe,expect,it,vi } from 'vitest';
import { PracticePanel } from './components/PracticePanel';
import { practiceApi } from './practiceApi';
import { practicePaperSchema,practiceReferenceSchema } from './practiceTypes';

function paper(courseId='c1',revealed=false){return practicePaperSchema.parse({id:`p-${courseId}`,course_id:courseId,title:`${courseId} 练习`,status:'SUCCEEDED',tier_id:'basic',model:'current-model',mode:'PRACTICE',difficulty:'STANDARD',question_count:1,price_cents:20,payable_cents:0,billing_mode:'TRIAL',created_at:'2026-10-17T04:00:00Z',answers_revealed:revealed,questions:[{id:`q-${courseId}`,type:'SINGLE_CHOICE',stem:'测试题干',options:[{key:'A',text:'甲'},{key:'B',text:'乙'}],topic_ids:['t1'],sources:[],scope_basis:'CONFIRMED',...(revealed?{answer:'A',explanation:'解锁后的解析'}:{})}],submission:revealed?{answers:[{question_id:`q-${courseId}`,answer:'A',is_correct:true,grading:'EXACT_CHOICE'}]}:null});}
const catalog={billing_mode:'TRIAL' as const,currency:'CNY' as const,tiers:[
  {id:'basic' as const,name:'基础档',description:'日常练习',model:'current-model',available:true,thinking:false,review_enabled:false,price_per_question_cents:20,max_questions:20},
  {id:'advanced' as const,name:'进阶档',description:'综合推理',model:'advanced-model',available:false,reason:'尚未启用进阶模型',thinking:true,review_enabled:false,price_per_question_cents:60,max_questions:20},
  {id:'expert' as const,name:'严谨档',description:'复杂数学与独立复核',model:'expert-model',available:false,reason:'尚未启用复核模型',thinking:true,review_enabled:true,price_per_question_cents:150,max_questions:20},
]};
function quote(){return {quote_id:'quote1',expires_at:'2099-01-01T00:00:00Z',price_cents:100,payable_cents:0,billing_mode:'TRIAL' as const,topic_count:12,warnings:[]};}
function reference(id='r1',status:'QUEUED'|'RUNNING'|'SUCCEEDED'|'FAILED'='SUCCEEDED') {return practiceReferenceSchema.parse({id,course_id:'c1',filename:`${id}.pdf`,kind:'PAST_EXAM',status,is_active:true,progress:{stage:status,message:status==='SUCCEEDED'?'解析完成':'已进入参考题解析队列',updated_at:'2026-10-17T04:00:00Z',events:[]},error_code:null,page_count:status==='SUCCEEDED'?3:0,created_at:'2026-10-17T04:00:00Z',summary:status==='SUCCEEDED'?'已提取 3 页；只参考形式与难度。':null});}
const created=vi.fn();const library=vi.fn();
function openReferences(){fireEvent.click(screen.getByLabelText('出题参考').querySelector('summary')!);}
beforeEach(()=>{
  localStorage.clear();created.mockReset();library.mockReset();vi.spyOn(practiceApi,'tiers').mockResolvedValue(catalog);vi.spyOn(practiceApi,'list').mockResolvedValue({papers:[]});
  vi.spyOn(practiceApi,'quote').mockResolvedValue(quote());vi.spyOn(practiceApi,'create').mockResolvedValue(paper());vi.spyOn(practiceApi,'read').mockResolvedValue(paper());vi.spyOn(practiceApi,'submit').mockResolvedValue(paper('c1',true));vi.spyOn(practiceApi,'cancel').mockResolvedValue({...paper(),status:'CANCELLED'});
  vi.spyOn(practiceApi,'references').mockResolvedValue({references:[]});vi.spyOn(practiceApi,'uploadReference').mockResolvedValue(reference('uploaded','QUEUED'));vi.spyOn(practiceApi,'archiveReference').mockResolvedValue({...reference(),is_active:false});
});
describe('practice references and background',()=>{
  it('explains automatic quality adjustments and the existing API cost before creating a paper',()=>{
    render(<PracticePanel courseId="c1" userId="u1" onCreated={created} onLibrary={library}/>);
    expect(screen.getByText('系统会先多出候选题，筛选并调整后组成试卷。此过程不重复收取平台费用，仍会消耗服务端 API 额度。')).toBeTruthy();
    expect(screen.getByText('题目内容以当前课程资料为准，课程名称仅作标识；计算与证明也限定在资料内容内。')).toBeTruthy();
    expect(practiceApi.create).not.toHaveBeenCalled();
  });
  it('keeps difficulty visible beside the main settings and never duplicates it inside optional references',async()=>{
    render(<PracticePanel courseId="c1" userId="u1" onCreated={created} onLibrary={library}/>);
    expect(screen.getByLabelText('出题参考').hasAttribute('open')).toBe(false);
    expect(screen.getByRole('button',{name:'基础'})).toBeTruthy();expect(screen.getByRole('button',{name:'标准'}).getAttribute('aria-pressed')).toBe('true');
    fireEvent.click(screen.getByRole('button',{name:'挑战'}));
    await waitFor(()=>expect(practiceApi.quote).toHaveBeenLastCalledWith(expect.objectContaining({tier_id:'basic',difficulty:'CHALLENGE'}),expect.any(AbortSignal)));
    openReferences();expect(screen.getAllByRole('button',{name:'挑战'})).toHaveLength(1);
    expect(within(screen.getByLabelText('出题参考')).queryByRole('button',{name:'挑战'})).toBeNull();
  });
  it('works without reference uploads and sends explicit course, exam and difficulty choices',async()=>{
    render(<PracticePanel courseId="c1" userId="u1" onCreated={created} onLibrary={library}/>);openReferences();
    expect(screen.getByText('只作课程背景，不按学校名气判断题目难度。')).toBeTruthy();
    fireEvent.click(screen.getByRole('button',{name:'高阶课程'}));fireEvent.click(screen.getByRole('button',{name:'计算应用'}));fireEvent.click(screen.getByRole('button',{name:'挑战'}));
    fireEvent.change(screen.getByLabelText('院校与专业背景'),{target:{value:'计算机专业，大二'}});fireEvent.change(screen.getByLabelText('老师的出题要求'),{target:{value:'过程需写清楚'}});fireEvent.change(screen.getByLabelText('考试时长（分钟）'),{target:{value:'90'}});
    await waitFor(()=>expect(practiceApi.quote).toHaveBeenLastCalledWith(expect.objectContaining({reference_ids:[],difficulty:'CHALLENGE',profile:{course_level:'ADVANCED',exam_style:'CALCULATION',institution_context:'计算机专业，大二',instructor_requirements:'过程需写清楚',duration_minutes:90}}),expect.any(AbortSignal)));
    expect(practiceApi.uploadReference).not.toHaveBeenCalled();expect(practiceApi.create).not.toHaveBeenCalled();
  });
  it('selects only successful local references, limits to three and uses relative difficulty labels',async()=>{
    vi.mocked(practiceApi.references).mockResolvedValue({references:[reference('r1'),reference('r2'),reference('r3'),reference('r4'),reference('pending','RUNNING'),{...reference('archived'),is_active:false}]});
    render(<PracticePanel courseId="c1" userId="u1" onCreated={created} onLibrary={library}/>);openReferences();await screen.findByRole('button',{name:/^r1\.pdf/});
    expect(screen.getByRole('button',{name:/^pending\.pdf/}).hasAttribute('disabled')).toBe(true);expect(screen.queryByRole('button',{name:/^archived\.pdf/})).toBeNull();
    for(const id of ['r1','r2','r3'])fireEvent.click(screen.getByRole('button',{name:new RegExp(`^${id}\\.pdf`)}));
    expect(screen.getByRole('button',{name:/^r4\.pdf/}).hasAttribute('disabled')).toBe(true);expect(screen.getByRole('button',{name:'接近参考'})).toBeTruthy();
    fireEvent.click(screen.getByRole('button',{name:'更难'}));await waitFor(()=>expect(practiceApi.quote).toHaveBeenLastCalledWith(expect.objectContaining({reference_ids:['r1','r2','r3'],difficulty:'CHALLENGE'}),expect.any(AbortSignal)));
    fireEvent.click(screen.getByRole('button',{name:'不使用样题'}));expect(screen.getByRole('button',{name:'挑战'})).toBeTruthy();
  });
  it('uploads an independent past exam, polls parsing and enables selection only after success',async()=>{
    vi.mocked(practiceApi.references).mockResolvedValueOnce({references:[]}).mockResolvedValueOnce({references:[reference('uploaded','QUEUED')]}).mockResolvedValueOnce({references:[reference('uploaded')]});
    render(<PracticePanel courseId="c1" userId="u1" onCreated={created} onLibrary={library}/>);openReferences();await screen.findByText('没样题也没关系，按课程内容和下面的要求估计；不确定时可保留默认值。');
    const file=new File(['sample'],'数学真题.pdf',{type:'application/pdf'});fireEvent.change(screen.getByLabelText('上传真题或参考题'),{target:{files:[file]}});
    await screen.findByText('已进入参考题解析队列');expect(screen.getByRole('button',{name:/^uploaded\.pdf/}).hasAttribute('disabled')).toBe(true);
    await waitFor(()=>expect(screen.getByRole('button',{name:/^uploaded\.pdf/}).hasAttribute('disabled')).toBe(false),{timeout:3500});
    expect(practiceApi.uploadReference).toHaveBeenCalledWith('c1',file,'PAST_EXAM',expect.any(AbortSignal));fireEvent.click(screen.getByRole('button',{name:/^uploaded\.pdf/}));
    await waitFor(()=>expect(practiceApi.quote).toHaveBeenLastCalledWith(expect.objectContaining({reference_ids:['uploaded']}),expect.any(AbortSignal)));
  });
  it('keeps a selected reference out of subsequent quotes after removal',async()=>{
    vi.mocked(practiceApi.references).mockResolvedValue({references:[reference()]});render(<PracticePanel courseId="c1" userId="u1" onCreated={created} onLibrary={library}/>);openReferences();await screen.findByRole('button',{name:/^r1\.pdf/});
    fireEvent.click(screen.getByRole('button',{name:/^r1\.pdf/}));await screen.findByRole('button',{name:'接近参考'});
    fireEvent.click(screen.getByRole('button',{name:'移除参考题 r1.pdf'}));await waitFor(()=>expect(screen.queryByRole('button',{name:/^r1\.pdf/})).toBeNull());
    await waitFor(()=>expect(practiceApi.quote).toHaveBeenLastCalledWith(expect.objectContaining({reference_ids:[]}),expect.any(AbortSignal)));
  });
  it('rejects unsupported uploads in the browser and never posts another course reference',async()=>{
    vi.mocked(practiceApi.references).mockResolvedValue({references:[{...reference(),course_id:'other',filename:'其他课程私有样题.pdf'}]});
    render(<PracticePanel courseId="c1" userId="u1" onCreated={created} onLibrary={library}/>);openReferences();await screen.findByText('参考题记录与当前课程不一致，请刷新后重新选择。');expect(screen.queryByText('其他课程私有样题.pdf')).toBeNull();
    fireEvent.change(screen.getByLabelText('上传真题或参考题'),{target:{files:[new File(['unsupported'],'bad.docx')]}});await screen.findByText('请上传 PDF、PPT 或图片格式的真题与参考题。');expect(practiceApi.uploadReference).not.toHaveBeenCalled();
  });
});
afterEach(()=>{cleanup();vi.restoreAllMocks();});
describe('practice interactions',()=>{
  it('opens the accepted task immediately and leaves reading the paper to its independent page',async()=>{
    const queued={...paper(),status:'QUEUED' as const,questions:[]};vi.mocked(practiceApi.create).mockResolvedValue(queued);
    render(<PracticePanel courseId="c1" userId="u1" onCreated={created} onLibrary={library}/>);
    await screen.findByText('本地试用应付 ¥0.00');fireEvent.click(screen.getByRole('button',{name:'生成专项练习'}));
    await waitFor(()=>expect(created).toHaveBeenCalledWith(queued));expect(practiceApi.read).not.toHaveBeenCalled();expect(practiceApi.list).not.toHaveBeenCalled();
    expect(screen.queryByLabelText('当前练习试卷')).toBeNull();expect(screen.queryByLabelText('已保存的练习')).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'我的试卷'}));expect(library).toHaveBeenCalledOnce();
  });
  it('uses direct options, disabled unavailable models and a server quote without starting model work',async()=>{
    const {container}=render(<PracticePanel courseId="c1" userId="u1" onCreated={created} onLibrary={library}/>);
    await screen.findByText('本地试用应付 ¥0.00');
    expect(container.querySelector('select')).toBeNull();expect(screen.getByRole('button',{name:/进阶档/}).hasAttribute('disabled')).toBe(true);
    expect(screen.getByText('尚未启用进阶模型')).toBeTruthy();expect(screen.getByText('可用 12 项内容 · 拟售合计 ¥1.00')).toBeTruthy();
    expect(practiceApi.create).not.toHaveBeenCalled();expect(practiceApi.submit).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button',{name:'1 题试出'}));
    await waitFor(()=>expect(practiceApi.quote).toHaveBeenLastCalledWith(expect.objectContaining({question_count:1,question_types:['SINGLE_CHOICE'],include_inferred:true}),expect.any(AbortSignal)));
    expect(screen.getByRole('button',{name:'证明题'}).hasAttribute('disabled')).toBe(false);
  });
  it('invalidates an old quote as soon as an option changes, and ignores its late response',async()=>{
    let resolveOld!:(value:ReturnType<typeof quote>)=>void;vi.mocked(practiceApi.quote).mockImplementationOnce(()=>new Promise(resolve=>{resolveOld=resolve;}));
    render(<PracticePanel courseId="c1" userId="u1" onCreated={created} onLibrary={library}/>);await waitFor(()=>expect(practiceApi.quote).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole('button',{name:'10 题'}));resolveOld(quote());
    expect(screen.getByRole('button',{name:'生成专项练习'}).hasAttribute('disabled')).toBe(true);
    await waitFor(()=>expect(practiceApi.quote).toHaveBeenCalledTimes(2));await screen.findByText('本地试用应付 ¥0.00');
    fireEvent.click(screen.getByRole('button',{name:'生成专项练习'}));await waitFor(()=>expect(practiceApi.create).toHaveBeenCalledTimes(1));
    expect(practiceApi.quote).toHaveBeenLastCalledWith(expect.objectContaining({question_count:10}),expect.any(AbortSignal));
  });
  it('switches the one-question trial type directly and keeps exactly one type selected',async()=>{
    render(<PracticePanel courseId="c1" userId="u1" onCreated={created} onLibrary={library}/>);fireEvent.click(screen.getByRole('button',{name:'1 题试出'}));
    fireEvent.click(screen.getByRole('button',{name:'计算题'}));
    expect(screen.getByRole('button',{name:'单选题'}).getAttribute('aria-pressed')).toBe('false');
    await waitFor(()=>expect(practiceApi.quote).toHaveBeenLastCalledWith(expect.objectContaining({question_count:1,question_types:['CALCULATION']}),expect.any(AbortSignal)));
    fireEvent.click(screen.getByRole('button',{name:'证明题'}));
    await waitFor(()=>expect(practiceApi.quote).toHaveBeenLastCalledWith(expect.objectContaining({question_count:1,question_types:['PROOF']}),expect.any(AbortSignal)));
    fireEvent.click(screen.getByRole('button',{name:'证明题'}));expect(screen.getByRole('button',{name:'证明题'}).getAttribute('aria-pressed')).toBe('true');
    fireEvent.click(screen.getByRole('button',{name:'5 题'}));fireEvent.click(screen.getByRole('button',{name:'计算题'}));
    await waitFor(()=>expect(practiceApi.quote).toHaveBeenLastCalledWith(expect.objectContaining({question_count:5,question_types:['PROOF','CALCULATION']}),expect.any(AbortSignal)));
  });


  it('uses the same generation key when retrying a failed network request',async()=>{
    vi.mocked(practiceApi.create).mockRejectedValueOnce(new Error('网络中断'));render(<PracticePanel courseId="c1" userId="u1" onCreated={created} onLibrary={library}/>);
    await screen.findByText('本地试用应付 ¥0.00');fireEvent.click(screen.getByRole('button',{name:'生成专项练习'}));await screen.findByText('网络中断');
    fireEvent.click(screen.getByRole('button',{name:'生成专项练习'}));await waitFor(()=>expect(created).toHaveBeenCalledTimes(1));
    expect(vi.mocked(practiceApi.create).mock.calls[0][2]).toBe(vi.mocked(practiceApi.create).mock.calls[1][2]);
  });
  it('ignores an accepted old course task after the settings page switches course',async()=>{
    let resolveOld!:(value:ReturnType<typeof paper>)=>void;vi.mocked(practiceApi.create).mockImplementationOnce(()=>new Promise(resolve=>{resolveOld=resolve;}));
    const view=render(<PracticePanel courseId="c1" userId="u1" onCreated={created} onLibrary={library}/>);
    await screen.findByText('本地试用应付 ¥0.00');fireEvent.click(screen.getByRole('button',{name:'生成专项练习'}));await waitFor(()=>expect(practiceApi.create).toHaveBeenCalledOnce());
    view.rerender(<PracticePanel courseId="c2" userId="u1" onCreated={created} onLibrary={library}/>);resolveOld(paper());
    await waitFor(()=>expect(practiceApi.quote).toHaveBeenLastCalledWith(expect.objectContaining({course_id:'c2'}),expect.any(AbortSignal)));
    expect(created).not.toHaveBeenCalled();expect(screen.queryByText('c1 练习')).toBeNull();
  });
  it('uses the current navigation callback when the accepted task resolves',async()=>{
    let release!:(value:ReturnType<typeof paper>)=>void;const newRoute=vi.fn();vi.mocked(practiceApi.create).mockImplementationOnce(()=>new Promise(resolve=>{release=resolve;}));
    const view=render(<PracticePanel courseId="c1" userId="u1" onCreated={created} onLibrary={library}/>);
    await screen.findByText('本地试用应付 ¥0.00');fireEvent.click(screen.getByRole('button',{name:'生成专项练习'}));await waitFor(()=>expect(practiceApi.create).toHaveBeenCalledOnce());
    view.rerender(<PracticePanel courseId="c1" userId="u1" onCreated={newRoute} onLibrary={library}/>);release(paper());
    await waitFor(()=>expect(newRoute).toHaveBeenCalledWith(paper()));expect(created).not.toHaveBeenCalled();
  });



});

