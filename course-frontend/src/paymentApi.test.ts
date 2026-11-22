import { afterEach,describe,expect,it,vi } from 'vitest';
import { paymentApi } from './paymentApi';
import { practicePaperSchema,practiceTiersSchema } from './practiceTypes';

afterEach(()=>vi.unstubAllGlobals());
describe('payment order protocol',()=>{
  it('posts only the server quote and stable operation key with the authenticated session',async()=>{
    const fetch=vi.fn().mockResolvedValue(new Response(JSON.stringify({id:'order1',environment:'SANDBOX',extra:'ignored'}),{status:201}));vi.stubGlobal('fetch',fetch);
    expect(await paymentApi.createOrder('quote1','same-key')).toEqual({id:'order1',environment:'SANDBOX'});
    expect(fetch.mock.calls[0][0]).toBe('/api/payments/orders');expect(fetch.mock.calls[0][1].credentials).toBe('include');
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({quote_id:'quote1',idempotency_key:'same-key'});
  });
  it('fails closed when the order response is missing its environment or identifier',async()=>{
    const fetch=vi.fn().mockResolvedValue(new Response(JSON.stringify({id:'order1',payment_html:'<form>fake</form>'}),{status:200}));vi.stubGlobal('fetch',fetch);
    await expect(paymentApi.createOrder('quote1','same-key')).rejects.toThrow('格式不匹配');
  });
  it('opens only the same-origin order page with an encoded identifier',()=>{
    const assign=vi.fn();vi.stubGlobal('window',{location:{assign}});
    paymentApi.openOrder('order/a?next=https://example.com');
    expect(assign).toHaveBeenCalledWith('/api/payments/orders/order%2Fa%3Fnext%3Dhttps%3A%2F%2Fexample.com/page');
  });
  it('translates known and future payment error codes without exposing internals',async()=>{
    const fetch=vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({detail:'PAYMENT_PROVIDER_TIMEOUT'}),{status:502})).mockResolvedValueOnce(new Response(JSON.stringify({detail:'PAYMENT_NEW_PROVIDER_CODE'}),{status:409}));vi.stubGlobal('fetch',fetch);
    await expect(paymentApi.createOrder('quote1','same-key')).rejects.toThrow('支付宝响应超时');
    await expect(paymentApi.createOrder('quote1','same-key')).rejects.toThrow('请到我的订单核对状态');
  });
  it('accepts sandbox and production catalogs while retaining old free paper records',()=>{
    for(const billing_mode of ['ALIPAY_SANDBOX','ALIPAY_PRODUCTION'])expect(practiceTiersSchema.parse({billing_mode,currency:'CNY',tiers:[]}).billing_mode).toBe(billing_mode);
    expect(practicePaperSchema.parse({id:'old',course_id:'c1',title:'旧卷',status:'QUEUED',tier_id:'basic',model:null,mode:'PRACTICE',difficulty:'STANDARD',question_count:1,price_cents:20,payable_cents:0,billing_mode:'TRIAL',created_at:'2026-10-17T00:00:00Z',answers_revealed:false,questions:[]}).payable_cents).toBe(0);
  });
});
