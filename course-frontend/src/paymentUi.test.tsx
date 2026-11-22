// @vitest-environment jsdom
import { cleanup,fireEvent,render,screen,waitFor } from '@testing-library/react';
import { afterEach,beforeEach,describe,expect,it,vi } from 'vitest';
import { PracticePanel } from './components/PracticePanel';
import { paymentApi } from './paymentApi';
import { practiceApi } from './practiceApi';
import { practicePaperSchema,type PracticeBillingMode } from './practiceTypes';

const created=vi.fn();
const catalog={currency:'CNY' as const,tiers:[{id:'basic' as const,name:'基础档',description:'日常练习',model:'test-model',available:true,thinking:false,review_enabled:true,price_per_question_cents:20,max_questions:20}]};
const paper=practicePaperSchema.parse({id:'paper1',course_id:'c1',title:'练习',status:'QUEUED',tier_id:'basic',model:'test-model',mode:'PRACTICE',difficulty:'STANDARD',question_count:5,price_cents:100,payable_cents:0,billing_mode:'TRIAL',created_at:'2026-10-17T04:00:00Z',answers_revealed:false,questions:[]});
function configure(mode:PracticeBillingMode){
  vi.spyOn(practiceApi,'tiers').mockResolvedValue({...catalog,billing_mode:mode});
  vi.spyOn(practiceApi,'quote').mockResolvedValue({quote_id:'quote1',expires_at:'2099-01-01T00:00:00Z',price_cents:100,payable_cents:mode==='TRIAL'?0:100,billing_mode:mode,topic_count:12,warnings:[]});
}
beforeEach(()=>{
  created.mockReset();vi.spyOn(practiceApi,'create').mockResolvedValue(paper);
  vi.spyOn(practiceApi,'references').mockResolvedValue({references:[]});
  vi.spyOn(paymentApi,'createOrder').mockResolvedValue({id:'order1',environment:'SANDBOX'});
  vi.spyOn(paymentApi,'openOrder').mockImplementation(()=>{});
});
afterEach(()=>{cleanup();vi.restoreAllMocks();});
const show=()=>render(<PracticePanel courseId="c1" userId="u1" onCreated={created} onLibrary={()=>{}}/>);
describe('practice checkout',()=>{
  it('keeps the free trial flow and creates a paper without a payment order',async()=>{
    configure('TRIAL');show();await screen.findByText('本地试用应付 ¥0.00');
    expect(screen.queryByRole('link',{name:'我的订单'})).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'生成专项练习'}));
    await waitFor(()=>expect(created).toHaveBeenCalledWith(paper));
    expect(practiceApi.create).toHaveBeenCalledWith('c1','quote1',expect.any(String),expect.any(AbortSignal));
    expect(paymentApi.createOrder).not.toHaveBeenCalled();expect(paymentApi.openOrder).not.toHaveBeenCalled();
  });
  it('shows sandbox amounts and redirects to the saved order instead of creating a paper',async()=>{
    configure('ALIPAY_SANDBOX');show();await screen.findByText('沙箱支付金额 ¥1.00');
    expect(screen.getByText(/不扣除真实资金/)).toBeTruthy();
    expect(screen.getByRole('link',{name:'我的订单'}).getAttribute('href')).toBe('/api/payments/history/page');
    fireEvent.click(screen.getByRole('button',{name:'支付宝沙箱支付并生成'}));
    await waitFor(()=>expect(paymentApi.openOrder).toHaveBeenCalledWith('order1'));
    expect(paymentApi.createOrder).toHaveBeenCalledWith('quote1',expect.any(String),expect.any(AbortSignal));
    expect(practiceApi.create).not.toHaveBeenCalled();expect(created).not.toHaveBeenCalled();
  });
  it('uses a stable order key when the first checkout request fails and never falls back to free creation',async()=>{
    configure('ALIPAY_SANDBOX');vi.mocked(paymentApi.createOrder).mockRejectedValueOnce(new Error('支付请求超时'));
    show();await screen.findByText('沙箱支付金额 ¥1.00');fireEvent.click(screen.getByRole('button',{name:'支付宝沙箱支付并生成'}));
    await screen.findByRole('alert');expect(paymentApi.openOrder).not.toHaveBeenCalled();expect(practiceApi.create).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button',{name:'支付宝沙箱支付并生成'}));await waitFor(()=>expect(paymentApi.openOrder).toHaveBeenCalledOnce());
    expect(vi.mocked(paymentApi.createOrder).mock.calls[0][1]).toBe(vi.mocked(paymentApi.createOrder).mock.calls[1][1]);
  });
  it('rejects an unexpected production order returned for sandbox checkout',async()=>{
    configure('ALIPAY_SANDBOX');vi.mocked(paymentApi.createOrder).mockResolvedValue({id:'wrong-env',environment:'PRODUCTION'});
    show();await screen.findByText('沙箱支付金额 ¥1.00');fireEvent.click(screen.getByRole('button',{name:'支付宝沙箱支付并生成'}));
    await screen.findByText('订单支付环境与当前报价不一致，请重新读取配置后核对。');
    expect(paymentApi.openOrder).not.toHaveBeenCalled();expect(practiceApi.create).not.toHaveBeenCalled();
  });
  it('labels production payments as real amounts and follows the production order',async()=>{
    configure('ALIPAY_PRODUCTION');vi.mocked(paymentApi.createOrder).mockResolvedValue({id:'production-order',environment:'PRODUCTION'});
    show();await screen.findByText('实付金额 ¥1.00');expect(screen.queryByText(/不扣除真实资金/)).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'支付宝支付并生成'}));await waitFor(()=>expect(paymentApi.openOrder).toHaveBeenCalledWith('production-order'));
    expect(practiceApi.create).not.toHaveBeenCalled();
  });
  it('ignores an old checkout response after switching course',async()=>{
    configure('ALIPAY_SANDBOX');let release!:(value:{id:string;environment:'SANDBOX'})=>void;
    vi.mocked(paymentApi.createOrder).mockImplementationOnce(()=>new Promise(resolve=>{release=resolve;}));
    const view=show();await screen.findByText('沙箱支付金额 ¥1.00');fireEvent.click(screen.getByRole('button',{name:'支付宝沙箱支付并生成'}));
    await waitFor(()=>expect(paymentApi.createOrder).toHaveBeenCalledOnce());
    view.rerender(<PracticePanel courseId="c2" userId="u1" onCreated={created} onLibrary={()=>{}}/>);release({id:'old-order',environment:'SANDBOX'});
    await waitFor(()=>expect(practiceApi.quote).toHaveBeenLastCalledWith(expect.objectContaining({course_id:'c2'}),expect.any(AbortSignal)));
    expect(paymentApi.openOrder).not.toHaveBeenCalled();expect(practiceApi.create).not.toHaveBeenCalled();
  });
});
