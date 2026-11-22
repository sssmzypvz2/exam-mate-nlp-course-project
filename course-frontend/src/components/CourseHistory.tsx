import { useEffect, useMemo, useState } from 'react';
import { ApiClient } from '../api';
import type { CourseHistory as HistoryData } from '../types';

function decision(raw: unknown) {
  if (!raw || typeof raw !== 'object') return '无记录';
  const value = raw as Record<string, unknown>;
  const label = value.status === 'NOT_COVERED' ? '明确没讲'
    : value.status === 'CONFIRMED' ? value.teaching_depth === 'DETAILED' ? '详细讲过'
      : value.teaching_depth === 'BRIEF' ? '简单提过' : '讲过，详细程度待确认'
    : value.status === 'UNCERTAIN' ? '待核实' : '尚未确认';
  return `${label}${value.has_conflict ? ' · 存在证据冲突' : ''}`;
}
export function CourseHistory({courseId}: {courseId: string | null}) {
  const api = useMemo(() => new ApiClient(), []);
  const [data, setData] = useState<HistoryData | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [query, setQuery] = useState('');
  const [kind, setKind] = useState('ALL');
  const [moreBusy, setMoreBusy] = useState(false);
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setData(null); setError('');
    if (!courseId) {setLoading(false); return;}
    void api.history(courseId, controller.signal).then(result => {if (!controller.signal.aborted) setData(result);})
      .catch(cause => {if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '历史暂时无法读取。');})
      .finally(() => {if (!controller.signal.aborted) setLoading(false);});
    return () => controller.abort();
  }, [api, courseId]);
  const events = data?.events || [];
  const visible = events.filter(event => (kind === 'ALL' || event.kind === kind) && `${event.title} ${event.detail}`.toLowerCase().includes(query.toLowerCase()));
  const labels: Record<string,string> = {COURSE:'课程',MATERIAL:'资料',ANALYSIS:'分析',ANSWER:'范围确认',CORRECTION:'更正',REVOKE:'撤销',CONFLICT:'冲突'};
  async function more() {
    if (!courseId || moreBusy) return; setMoreBusy(true);
    try {const result = await api.history(courseId, undefined, events.length); setData(current => current ? {...result, events:[...current.events,...result.events]} : result);}
    catch (cause) {setError(cause instanceof Error ? cause.message : '记录暂时无法读取。');}
    finally {setMoreBusy(false);}
  }
  return <section className="history-panel rounded-2xl border border-slate-200 bg-white p-5 sm:p-6">
    <span className="eyebrow">TRACEABLE DECISIONS</span><h2 className="mt-2 text-xl font-semibold text-slate-900">课程历史</h2>
    <p className="mt-3 text-xs leading-6 text-slate-500">确认、更正与撤销均保留记录。资料更新不会静默改写你的决定。</p>
    <div className="mt-5 flex flex-wrap gap-3"><input className="field min-w-0 flex-1" aria-label="搜索历史" placeholder="搜索知识点或操作说明" value={query} onChange={event => setQuery(event.target.value)} /><select aria-label="历史类型" className="field !w-auto" value={kind} onChange={event => setKind(event.target.value)}><option value="ALL">全部类型</option>{Array.from(new Set(events.map(event => event.kind))).map(item => <option key={item} value={item}>{labels[item] || item}</option>)}</select></div>
    {error && <p role="alert" className="mt-4 text-xs text-red-700">{error}</p>}
    {loading ? <p role="status" className="py-10 text-center text-xs text-slate-400">正在读取历史…</p> : !visible.length ? <p className="py-10 text-center text-xs text-slate-400">{courseId ? '暂无匹配的历史记录。' : '先选择一门课程。'}</p> : <ol className="mt-6 space-y-5">{visible.map(event => <li key={event.id} className="border-l-2 border-blue-100 pl-4">
      <div className="flex flex-wrap justify-between gap-2"><h3 className="text-sm font-medium text-slate-700">{event.title}</h3><time className="text-[10px] text-slate-400" dateTime={event.at}>{new Date(event.at).toLocaleString('zh-CN')}</time></div>
      <p className="mt-2 whitespace-pre-wrap break-words text-xs leading-6 text-slate-500">{event.detail}</p><span className="mt-2 inline-block rounded bg-slate-50 px-2 py-1 text-[10px] text-slate-400">{labels[event.kind] || event.kind}</span>
      {['ANSWER','CORRECTION','REVOKE'].includes(event.kind) && Boolean(event.after) && <details className="mt-2 text-[11px] text-slate-500"><summary className="cursor-pointer">查看决定变化</summary><p className="mt-2 leading-6">{decision(event.before)} → {decision(event.after)}</p></details>}
    </li>)}</ol>}
    {data && data.total !== undefined && events.length < data.total && <button className="button-secondary mt-5" disabled={moreBusy} onClick={() => void more()}>{moreBusy ? '正在读取…' : `加载更早记录（已显示 ${events.length} / ${data.total}）`}</button>}
    {data && <p className="mt-5 text-[10px] text-slate-400">已读取 {events.length} 条记录。筛选与搜索针对已读取的历史。</p>}
  </section>;
}

