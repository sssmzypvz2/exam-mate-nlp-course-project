// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Home } from './components/Home';
import { emailApi } from './emailApi';
import type { useSession } from './useSession';

afterEach(() => {cleanup(); vi.restoreAllMocks();});
function setup(overrides: Partial<ReturnType<typeof useSession>> = {}, demoOnly = false, initialLoginOpen = false) {
  const session = {authenticated: false, user: null, registration_enabled: true, account_auth_enabled: true,
    loading: false, busy: false, error: '', login: vi.fn().mockResolvedValue(true), register: vi.fn().mockResolvedValue(true),
    changePassword: vi.fn(), logout: vi.fn(), check: vi.fn(), ...overrides} as ReturnType<typeof useSession>;
  const onWorkspace = vi.fn(), onDemo = vi.fn();
  return {session, onWorkspace, onDemo, ...render(<Home session={session} demoOnly={demoOnly} initialLoginOpen={initialLoginOpen} onDemo={onDemo} onWorkspace={onWorkspace}/>)};
}

describe('home preview interactions stay inside the example', () => {
  it('switches material, scope and practice examples with buttons and keyboard without invoking account or recovery services', () => {
    const forgot = vi.spyOn(emailApi, 'forgot');
    const {session, onWorkspace, onDemo} = setup();
    fireEvent.click(screen.getByRole('tab', {name: '资料'}));
    expect(screen.getByRole('tabpanel').textContent).toContain('lecture_01');
    expect(screen.getByRole('tab', {name: '资料'}).getAttribute('aria-selected')).toBe('true');
    fireEvent.keyDown(screen.getByRole('tab', {name: '资料'}), {key: 'ArrowRight'});
    expect(screen.getByRole('tab', {name: '范围'}).getAttribute('aria-selected')).toBe('true');
    fireEvent.click(screen.getByRole('button', {name: '不确定', exact: true}));
    expect(screen.getByRole('status').textContent).toContain('保留未知，不当作没有讲');
    fireEvent.click(screen.getByRole('button', {name: '没有讲', exact: true}));
    expect(screen.getByRole('button', {name: '没有讲', exact: true}).getAttribute('aria-pressed')).toBe('true');
    fireEvent.click(screen.getByRole('tab', {name: '练习'}));
    fireEvent.click(screen.getByRole('button', {name: '查看示例解答'}));
    expect(screen.getByRole('status').textContent).toContain('B. 栈');
    fireEvent.click(screen.getByRole('button', {name: '收起示例解答'}));
    expect(screen.queryByRole('status')).toBeNull();
    expect(forgot).not.toHaveBeenCalled(); expect(session.login).not.toHaveBeenCalled();
    expect(session.register).not.toHaveBeenCalled(); expect(onWorkspace).not.toHaveBeenCalled(); expect(onDemo).not.toHaveBeenCalled();
  });

  it('takes local-preview visitors into the demo and signed-in visitors into their workspace', () => {
    const first = setup({}, true);
    fireEvent.click(screen.getByRole('button', {name: '进入本地试用 →'}));
    expect(first.onDemo).toHaveBeenCalledOnce(); expect(screen.queryByRole('dialog')).toBeNull(); first.unmount();
    const signedIn = setup({authenticated: true});
    fireEvent.click(screen.getByRole('button', {name: '进入工作台 →'}));
    expect(signedIn.onWorkspace).toHaveBeenCalledOnce(); expect(screen.queryByRole('dialog')).toBeNull();
  });
});

describe('home account modal preserves account flows', () => {
  it('opens a single login dialog, traps focus, closes with Escape and restores its trigger', () => {
    setup(); const trigger = screen.getByRole('button', {name: '登录 / 注册 →'}); trigger.focus(); fireEvent.click(trigger);
    const modal = screen.getByRole('dialog', {name: '欢迎回来'}); expect(screen.getAllByRole('heading', {name: '欢迎回来'})).toHaveLength(1);
    expect(document.activeElement).toBe(screen.getByLabelText('用户名'));
    const first = within(modal).getByRole('button', {name: '关闭登录窗口'});
    const last = within(modal).getByRole('button', {name: '忘记密码'});
    first.focus(); fireEvent.keyDown(document, {key: 'Tab', shiftKey: true}); expect(document.activeElement).toBe(last);
    fireEvent.keyDown(document, {key: 'Tab'}); expect(document.activeElement).toBe(first);
    fireEvent.change(screen.getByLabelText('密码'), {target: {value: 'unsent-password'}});
    fireEvent.keyDown(document, {key: 'Escape'}); expect(screen.queryByRole('dialog')).toBeNull(); expect(document.activeElement).toBe(trigger);
    fireEvent.click(trigger); expect((screen.getByLabelText('密码') as HTMLInputElement).value).toBe('');
    fireEvent.click(screen.getByRole('button', {name: '关闭登录窗口'})); expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('keeps the existing login and registration arguments and only enters after success', async () => {
    const login = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    const {session, onWorkspace} = setup({login, error: '账号或密码不正确。'}, false, true);
    expect(screen.getByRole('alert').textContent).toBe('账号或密码不正确。');
    fireEvent.change(screen.getByLabelText('用户名'), {target: {value: 'student_1'}});
    fireEvent.change(screen.getByLabelText('密码'), {target: {value: 'test-password'}});
    fireEvent.click(screen.getByRole('button', {name: '登录工作台'}));
    await waitFor(() => expect(login).toHaveBeenCalledWith('student_1', 'test-password'));
    expect(onWorkspace).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', {name: '没有账号？注册'}));
    expect((screen.getByLabelText('密码') as HTMLInputElement).value).toBe('');
    fireEvent.change(screen.getByLabelText('显示名称'), {target: {value: '小同学'}});
    fireEvent.change(screen.getByLabelText('密码'), {target: {value: 'new-test-password'}});
    fireEvent.click(screen.getByRole('button', {name: '注册并进入工作台'}));
    await waitFor(() => expect(onWorkspace).toHaveBeenCalledOnce());
    expect(session.register).toHaveBeenCalledWith('student_1', 'new-test-password', '小同学');
  });

  it('does not dismiss or submit again while the account request is busy', () => {
    const {session} = setup({busy: true}, false, true);
    fireEvent.keyDown(document, {key: 'Escape'}); expect(screen.getByRole('dialog')).toBeTruthy();
    expect(screen.getByRole('button', {name: '关闭登录窗口'}).hasAttribute('disabled')).toBe(true);
    fireEvent.submit(screen.getByLabelText('用户名').closest('form')!);
    expect(session.login).not.toHaveBeenCalled(); expect(session.register).not.toHaveBeenCalled();
  });
});
