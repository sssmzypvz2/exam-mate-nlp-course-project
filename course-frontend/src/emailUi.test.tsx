// @vitest-environment jsdom
import { act,cleanup,fireEvent,render,screen,waitFor } from '@testing-library/react';
import { afterAll,afterEach,beforeAll,beforeEach,describe,expect,it,vi } from 'vitest';
import { EmailBinding } from './components/EmailBinding';
import { EmailActionPage } from './components/EmailActionPage';
import { Home } from './components/Home';
import { emailApi } from './emailApi';
import type { EmailState } from './emailApi';
import type { useSession } from './useSession';
import { sessionApi } from './api';

const token='A'.repeat(43);const back=vi.fn();const complete=vi.fn();
const unbound:EmailState={email:null,email_verified:false,pending:null,delivery_configured:true};
const pending={masked_email:'s***@example.com',status:'QUEUED',expires_at:'2026-10-18T04:00:00Z'};
const generic='若该邮箱已验证绑定且邮件服务可用，你将收到重置链接。';
const scrollDescriptor=Object.getOwnPropertyDescriptor(HTMLElement.prototype,'scrollIntoView');
beforeAll(()=>Object.defineProperty(HTMLElement.prototype,'scrollIntoView',{configurable:true,value:vi.fn()}));
afterAll(()=>{if(scrollDescriptor)Object.defineProperty(HTMLElement.prototype,'scrollIntoView',scrollDescriptor);else delete (HTMLElement.prototype as unknown as Record<string,unknown>).scrollIntoView;});
beforeEach(()=>{
  localStorage.clear();history.replaceState(null,'','/');back.mockReset();complete.mockReset();
  vi.spyOn(emailApi,'state').mockResolvedValue(unbound);vi.spyOn(emailApi,'bind').mockResolvedValue({message:'验证申请已进入发送队列，请在邮件中确认。',pending});
  vi.spyOn(emailApi,'verify').mockResolvedValue({message:'邮箱验证完成。',email_verified:true});vi.spyOn(emailApi,'reset').mockResolvedValue({message:'密码已重置。'});vi.spyOn(emailApi,'forgot').mockResolvedValue({message:generic});vi.spyOn(sessionApi,'login');
});
afterEach(()=>{cleanup();vi.useRealTimers();vi.restoreAllMocks();});
describe('recovery email binding',()=>{
  it('shows disabled delivery honestly and never submits a binding request',async()=>{
    vi.mocked(emailApi.state).mockResolvedValue({...unbound,delivery_configured:false});render(<EmailBinding userId="u1"/>);
    await screen.findByText('网站尚未启用邮件发送，暂时不能发送验证或重置邮件。请联系管理员配置后再使用。');
    expect(screen.getByRole('button',{name:'发送邮箱验证链接'}).hasAttribute('disabled')).toBe(true);expect(emailApi.bind).not.toHaveBeenCalled();expect(screen.queryByText('邮箱验证完成。')).toBeNull();
  });
  it('requires current password and keeps a queued email distinct from verified binding',async()=>{
    vi.spyOn(Date,'now').mockReturnValue(Date.parse('2026-10-17T04:00:00Z'));
    render(<EmailBinding userId="u1"/>);await screen.findByText('尚未绑定已验证邮箱');
    fireEvent.change(screen.getByLabelText('找回邮箱地址'),{target:{value:'student@example.com'}});fireEvent.change(screen.getByLabelText('绑定邮箱的当前密码'),{target:{value:'current-password'}});
    fireEvent.click(screen.getByRole('button',{name:'发送邮箱验证链接'}));await screen.findByText('验证申请已进入发送队列，请在邮件中确认。');
    expect(emailApi.bind).toHaveBeenCalledWith('student@example.com','current-password',expect.any(AbortSignal));expect(screen.getByText('尚未绑定已验证邮箱')).toBeTruthy();
    expect(screen.getByText(/s\*\*\*@example\.com · 验证邮件正在等待发送/)).toBeTruthy();expect((screen.getByLabelText('绑定邮箱的当前密码') as HTMLInputElement).value).toBe('');
    expect(localStorage.length).toBe(0);
  });
  it('discards a previous account email response after switching user',async()=>{
    let release!:(value:EmailState)=>void;vi.mocked(emailApi.state).mockImplementationOnce(()=>new Promise(resolve=>{release=resolve;})).mockResolvedValueOnce({...unbound,email:'new@example.com',email_verified:true});
    const view=render(<EmailBinding userId="old-user"/>);view.rerender(<EmailBinding userId="new-user"/>);await screen.findByText('new@example.com');
    await act(async()=>{release({...unbound,email:'old-private@example.com',email_verified:true});});expect(screen.queryByText('old-private@example.com')).toBeNull();
  });
  it('blocks email changes before the required initial password change',()=>{
    render(<EmailBinding userId="u1" requirePasswordChange/>);expect(screen.getByText('修改初始密码后，可以绑定用于找回账号的邮箱。')).toBeTruthy();expect(emailApi.state).not.toHaveBeenCalled();expect(emailApi.bind).not.toHaveBeenCalled();
  });
  it('refreshes queued and sent requests until verification finishes, then stops polling',async()=>{
    vi.useFakeTimers();vi.setSystemTime(new Date('2026-10-17T04:00:00Z'));
    vi.mocked(emailApi.state).mockResolvedValueOnce({...unbound,pending}).mockResolvedValueOnce({...unbound,pending:{...pending,status:'SENT'}}).mockResolvedValueOnce({...unbound,email:'student@example.com',email_verified:true});
    render(<EmailBinding userId="u1"/>);await act(async()=>{});
    await act(async()=>{await vi.advanceTimersByTimeAsync(5000);});expect(screen.getByText(/验证邮件已提交发送，请在邮箱中确认/)).toBeTruthy();
    await act(async()=>{await vi.advanceTimersByTimeAsync(5000);});expect(screen.getByText('student@example.com')).toBeTruthy();
    await act(async()=>{await vi.advanceTimersByTimeAsync(20000);});expect(emailApi.state).toHaveBeenCalledTimes(3);
  });
  it('stops on failure or expiry but refreshes when returning from an email window',async()=>{
    vi.useFakeTimers();vi.setSystemTime(new Date('2026-10-17T04:00:00Z'));vi.mocked(emailApi.state).mockResolvedValueOnce({...unbound,pending:{...pending,status:'FAILED'}}).mockResolvedValueOnce({...unbound,email:'verified@example.com',email_verified:true});
    render(<EmailBinding userId="u1"/>);await act(async()=>{});await act(async()=>{await vi.advanceTimersByTimeAsync(20000);});expect(emailApi.state).toHaveBeenCalledTimes(1);
    fireEvent.focus(window);await act(async()=>{});expect(screen.getByText('verified@example.com')).toBeTruthy();expect(emailApi.state).toHaveBeenCalledTimes(2);
  });
  it('does not poll an already expired pending link',async()=>{
    vi.useFakeTimers();vi.setSystemTime(new Date('2026-10-19T04:00:00Z'));vi.mocked(emailApi.state).mockResolvedValue({...unbound,pending});
    render(<EmailBinding userId="u1"/>);await act(async()=>{});expect(screen.getByText(/验证链接已过期，请重新申请/)).toBeTruthy();
    await act(async()=>{await vi.advanceTimersByTimeAsync(20000);});expect(emailApi.state).toHaveBeenCalledTimes(1);
  });
});
describe('email action links',()=>{
  it('clears sensitive URL fields and waits for explicit confirmation before consuming a verification token',async()=>{
    history.replaceState(null,'',`/?workspace=1&auth_action=verify-email&token=${token}`);
    render(<EmailActionPage action="verify-email" token={token} onBack={back} onComplete={complete}/>);
    expect(location.search).toBe('?workspace=1');expect(document.body.textContent).not.toContain(token);expect(localStorage.length).toBe(0);expect(emailApi.verify).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button',{name:'确认绑定邮箱'}));await screen.findByText('邮箱验证完成。');
    expect(emailApi.verify).toHaveBeenCalledWith(token,expect.any(AbortSignal));expect(complete).toHaveBeenCalledOnce();expect(screen.queryByRole('button',{name:'确认绑定邮箱'})).toBeNull();
  });
  it('clears a fragment token while preserving unrelated fragment parameters and ordinary anchors',()=>{
    history.replaceState(null,'',`/?auth_action=verify-email&workspace=1#token=${token}&section=account`);
    const first=render(<EmailActionPage action="verify-email" token={token} onBack={back}/>);
    expect(location.search).toBe('?workspace=1');expect(location.hash).toBe('#section=account');expect(emailApi.verify).not.toHaveBeenCalled();first.unmount();
    history.replaceState(null,'',`/?auth_action=verify-email#ordinary-anchor`);render(<EmailActionPage action="verify-email" token={token} onBack={back}/>);
    expect(location.hash).toBe('#ordinary-anchor');expect(location.href).not.toContain(token);expect(localStorage.length).toBe(0);
  });
  it('still clears every sensitive URL field when the router rejects conflicting query and fragment tokens',()=>{
    history.replaceState(null,'',`/?auth_action=verify-email&token=${token}#token=${'B'.repeat(43)}&token=${token}&section=account`);
    render(<EmailActionPage action="verify-email" token="" onBack={back}/>);
    expect(screen.getByRole('alert').textContent).toContain('链接无效');expect(location.search).toBe('');expect(location.hash).toBe('#section=account');
    expect(emailApi.verify).not.toHaveBeenCalled();expect(emailApi.reset).not.toHaveBeenCalled();
  });
  it('checks both new passwords and never signs in automatically after reset',async()=>{
    render(<EmailActionPage action="reset-password" token={token} onBack={back} onComplete={complete}/>);
    fireEvent.change(screen.getByLabelText('重置的新密码'),{target:{value:'new-password-123'}});fireEvent.change(screen.getByLabelText('再次输入重置的新密码'),{target:{value:'different-password'}});
    fireEvent.click(screen.getByRole('button',{name:'确认重置密码'}));await screen.findByText('两次输入的新密码不一致。');expect(emailApi.reset).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText('再次输入重置的新密码'),{target:{value:'new-password-123'}});fireEvent.click(screen.getByRole('button',{name:'确认重置密码'}));await screen.findByText('密码已重置。');
    expect(emailApi.reset).toHaveBeenCalledWith(token,'new-password-123',expect.any(AbortSignal));expect(sessionApi.login).not.toHaveBeenCalled();fireEvent.click(screen.getByRole('button',{name:'返回登录'}));expect(back).toHaveBeenCalledOnce();
  });
  it('explains a missing or malformed token without any verification or reset request',()=>{
    render(<EmailActionPage action="verify-email" token="bad" onBack={back}/>);expect(screen.getByRole('alert').textContent).toContain('链接无效或内容不完整');expect(emailApi.verify).not.toHaveBeenCalled();expect(emailApi.reset).not.toHaveBeenCalled();
  });
  it('clears a rejected action link without submitting even a well-formed token',()=>{
    history.replaceState(null,'',`/?auth_action=unknown&auth_action=verify-email&token=${token}#token=${token}&section=account`);
    render(<EmailActionPage action="invalid" token={token} onBack={back}/>);
    expect(screen.getByRole('heading',{name:'邮箱链接无效'})).toBeTruthy();expect(screen.getByRole('alert').textContent).toContain('链接无效');
    expect(location.search).toBe('');expect(location.hash).toBe('#section=account');expect(emailApi.verify).not.toHaveBeenCalled();expect(emailApi.reset).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button',{name:'返回网站'}));expect(back).toHaveBeenCalledOnce();
  });
  it('ignores an action response arriving after the link page has been closed',async()=>{
    let release!:(value:{message:string;email_verified:true})=>void;vi.mocked(emailApi.verify).mockImplementationOnce(()=>new Promise(resolve=>{release=resolve;}));
    const view=render(<EmailActionPage action="verify-email" token={token} onBack={back} onComplete={complete}/>);fireEvent.click(screen.getByRole('button',{name:'确认绑定邮箱'}));view.unmount();
    await act(async()=>{release({message:'邮箱验证完成。',email_verified:true});});expect(complete).not.toHaveBeenCalled();
  });
});
describe('forgotten password entry',()=>{
  it('can open the login form immediately after returning from an email action link',()=>{
    const session={authenticated:false,user:null,registration_enabled:false,account_auth_enabled:true,loading:false,busy:false,error:'',login:vi.fn(),register:vi.fn(),changePassword:vi.fn(),logout:vi.fn(),check:vi.fn()} as ReturnType<typeof useSession>;
    render(<Home session={session} demoOnly={false} initialLoginOpen onDemo={vi.fn()} onWorkspace={vi.fn()}/>);
    expect(screen.getByLabelText('用户名')).toBeTruthy();expect(screen.getByRole('button',{name:'忘记密码'})).toBeTruthy();
  });
  it('offers recovery from login, uses the neutral server message and returns to a clean login form',async()=>{
    const session={authenticated:false,user:null,registration_enabled:true,account_auth_enabled:true,loading:false,busy:false,error:'',login:vi.fn(),register:vi.fn(),changePassword:vi.fn(),logout:vi.fn(),check:vi.fn()} as ReturnType<typeof useSession>;
    render(<Home session={session} demoOnly={false} onDemo={vi.fn()} onWorkspace={vi.fn()}/>);fireEvent.click(screen.getByRole('button',{name:'登录 / 注册 →'}));
    fireEvent.change(screen.getByLabelText('密码'),{target:{value:'old-unsent-password'}});fireEvent.click(screen.getByRole('button',{name:'忘记密码'}));
    fireEvent.change(screen.getByLabelText('找回密码的邮箱'),{target:{value:'student@example.com'}});fireEvent.click(screen.getByRole('button',{name:'申请密码重置邮件'}));await screen.findByText(generic);
    expect(emailApi.forgot).toHaveBeenCalledWith('student@example.com',expect.any(AbortSignal));expect(screen.queryByText('邮件已发送')).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'返回登录'}));expect((screen.getByLabelText('密码') as HTMLInputElement).value).toBe('');expect(screen.queryByLabelText('找回密码的邮箱')).toBeNull();expect(localStorage.length).toBe(0);
  });
});
