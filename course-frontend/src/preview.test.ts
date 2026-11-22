import { afterEach, describe, expect, it, vi } from 'vitest';
import { PreviewStore } from './usePreview';
import { stats } from './model';

class MemoryStorage {
  values=new Map<string,string>();
  getItem(key:string){return this.values.get(key)||null;}
  setItem(key:string,value:string){this.values.set(key,value);}
}
const find=(store:PreviewStore,name:string)=>store.getSnapshot().data!.chapters.flatMap(c=>c.topics).find(t=>t.name===name)!;
afterEach(()=>vi.useRealTimers());
describe('local preview business lifecycle',()=>{
  it('keeps textbook-only scope pending and does not propagate a parent decision',async()=>{
    const store=new PreviewStore(new MemoryStorage());
    const red=find(store,'红黑树');expect(red.uncertainty_reasons).toContain('TEXTBOOK_ONLY');
    expect(store.getSnapshot().questions!.question!.payload.related_topics).toEqual([red.id]);
    await store.correct(structuredClone(find(store,'树')),'SET','详细讲过');
    expect(find(store,'红黑树').status).toBe('UNCERTAIN');
    store.answer('没有讲');
    expect(find(store,'红黑树')).toMatchObject({status:'NOT_COVERED',confidence:1});
    const totals=stats(store.getSnapshot().data);expect(totals.taught+totals.excluded+totals.pending).toBe(totals.total);
  });
  it('persists uncertain answers and avoids immediately asking again after refresh or plan',()=>{
    const storage=new MemoryStorage();const store=new PreviewStore(storage);
    const id=find(store,'红黑树').id;store.answer('不确定');store.plan();
    expect(store.getSnapshot().questions!.question?.payload.related_topics).not.toContain(id);
    const restored=new PreviewStore(storage);expect(find(restored,'红黑树').status).toBe('UNCERTAIN');
    expect(restored.getSnapshot().questions!.question?.payload.related_topics).not.toContain(id);
    expect(restored.getSnapshot().course!.history.some(e=>e.kind==='ANSWER')).toBe(true);
  });
  it('preserves the original decision on unsure conflict, then records correction and revoke',async()=>{
    const store=new PreviewStore(new MemoryStorage());store.answer('没有讲');store.revealConflict();
    expect(find(store,'红黑树')).toMatchObject({status:'NOT_COVERED',has_conflict:true,confidence:1});
    expect(store.getSnapshot().questions!.question!.kind).toBe('CLARIFY_CONFLICT');
    store.answer('不确定');expect(find(store,'红黑树')).toMatchObject({status:'NOT_COVERED',has_conflict:true,confidence:1});
    await store.correct(structuredClone(find(store,'红黑树')),'SET','简单提过','回看笔记');
    expect(find(store,'红黑树')).toMatchObject({status:'CONFIRMED',has_conflict:false,teaching_depth:'BRIEF'});
    const stale=structuredClone(find(store,'红黑树'));
    await store.correct(structuredClone(stale),'REVOKE');
    expect(find(store,'红黑树')).toMatchObject({status:'UNCERTAIN',active_confirmation_id:null});
    expect(await store.correct(stale,'SET','没有讲')).toBe(false);
    expect(store.getSnapshot().course!.history.map(e=>e.kind)).toEqual(expect.arrayContaining(['ANSWER','CONFLICT','CORRECTION','REVOKE']));
  });
  it('reruns sample analysis without erasing decisions, and recovers an interrupted task',()=>{
    vi.useFakeTimers();const storage=new MemoryStorage();const store=new PreviewStore(storage);store.answer('没有讲');
    const before=structuredClone(find(store,'红黑树'));store.analyze(true);vi.advanceTimersByTime(4000);
    expect(store.getSnapshot().course!.task!.status).toBe('SUCCEEDED');
    expect(find(store,'红黑树')).toMatchObject({id:before.id,status:'NOT_COVERED',active_confirmation_id:before.active_confirmation_id});
    store.analyze(true);const restored=new PreviewStore(storage);
    expect(restored.getSnapshot().course!.task!.status).toBe('FAILED');
    expect(restored.getSnapshot().busy).toBe(false);expect(find(restored,'红黑树').status).toBe('NOT_COVERED');store.dispose();
  });
  it('cancels a task and blocks writes on archived courses',()=>{
    vi.useFakeTimers();const store=new PreviewStore(new MemoryStorage());store.analyze(false,true);store.cancelAnalysis();vi.advanceTimersByTime(5000);
    expect(store.getSnapshot().course!.task!.status).toBe('CANCELLED');
    const id=store.getSnapshot().course!.id;store.archiveCourse(id,true);const revision=store.getSnapshot().data!.revision;
    store.answer('没有讲');store.analyze(true);expect(store.getSnapshot().data!.revision).toBe(revision);
    expect(store.getSnapshot().busy).toBe(false);
  });
  it('never persists original file data or blob URLs',()=>{
    const storage=new MemoryStorage();const store=new PreviewStore(storage);
    store.addFiles([{file:new File(['%PDF-sample'],'my-course.pdf',{type:'application/pdf'}),sourceType:'TEACHER_SLIDES'}]);
    expect([...storage.values.values()].join('')).not.toContain('blob:');
    const restored=new PreviewStore(storage);expect(restored.getSnapshot().course!.documents.find(d=>d.filename==='my-course.pdf')!.previewUrl).toBeUndefined();
    store.dispose();
  });
  it('has no default fixed question cap and persists user pause through plan, reload and reanalysis',()=>{
    vi.useFakeTimers();const storage=new MemoryStorage();const first=new PreviewStore(storage);first.plan();
    for(const [key,value] of storage.values){const saved=JSON.parse(value);saved.rounds[saved.selectedId]=30;storage.setItem(key,JSON.stringify(saved));}
    const store=new PreviewStore(storage);expect(store.getSnapshot().questions!.reason).toBe('AWAITING_ANSWER');
    const question=store.getSnapshot().questions!.question!;const revision=store.getSnapshot().data!.revision;
    store.pause();store.answer('没有讲');expect(store.getSnapshot().data!.revision).toBe(revision);
    store.plan();expect(store.getSnapshot().questions).toMatchObject({reason:'PAUSED',session_paused:true,question:null});
    const restored=new PreviewStore(storage);expect(restored.getSnapshot().questions!.reason).toBe('PAUSED');
    const document=restored.getSnapshot().course!.documents[0];restored.updateDocument(document.id,{sourceType:document.sourceType,isActive:document.isActive});
    restored.analyze(true);vi.advanceTimersByTime(4000);expect(restored.getSnapshot().questions!.reason).toBe('PAUSED');
    restored.resume();expect(restored.getSnapshot().questions!.question!.payload.related_topics).toEqual(question.payload.related_topics);
    expect(restored.getSnapshot().questions!.session_paused).toBe(false);
    const continued=new PreviewStore(storage);expect(continued.getSnapshot().questions!.reason).toBe('AWAITING_ANSWER');
    expect(continued.getSnapshot().course!.history.map(event=>event.title)).toEqual(expect.arrayContaining(['暂停范围确认','继续范围确认']));
    store.dispose();restored.dispose();continued.dispose();
  });
  it('imports new-course candidates without inherited confirmations and never completes partial or failed materials',()=>{
    vi.useFakeTimers();const store=new PreviewStore(new MemoryStorage());store.createCourse('New course','');
    store.addFiles([{file:new File(['%PDF-test'],'sample.pdf',{type:'application/pdf'}),sourceType:'TEACHER_SLIDES'}]);
    store.analyze(false);vi.advanceTimersByTime(4000);
    const data=store.getSnapshot().data!;
    expect(data.chapters.flatMap(c=>c.topics).every(t=>['UNKNOWN','UNCERTAIN'].includes(t.status)&&!t.active_confirmation_id)).toBe(true);
    expect(data.completion_status).toBe('PARTIAL');
    store.analyze(true,true);vi.advanceTimersByTime(2000);expect(store.getSnapshot().data!.completion_status).toBe('PARTIAL');store.dispose();
  });
});
