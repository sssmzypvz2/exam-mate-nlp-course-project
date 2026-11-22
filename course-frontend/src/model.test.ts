import { describe, expect, it } from 'vitest';
import { appearance, answerLabels, markdown, matchesScopeFilter, stats, syllabusSnapshot, topicStats } from './model';
import { DemoClient, demoCourseId, sampleSyllabus } from './demo';
import { questionsSchema, syllabusSchema } from './types';

describe('scope semantics', () => {
  it('does not render confirmed-not-taught as green even at confidence=1', () => {
    expect(appearance({status: 'NOT_COVERED', confidence: 1}).tone).toBe('gray');
    expect(appearance({status: 'UNCERTAIN', confidence: 0.95}).tone).toBe('yellow');
    expect(appearance({status: 'CONFIRMED', confidence: 1}).tone).toBe('green');
  });
  it('counts pending and excluded topics separately', () => {
    expect(stats(sampleSyllabus())).toMatchObject({total: 12, taught: 6, pending: 4, excluded: 2});
    expect(stats(null).resolved).toBe(0);
  });
  it('gives unresolved conflicts priority over the preserved decision color', () => {
    expect(appearance({status: 'CONFIRMED', confidence: 1, has_conflict: true})).toMatchObject({tone: 'red', label: '证据冲突 · 待澄清'});
    expect(appearance({status: 'NOT_COVERED', confidence: 1, has_conflict: true}).tone).toBe('red');
  });
  it('partitions candidates consistently between stable taught, stable excluded, and pending filters', () => {
    const base = sampleSyllabus().chapters[0].topics[0];
    const topics = (['UNKNOWN', 'UNCERTAIN', 'CONFIRMED', 'NOT_COVERED'] as const).flatMap(status =>
      [false, true].map(has_conflict => ({...base, id: `${status}-${has_conflict}`, status, has_conflict})));
    const overview = topicStats(topics);
    const count = (filter: Parameters<typeof matchesScopeFilter>[1]) => topics.filter(topic => matchesScopeFilter(topic, filter)).length;
    expect(overview).toMatchObject({total: 8, taught: 1, excluded: 1, pending: 6, conflicts: 4});
    expect(count('taught')).toBe(overview.taught); expect(count('excluded')).toBe(overview.excluded);
    expect(count('pending')).toBe(overview.pending); expect(count('conflict')).toBe(overview.conflicts);
    expect(count('all')).toBe(overview.total);
    expect(overview.taught + overview.excluded + overview.pending).toBe(overview.total);
    for (const topic of topics.filter(topic => topic.has_conflict)) {
      expect(matchesScopeFilter(topic, 'pending')).toBe(true);
      expect(matchesScopeFilter(topic, 'taught')).toBe(false); expect(matchesScopeFilter(topic, 'excluded')).toBe(false);
    }
  });
  it('computes chapter display statistics from topics even when legacy coverage is stale', () => {
    const data = sampleSyllabus(); const chapter = data.chapters[0];
    chapter.topics[0].has_conflict = true;
    chapter.coverage.confirmed_count = 999; chapter.coverage.candidate_count = 999;
    const snapshot = syllabusSnapshot(data);
    expect(snapshot.chapters[0].display_summary).toMatchObject({total: 2, taught: 1, excluded: 0, pending: 1, conflicts: 1, resolved: 0.5});
    expect(markdown(data)).toContain('稳定讲过 1；稳定未讲 0；待确认 1（其中冲突 1）；候选总数 2');
  });
  it('maps the requested labels to existing backend option values', () => {
    expect(answerLabels['简单提过'].title).toBe('简单介绍');
    expect(answerLabels['没有讲'].title).toBe('没讲');
  });
  it('exports excluded and uncertain topics without hiding gaps', () => {
    const text = markdown(sampleSyllabus());
    expect(text).toContain('红黑树：待确认');
    expect(text).toContain('B 树：老师未讲');
    expect(text).toContain('考试范围尚未单独确认');
  });
  it('exports a conflict as needing clarification while retaining the original decision and API status', () => {
    const data = sampleSyllabus();
    data.chapters = [{...data.chapters[0], topics: [{...data.chapters[0].topics[0], name: '红黑树', status: 'NOT_COVERED', teaching_depth: 'NOT_COVERED', has_conflict: true, confidence: 1}]}];
    data.completion_status = 'COMPLETE';
    const before = structuredClone(data);
    const text = markdown(data);
    expect(text).toContain('- 红黑树：证据冲突 · 待澄清');
    expect(text).not.toContain('- 红黑树：老师未讲');
    expect(text).toContain('保留的原决定：老师未讲；原判断确定度 100%');
    expect(text).toContain('课程考纲（待确认）');
    const snapshot = syllabusSnapshot(data); const exportedTopic = snapshot.chapters[0].topics[0];
    expect(snapshot.completion_status).toBe('PARTIAL');
    expect(exportedTopic).toMatchObject({status: 'NOT_COVERED', display_status: 'NEEDS_CLARIFICATION', original_decision: {status: 'NOT_COVERED', teaching_depth: 'NOT_COVERED', confidence: 1}});
    expect(syllabusSchema.parse(JSON.parse(JSON.stringify(snapshot))).chapters[0].topics[0].status).toBe('NOT_COVERED');
    expect(data).toEqual(before);
  });
  it('rejects malformed option order in server responses', () => {
    const response = {course_id: demoCourseId, revision: 1, reason: 'AWAITING_ANSWER',
      question: {id: 'q', priority: 1, payload: {question: '是否讲过？',
        options: ['没有讲', '简单提过', '详细讲过', '不确定'], related_topics: ['t']}}};
    expect(questionsSchema.safeParse(response).success).toBe(false);
  });
  it.each(['SOURCE_CONTEXT', 'NEEDS_MATERIAL', 'QUESTION_BUDGET', 'PLANNING_REQUIRED'])('accepts the current planning state %s', reason => {
    expect(questionsSchema.parse({course_id: demoCourseId, revision: 1, question: null, reason}).reason).toBe(reason);
  });
});

