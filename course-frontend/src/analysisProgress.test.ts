import { describe, expect, it } from 'vitest';
import { describeJob, describeProgressEvent, progressEntries } from './analysisProgress';
import { jobSchema } from './types';
const sample = {id:'j1',document_id:'d1',status:'RUNNING',attempts:1,warnings:[],error_code:null,created_at:'2026-10-17T00:00:00Z',updated_at:'2026-10-17T00:01:00Z'};
describe('real analysis progress', () => {
  it('keeps legacy running jobs readable without inventing percent or ETA', () => {
    const text = describeJob(jobSchema.parse(sample));
    expect(text.label).toBe('正在分析'); expect(text.count).toBe(''); expect(text.detail).toContain('暂未记录');
  });
  it('distinguishes a queued file from a file actively being processed', () => {
    expect(describeJob(jobSchema.parse({...sample,status:'QUEUED'})).label).toBe('等待分析');
  });
  it('shows exact phase counts and does not call a finished phase the whole completed job', () => {
    const text = describeJob(jobSchema.parse({...sample,progress:{stage:'OCR',message:'正在识别图片文字',current:6,total:6,unit:'image',updated_at:sample.updated_at}}));
    expect(text.count).toBe('6 / 6 张图片'); expect(text.label).toBe('识别图片文字'); expect(text.label).not.toBe('分析完成');
  });
  it('does not invent a total when only completed requests are known', () => {
    const text = describeJob(jobSchema.parse({...sample,progress:{stage:'OCR',message:'识别请求已返回',current:6,total:null,unit:'request',updated_at:sample.updated_at}}));
    expect(text.count).toBe('当前计数 6 次识别请求'); expect(text.count).not.toContain('%');
  });
  it('shows only real server events in chronological order and preserves their exact messages', () => {
    const events = [
      {stage:'EXTRACTING',message:'已提取第 2 个片段的候选知识点',current:2,total:8,unit:'chunk',updated_at:'2026-10-17T00:03:00Z'},
      {stage:'PARSING',message:'读取文件完成，共 127 页',current:127,total:127,unit:'page',updated_at:'2026-10-17T00:01:00Z'},
      {stage:'OCR',message:'已完成 6 次图片文字识别',current:6,total:null,unit:'request',updated_at:'2026-10-17T00:02:00Z'},
    ];
    const job = jobSchema.parse({...sample,progress:{...events[0],events}});
    const entries = progressEntries(job);
    expect(entries.map(event => event.message)).toEqual([events[1].message,events[2].message,events[0].message]);
    expect(entries).toHaveLength(3); expect(describeProgressEvent(entries[2]).count).toBe('2 / 8 个片段');
  });
  it('does not generate a process log for older or queued jobs that have no events', () => {
    expect(progressEntries(jobSchema.parse(sample))).toEqual([]);
    const queued = jobSchema.parse({...sample,status:'QUEUED',progress:{stage:'PARSING',message:'等待处理',current:null,total:null,unit:null,updated_at:sample.updated_at}});
    expect(queued.progress?.events).toEqual([]); expect(progressEntries(queued)).toEqual([]);
  });
});
