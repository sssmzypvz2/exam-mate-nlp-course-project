import { useId, useRef, useState } from 'react';
import type { CourseSelection } from '../types';
import './course-manager.css';

type CourseManagerProps = {
  courses: CourseSelection[]; loading: boolean; busy: boolean;
  onCreate: (name: string) => Promise<boolean>;
  onUpdate: (id: string, change: {name?: string; archived?: boolean}) => Promise<boolean>;
  onOpen: (id: string) => void;
};
const normalize = (value: string) => value.normalize('NFKC').trim().toLocaleLowerCase('zh-CN');
const collator = new Intl.Collator('zh-CN', {numeric: true});
const createdTime = (course: CourseSelection) => {
  const value = course.created_at ? Date.parse(course.created_at) : NaN;
  return Number.isFinite(value) ? value : 0;
};
const createdLabel = (course: CourseSelection) => createdTime(course)
  ? `创建于 ${new Date(course.created_at!).toLocaleDateString('zh-CN', {year: 'numeric', month: 'short', day: 'numeric'})}`
  : '资料与范围记录独立保存';
function CourseIcon({small = false}: {small?: boolean}) {
  return <svg width={small ? 20 : 24} height={small ? 20 : 24} viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M5 4.5h13.5A1.5 1.5 0 0 1 20 6v14H6.5A2.5 2.5 0 0 1 4 17.5V5.5a1 1 0 0 1 1-1Z" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round"/><path d="M4 17.5A2.5 2.5 0 0 1 6.5 15H20M8 8h7M8 11h4" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round"/></svg>;
}

