"""Authenticated checkout and order pages; public callbacks are cryptographically verified."""
import html
import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import payments_service as service
from app.db import get_db
from app.payments_config import PaymentSettings, load_runtime
from app.payments_db import PaymentOrder
from app.security import authorize
from app.services.course_service import transaction

NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY"}


def private(response: Response):
    response.headers.update(NO_STORE)


router = APIRouter(prefix="/payments", tags=["payments"], dependencies=[Depends(private)])


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idempotency_key: str = Field(min_length=8, max_length=120, pattern=r"^[A-Za-z0-9_.:-]+$")


class OrderRequest(Action):
    quote_id: UUID


@router.post("/orders", status_code=201)
def create(body: OrderRequest, db: Session = Depends(get_db), principal=Depends(authorize)):
    with transaction(db):
        row = service.create_order(db, principal, body.quote_id, body.idempotency_key)
        result = service.view(db, row)
    return result


@router.get("/orders")
def orders(db: Session = Depends(get_db), principal=Depends(authorize)):
    rows = db.scalars(select(PaymentOrder).where(PaymentOrder.buyer_id == principal.user_id)
                      .order_by(PaymentOrder.created_at.desc()).limit(100)).all()
    return {"orders": [service.view(db, row) for row in rows]}


@router.get("/orders/{order_id}")
def read(order_id: UUID, db: Session = Depends(get_db), principal=Depends(authorize)):
    return service.view(db, service.owned_order(db, principal, order_id))


@router.post("/orders/{order_id}/sync")
def sync(order_id: UUID, db: Session = Depends(get_db), principal=Depends(authorize)):
    with transaction(db):
        result = service.view(db, service.sync_order(db, principal, order_id))
    return result


@router.post("/orders/{order_id}/close")
def close(order_id: UUID, db: Session = Depends(get_db), principal=Depends(authorize)):
    with transaction(db):
        result = service.view(db, service.close_order(db, principal, order_id))
    return result


@router.post("/orders/{order_id}/refund")
def refund(order_id: UUID, body: Action, db: Session = Depends(get_db), principal=Depends(authorize)):
    with transaction(db):
        row, request = service.prepare_refund(db, principal, order_id, body.idempotency_key)
        refund_id = request.id
    # The persisted identity survives timeout; no new refund number is invented on retry.
    with transaction(db):
        row, _ = service.send_refund(db, principal, order_id, refund_id)
        result = service.view(db, row)
    return result


@router.post("/orders/{order_id}/refunds/{refund_id}/sync")
def refund_sync(order_id: UUID, refund_id: UUID, db: Session = Depends(get_db), principal=Depends(authorize)):
    with transaction(db):
        row, _ = service.query_refund(db, principal, order_id, refund_id)
        result = service.view(db, row)
    return result


@router.post("/notify", response_class=PlainTextResponse)
async def notify(request: Request, db: Session = Depends(get_db)):
    try:
        body = await request.body()
        if len(body) > 32_768:
            return PlainTextResponse("fail")
        form = await request.form()
        entries = list(form.multi_items())
        if len(entries) != len({key for key, _ in entries}) or any(not isinstance(v, str) for _, v in entries):
            return PlainTextResponse("fail")
        with transaction(db):
            service.notify(db, dict(entries))
        return PlainTextResponse("success", headers=NO_STORE)
    except Exception:  # noqa: BLE001 - external callback boundary must always acknowledge safely
        db.rollback()
        # Never log the callback body, signature or buyer personal details.
        return PlainTextResponse("fail", headers=NO_STORE)


def shell(title, content, script=""):
    return HTMLResponse("""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>""" + html.escape(title) + """ · 考前搭子</title>
<style>*{box-sizing:border-box}body{margin:0;background:#f6f8fb;color:#152339;font:15px/1.75 system-ui,'Microsoft YaHei',sans-serif}
main{max-width:740px;margin:7vh auto;padding:32px;background:white;border:1px solid #e5eaf1;border-radius:20px;box-shadow:0 12px 50px #20385209}
header{display:flex;align-items:center;justify-content:space-between;margin-bottom:26px}.brand{font-size:20px;font-weight:750;color:#0e7490;text-decoration:none}
h1{font-size:25px;margin:16px 0}h2{font-size:18px}p{margin:10px 0}.muted{color:#66778a;font-size:13px}.amount{font-size:36px;font-weight:750;letter-spacing:-1px}
.tag{display:inline-block;padding:3px 10px;border-radius:20px;background:#ecfdf5;color:#047857;font-size:12px}.notice{padding:14px 16px;background:#fff9eb;border-radius:12px;color:#8a5b12}
.actions{display:flex;gap:10px;flex-wrap:wrap;margin:24px 0}button,.button{font:inherit;cursor:pointer;border:1px solid #d7e0e9;border-radius:9px;padding:10px 17px;background:white;color:#24364a;text-decoration:none}
.primary{background:#0e7490;color:white;border-color:#0e7490}button:disabled{opacity:.5;cursor:wait}.error{color:#b45309;white-space:pre-wrap}
.row{padding:16px 0;border-bottom:1px solid #edf1f5}.row a{color:#0e7490;text-decoration:none}.status{font-weight:650}code{font-size:12px;word-break:break-all}
@media(max-width:600px){main{margin:16px;padding:22px}h1{font-size:23px}.amount{font-size:32px}}</style></head><body><main>
<header><a class="brand" href="/">考前搭子</a><span class="muted">支付宝 · 订单服务</span></header>""" + content +
        "</main>" + ("<script>" + script + "</script>" if script else "") + "</body></html>", headers=NO_STORE)


