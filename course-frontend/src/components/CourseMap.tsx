import { useState } from 'react';
import type { Correction, Syllabus, Topic } from '../types';
import { appearance, decisionLabel, matchesScopeFilter, topicStats } from '../model';
import type { ScopeFilter } from '../model';
import { TopicDetail } from './TopicDetail';
const tones = {green: 'border-emerald-200 bg-emerald-50/80 text-emerald-950', yellow: 'border-amber-200 bg-amber-50/80 text-amber-950', gray: 'border-slate-200 bg-slate-50 text-slate-500', red: 'border-rose-300 bg-rose-50 text-rose-950'};
export function CourseMap({data, focusedIds = [], busy, onCorrect}: {
  data: Syllabus | null; focusedIds?: string[]; busy: boolean;
  onCorrect: (topic: Topic, action: Correction['action'], option?: Correction['option'], reason?: string) => Promise<boolean>;
}) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [filter, setFilter] = useState<ScopeFilter>('all');
  const [query, setQuery] = useState('');
  const current = data?.chapters.flatMap(chapter => chapter.topics).find(topic => topic.id === selectedId);
  const choose = (id: string) => {setSelectedId(id); requestAnimationFrame(() => {const detail = document.getElementById('topic-detail'); detail?.focus({preventScroll: true}); detail?.scrollIntoView({behavior: 'smooth', block: 'nearest'});});};
  const visible = (topic: Topic) => `${topic.name} ${topic.standard_name}`.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()) && matchesScopeFilter(topic, filter);
  const hasResults = data?.chapters.some(chapter => chapter.topics.some(visible));
  return <section aria-label="当前课程地图">
    <div className="mb-4 flex flex-wrap items-end justify-between gap-3"><div><span className="eyebrow">YOUR COURSE, MAPPED</span><h2 className="mt-1 text-xl font-semibold text-slate-900">把范围，一点点确认清楚</h2><p className="mt-2 text-xs text-slate-500">点击知识点查看原文，随时更正或撤销。</p></div>
      <div className="flex flex-wrap gap-3 text-[11px] text-slate-500"><span className="text-emerald-700">● 已讲</span><span className="text-amber-600">● 待确认</span><span className="text-slate-400">● 未讲</span><span className="text-rose-700">● 冲突</span></div></div>
    {!!data?.chapters.length && <div className="mb-4 flex flex-wrap gap-2"><label className="min-w-0 flex-1"><span className="sr-only">搜索知识点</span><input className="field" value={query} onChange={event => setQuery(event.target.value)} placeholder="搜索知识点…" /></label>
      <label><span className="sr-only">筛选知识点</span><select className="field" value={filter} onChange={event => setFilter(event.target.value as ScopeFilter)}><option value="all">全部状态</option><option value="pending">等待确认（含冲突）</option><option value="taught">已确认讲过</option><option value="excluded">老师未讲</option><option value="conflict">证据冲突</option></select></label></div>}
    {!data?.chapters.length ? <div className="flex min-h-64 flex-col items-center justify-center rounded-2xl border border-dashed border-slate-300 bg-white p-8 text-center">
      <span aria-hidden="true" className="mb-4 text-4xl text-blue-200">◇</span><h3 className="font-medium text-slate-700">课程地图还在等第一份线索</h3><p className="mt-2 max-w-sm text-sm leading-6 text-slate-500">上传并分析课程资料后，候选知识点会按章节出现在这里。</p></div>
      : !hasResults ? <p className="rounded-xl border border-slate-200 bg-white p-8 text-center text-sm text-slate-500">没有匹配的知识点，试试其他关键词或状态。</p>
      : <div className="grid gap-4 sm:grid-cols-2">{data.chapters.map((chapter, index) => {
        const topics = chapter.topics.filter(visible); if (!topics.length) return null;
        const overview = topicStats(chapter.topics);
        return <article key={chapter.name} className="rounded-2xl border border-slate-200 bg-white p-4">
          <div className="mb-4 flex items-center gap-3"><span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-slate-100 text-xs font-semibold text-slate-500">{String(index + 1).padStart(2, '0')}</span>
            <div className="min-w-0"><h3 className="text-sm font-semibold text-slate-800">{chapter.name.replace(/^\d+\s*·\s*/, '')}</h3><p className="mt-1 text-[11px] leading-5 text-slate-400">{overview.total} 个候选 · 已讲 {overview.taught} · 未讲 {overview.excluded} · 待确认 {overview.pending}{overview.conflicts > 0 ? `（含 ${overview.conflicts} 个冲突）` : ''}</p></div></div>
          <ul className="space-y-2">{topics.map(topic => {const style = appearance(topic); const focused = focusedIds.includes(topic.id);
            return <li key={topic.id}><button type="button" onClick={() => choose(topic.id)} aria-expanded={current?.id === topic.id} aria-controls={current?.id === topic.id ? 'topic-detail' : undefined} aria-label={`查看${topic.name}，${topic.has_conflict ? '证据冲突' : style.label}`}
              className={`w-full rounded-xl border px-3 py-3 text-left transition hover:shadow-md ${tones[style.tone]} ${focused ? 'ring-2 ring-blue-300 ring-offset-2' : ''}`}>
              <span className="flex items-start justify-between gap-2"><span className="min-w-0 break-words text-sm font-medium">{topic.name}</span><span className="shrink-0 text-xs opacity-60">{topic.has_conflict ? '待澄清' : `${Math.round(topic.confidence * 100)}%`}</span></span>
              <span className="mt-2 flex justify-between gap-2 text-[10px] opacity-70"><span>{style.label}</span><span>{focused ? '正在确认' : '查看线索 ↗'}</span></span>
              {topic.has_conflict && <span className="mt-2 block text-[10px] opacity-70">保留原决定：{decisionLabel(topic)}</span>}
            </button></li>;})}</ul></article>;
      })}</div>}
    <p className="mt-3 text-[11px] leading-5 text-slate-400">百分比是对讲授状态的确定程度。明确“未讲”也可以是 100%；它不是讲过的概率。</p>
    {current && <TopicDetail topic={current} busy={busy} onClose={() => setSelectedId(null)} onCorrect={onCorrect} />}
  </section>;
}
