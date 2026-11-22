import { afterEach, describe, expect, it, vi } from 'vitest';
import { adminApi, ApiClient, sessionApi } from './api';
import { demoCourseId, sampleSyllabus } from './demo';

function reply(body: unknown, status = 200) {
  const fetch = vi.fn().mockImplementation(async () => new Response(JSON.stringify(body), {status, headers: {'Content-Type': 'application/json'}}));
  vi.stubGlobal('fetch', fetch); return fetch;
}
afterEach(() => vi.unstubAllGlobals());
describe('same-origin session protocol', () => {
  it('uses cookie credentials without exposing a service authorization header', async () => {
    const fetch = reply(sampleSyllabus());
    await new ApiClient().syllabus(demoCourseId);
    const [url, init] = fetch.mock.calls[0];
    expect(url).toBe('/api/syllabus?course_id=' + demoCourseId);
    expect(init.credentials).toBe('include');
    expect(init.headers?.Authorization).toBeUndefined();
  });
  it('establishes a personal session using credentials without persisting secrets', async () => {
    const fetch = reply({authenticated: true, label: '我的账号', user: {id:'u1', username:'test_user', display_name:'测试用户', role:'USER', active:true, must_change_password:false}});
    expect((await sessionApi.login('test_user', 'a-long-password')).user?.id).toBe('u1');
    expect(fetch.mock.calls[0][0]).toBe('/auth/login');
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({username:'test_user',password:'a-long-password'});
  });
  it('uploads source identity and a replacement document reference as form fields', async () => {
    const fetch = reply({course_id: demoCourseId, document_id: 'doc-new', filename: 'slides.pdf', duplicate: false, analysis_state: 'UPLOADED'});
    await new ApiClient().upload(new File(['sample'], 'slides.pdf'), demoCourseId, '数据结构', 'TEACHER_SLIDES', 'doc-old');
    const form = fetch.mock.calls[0][1].body as FormData;
    expect(form.get('source_type')).toBe('TEACHER_SLIDES'); expect(form.get('supersedes_id')).toBe('doc-old');
    expect(form.get('course_id')).toBe(demoCourseId);
  });
  it('sends topic revision and the same idempotency key when retrying a correction', async () => {
    const fetch = reply({course_id: demoCourseId, revision: 11, topic: {id: 't', status: 'NOT_COVERED'}, idempotent_replay: false});
    const body = {topic_id: 't', expected_revision: 4, action: 'SET' as const, option: '没有讲' as const, reason: '笔记核实', idempotency_key: 'fixed-key'};
    const api = new ApiClient(); await api.correct(demoCourseId, body); await api.correct(demoCourseId, body);
    expect(fetch.mock.calls[0][1].body).toBe(fetch.mock.calls[1][1].body);
    expect(JSON.parse(fetch.mock.calls[0][1].body).expected_revision).toBe(4);
  });
  it('sends document lifecycle revision separately from course revision', async () => {
    const fetch = reply({document_id: 'd', source_type: 'TEXTBOOK', is_active: true, revision: 3});
    await new ApiClient().updateDocument(demoCourseId, 'd', 2, {source_type: 'TEXTBOOK'});
    expect(fetch.mock.calls[0][1].method).toBe('PUT');
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({course_id: demoCourseId, expected_revision: 2, source_type: 'TEXTBOOK'});
  });
  it('notifies the session UI when an authenticated API returns 401', async () => {
    const events = new EventTarget(); const listener = vi.fn(); events.addEventListener('session-expired', listener);
    vi.stubGlobal('window', events); reply({detail: 'invalid session'}, 401);
    await expect(new ApiClient().courses()).rejects.toThrow('登录已过期'); expect(listener).toHaveBeenCalledOnce();
  });
  it('keeps a valid session when an incorrect current password is rejected', async () => {
    const events = new EventTarget(); const listener = vi.fn(); events.addEventListener('session-expired', listener); vi.stubGlobal('window', events);
    reply({detail:'current password is incorrect'},401);
    await expect(sessionApi.changePassword('wrong-password','new-password-123')).rejects.toThrow('当前密码不正确');
    expect(listener).not.toHaveBeenCalled();
  });
  it('does not expire a newly signed-in account when an old request later returns 401', async () => {
    const events = new EventTarget(); const listener = vi.fn(); events.addEventListener('session-expired', listener); vi.stubGlobal('window', events);
    let release!: (response: Response) => void;
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(resolve => {release = resolve;})));
    const old = new ApiClient().courses().catch(error => error);
    reply({authenticated:true,user:{id:'new-user',username:'new_user',display_name:'新用户',role:'USER',active:true,must_change_password:false}});
    await sessionApi.login('new_user','new-password-123');
    release(new Response(JSON.stringify({detail:'Sign-in required'}), {status:401,headers:{'Content-Type':'application/json'}}));
    await expect(old).resolves.toBeInstanceOf(Error);
    expect(listener).not.toHaveBeenCalled();
  });
  it('creates and archives real courses using the server contract', async () => {
    const fetch = reply({id:'course1', name:'数据结构', archived:false, created_at:'2026-10-16T12:00:00Z'});
    const api = new ApiClient(); await api.createCourse('数据结构');
    expect(fetch.mock.calls[0][0]).toBe('/api/courses'); expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({name:'数据结构'});
    await api.updateCourse('course1',{archived:true});
    expect(fetch.mock.calls[1][0]).toBe('/api/courses/course1'); expect(fetch.mock.calls[1][1].method).toBe('PATCH');
  });
  it('registers using a normal account and changes password on the authenticated cookie', async () => {
    const fetch = reply({authenticated:true, user:{id:'u1',username:'student1',display_name:'同学',role:'USER',active:true,must_change_password:false},registration_enabled:true});
    await sessionApi.register('student1','student-password-123','同学');
    expect(fetch.mock.calls[0][0]).toBe('/auth/register');
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({username:'student1',password:'student-password-123',display_name:'同学'});
    await sessionApi.changePassword('student-password-123','new-student-password');
    expect(fetch.mock.calls[1][0]).toBe('/auth/password');
    expect(fetch.mock.calls[1][1].credentials).toBe('include');
  });
  it('keeps administrator reset and role updates on distinct authenticated endpoints', async () => {
    const fetch = reply({user:{id:'u1',username:'student1',display_name:'同学',role:'USER',active:false,must_change_password:true}});
    await adminApi.update('u1',{active:false});
    expect(fetch.mock.calls[0][0]).toBe('/api/admin/users/u1');
    expect(fetch.mock.calls[0][1].method).toBe('PATCH');
    reply({ok:true}); await expect(adminApi.resetPassword('u1','new-password-123')).resolves.toEqual({ok:true});
  });
  it('reads document lifecycle and history through account protected course endpoints', async () => {
    const fetch = reply({documents:[{id:'d1',document_id:'d1',filename:'课件.pdf',source_type:'TEACHER_SLIDES',is_active:false,revision:3,created_at:'2026-10-16T12:00:00Z',status:'UPLOADED',latest_job:null,file_url:'/documents/d1/file'}]});
    expect((await new ApiClient().documents('c1')).documents[0].revision).toBe(3);
    expect(fetch.mock.calls[0][0]).toBe('/api/courses/c1/documents');
    const history = reply({events:[],total:300,offset:200,limit:200});
    await new ApiClient().history('c1',undefined,200);
    expect(history.mock.calls[0][0]).toBe('/api/courses/c1/history?offset=200');
  });
  it('sends only the explicitly selected batch topic IDs and a separate pause/resume command',async()=>{
    const fetch=reply({course_id:'c1',revision:3,question_id:'q1',idempotent_replay:false,topic:{id:'t2',status:'CONFIRMED'}});
    await new ApiClient().answer('c1','q1','简单提过','same-key',['t2']);
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({course_id:'c1',question_id:'q1',option:'简单提过',idempotency_key:'same-key',selected_topic_ids:['t2']});
    const pause=reply({course_id:'c1',revision:3,question:null,reason:'PAUSED',session_paused:true});
    expect((await new ApiClient().pause('c1')).session_paused).toBe(true);expect(pause.mock.calls[0][0]).toBe('/api/pause');
    const resume=reply({course_id:'c1',revision:3,question:null,reason:'PLANNING',session_paused:false});
    expect((await new ApiClient().resume('c1')).reason).toBe('PLANNING');expect(resume.mock.calls[0][0]).toBe('/api/resume');
  });
  it('accepts persisted question-batch metadata without requiring it from older responses',async()=>{
    reply({course_id:'c1',revision:4,question:null,reason:'PLANNING',question_batch:{batch_id:'batch1',position:1,total:20,remaining:19}});
    expect((await new ApiClient().questions('c1')).question_batch).toEqual({batch_id:'batch1',position:1,total:20,remaining:19});
    reply({course_id:'c1',revision:4,question:null,reason:'PAUSED',session_paused:true});
    expect((await new ApiClient().questions('c1')).question_batch).toBeUndefined();
  });
  it('submits mixed topic answers atomically and keeps the identical request key on retry',async()=>{
    const answers=[{topic_id:'a',option:'详细讲过' as const},{topic_id:'b',option:'没有讲' as const},{topic_id:'c',option:'不确定' as const}];
    const bodies:string[]=[];
    vi.stubGlobal('fetch',vi.fn(async(_url,init)=>{bodies.push(init.body);return new Response(JSON.stringify(bodies.length===1?{detail:'temporary error'}:{course_id:'c1',revision:4,question_id:'q1',idempotent_replay:true,topic:{id:'a',status:'CONFIRMED'},topics:[]}),{status:bodies.length===1?500:200,headers:{'Content-Type':'application/json'}});}));
    const client=new ApiClient();await expect(client.answerTopics('c1','q1',answers,'retry-key')).rejects.toThrow();
    await expect(client.answerTopics('c1','q1',answers,'retry-key')).resolves.toMatchObject({idempotent_replay:true});
    expect(bodies[0]).toBe(bodies[1]);
    expect(JSON.parse(bodies[0])).toEqual({course_id:'c1',question_id:'q1',idempotency_key:'retry-key',topic_answers:answers});
    expect(JSON.parse(bodies[0])).not.toHaveProperty('option');expect(JSON.parse(bodies[0])).not.toHaveProperty('selected_topic_ids');
  });
  it('rejects malformed server data instead of rendering it as a successful course', async () => {
    reply({course_id: demoCourseId, chapters: []});
    await expect(new ApiClient().syllabus(demoCourseId)).rejects.toThrow('格式不匹配');
  });
  it('submits only the explicit scope answer and keeps identical content/key after a failed response',async()=>{
    const bodies:string[]=[];const answer={coverage:'PARTIAL' as const,cutoff_position:12,exception_topic_ids:['member2'],note:'最后自学'};
    vi.stubGlobal('fetch',vi.fn(async(_url,init)=>{bodies.push(init.body);return new Response(JSON.stringify(bodies.length===1?{detail:'temporary error'}:{idempotent_replay:true}),{status:bodies.length===1?500:200,headers:{'Content-Type':'application/json'}});}));
    const api=new ApiClient();await expect(api.answerScope('c1','scope-q1',answer,'scope-retry-key')).rejects.toThrow();
    await expect(api.answerScope('c1','scope-q1',answer,'scope-retry-key')).resolves.toMatchObject({idempotent_replay:true});
    expect(bodies[0]).toBe(bodies[1]);
    expect(JSON.parse(bodies[0])).toEqual({course_id:'c1',question_id:'scope-q1',idempotency_key:'scope-retry-key',scope_answer:answer});
    for(const field of ['option','selected_topic_ids','topic_answers','text'])expect(JSON.parse(bodies[0])).not.toHaveProperty(field);
  });
  it('continues critical details through an explicit command after the initial range is located',async()=>{
    const fetch=reply({course_id:'c1',revision:7,question:null,reason:'PLANNING'});
    expect((await new ApiClient().continueDetails('c1')).reason).toBe('PLANNING');
    expect(fetch.mock.calls[0][0]).toBe('/api/continue-details');expect(fetch.mock.calls[0][1].method).toBe('POST');
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({course_id:'c1'});
  });
  it('corrects and revokes range claims separately from direct topic corrections',async()=>{
    const claim={id:'claim1',unit_id:'unit1',label:'树结构专题',coverage:'NONE',cutoff_position:null,exception_topic_ids:[],note:'核对课堂笔记',status:'ACTIVE',supersedes_id:null,created_at:'2026-10-17T10:00:00Z'};
    const fetch=reply({claim,idempotent_replay:false});const api=new ApiClient();
    await api.changeScopeClaim('c1','claim1','correct','correct-key',{coverage:'NONE',note:'核对课堂笔记'});
    expect(fetch.mock.calls[0][0]).toBe('/api/scope-claims/claim1/correct');
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({course_id:'c1',idempotency_key:'correct-key',scope_answer:{coverage:'NONE',note:'核对课堂笔记'}});
    await api.changeScopeClaim('c1','claim1','revoke','revoke-key');
    expect(fetch.mock.calls[1][0]).toBe('/api/scope-claims/claim1/revoke');
    expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual({course_id:'c1',idempotency_key:'revoke-key'});
  });
});