def order_page(order_id=None):
    cfg = PaymentSettings()
    prefix = cfg.public_api_prefix + "/payments"
    # Only server-generated UUIDs/configured prefixes enter this executable block.
    init = "const orderId=" + json.dumps(str(order_id) if order_id else None) + ";const base=" + json.dumps(prefix) + ";"
    script = init + r"""
const statusNames={PENDING:'等待付款',PAID:'付款已确认',CLOSED:'订单已关闭',REFUNDING:'正在确认退款',REFUNDED:'已原路退款',PARTIALLY_REFUNDED:'已部分退款'};
const $=id=>document.getElementById(id);let busy=false;let latest=null;let ticks=0;
function showError(code){$('error').textContent=code==='PAYMENT_PROVIDER_UNAVAILABLE'?'暂时未能连接支付宝，请稍后刷新。':code==='PAYMENT_QUERY_UNAVAILABLE'?'暂时未能查询交易，请稍后重试。':code==='PAYMENT_RECEIPT_MISMATCH'?'支付信息未通过核对，请联系管理员。':code==='PAYMENT_ORDER_ALREADY_PAID'?'该订单已付款，请刷新结果。':code==='PAYMENT_REFUND_NOT_AVAILABLE'?'此订单当前不可自助退款，请联系管理员。':code==='PRACTICE_TASK_ACTIVE'?'本课程已有生成任务，稍后可再次确认。':'操作未完成，请重试或联系管理员。';}
async function api(path,method='GET',data){const r=await fetch(base+path,{method,credentials:'same-origin',headers:method==='POST'?{'Content-Type':'application/json'}:{},body:method==='POST'?JSON.stringify(data||{}):undefined});let x;try{x=await r.json();}catch{throw new Error('PAYMENT_RESPONSE_INVALID');}if(!r.ok)throw new Error(r.status===401?'SIGN_IN_REQUIRED':x.detail||'PAYMENT_UNAVAILABLE');return x;}
function display(x){latest=x;$('title').textContent=x.title;$('amount').textContent='¥'+(x.amount_cents/100).toFixed(2);$('status').textContent=statusNames[x.status]||'待确认';$('number').textContent=x.out_trade_no;$('environment').textContent=x.environment==='SANDBOX'?'沙箱测试':'正式支付';$('notice').textContent=x.environment==='SANDBOX'?'当前为支付宝沙箱，不扣真实资金。请使用沙箱买家账号；出题仍会消耗部署者模型 API 额度。':'付款后生成本次所选练习。模型可能存在错误；生成未交付或最终失败可申请原路全额退款。';
$('pay').hidden=x.status!=='PENDING'||new Date(x.expires_at)<=new Date();$('pay').href=base+'/orders/'+encodeURIComponent(x.id)+'/checkout';$('close').hidden=x.status!=='PENDING';$('refund').hidden=!x.can_refund&&x.status!=='REFUNDING';$('refund').textContent=x.status==='REFUNDING'?'重试同一笔退款':'申请原路全额退款';$('paper').hidden=!x.paper_id;
if(x.paper_id){$('paper').href='/?workspace=1&view=paper&paper='+encodeURIComponent(x.paper_id)+'&course='+encodeURIComponent(x.course_id);$('paper').textContent=x.paper_status==='FAILED'?'查看生成记录':'进入试卷';}
$('detail').textContent=x.status==='REFUNDED'?'退款已确认，到账时间以支付宝记录为准。':x.status==='REFUNDING'?'退款结果正在确认，请稍后刷新，不要重复创建退款。':x.paper_id?'支付已确认，已创建试卷任务。':x.status==='PAID'?'付款已确认，当前暂不能生成。可稍后刷新重试，或申请原路退款。':'支付成功需要由服务器核实，网页回跳不代表已到账。';
if(x.error_code)$('detail').textContent+=' 生成条件发生变化或暂不可用，可申请原路全额退款。';}
async function run(action){if(busy||!orderId)return;busy=true;document.querySelectorAll('button').forEach(x=>x.disabled=true);$('error').textContent='';try{const path='/orders/'+encodeURIComponent(orderId);const x=action==='read'?await api(path):await api(path+'/'+action,'POST',action==='refund'?{idempotency_key:'refund:'+orderId}:{});display(x);}catch(e){if(e.message==='SIGN_IN_REQUIRED'){$('error').textContent='请先回到考前搭子登录，再从“我的订单”进入。';}else showError(e.message);}finally{busy=false;document.querySelectorAll('button').forEach(x=>x.disabled=false);}}
$('sync').onclick=()=>run('sync');$('close').onclick=()=>run('close');$('refund').onclick=()=>run('refund');$('history').href=base+'/history/page';
if(orderId){run('read').then(()=>run('sync'));const timer=setInterval(()=>{ticks++;if(ticks>24||latest&&['REFUNDED','CLOSED'].includes(latest.status)){clearInterval(timer);return;}if(latest&&(!latest.paper_id||latest.status==='REFUNDING'))run('sync');},5000);}else{$('status').textContent='请从我的订单查看';$('detail').textContent='这里是支付结果页。没有可核实的订单信息，请返回我的订单查看。';$('sync').hidden=true;}
"""
    return shell("支付结果", """<span id="environment" class="tag">订单服务</span><h1 id="title">确认支付结果</h1>
<p class="amount" id="amount">—</p><p class="status" id="status">正在读取订单…</p><p id="detail" class="muted"></p>
<p id="notice" class="notice">支付状态以服务器核实结果为准。</p><p class="muted">订单号 <code id="number">—</code></p>
<div class="actions"><a id="pay" class="button primary" hidden>前往支付宝收银台</a><a id="paper" class="button primary" hidden>进入试卷</a>
<button id="sync">我已完成支付，刷新结果</button><button id="close" hidden>关闭未付款订单</button><button id="refund" hidden>申请原路全额退款</button></div>
<p id="error" role="alert" class="error"></p><p class="muted"><a id="history">我的订单</a> · <a href="/?workspace=1&view=practice">返回课程工作台</a></p>""", script)


