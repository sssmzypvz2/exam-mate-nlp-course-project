import { useEffect,useRef,useState } from 'react';
import { emailApi,validEmailToken } from '../emailApi';

interface EmailActionPageProps {action:'verify-email'|'reset-password'|'invalid';token:string;onBack:()=>void;onComplete?:()=>void}
export function EmailActionPage(props:EmailActionPageProps){return <EmailActionForm key={`${props.action}:${props.token}`} {...props}/>;}
function EmailActionForm({action,token,onBack,onComplete}:EmailActionPageProps){
  const [password,setPassword]=useState('');const [repeat,setRepeat]=useState('');const [error,setError]=useState('');const [notice,setNotice]=useState('');const [busy,setBusy]=useState(false);const [complete,setComplete]=useState(false);
  const controller=useRef<AbortController|null>(null);const onCompleteRef=useRef(onComplete);onCompleteRef.current=onComplete;
  useEffect(()=>{
    const url=new URL(window.location.href);url.searchParams.delete('token');url.searchParams.delete('auth_action');
    const fragment=url.hash.slice(1);const clean=fragment.split('&').filter(part=>{
      const separator=part.indexOf('=');if(separator<0)return true;
      try{return decodeURIComponent(part.slice(0,separator).replace(/\+/g,' '))!=='token';}catch{return true;}
    }).join('&');
    if(clean!==fragment)url.hash=clean;
    history.replaceState(history.state,'',url.pathname+url.search+url.hash);
    return()=>controller.current?.abort();
  },[]);
  const valid=action!=='invalid'&&validEmailToken(token);
  const submit=async()=>{
    if(!valid||busy||complete)return;setError('');
    if(action==='reset-password'){
      if(password.length<10||password.length>128){setError('新密码需要 10–128 位。');return;}
      if(password!==repeat){setError('两次输入的新密码不一致。');return;}
    }
    controller.current?.abort();const next=new AbortController();controller.current=next;setBusy(true);
    try{
      const result=await (action==='verify-email'?emailApi.verify(token,next.signal):emailApi.reset(token,password,next.signal));
      if(next.signal.aborted)return;setNotice(result.message);setComplete(true);setPassword('');setRepeat('');onCompleteRef.current?.();
    }catch(error){if(!next.signal.aborted)setError(error instanceof Error?error.message:'操作未完成，请重新申请邮件后再试。');}
    finally{if(!next.signal.aborted)setBusy(false);}
  };
  return <main className="min-h-screen bg-[#f8fafb] px-5 py-14 text-slate-700"><section className="mx-auto max-w-lg rounded-2xl border border-slate-200 bg-white p-6 sm:p-8" aria-label="邮箱账号操作"><p className="eyebrow">ACCOUNT & SECURITY</p><h1 className="mt-3 text-2xl font-semibold text-slate-900">{action==='invalid'?'邮箱链接无效':action==='verify-email'?'确认绑定邮箱':'重置账号密码'}</h1>
    {!valid?<p role="alert" className="mt-5 rounded-xl bg-amber-50 p-4 text-sm leading-7 text-amber-800">这个链接无效或内容不完整，请重新申请邮件。</p>:complete?<div className="mt-5"><p role="status" className="text-sm leading-7 text-blue-700">{notice}</p><p className="mt-3 text-xs leading-6 text-slate-500">{action==='reset-password'?'密码重置完成，请使用新密码重新登录。':'邮箱验证完成，可返回网站继续使用。'}</p></div>:<form className="mt-5 space-y-4" onSubmit={event=>{event.preventDefault();void submit();}}>{action==='verify-email'?<p className="text-sm leading-7 text-slate-500">点击下方按钮，确认将这封邮件对应的邮箱绑定到申请账号。</p>:<><label className="block text-xs text-slate-500">新密码<input type="password" className="field mt-2" aria-label="重置的新密码" autoComplete="new-password" minLength={10} maxLength={128} required disabled={busy} value={password} onChange={event=>setPassword(event.target.value)}/></label><label className="block text-xs text-slate-500">再次输入新密码<input type="password" className="field mt-2" aria-label="再次输入重置的新密码" autoComplete="new-password" minLength={10} maxLength={128} required disabled={busy} value={repeat} onChange={event=>setRepeat(event.target.value)}/></label><p className="text-[10px] leading-6 text-slate-400">10–128 位。重置后需重新登录。</p></>}{error&&<p role="alert" className="text-xs leading-6 text-red-700">{error}</p>}<button type="submit" className="button-primary min-h-11 w-full" disabled={busy||(action==='reset-password'&&(!password||!repeat))}>{busy?'正在保存…':action==='verify-email'?'确认绑定邮箱':'确认重置密码'}</button></form>}
    <button type="button" className="button-secondary mt-5 w-full" onClick={onBack}>{complete&&action==='reset-password'?'返回登录':'返回网站'}</button>
  </section></main>;
}
