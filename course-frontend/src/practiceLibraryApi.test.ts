import { afterEach, describe, expect, it, vi } from 'vitest';
import { practiceApi } from './practiceApi';
import { practiceLibraryItemSchema, practiceLibrarySchema } from './practiceTypes';

function item() {
  return {id: 'paper-owner', course_id: 'course-owner', course_name: '我的课程', title: '积分模拟卷',
    status: 'RUNNING', tier_id: 'basic', model: 'current-model', mode: 'MOCK', difficulty: 'STANDARD',
    question_count: 5, created_at: '2026-10-17T05:00:00Z', answers_revealed: false,
    progress: {stage: 'GENERATION', message: '正在出题', updated_at: '2026-10-17T05:00:00Z'}, error_code: null};
}
function reply(body: unknown, status = 200) {
  const fetch = vi.fn(async () => new Response(JSON.stringify(body), {status, headers: {'Content-Type': 'application/json'}}));
  vi.stubGlobal('fetch', fetch); return fetch;
}
afterEach(() => vi.unstubAllGlobals());

describe('practice library metadata contract', () => {
  it('accepts course-owned summary metadata without requiring a selected course or full question data', () => {
    const result = practiceLibrarySchema.parse({papers: [item()], total: 1, offset: 0, limit: 12});
    expect(result.papers[0].course_name).toBe('我的课程');
    expect(result.papers[0].progress?.message).toBe('正在出题');
    expect('questions' in result.papers[0]).toBe(false);
  });

  it.each(['questions', 'answer', 'explanation', 'solution_steps', 'submission', 'model_api_key'])
    ('rejects protected or non-summary field %s even on already submitted papers', key => {
      expect(practiceLibraryItemSchema.safeParse({...item(), answers_revealed: true, [key]: 'must-not-leak'}).success).toBe(false);
    });

  it('rejects invalid states, counts or pagination rather than coercing them', () => {
    expect(practiceLibraryItemSchema.safeParse({...item(), status: 'DONE'}).success).toBe(false);
    expect(practiceLibraryItemSchema.safeParse({...item(), question_count: 0}).success).toBe(false);
    expect(practiceLibrarySchema.safeParse({papers: [], total: -1, offset: 0, limit: 12}).success).toBe(false);
    expect(practiceLibrarySchema.safeParse({papers: [], total: 0, offset: '0', limit: 12}).success).toBe(false);
  });
});

describe('practice library HTTP client', () => {
  it('encodes title and course query values once, preserving zero offset and explicit page size', async () => {
    const fetch = reply({papers: [], total: 0, offset: 0, limit: 12});
    const title = '积分 & 微分?状态=待做#x + 100%';
    const course = 'course/?&= + 中文';
    await practiceApi.library({course_id: course, q: title, status: 'RUNNING', offset: 0, limit: 12});
    const [target, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
    const parsed = new URL(target, 'http://localhost');
    expect(parsed.pathname).toBe('/api/practice/library'); expect(parsed.searchParams.get('q')).toBe(title);
    expect(parsed.searchParams.get('course_id')).toBe(course); expect(parsed.searchParams.get('status')).toBe('RUNNING');
    expect(parsed.searchParams.get('offset')).toBe('0'); expect(parsed.searchParams.get('limit')).toBe('12');
    expect([...parsed.searchParams.keys()].sort()).toEqual(['course_id', 'limit', 'offset', 'q', 'status']);
    expect(init.credentials).toBe('include'); expect(init.cache).toBe('no-store');
    expect(new Headers(init.headers).has('Authorization')).toBe(false);
  });

  it('omits empty filters and never sends a client-chosen account owner ID', async () => {
    const fetch = reply({papers: [item()], total: 1, offset: 0, limit: 12});
    const result = await practiceApi.library({q: '', course_id: undefined, status: undefined});
    expect(result.papers[0].id).toBe('paper-owner');
    const target = fetch.mock.calls[0][0] as unknown as string;
    expect(new URL(target, 'http://localhost').searchParams.size).toBe(0);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it('refuses a response that tries to deliver full paper questions through the summary endpoint', async () => {
    reply({papers: [{...item(), questions: [{stem: 'private', answer: 'A'}]}], total: 1, offset: 0, limit: 12});
    await expect(practiceApi.library()).rejects.toThrow('服务返回的数据格式不匹配');
  });

  it('returns a 404 as an API error without exposing an unrecognized backend detail', async () => {
    reply({detail: 'private-course-owner-not-found'}, 404);
    await expect(practiceApi.library({course_id: 'outside-course'})).rejects.toMatchObject({status: 404});
  });

  it('propagates caller cancellation through the request signal without fetching another page', async () => {
    const controller = new AbortController();
    const fetch = vi.fn((_url: string, init: RequestInit) => new Promise<Response>((_resolve, reject) => {
      const signal = init.signal!;
      const aborted = () => reject(new DOMException('Cancelled', 'AbortError'));
      if (signal.aborted) aborted(); else signal.addEventListener('abort', aborted, {once: true});
    }));
    vi.stubGlobal('fetch', fetch);
    const task = practiceApi.library({q: 'old-filter'}, controller.signal);
    const assertion = expect(task).rejects.toMatchObject({name: 'AbortError'});
    controller.abort(); await assertion;
    expect(fetch).toHaveBeenCalledTimes(1);
    expect((fetch.mock.calls[0][1].signal as AbortSignal).aborted).toBe(true);
  });
});
