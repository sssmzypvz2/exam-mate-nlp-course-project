import { z } from 'zod';
import type { AnswerOption, Correction, Gateway, ScopeAnswer, SourceType, TopicAnswer } from './types';
import { adminAuditSchema, adminStatsSchema, adminUsersSchema, analyzeSchema, answerSchema, correctionSchema, courseSchema, coursesSchema, documentsSchema, documentUpdateSchema, historySchema, questionsSchema, scopeClaimResultSchema, sessionSchema, syllabusSchema, uploadSchema, userSchema } from './types';

export class ApiError extends Error {
  constructor(message: string, public status = 0) { super(message); this.name = 'ApiError'; }
}
let sessionRevision = 0;
const practiceErrors:Record<string,string>={
  PAYMENT_DISABLED:'当前暂未启用支付宝支付，请联系管理员。',PAYMENT_NOT_CONFIGURED:'支付宝支付尚未配置完成，请联系管理员。',
  PAYMENT_NOT_ENABLED:'当前暂未启用支付宝支付，请联系管理员。',PAYMENT_CONFIG_INVALID:'支付宝支付配置暂不可用，请联系管理员。',
  PAYMENT_PRODUCTION_NOT_READY:'支付宝正式收款尚未开通完成，请联系管理员。',PAYMENT_PROVIDER_UNAVAILABLE:'暂时无法连接支付宝，请到我的订单核对状态后重试。',
  PAYMENT_ORDER_NOT_FOUND:'没有找到这笔订单，请从我的订单重新打开。',PAYMENT_QUOTE_EXPIRED:'报价已过期，请刷新报价后重新支付。',
  PAYMENT_ORDER_EXPIRED:'这笔订单已过期，请重新获取报价。',PAYMENT_ORDER_CLOSED:'这笔订单已关闭，请重新获取报价。',
  PAYMENT_IDEMPOTENCY_CONFLICT:'这次支付请求与已有订单不一致，请先到我的订单核对。',PAYMENT_PENDING:'订单支付结果正在确认，请到我的订单查看。',
  PAYMENT_PROVIDER_FAILED:'支付宝暂时无法处理请求，请到我的订单核对支付状态后重试。',PAYMENT_PROVIDER_TIMEOUT:'支付宝响应超时，请到我的订单核对支付状态后重试。',
  PAYMENT_REQUIRED:'当前出题需要先完成支付，请刷新报价后继续。',
  PRACTICE_TIER_UNAVAILABLE:'这个出题档次暂未启用，请选择其他档次。',PRACTICE_NO_ELIGIBLE_TOPICS:'当前还没有适合出题的范围。请先确认章节范围或部分知识点，再来生成练习。',
  PRACTICE_QUESTION_LIMIT:'题量超过当前档次上限，请减少题量。',PRACTICE_QUESTION_TYPE_COUNT:'每种题型至少需要 1 题，请增加题量或减少题型。',
  PRACTICE_QUOTE_LIMIT:'报价操作较频繁，请稍后再试。',PRACTICE_QUOTE_EXPIRED:'报价已过期，请刷新报价后重新生成。',PRACTICE_QUOTE_USED:'这份报价已生成过试卷，请查看已保存的练习，或刷新报价重新生成。',
  PRACTICE_POLICY_CHANGED_REQUOTE:'出题流程已更新，请刷新报价后继续。',
  PRACTICE_SCOPE_CHANGED:'课程范围或资料已变化，请刷新报价后重新生成。',PRACTICE_TIER_CHANGED:'模型或价格配置已变化，请刷新报价后重新生成。',
  PRACTICE_SCOPE_UNSUPPORTED:'模型生成内容偏离课程资料，请重新出题或调整模型档次。',
  PRACTICE_SCOPE_UNVERIFIED:'模型未能核实题目与课程资料的对应，请重新出题或调整模型档次。',
  PRACTICE_TASK_ACTIVE:'当前已有一份练习正在生成，请先等待完成或取消该任务。',PRACTICE_PAPER_LIMIT:'已保存练习数量达到本地试用上限，请联系管理员。',PRACTICE_DAILY_LIMIT:'今天已达到本地出题额度，请明天再试或联系管理员。',
  PRACTICE_SUBMISSION_EXISTS:'这份试卷已提交，请刷新查看已保存的答卷与答案。',PRACTICE_NOT_READY:'试卷尚未生成完成，请稍后再提交。',PRACTICE_ANSWER_SET_MISMATCH:'答卷与当前题目不一致，请刷新试卷后重新提交。',
  PRACTICE_IDEMPOTENCY_CONFLICT:'这次操作与之前的提交不一致，请刷新记录后核对。',PRACTICE_NOT_CANCELLABLE:'这个任务已结束，不能再取消，请刷新记录。',
  PRACTICE_REFERENCE_NOT_FOUND:'找不到所选参考题，请重新选择本课程的样题。',PRACTICE_REFERENCE_NOT_READY:'所选参考题尚未解析完成或已移除，请重新选择。',PRACTICE_REFERENCE_EMPTY:'参考题没有提取到可读内容，请换一份清晰资料，或先不使用样题。',
  PRACTICE_REFERENCE_LIMIT:'本课程参考题数量已达试用上限，请联系管理员。',PRACTICE_REFERENCE_TASK_LIMIT:'当前已有多份参考题等待解析，请完成后再上传。',PRACTICE_REFERENCE_PREVIOUS_FAILED:'相同参考题此前未能完成解析，请更换一份清晰资料，或先不使用样题。',
};
export function invalidateSessionContext() {sessionRevision += 1;}
async function changedSession<T>(task: Promise<T>): Promise<T> {
  const result = await task; sessionRevision += 1; return result;
}

