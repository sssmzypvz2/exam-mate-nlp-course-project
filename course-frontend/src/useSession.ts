import { useCallback, useEffect, useRef, useState } from 'react';
import { invalidateSessionContext, sessionApi } from './api';
import type { Session } from './types';

const empty: Session = {authenticated: false, user: null, registration_enabled: false, account_auth_enabled: true};
const sessionSignal = 'course-scope.session-change.v1';
function publishSessionChange() {
  try {localStorage.setItem(sessionSignal, crypto.randomUUID());} catch { /* Cross-tab synchronization is optional when storage is unavailable. */ }
}
export function useSession(available = true) {
  const [session, setSession] = useState<Session>(empty);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const locked = useRef(false);
  const generation = useRef(0);
  const check = useCallback(async () => {
    if (!available) {setLoading(false); return;}
    const request = ++generation.current;
    setLoading(true); setError('');
    try {const result = await sessionApi.read(); if (request === generation.current) setSession(result);}
    catch (cause) {if (request === generation.current) {setSession(empty); setError(cause instanceof Error ? cause.message : '登录状态暂时无法读取。');}}
    finally {if (request === generation.current) setLoading(false);}
  }, [available]);
  useEffect(() => {void check(); const expired = () => {generation.current += 1; setLoading(false); setSession(current => ({...empty, registration_enabled: current.registration_enabled})); setError('登录已过期，请重新登录。'); publishSessionChange();};
    const external = (event: StorageEvent) => {if (event.key === sessionSignal) {invalidateSessionContext(); setSession(current => ({...empty, registration_enabled: current.registration_enabled})); void check();}};
    window.addEventListener('session-expired', expired); window.addEventListener('storage', external);
    return () => {window.removeEventListener('session-expired', expired); window.removeEventListener('storage', external);};
  }, [check]);
  async function authenticate(task: () => Promise<Session>) {
    if (locked.current) return false;
    const request = ++generation.current; setLoading(false);
    locked.current = true; setBusy(true); setError('');
    try {const result = await task(); if (request !== generation.current) {await check(); return false;} if (!result.authenticated || !result.user) throw new Error('登录未通过验证。'); setSession(result); publishSessionChange(); return true;}
    catch (cause) {setError(cause instanceof Error ? cause.message : '操作失败，请稍后重试。'); return false;}
    finally {locked.current = false; setBusy(false);}
  }
  async function logout(all = false) {
    if (locked.current) return false;
    generation.current += 1; setLoading(false);
    locked.current = true; setBusy(true); setError('');
    try {if (all) await sessionApi.logoutAll(); else await sessionApi.logout(); setSession(current => ({...empty, registration_enabled: current.registration_enabled})); publishSessionChange(); return true;}
    catch (cause) {setError(cause instanceof Error ? cause.message : '退出失败，请重试。'); return false;}
    finally {locked.current = false; setBusy(false);}
  }
  return {...session, loading, busy, error, login: (username: string, password: string) => authenticate(() => sessionApi.login(username.trim(), password)),
    register: (username: string, password: string, name: string) => authenticate(() => sessionApi.register(username.trim(), password, name.trim() || username.trim())),
    changePassword: (current: string, next: string) => authenticate(() => sessionApi.changePassword(current, next)), logout, check};
}