@router.get("/orders/{order_id}/page", response_class=HTMLResponse)
def page(order_id: UUID, db: Session = Depends(get_db), principal=Depends(authorize)):
    service.owned_order(db, principal, order_id)
    return order_page(order_id)


@router.get("/orders/{order_id}/checkout", response_class=HTMLResponse)
def checkout(order_id: UUID, db: Session = Depends(get_db), principal=Depends(authorize)):
    return HTMLResponse(service.checkout(db, principal, order_id), headers=NO_STORE)


@router.get("/return", response_class=HTMLResponse)
def returned(request: Request, db: Session = Depends(get_db)):
    # A cross-site return may lack a Strict cookie. Show a public shell; its same-origin
    # API reads still require the buyer's authenticated session. Unsigned IDs are ignored.
    pairs = list(request.query_params.multi_items())
    if not pairs:
        return order_page()
    if len(pairs) != len({key for key, _ in pairs}):
        return order_page()
    params = dict(pairs)
    from app.payments_provider import AlipayProvider
    try:
        provider = AlipayProvider(load_runtime())
        if provider.verify(params):
            row = db.scalar(select(PaymentOrder).where(PaymentOrder.out_trade_no == params.get("out_trade_no")))
            if row and row.app_id == provider.runtime.app_id and row.environment == provider.runtime.environment:
                return order_page(row.id)
    except HTTPException:
        pass
    return order_page()


@router.get("/history/page", response_class=HTMLResponse)
def history(db: Session = Depends(get_db), principal=Depends(authorize)):
    rows = db.scalars(select(PaymentOrder).where(PaymentOrder.buyer_id == principal.user_id)
                      .order_by(PaymentOrder.created_at.desc()).limit(100)).all()
    prefix = PaymentSettings().public_api_prefix + "/payments"
    names = {"PENDING": "待付款", "PAID": "已付款", "CLOSED": "已关闭", "REFUNDING": "退款确认中",
             "REFUNDED": "已退款", "PARTIALLY_REFUNDED": "部分退款"}
    content = "<h1>我的订单</h1><p class='muted'>查看支付、试卷交付及原路退款状态。</p>"
    for row in rows:
        content += (f'<div class="row"><a href="{prefix}/orders/{row.id}/page">'
            f'{html.escape(row.title)}</a><p>¥{service.amount_text(row.amount_cents)} · '
            f'{names.get(row.status, "待确认")} · {"沙箱" if row.environment == "SANDBOX" else "正式"}</p>'
            f'<code>{row.out_trade_no}</code></div>')
    if not rows:
        content += "<p>还没有支付订单。</p>"
    return shell("我的订单", content + '<p><a href="/?workspace=1&view=practice">返回工作台</a></p>')
