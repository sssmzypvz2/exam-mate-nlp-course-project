import { z } from 'zod';
import { ApiError,request } from './api';

export const emailAddressSchema=z.email().max(254);
export const emailPendingSchema=z.object({masked_email:z.string(),status:z.string(),expires_at:z.string()});
export const emailStateSchema=z.object({email:z.string().nullable(),email_verified:z.boolean(),pending:emailPendingSchema.nullable(),delivery_configured:z.boolean()});
export const emailBindSchema=z.object({message:z.string(),pending:emailPendingSchema.nullable()});
const messageSchema=z.object({message:z.string()});
const verifiedSchema=z.object({message:z.string(),email_verified:z.literal(true)});
export type EmailState=z.infer<typeof emailStateSchema>;
export function validEmailToken(token:string){return /^[A-Za-z0-9_-]{32,128}$/.test(token);}
type Operation='state'|'bind'|'verify'|'forgot'|'reset';
async function readable<T>(operation:Operation,task:Promise<T>):Promise<T>{
  try{return await task;}catch(error){
    if(!(error instanceof ApiError))throw error;
    if(error.status===503)throw new ApiError('网站暂未启用邮件发送，或邮件服务暂不可用。请稍后重试或联系管理员。',503);
    if(operation==='bind'&&error.status===401)throw new ApiError('当前密码不正确，请重新输入。',401);
    if(operation==='bind'&&error.status===403)throw new ApiError('请先修改初始密码，再绑定找回邮箱。',403);
    if(operation==='bind'&&error.status===409)throw new ApiError('这个邮箱暂时无法绑定，请核对当前绑定状态或换一个邮箱。',409);
    if(operation==='verify'&&error.status===409)throw new ApiError('这个邮箱已被其他账号绑定，请返回账号设置重新申请其他邮箱。',409);
    if(operation==='reset'&&error.status===422)throw new ApiError('请换一个与原密码不同、符合 10–128 位要求的新密码。',422);
    if((operation==='verify'||operation==='reset')&&[400,404,409,410,422].includes(error.status))throw new ApiError('这个链接无效、已使用或已过期，请重新申请邮件。',error.status);
    if(operation==='bind'&&error.status===422)throw new ApiError('请填写有效邮箱和当前密码。',422);
    throw error;
  }
}
const json=(body:unknown):RequestInit=>({method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
export const emailApi={
  state:(signal?:AbortSignal)=>readable('state',request('/auth/email',emailStateSchema,{},signal)),
  bind:(email:string,current_password:string,signal?:AbortSignal)=>readable('bind',request('/auth/email/bind',emailBindSchema,json({email,current_password}),signal)),
  verify:(token:string,signal?:AbortSignal)=>readable('verify',request('/auth/email/verify',verifiedSchema,json({token}),signal)),
  forgot:(email:string,signal?:AbortSignal)=>readable('forgot',request('/auth/password/forgot',messageSchema,json({email}),signal)),
  reset:(token:string,new_password:string,signal?:AbortSignal)=>readable('reset',request('/auth/password/reset',messageSchema,json({token,new_password}),signal)),
};
