import { useState } from 'react';
import type { useSession } from '../useSession';
import { EmailBinding } from './EmailBinding';

export function AccountPanel({session}: {session: ReturnType<typeof useSession>}) {
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const [repeat, setRepeat] = useState('');
  const [notice, setNotice] = useState('');
  const user = session.user;
  return <section className="account-panel rounded-2xl border border-slate-200 bg-white p-5 sm:p-7">
    <span className="eyebrow">ACCOUNT & SECURITY</span><h2 className="mt-2 text-xl font-semibold text-slate-900">账号与安全</h2>
    <div className="mt-5 grid gap-4 rounded-xl bg-slate-50 p-4 sm:grid-cols-3">{[['用户名', user?.username], ['显示名称', user?.display_name], ['角色', user?.role === 'ADMIN' ? '管理员' : '普通用户']].map(([title,value]) => <div key={title}><p className="text-[11px] text-slate-400">{title}</p><p className="mt-2 break-words text-sm font-medium text-slate-700">{value}</p></div>)}</div>
    {user?.must_change_password && <p role="alert" className="mt-5 rounded-xl border border-amber-200 bg-amber-50 p-4 text-xs leading-6 text-amber-800">请先修改初始密码，再进入课程工作台。修改后，其他已登录会话将自动退出。</p>}
    <form className="mt-6 max-w-md space-y-4" onSubmit={async event => {event.preventDefault(); setNotice(''); if (next !== repeat) {setNotice('两次输入的新密码不一致。'); return;} if (next === current) {setNotice('请使用与原密码不同的新密码。'); return;} if (await session.changePassword(current, next)) {setCurrent(''); setNext(''); setRepeat(''); setNotice('密码已更新，其他会话已失效。');}}}>
      <h3 className="text-sm font-semibold text-slate-800">修改密码</h3>
      <label className="block text-xs text-slate-500">当前密码<input className="field mt-2" type="password" name="current_password" autoComplete="current-password" required maxLength={128} disabled={session.busy} value={current} onChange={event => setCurrent(event.target.value)} /></label>
      <label className="block text-xs text-slate-500">新密码<input className="field mt-2" type="password" name="new_password" autoComplete="new-password" required minLength={10} maxLength={128} disabled={session.busy} value={next} onChange={event => setNext(event.target.value)} /><span className="mt-1 block text-[10px] text-slate-400">10–128 位，请使用独立密码。</span></label>
      <label className="block text-xs text-slate-500">再次输入新密码<input className="field mt-2" type="password" name="confirm_password" autoComplete="new-password" required minLength={10} maxLength={128} disabled={session.busy} value={repeat} onChange={event => setRepeat(event.target.value)} /></label>
      {notice && <p role="status" className="text-xs leading-6 text-blue-700">{notice}</p>}{session.error && <p role="alert" className="text-xs leading-6 text-red-700">{session.error}</p>}
      <button className="button-primary" disabled={session.busy}>{session.busy ? '正在保存…' : '更新密码'}</button>
    </form>
    {user&&<EmailBinding userId={user.id} disabled={session.busy} requirePasswordChange={user.must_change_password}/>}
    <div className="mt-7 border-t border-slate-100 pt-5"><h3 className="text-sm font-semibold text-slate-800">登录会话</h3><p className="mt-2 text-xs leading-6 text-slate-500">在其他设备使用过账号，可以一并退出所有设备，随后重新登录。</p><button className="button-secondary mt-3" disabled={session.busy} onClick={() => void session.logout(true)}>退出所有设备</button></div>
  </section>;
}
