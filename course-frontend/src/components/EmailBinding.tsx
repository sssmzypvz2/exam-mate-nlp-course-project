import { useEffect,useRef,useState } from 'react';
import { emailAddressSchema,emailApi } from '../emailApi';
import type { EmailState } from '../emailApi';

interface EmailBindingProps {userId:string;disabled?:boolean;requirePasswordChange?:boolean}
function pendingLabel(status:string,expiresAt:string){
  if(Date.parse(expiresAt)<=Date.now())return '验证链接已过期，请重新申请';
  if(['FAILED','DELIVERY_FAILED'].includes(status))return '验证邮件发送未完成';
  if(['SENT','DELIVERED'].includes(status))return '验证邮件已提交发送，请在邮箱中确认';
  if(status==='EXPIRED')return '验证链接已过期，请重新申请';
  if(status==='CANCELLED')return '该次绑定申请已取消，可重新申请';
  if(['QUEUED','SENDING'].includes(status))return '验证邮件正在等待发送';
  return '等待邮箱验证';
}
export function EmailBinding(props:EmailBindingProps){
  return props.requirePasswordChange?<section className="mt-7 border-t border-slate-100 pt-5"><h3 className="text-sm font-semibold text-slate-800">找回邮箱</h3><p className="mt-2 text-xs leading-6 text-slate-500">修改初始密码后，可以绑定用于找回账号的邮箱。</p></section>:<BindingForm key={props.userId} {...props}/>;
}
function BindingForm({disabled=false}:EmailBindingProps){
  const [state,setState]=useState<EmailState|null>(null);const [loading,setLoading]=useState(true);const [busy,setBusy]=useState(false);
  const [email,setEmail]=useState('');const [password,setPassword]=useState('');const [error,setError]=useState('');const [notice,setNotice]=useState('');const [revision,setRevision]=useState(0);
  const action=useRef<AbortController|null>(null);
  useEffect(()=>()=>action.current?.abort(),[]);
  useEffect(()=>{
    const controller=new AbortController();setLoading(true);setError('');
    void emailApi.state(controller.signal).then(value=>{if(!controller.signal.aborted)setState(value);})
      .catch(error=>{if(!controller.signal.aborted)setError(error instanceof Error?error.message:'暂时无法读取邮箱状态。');}).finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    return()=>controller.abort();
  },[revision]);
  useEffect(()=>{
    const pending=state?.pending;const remaining=pending?Date.parse(pending.expires_at)-Date.now():0;
    if(busy||loading||disabled||!state?.delivery_configured||!pending||!['QUEUED','SENDING','SENT'].includes(pending.status)||!(remaining>0))return;
    const timer=setTimeout(()=>setRevision(value=>value+1),Math.min(5000,remaining));return()=>clearTimeout(timer);
  },[state,busy,loading,disabled]);
  useEffect(()=>{
    const refresh=()=>{if(!busy&&!disabled)setRevision(value=>value+1);};window.addEventListener('focus',refresh);
    return()=>window.removeEventListener('focus',refresh);
  },[busy,disabled]);
  const submit=async()=>{
    setError('');setNotice('');if(!emailAddressSchema.safeParse(email.trim()).success){setError('请填写有效的邮箱地址。');return;}
    if(!password){setError('请填写当前密码。');return;}
    action.current?.abort();const controller=new AbortController();action.current=controller;setBusy(true);
    try{
      const result=await emailApi.bind(email.trim(),password,controller.signal);if(controller.signal.aborted)return;
      setState(current=>current?{...current,pending:result.pending}:current);setNotice(result.message);setEmail('');setPassword('');
    }catch(error){if(!controller.signal.aborted){setError(error instanceof Error?error.message:'暂时无法申请绑定邮箱。');setPassword('');}}
    finally{if(!controller.signal.aborted)setBusy(false);}
  };
  const locked=disabled||busy||loading||!state?.delivery_configured;
  return <section className="mt-7 border-t border-slate-100 pt-5" aria-label="找回邮箱设置"><div className="flex flex-wrap items-center justify-between gap-2"><h3 className="text-sm font-semibold text-slate-800">找回邮箱</h3><button type="button" className="button-quiet !py-1 !text-[10px]" disabled={disabled||busy||loading} onClick={()=>setRevision(value=>value+1)}>刷新邮箱状态</button></div>
    <p className="mt-2 text-xs leading-6 text-slate-500">验证邮箱后，忘记密码时可申请重置链接。</p>
    {loading&&<p role="status" className="mt-3 text-xs text-slate-400">正在读取邮箱状态…</p>}
    {state&&<div className="mt-3 rounded-xl bg-slate-50 p-4 text-xs leading-6"><p className="text-slate-600">{state.email_verified&&state.email?<><span className="font-medium">已验证邮箱：</span><span className="break-all">{state.email}</span></>:'尚未绑定已验证邮箱'}</p>{state.pending&&<p className="mt-2 text-slate-500">{state.pending.masked_email} · {pendingLabel(state.pending.status,state.pending.expires_at)}<span className="mt-1 block text-[10px] text-slate-400">链接有效期至 {new Date(state.pending.expires_at).toLocaleString('zh-CN')}</span></p>}</div>}
    {state&&!state.delivery_configured&&<p role="status" className="mt-3 rounded-lg bg-amber-50 px-3 py-2 text-xs leading-6 text-amber-800">网站尚未启用邮件发送，暂时不能发送验证或重置邮件。请联系管理员配置后再使用。</p>}
    <form className="mt-4 max-w-md space-y-4" onSubmit={event=>{event.preventDefault();if(!locked)void submit();}}><label className="block text-xs text-slate-500">{state?.email_verified?'新的找回邮箱':'找回邮箱'}<input type="email" className="field mt-2" name="recovery_email" aria-label="找回邮箱地址" autoComplete="email" maxLength={254} required disabled={locked} value={email} onChange={event=>setEmail(event.target.value)} placeholder="填写你能正常收信的邮箱"/></label><label className="block text-xs text-slate-500">验证当前密码<input type="password" className="field mt-2" name="email_current_password" aria-label="绑定邮箱的当前密码" autoComplete="current-password" maxLength={128} required disabled={locked} value={password} onChange={event=>setPassword(event.target.value)}/></label>
      {error&&<p role="alert" className="text-xs leading-6 text-red-700">{error}</p>}{notice&&<p role="status" className="text-xs leading-6 text-blue-700">{notice}</p>}
      <button type="submit" className="button-primary" disabled={locked||!email.trim()||!password}>{busy?'正在申请…':'发送邮箱验证链接'}</button>
      <p className="text-[10px] leading-6 text-slate-400">需打开邮件链接并点击确认，邮箱验证后才可用于找回密码。</p>
    </form>
  </section>;
}
