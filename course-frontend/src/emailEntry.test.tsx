// @vitest-environment jsdom
import { cleanup,fireEvent,render,screen,waitFor } from '@testing-library/react';
import { afterEach,beforeEach,expect,it,vi } from 'vitest';
import RealApp from './RealApp';
import { emailApi } from './emailApi';

const session=vi.hoisted(()=>({authenticated:false,user:null,registration_enabled:true,account_auth_enabled:true,loading:false,busy:false,error:'',check:vi.fn(),login:vi.fn(),register:vi.fn(),logout:vi.fn(),changePassword:vi.fn()}));
vi.mock('./useSession',()=>({useSession:()=>session}));
const token='synthetic_email_token_for_navigation_test_123456';
beforeEach(()=>{vi.clearAllMocks();window.history.replaceState(null,'','/');});
afterEach(()=>{cleanup();vi.restoreAllMocks();});

it('opens the email fragment before login, scrubs the token, and consumes it only on confirmation',async()=>{
  window.history.replaceState(null,'',`/?auth_action=verify-email#token=${token}`);
  const verify=vi.spyOn(emailApi,'verify').mockResolvedValue({message:'邮箱已验证并绑定。',email_verified:true});
  render(<RealApp/>);
  expect(screen.getByRole('heading',{name:'确认绑定邮箱'})).toBeTruthy();
  expect(window.location.href).not.toContain(token);expect(window.location.search).not.toContain('auth_action');
  expect(verify).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button',{name:'确认绑定邮箱'}));
  await screen.findByText('邮箱已验证并绑定。');
  expect(verify).toHaveBeenCalledWith(token,expect.any(AbortSignal));
  expect(session.check).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button',{name:'返回网站'}));
  expect(screen.getByRole('heading',{name:'欢迎回来'})).toBeTruthy();
});

it('rejects ambiguous query plus fragment tokens without sending a verification request',()=>{
  window.history.replaceState(null,'',`/?auth_action=verify-email&token=${token}#token=${token}`);
  const verify=vi.spyOn(emailApi,'verify');render(<RealApp/>);
  expect(screen.getByRole('alert').textContent).toContain('链接无效');
  expect(window.location.href).not.toContain(token);expect(verify).not.toHaveBeenCalled();
});

it('clears tokens from a malformed action instead of exposing them on the home page',()=>{
  window.history.replaceState(null,'',`/?auth_action=other-action&token=${token}#token=${token}`);
  const verify=vi.spyOn(emailApi,'verify');const reset=vi.spyOn(emailApi,'reset');render(<RealApp/>);
  expect(screen.getByRole('heading',{name:'邮箱链接无效'})).toBeTruthy();
  expect(window.location.href).not.toContain(token);expect(verify).not.toHaveBeenCalled();expect(reset).not.toHaveBeenCalled();
});

it('accepts a legacy reset link, checks matching passwords, and returns directly to login',async()=>{
  window.history.replaceState(null,'',`/?auth_action=reset-password&token=${token}`);
  const reset=vi.spyOn(emailApi,'reset').mockResolvedValue({message:'密码已重设，请重新登录。'});
  render(<RealApp/>);expect(window.location.search).not.toContain('token');
  fireEvent.change(screen.getByLabelText('重置的新密码'),{target:{value:'synthetic-new-password'}});
  fireEvent.change(screen.getByLabelText('再次输入重置的新密码'),{target:{value:'synthetic-other-password'}});
  fireEvent.click(screen.getByRole('button',{name:'确认重置密码'}));
  expect(screen.getByRole('alert').textContent).toContain('不一致');expect(reset).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText('再次输入重置的新密码'),{target:{value:'synthetic-new-password'}});
  fireEvent.click(screen.getByRole('button',{name:'确认重置密码'}));
  await waitFor(()=>expect(reset).toHaveBeenCalledWith(token,'synthetic-new-password',expect.any(AbortSignal)));
  await screen.findByRole('button',{name:'返回登录'});expect(session.login).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button',{name:'返回登录'}));
  expect(screen.getByRole('heading',{name:'欢迎回来'})).toBeTruthy();
});