// Only the HttpOnly session cookie crosses the browser boundary. Service secrets stay on the server.
export async function request<T>(path: string, schema: z.ZodType<T>, init: RequestInit = {}, signal?: AbortSignal, timeout = 20000): Promise<T> {
  const startedSession = sessionRevision;
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (signal?.aborted) controller.abort();
  signal?.addEventListener('abort', abort, {once: true});
  let timedOut = false;
  const timer = setTimeout(() => {timedOut = true; controller.abort();}, timeout);
  try {
    const response = await fetch(path, {...init, signal: controller.signal, cache: 'no-store', credentials: 'include'});
    const body: unknown = await response.json().catch(() => null);
    if (!response.ok) {
      if (response.status === 401 && path.startsWith('/api/') && startedSession === sessionRevision) window.dispatchEvent(new Event('session-expired'));
      const fallback = response.status === 401 ? '账号或密码不正确，或登录已过期，请重新登录。'
        : response.status === 403 ? '当前会话没有权限访问这门课程。'
        : response.status === 409 ? '资料或知识点状态已变化，请刷新并核对后重新提交。'
        : response.status === 413 ? '文件过大，请压缩到 30 MB 以内再上传。'
        : response.status === 415 ? '暂不支持这种格式，请上传 PDF、PPT 或图片。'
        : response.status === 422 ? '提交内容不符合要求，请检查文件或填写内容。'
        : response.status === 429 ? '操作较频繁，请稍等一会再试。'
        : response.status === 404 ? '没有找到课程或资料，请从课程列表重新选择。'
        : `服务暂时无法完成操作（${response.status}），请稍后重试。`;
      const detail = body && typeof body === 'object' && 'detail' in body ? body.detail : null;
      const known: Record<string, string> = {'username already exists': '这个用户名已被使用，请换一个。', 'registration is closed; contact the administrator': '当前暂未开放注册，请联系管理员创建账号。', 'current password is incorrect': '当前密码不正确。', 'password_change_required': '请先修改初始密码，再使用课程功能。', 'cannot disable or demote your current administrator account': '不能停用或降级当前登录的管理员账号。', 'at least one active administrator is required': '必须保留至少一个可用的管理员账号。', 'account capacity reached; contact the administrator': '当前试用账号数量已满，请联系管理员。', 'new password must differ from current password': '请使用与原密码不同的新密码。', 'administrator access required': '当前账号没有网站管理权限。'};
      const translated = typeof detail === 'string' ? practiceErrors[detail]||known[detail.toLowerCase()]||(detail.startsWith('PAYMENT_')?'支付操作未完成，请到我的订单核对状态，或联系管理员。':undefined) : undefined;
      throw new ApiError(translated || (typeof detail === 'string' && /[\u3400-\u9fff]/.test(detail) ? detail : fallback), response.status);
    }
    const parsed = schema.safeParse(body);
    if (!parsed.success) throw new ApiError('服务返回的数据格式不匹配，请联系项目开发者。');
    return parsed.data;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    if (timedOut) throw new ApiError(path.startsWith('/api/payments/')?'支付请求超时，请到我的订单核对状态后再继续。':'请求超时，请重试。已提交的后台分析任务会继续处理。');
    if (controller.signal.aborted) throw error;
    throw new ApiError('暂时无法连接服务，请检查网络后重试。');
  } finally {clearTimeout(timer); signal?.removeEventListener('abort', abort);}
}
const json = (body: unknown, method = 'POST'): RequestInit => ({method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
export const sessionApi = {
  read: () => changedSession(request('/auth/session', sessionSchema)),
  login: (username: string, password: string) => changedSession(request('/auth/login', sessionSchema, json({username, password}))),
  register: (username: string, password: string, display_name: string) => changedSession(request('/auth/register', sessionSchema, json({username, password, display_name}))),
  changePassword: (current_password: string, new_password: string) => changedSession(request('/auth/password', sessionSchema, json({current_password, new_password}))),
  logoutAll: () => changedSession(request('/auth/logout-all', z.unknown(), json({}))),
  logout: () => changedSession(request('/auth/session', z.unknown(), {method: 'DELETE'})),
};
export const adminApi = {
  users: () => request('/api/admin/users', adminUsersSchema),
  stats: () => request('/api/admin/stats', adminStatsSchema),
  audit: () => request('/api/admin/audit', adminAuditSchema),
  create: (body: {username: string; password: string; display_name: string; role: 'ADMIN' | 'USER'}) => request('/api/admin/users', z.object({user: userSchema}), json(body)),
  update: (id: string, body: {active?: boolean; role?: 'ADMIN' | 'USER'; display_name?: string}) => request(`/api/admin/users/${encodeURIComponent(id)}`, z.object({user: userSchema}), json(body, 'PATCH')),
  resetPassword: (id: string, password: string) => request(`/api/admin/users/${encodeURIComponent(id)}/password`, z.object({ok: z.boolean()}), json({password})),
};

export class ApiClient implements Gateway {
  courses(signal?: AbortSignal) {return request('/api/courses?archived=all', coursesSchema, {}, signal);}
  createCourse(name: string) {return request('/api/courses', courseSchema, json({name}));}
  updateCourse(id: string, body: {name?: string; archived?: boolean}) {return request(`/api/courses/${encodeURIComponent(id)}`, courseSchema, json(body, 'PATCH'));}
  documents(id: string, signal?: AbortSignal) {return request(`/api/courses/${encodeURIComponent(id)}/documents`, documentsSchema, {}, signal);}
  history(id: string, signal?: AbortSignal, offset = 0) {return request(`/api/courses/${encodeURIComponent(id)}/history?offset=${offset}`, historySchema, {}, signal);}
  syllabus(id: string, signal?: AbortSignal) {return request(`/api/syllabus?course_id=${encodeURIComponent(id)}`, syllabusSchema, {}, signal);}
  questions(id: string, signal?: AbortSignal) {return request(`/api/questions?course_id=${encodeURIComponent(id)}`, questionsSchema, {}, signal);}
  upload(file: File, id: string | null, courseName: string, sourceType: SourceType, supersedesId?: string) {
    const form = new FormData(); form.append('file', file); form.append('source_type', sourceType);
    if (id) form.append('course_id', id); else form.append('course_name', courseName.trim());
    if (supersedesId) form.append('supersedes_id', supersedesId);
    return request('/api/upload', uploadSchema, {method: 'POST', body: form}, undefined, 120000);
  }
  analyze(id: string, completeness: 'PARTIAL' | 'COMPLETE', force = false) {
    return request('/api/analyze', analyzeSchema, json({course_id: id, material_completeness: completeness, force}));
  }
  answer(id: string, questionId: string, option: AnswerOption, key: string, selectedTopicIds?:string[]) {
    return request('/api/answer', answerSchema, json({course_id: id, question_id: questionId, option, idempotency_key: key,...(selectedTopicIds !== undefined ? {selected_topic_ids:selectedTopicIds} : {})}));
  }
  answerTopics(id:string,questionId:string,answers:TopicAnswer[],key:string) {
    return request('/api/answer',answerSchema,json({course_id:id,question_id:questionId,idempotency_key:key,topic_answers:answers}));
  }
  answerScope(id:string,questionId:string,answer:ScopeAnswer,key:string) {
    return request('/api/answer',z.object({idempotent_replay:z.boolean()}).passthrough(),json({course_id:id,question_id:questionId,idempotency_key:key,scope_answer:answer}));
  }
  continueDetails(id:string) {return request('/api/continue-details',questionsSchema,json({course_id:id}));}
  changeScopeClaim(id:string,claimId:string,action:'correct'|'revoke',key:string,answer?:ScopeAnswer) {
    return request(`/api/scope-claims/${encodeURIComponent(claimId)}/${action}`,scopeClaimResultSchema,json({course_id:id,idempotency_key:key,...(action==='correct'?{scope_answer:answer}:{})}));
  }
  correct(id: string, correction: Correction) {return request('/api/correction', correctionSchema, json({course_id: id, ...correction}));}
  updateDocument(id: string, documentId: string, revision: number, change: {source_type?: SourceType; is_active?: boolean}) {
    return request(`/api/documents/${encodeURIComponent(documentId)}`, documentUpdateSchema, json({course_id: id, expected_revision: revision, ...change}, 'PUT'));
  }
  plan(id: string) {return request('/api/plan', questionsSchema, json({course_id: id}));}
  pause(id:string) {return request('/api/pause',questionsSchema,json({course_id:id}));}
  resume(id:string) {return request('/api/resume',questionsSchema,json({course_id:id}));}
}
