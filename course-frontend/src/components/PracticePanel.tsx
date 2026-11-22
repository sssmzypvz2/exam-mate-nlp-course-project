import { useEffect,useRef,useState } from 'react';
import { practiceApi } from '../practiceApi';
import { paymentApi } from '../paymentApi';
import type { PracticeBillingMode,PracticePaper,PracticeQuote,PracticeSelection,PracticeTier } from '../practiceTypes';
import { difficultyNames,modeNames,questionTypeNames,referenceDifficultyNames,selectionFingerprint,yuan } from '../practice';
import { PracticeReferences } from './PracticeReferences';
import { PracticeCoveragePlan } from './PracticeCoveragePlan';
import './practice-experience.css';

const initialSelection=(courseId:string):PracticeSelection=>({course_id:courseId,tier_id:'basic',mode:'PRACTICE',question_count:5,question_types:['SINGLE_CHOICE','SHORT_ANSWER'],difficulty:'STANDARD',include_inferred:true,reference_ids:[],profile:{course_level:'UNDERGRADUATE',exam_style:'MIXED'}});
function message(error:unknown){return error instanceof Error?error.message:'操作未完成，请重试。';}
interface PracticePanelProps {courseId:string;userId:string;onCreated:(paper:PracticePaper)=>void;onLibrary:()=>void}
function Choices<T extends string|number>({label,value,items,disabled,onChange}:{label:string;value:T;items:{value:T;label:string}[];disabled?:boolean;onChange:(value:T)=>void}){
  return <fieldset disabled={disabled} className="practice-choice-field"><legend>{label}</legend><div className="practice-choice-row">{items.map(item=><button type="button" key={item.value} aria-pressed={value===item.value} className="practice-choice" onClick={()=>onChange(item.value)}>{item.label}</button>)}</div></fieldset>;
}
export function PracticePanel(props:PracticePanelProps){return <PracticeWorkspace key={`${props.userId}:${props.courseId}`} {...props}/>;}
function PracticeWorkspace({courseId,onCreated,onLibrary}:PracticePanelProps){
  const [selection,setSelection]=useState(()=>initialSelection(courseId));
  const [tiers,setTiers]=useState<PracticeTier[]>([]);
  const [catalogBillingMode,setCatalogBillingMode]=useState<PracticeBillingMode>('TRIAL');
  const [quote,setQuote]=useState<{value:PracticeQuote;fingerprint:string}|null>(null);
  const [quoteLoading,setQuoteLoading]=useState(false);const [loading,setLoading]=useState(true);const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');const [quoteError,setQuoteError]=useState('');const [refresh,setRefresh]=useState(0);
  const actionController=useRef<AbortController|null>(null);const createKey=useRef<{quoteId:string;key:string}|null>(null);
  const onCreatedRef=useRef(onCreated);onCreatedRef.current=onCreated;
  const selectionHash=selectionFingerprint(selection);
  useEffect(()=>()=>actionController.current?.abort(),[]);
  useEffect(()=>{
    const controller=new AbortController();setLoading(true);setError('');
    void practiceApi.tiers(controller.signal).then(catalog=>{if(!controller.signal.aborted){setTiers(catalog.tiers);setCatalogBillingMode(catalog.billing_mode);}})
      .catch(error=>{if(!controller.signal.aborted)setError(message(error));}).finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    return()=>controller.abort();
  },[refresh]);
  useEffect(()=>{
    const controller=new AbortController();setQuote(null);setQuoteError('');setQuoteLoading(true);
    const timer=setTimeout(()=>{void practiceApi.quote(selection,controller.signal).then(value=>{if(!controller.signal.aborted)setQuote({value,fingerprint:selectionHash});}).catch(error=>{if(!controller.signal.aborted)setQuoteError(message(error));}).finally(()=>{if(!controller.signal.aborted)setQuoteLoading(false);});},300);
    return()=>{clearTimeout(timer);controller.abort();};
  },[selectionHash,refresh]);
  const tier=tiers.find(item=>item.id===selection.tier_id);
  const currentQuote=quote?.fingerprint===selectionHash?quote.value:null;
  const billingMode=currentQuote?.billing_mode||catalogBillingMode;
  const set=<K extends keyof PracticeSelection>(field:K,value:PracticeSelection[K])=>setSelection(current=>({...current,[field]:value}));
  const generate=async()=>{
    if(!currentQuote||!tier?.available)return;if(Date.parse(currentQuote.expires_at)<=Date.now()){setQuoteError('报价已过期，请刷新报价。');return;}
    if(createKey.current?.quoteId!==currentQuote.quote_id)createKey.current={quoteId:currentQuote.quote_id,key:crypto.randomUUID()};
    actionController.current?.abort();const controller=new AbortController();actionController.current=controller;setBusy(true);setError('');
    try{
      if(currentQuote.billing_mode!=='TRIAL'){
        const order=await paymentApi.createOrder(currentQuote.quote_id,createKey.current.key,controller.signal);
        if(controller.signal.aborted)return;
        const expected=currentQuote.billing_mode==='ALIPAY_SANDBOX'?'SANDBOX':'PRODUCTION';
        if(order.environment!==expected)throw new Error('订单支付环境与当前报价不一致，请重新读取配置后核对。');
        paymentApi.openOrder(order.id);return;
      }
      const value=await practiceApi.create(courseId,currentQuote.quote_id,createKey.current.key,controller.signal);
      if(controller.signal.aborted)return;if(value.course_id!==courseId)throw new Error('返回的试卷不属于当前课程。');
      onCreatedRef.current(value);
    }catch(error){if(!controller.signal.aborted)setError(message(error));}finally{if(!controller.signal.aborted)setBusy(false);}
  };
  return <div className="practice-experience practice-builder" aria-label="出题设置">
    <header className="practice-page-heading no-print">
      <div><p className="practice-kicker">MAKE IT YOURS · 练习工坊</p><h1>把复习范围，变成一份好练习。</h1><p>按你的课程内容出题，自由选择题量、难度与参考风格。</p></div>
      <div className="practice-heading-actions">{billingMode!=='TRIAL'&&<a href="/api/payments/history/page" className="button-quiet">我的订单</a>}<button type="button" className="button-secondary" disabled={busy} onClick={onLibrary}>我的试卷 <span aria-hidden="true">↗</span></button></div>
    </header>
    {error&&<p role="alert" className="practice-alert practice-alert-error no-print">{error}</p>}
    <div className="practice-builder-grid no-print">
      <div className="practice-settings">
        <section className="practice-surface practice-settings-section">
          <div className="practice-section-heading"><span className="practice-section-number">01</span><div><h2>选择出题档次</h2><p>模型档次决定推理能力，题目难度在下一步单独设置。</p></div></div>
          <fieldset disabled={busy}><legend className="sr-only">选择出题档次</legend><div className="practice-tier-grid">{tiers.map((item,index)=><button type="button" key={item.id} disabled={!item.available||busy} aria-pressed={selection.tier_id===item.id} className="practice-tier-card" onClick={()=>set('tier_id',item.id)}>
            <span className="practice-tier-top"><span className="practice-tier-symbol" aria-hidden="true">{['✦','✧','✺'][index]||'✦'}</span><span className="practice-tier-selected" aria-hidden="true">{selection.tier_id===item.id?'✓':'○'}</span></span>
            <span className="practice-tier-name">{item.name}</span><span className="practice-tier-description">{item.description}</span>
            <span className="practice-tier-price">{billingMode==='TRIAL'?'拟售 ':billingMode==='ALIPAY_SANDBOX'?'沙箱 ':''}{yuan(item.price_per_question_cents)}<span> / 题</span></span>
            <span className="practice-tier-model">{item.available?item.model||'模型已配置':item.reason||'此档模型尚未启用'}{item.review_enabled?' · 自动核对':''}</span>
          </button>)}</div>{loading&&!tiers.length&&<p role="status" className="practice-loading-line">正在读取模型档次…</p>}</fieldset>
          <button type="button" className="button-quiet practice-config-refresh" disabled={busy||loading} onClick={()=>setRefresh(value=>value+1)}>重新读取配置 <span aria-hidden="true">↻</span></button>
        </section>
        <section className="practice-surface practice-settings-section">
          <div className="practice-section-heading"><span className="practice-section-number">02</span><div><h2>定制你的试卷</h2><p>从一题试出，到一份模拟卷。所有选项都可以直接点选。</p></div></div>
          <div className="practice-options-grid">
            <Choices label="生成内容" value={selection.mode} disabled={busy} items={[{value:'PRACTICE',label:'专项练习'},{value:'MOCK',label:'模拟卷'}]} onChange={value=>set('mode',value)}/>
            <Choices label="题量" value={selection.question_count} disabled={busy} items={[1,5,10,20].map(value=>({value,label:value===1?'1 题试出':`${value} 题`}))} onChange={value=>setSelection(current=>({...current,question_count:value,question_types:current.question_types.slice(0,value)}))}/>
            <fieldset disabled={busy} className="practice-choice-field practice-options-wide"><legend>题型 · {selection.question_count===1?'任选一种':'可多选'}</legend><div className="practice-choice-row">{Object.entries(questionTypeNames).map(([value,label])=>{const type=value as PracticeSelection['question_types'][number];const chosen=selection.question_types.includes(type);return <button type="button" key={value} disabled={busy||(selection.question_count>1&&!chosen&&selection.question_types.length>=selection.question_count)} title={selection.question_count>1&&!chosen&&selection.question_types.length>=selection.question_count?'增加题量后可选择更多题型':undefined} aria-pressed={chosen} className="practice-choice" onClick={()=>set('question_types',selection.question_count===1?[type]:chosen?selection.question_types.filter(item=>item!==type):[...selection.question_types,type])}>{label}</button>;})}</div><p className="practice-field-note">每种所选题型至少 1 题；1 题试出时选择一种题型。</p></fieldset>
            <div className="practice-options-wide"><Choices label="题目难度" value={selection.difficulty} disabled={busy} items={Object.entries(selection.reference_ids?.length?referenceDifficultyNames:difficultyNames).map(([value,label])=>({value:value as PracticeSelection['difficulty'],label}))} onChange={value=>set('difficulty',value)}/><p className="practice-field-note">题目难度与模型档次独立。{selection.reference_ids?.length?'以所选参考题为参照，内容仍限定在当前课程范围。':'未选样题时，按授课内容与所填要求估计难度。'}</p></div>
            <div className="practice-options-wide"><Choices label="范围依据" value={selection.include_inferred?'inferred':'confirmed'} disabled={busy} items={[{value:'inferred',label:'已确认 + 范围推定'},{value:'confirmed',label:'仅逐项确认'}]} onChange={value=>set('include_inferred',value==='inferred')}/><p className="practice-field-note">不用等所有项目确认完。默认使用已确认及范围推定内容，跳过未知、未讲和冲突项目。</p></div>
          </div>
          <p className="practice-scope-note"><span aria-hidden="true">↳</span> 题目内容以当前课程资料为准，课程名称仅作标识；计算与证明也限定在资料内容内。</p>
        </section>
        <section className="practice-surface practice-settings-section practice-reference-section"><div className="practice-section-heading"><span className="practice-section-number">03</span><div><h2>更贴近你的课堂</h2><p>上传历年题或补充老师的要求，也可以保留默认设置。</p></div><span className="practice-optional">可选</span></div><PracticeReferences courseId={courseId} selection={selection} disabled={busy} onChange={changes=>setSelection(current=>({...current,...changes}))}/></section>
      </div>
      <aside className="practice-summary" aria-label="本次出题摘要">
        <div className="practice-summary-art" aria-hidden="true"><span className="practice-summary-sheet sheet-back"/><span className="practice-summary-sheet sheet-front"><span>EXAM MATE</span><strong>{String(selection.question_count).padStart(2,'0')}</strong><i/><i/><i/></span><span className="practice-art-spark">✦</span></div>
        <p className="practice-kicker">YOUR NEXT PAPER</p><h2>这次，准备好好练。</h2>
        <dl className="practice-summary-details"><div><dt>练习形式</dt><dd>{modeNames[selection.mode]}</dd></div><div><dt>题量 / 难度</dt><dd>{selection.question_count} 题 · {(selection.reference_ids?.length?referenceDifficultyNames:difficultyNames)[selection.difficulty]}</dd></div><div><dt>出题档次</dt><dd>{tier?.name||'正在读取'}</dd></div><div><dt>题型</dt><dd>{selection.question_types.map(value=>questionTypeNames[value]).join('、')||'尚未选择'}</dd></div>{!!selection.reference_ids?.length&&<div><dt>出题参考</dt><dd>{selection.reference_ids.length} 份样题</dd></div>}</dl>
        <div className="practice-quote-box">
          <PracticeCoveragePlan key={currentQuote?.quote_id} coverage={currentQuote?.coverage}/>
          <p className="practice-quote-detail" role={quoteLoading?'status':undefined}>{quoteLoading?'正在核对可用范围与报价…':currentQuote?`${currentQuote.coverage?'':`可用 ${currentQuote.topic_count} 项内容 · `}${billingMode==='TRIAL'?'拟售合计':'订单合计'} ${yuan(currentQuote.price_cents)}`:'请选择有效配置并获取报价。'}</p>
          {currentQuote&&<p className="practice-payable">{billingMode==='TRIAL'?'本地试用应付':billingMode==='ALIPAY_SANDBOX'?'沙箱支付金额':'实付金额'} {yuan(currentQuote.payable_cents)}</p>}
          {billingMode==='TRIAL'&&<p className="practice-field-note">生成会消耗服务端已配置的 API 额度</p>}
          {billingMode==='ALIPAY_SANDBOX'&&<p className="practice-field-note">当前为支付宝沙箱，不扣除真实资金。完成沙箱支付后开始生成试卷。</p>}
          {billingMode==='ALIPAY_PRODUCTION'&&<p className="practice-field-note">完成支付宝支付后开始生成试卷，可在我的订单查看支付与处理进度。</p>}
          <button type="button" className="button-primary practice-generate" disabled={busy||quoteLoading||!currentQuote||!tier?.available||!selection.question_types.length||selection.question_count>(tier?.max_questions||0)} onClick={generate}>{busy?(billingMode==='TRIAL'?'正在保存任务…':'正在创建订单…'):billingMode==='ALIPAY_SANDBOX'?'支付宝沙箱支付并生成':billingMode==='ALIPAY_PRODUCTION'?'支付宝支付并生成':`生成${modeNames[selection.mode]}`}</button>
          {quoteError&&<p role="alert" className="practice-quote-error">{quoteError}<button type="button" className="ml-2 underline" onClick={()=>setRefresh(value=>value+1)}>刷新报价</button></p>}
          {currentQuote?.warnings.map((warning,index)=><p key={index} className="practice-quote-error">{warning}</p>)}
        </div>
        <p className="practice-summary-footnote">系统会先多出候选题，筛选并调整后组成试卷。此过程不重复收取平台费用，仍会消耗服务端 API 额度。</p>
        <p className="practice-summary-hint"><span aria-hidden="true">↗</span> 任务保存后可离开页面，随时从“我的试卷”查看。</p>
      </aside>
    </div>
  </div>;
}