describe('explicitly labelled local demo', () => {
  it('selects red-black trees first, then removes a confirmed topic from selection', async () => {
    const client = new DemoClient(); const first = await client.questions();
    expect(first.question?.payload.question).toContain('红黑树');
    await client.answer(demoCourseId, first.question!.id, '简单提过', 'key-1');
    const snapshot = await client.syllabus();
    const selected = snapshot.chapters.flatMap(chapter => chapter.topics).find(topic => topic.name === '红黑树');
    expect(selected).toMatchObject({status: 'CONFIRMED', teaching_depth: 'BRIEF', confidence: 1});
    expect((await client.questions()).question?.payload.related_topics).not.toContain(selected!.id);
  });
  it('keeps an unsure answer pending and temporarily skips it', async () => {
    const client = new DemoClient(); const first = await client.questions();
    await client.answer(demoCourseId, first.question!.id, '不确定', 'key-2');
    const selected = (await client.syllabus()).chapters.flatMap(chapter => chapter.topics).find(topic => topic.name === '红黑树');
    expect(selected?.status).toBe('UNCERTAIN'); expect(selected?.confidence).toBe(0.2);
    expect((await client.questions()).question?.payload.related_topics).not.toContain(selected!.id);
  });
  it('handles idempotent replies and rejects changed answers under the same key', async () => {
    const client = new DemoClient(); const first = await client.questions();
    await client.answer(demoCourseId, first.question!.id, '没有讲', 'key-3');
    const revision = (await client.syllabus()).revision;
    await client.answer(demoCourseId, first.question!.id, '没有讲', 'key-3');
    expect((await client.syllabus()).revision).toBe(revision);
    await expect(client.answer(demoCourseId, first.question!.id, '详细讲过', 'key-3')).rejects.toThrow('幂等键冲突');
  });
  it('keeps textbook-only evidence distinct from a classroom confirmation', async () => {
    const client = new DemoClient();
    const redBlack = (await client.syllabus()).chapters.flatMap(chapter => chapter.topics).find(topic => topic.name === '红黑树')!;
    expect(redBlack).toMatchObject({status: 'UNCERTAIN', uncertainty_reasons: ['TEXTBOOK_ONLY', 'CLASSROOM_ABSENCE']});
    expect(redBlack.source[0].source_type).toBe('TEXTBOOK');
  });
  it('corrects and revokes only the selected topic, with version and replay checks', async () => {
    const client = new DemoClient(); const question = (await client.questions()).question!;
    await client.answer(demoCourseId, question.id, '没有讲', 'original');
    const initial = await client.syllabus();
    const selected = initial.chapters.flatMap(chapter => chapter.topics).find(topic => topic.name === '红黑树')!;
    const correction = {topic_id: selected.id, expected_revision: selected.revision, action: 'SET' as const, option: '简单提过' as const, reason: '回看笔记', idempotency_key: 'correct'};
    await client.correct(demoCourseId, correction);
    const next = await client.syllabus();
    expect(next.chapters.flatMap(chapter => chapter.topics).find(topic => topic.id === selected.id)).toMatchObject({status: 'CONFIRMED', teaching_depth: 'BRIEF'});
    expect(next.chapters.flatMap(chapter => chapter.topics).find(topic => topic.name === 'AVL 树')?.status).toBe('UNCERTAIN');
    await client.correct(demoCourseId, correction);
    expect((await client.syllabus()).revision).toBe(next.revision);
    await expect(client.correct(demoCourseId, {...correction, idempotency_key: 'stale'})).rejects.toThrow('状态已变化');
    await client.correct(demoCourseId, {topic_id: selected.id, expected_revision: selected.revision + 1, action: 'REVOKE', reason: '', idempotency_key: 'revoke'});
    const revoked = (await client.syllabus()).chapters.flatMap(chapter => chapter.topics).find(topic => topic.id === selected.id)!;
    expect(revoked).toMatchObject({status: 'UNCERTAIN', active_confirmation_id: null, teaching_depth: 'UNKNOWN'});
    expect((await client.questions()).question?.payload.related_topics).not.toContain(selected.id);
  });
  it('preserves a prior answer when new evidence conflicts, until explicit clarification', async () => {
    const client = new DemoClient(); const question = (await client.questions()).question!;
    await client.answer(demoCourseId, question.id, '没有讲', 'original');
    client.revealConflict();
    const conflict = (await client.syllabus()).chapters.flatMap(chapter => chapter.topics).find(topic => topic.name === '红黑树')!;
    expect(conflict).toMatchObject({status: 'NOT_COVERED', has_conflict: true});
    expect(conflict.uncertainty_reasons).toEqual(['CONFLICT']);
    const overview = stats(await client.syllabus());
    expect(overview.conflicts).toBe(1);
    expect(overview.taught + overview.excluded + overview.pending).toBe(overview.total);
    expect(conflict.status).toBe('NOT_COVERED');
    const clarification = (await client.questions()).question!;
    expect(clarification.kind).toBe('CLARIFY_CONFLICT');
    await client.answer(demoCourseId, clarification.id, '不确定', 'unsure-conflict');
    expect((await client.syllabus()).unresolved_topic_ids).toContain(conflict.id);
    expect(markdown(await client.syllabus())).toContain('新资料与既有确认存在冲突');
    await client.correct(demoCourseId, {topic_id: conflict.id, expected_revision: conflict.revision + 1, action: 'SET', option: '详细讲过', reason: '', idempotency_key: 'resolve-conflict'});
    expect((await client.syllabus()).chapters.flatMap(chapter => chapter.topics).find(topic => topic.id === conflict.id)).toMatchObject({status: 'CONFIRMED', has_conflict: false});
  });
});