export function CourseManager({courses, loading, busy, onCreate, onUpdate, onOpen}: CourseManagerProps) {
  const [name, setName] = useState('');
  const [query, setQuery] = useState('');
  const [archived, setArchived] = useState(false);
  const [sort, setSort] = useState<'recent' | 'name'>('recent');
  const [editing, setEditing] = useState('');
  const [renamed, setRenamed] = useState('');
  const [confirm, setConfirm] = useState('');
  const createInput = useRef<HTMLInputElement>(null);
  const createId = useId();
  const searchId = useId();
  const currentCount = courses.filter(course => !course.archived).length;
  const archivedCount = courses.length - currentCount;
  const normalizedQuery = normalize(query);
  const visible = courses.filter(course => course.archived === archived && normalize(course.name).includes(normalizedQuery))
    .sort((left, right) => (sort === 'recent' ? createdTime(right) - createdTime(left) : 0)
      || collator.compare(left.name, right.name) || collator.compare(left.id, right.id));
  function changeView(next: boolean) {setArchived(next); setConfirm(''); setEditing('');}

  return <section className="course-manager" aria-labelledby="course-manager-title">
    <div className="cm-heading"><div><span className="cm-eyebrow">YOUR COURSE COLLECTION</span><h2 id="course-manager-title">每门课，都有自己的空间<span className="cm-heading-dot" aria-hidden="true"/></h2><p>整理资料、厘清授课范围，再把范围变成练习。</p></div><div className="cm-total"><CourseIcon small/><span>{courses.length} 门课程</span></div></div>
    <div className="cm-layout"><div className="cm-collection">
      <div className="cm-collection-heading"><div className="cm-tabs" aria-label="课程状态"><button type="button" aria-pressed={!archived} className={!archived ? 'is-active' : ''} onClick={() => changeView(false)}>进行中 <span>{currentCount}</span></button><button type="button" aria-pressed={archived} className={archived ? 'is-active' : ''} onClick={() => changeView(true)}>已归档 <span>{archivedCount}</span></button></div><span className="cm-private-note"><svg width="13" height="13" viewBox="0 0 16 16" fill="none" aria-hidden="true"><rect x="3.5" y="7" width="9" height="7" rx="2" stroke="currentColor"/><path d="M5.5 7V4.5a2.5 2.5 0 0 1 5 0V7" stroke="currentColor"/></svg>你的私人课程空间</span></div>
      <div className="cm-toolbar"><div className="cm-search"><label className="cm-sr-only" htmlFor={searchId}>搜索课程名称</label><svg width="18" height="18" viewBox="0 0 20 20" fill="none" aria-hidden="true"><circle cx="8.5" cy="8.5" r="5.5" stroke="currentColor" strokeWidth="1.5"/><path d="m13 13 4 4" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/></svg><input id={searchId} type="search" placeholder="找一门课程…" value={query} onChange={event => setQuery(event.target.value)}/>{query && <button type="button" className="cm-search-clear" aria-label="清空搜索内容" onClick={() => setQuery('')}>×</button>}</div><div className="cm-sort" aria-label="课程排序"><button type="button" aria-pressed={sort === 'recent'} className={sort === 'recent' ? 'is-active' : ''} onClick={() => setSort('recent')}>最近创建</button><button type="button" aria-pressed={sort === 'name'} className={sort === 'name' ? 'is-active' : ''} onClick={() => setSort('name')}>名称排序</button></div></div>
      {loading ? <div className="cm-loading" role="status"><span className="cm-loading-ring" aria-hidden="true"/>正在读取课程…</div> : !visible.length ? <div className="cm-empty"><span className="cm-empty-icon"><CourseIcon/></span><h3>{normalizedQuery ? '没有找到这门课程' : archived ? '这里还没有归档课程' : '从你的第一门课开始'}</h3><p>{normalizedQuery ? '换个关键词试试，或清空搜索查看全部课程。' : archived ? '暂时不用的课程可以先归档，资料和历史依然保留。' : '为这门课留一个位置，再上传课件、教材或笔记。'}</p>{normalizedQuery ? <button type="button" className="cm-button cm-button-secondary" onClick={() => setQuery('')}>清空搜索</button> : !archived && <button type="button" className="cm-button cm-button-primary" disabled={busy} onClick={() => createInput.current?.focus()}>新建第一门课程 <span aria-hidden="true">↗</span></button>}</div> : <><p className="cm-result-count" role="status">{normalizedQuery ? `找到 ${visible.length} 门课程` : `${archived ? '已归档' : '进行中'} · ${visible.length} 门课程`}</p><div className="cm-cards">{visible.map(course => <article key={course.id} className={`cm-card${course.archived ? ' cm-card-archived' : ''}`} aria-label={course.name}>
        <div className="cm-card-top"><span className="cm-card-icon"><CourseIcon/></span><span className="cm-card-badge">{course.archived ? '已归档' : '课程空间'}</span></div>
        {editing === course.id ? <form className="cm-rename" onSubmit={async event => {event.preventDefault(); if (busy || !renamed.trim()) return; if (await onUpdate(course.id, {name: renamed.trim()})) setEditing('');}}><label>新课程名称<input autoFocus className="cm-input" value={renamed} maxLength={200} required disabled={busy} onChange={event => setRenamed(event.target.value)} onKeyDown={event => {if (event.key === 'Escape' && !busy) {event.preventDefault(); setEditing('');}}}/></label><div className="cm-rename-actions"><button className="cm-button cm-button-primary" disabled={busy || !renamed.trim()}>保存</button><button type="button" className="cm-button cm-button-text" disabled={busy} onClick={() => setEditing('')}>取消</button></div></form> : <><h3>{course.name}</h3><p className="cm-card-date">{createdLabel(course)}</p></>}
        <div className="cm-card-footer"><div className="cm-card-tools"><button type="button" disabled={busy} onClick={() => {setConfirm(''); setEditing(course.id); setRenamed(course.name);}}>重命名</button><span aria-hidden="true">·</span><button type="button" disabled={busy} onClick={() => {setEditing(''); if (course.archived) void onUpdate(course.id, {archived: false}); else setConfirm(course.id);}}>{course.archived ? '恢复' : '归档'}</button></div>{!course.archived && <button type="button" className="cm-open" disabled={busy} onClick={() => onOpen(course.id)}>进入课程 <span aria-hidden="true">↗</span></button>}</div>
        {confirm === course.id && <div className="cm-archive-confirm"><p>归档后暂停处理这门课程，资料与确认历史都会保留。</p><div><button type="button" className="cm-button cm-button-secondary" disabled={busy} onClick={async () => {if (await onUpdate(course.id, {archived: true})) setConfirm('');}}>确认归档</button><button type="button" className="cm-button cm-button-text" disabled={busy} onClick={() => setConfirm('')}>取消</button></div></div>}
      </article>)}</div></>}
    </div>
    <aside className="cm-create-panel" aria-labelledby={`${createId}-title`}><div className="cm-create-art" aria-hidden="true"><span className="cm-art-orbit"/><span className="cm-art-sheet cm-art-sheet-back"/><span className="cm-art-sheet cm-art-sheet-front"><CourseIcon/><i/><i/><i/></span><span className="cm-art-star">✦</span><span className="cm-art-plus">+</span></div><div className="cm-create-body"><span className="cm-eyebrow">MAKE ROOM FOR A NEW COURSE</span><h3 id={`${createId}-title`}>下一门，准备好了吗？</h3><p className="cm-create-intro">给课程起个名字，复习就有了起点。</p><form onSubmit={async event => {event.preventDefault(); if (busy || !name.trim()) return; if (await onCreate(name.trim())) setName('');}}><label htmlFor={createId}>课程名称 <span>最多 200 字</span></label><input ref={createInput} id={createId} className="cm-input" value={name} onChange={event => setName(event.target.value)} required maxLength={200} placeholder="例如：数据结构与算法" disabled={busy}/><button className="cm-button cm-button-primary cm-create-submit" disabled={busy || !name.trim()}>创建并进入课程 <span aria-hidden="true">↗</span></button></form><ol className="cm-next-steps"><li><span>01</span><div>上传课程资料<small>课件、教材或课堂笔记</small></div></li><li><span>02</span><div>确认实际授课范围<small>从章节到关键细节，随时暂停</small></div></li><li><span>03</span><div>开始练习与模拟<small>依据已确定的课程内容出题</small></div></li></ol><p className="cm-create-footnote">课程名称用于区分课程，实际分析以资料为依据。真实分析会使用网站配置的模型额度。</p></div></aside>
    </div>
  </section>;
}
