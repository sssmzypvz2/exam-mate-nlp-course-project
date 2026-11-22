import { afterEach,describe,expect,it,vi } from 'vitest';
import { emailApi,validEmailToken } from './emailApi';

function reply(body:unknown,status=200){const fetch=vi.fn().mockImplementation(async()=>new Response(JSON.stringify(body),{status}));vi.stubGlobal('fetch',fetch);return fetch;}
afterEach(()=>vi.unstubAllGlobals());
describe('email account HTTP protocol',()=>{
  it('reads only the authenticated email state over the session cookie',async()=>{
    const fetch=reply({email:'student@example.com',email_verified:true,pending:null,delivery_configured:false});
    expect((await emailApi.state()).email).toBe('student@example.com');expect(fetch.mock.calls[0][0]).toBe('/auth/email');expect(fetch.mock.calls[0][1].credentials).toBe('include');expect(fetch.mock.calls[0][1].headers?.Authorization).toBeUndefined();
  });
  it('requires the current password for binding and keeps the target email in the body',async()=>{
    const fetch=reply({message:'验证申请已进入发送队列。',pending:{masked_email:'s***@example.com',status:'QUEUED',expires_at:'2026-10-18T04:00:00Z'}});
    await emailApi.bind('student@example.com','current-password');expect(fetch.mock.calls[0][0]).toBe('/auth/email/bind');expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({email:'student@example.com',current_password:'current-password'});
  });
  it('posts verification and reset secrets only in JSON rather than URL parameters',async()=>{
    const token='A'.repeat(43);const fetch=reply({message:'验证完成。',email_verified:true});await emailApi.verify(token);
    expect(fetch.mock.calls[0][0]).toBe('/auth/email/verify');expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({token});
    fetch.mockImplementation(async()=>new Response(JSON.stringify({message:'密码已重置。'}),{status:200}));await emailApi.reset(token,'new-password-123');expect(fetch.mock.calls[1][0]).toBe('/auth/password/reset');expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual({token,new_password:'new-password-123'});
  });
  it('accepts the same conditional forgotten-password response without claiming mailbox delivery',async()=>{
    const text='若该邮箱已验证绑定且邮件服务可用，你将收到重置链接。';const fetch=reply({message:text});
    expect(await emailApi.forgot('student@example.com')).toEqual({message:text});expect(fetch.mock.calls[0][0]).toBe('/auth/password/forgot');expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({email:'student@example.com'});
  });
  it('explains unavailable sending, a wrong password and invalid links in ordinary language',async()=>{
    reply({detail:'EMAIL_NOT_CONFIGURED'},503);await expect(emailApi.bind('s@example.com','current')).rejects.toThrow('暂未启用邮件发送');
    reply({detail:'EMAIL_CURRENT_PASSWORD_INVALID'},401);await expect(emailApi.bind('s@example.com','wrong')).rejects.toThrow('当前密码不正确');
    reply({detail:'EMAIL_LINK_INVALID_OR_EXPIRED'},400);await expect(emailApi.verify('A'.repeat(43))).rejects.toThrow('无效、已使用或已过期');
    reply({detail:'EMAIL_PASSWORD_UNCHANGED'},422);await expect(emailApi.reset('A'.repeat(43),'existing-password')).rejects.toThrow('与原密码不同');
  });
  it('strictly checks the state contract instead of inventing a verified mailbox',async()=>{
    reply({email:'private@example.com',pending:null});await expect(emailApi.state()).rejects.toThrow('数据格式不匹配');
  });
  it('matches the server URL-safe token boundary without normalizing the secret',()=>{
    expect(validEmailToken('A'.repeat(43))).toBe(true);expect(validEmailToken('A'.repeat(32))).toBe(true);expect(validEmailToken('A'.repeat(128))).toBe(true);
    for(const token of ['', 'A'.repeat(31),'A'.repeat(129),'A'.repeat(32)+'?',' '+ 'A'.repeat(43),'A'.repeat(32)+'/'])expect(validEmailToken(token)).toBe(false);
  });
});
