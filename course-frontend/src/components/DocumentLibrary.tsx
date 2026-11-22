import { useEffect, useMemo, useState } from 'react';
import { ApiClient } from '../api';
import type { CourseDocuments, SourceType } from '../types';
import { sourceLabels } from '../types';
import './material-experience.css';
export function DocumentLibrary({courseId, revision, busy, onUpdate}: {courseId: string | null; revision: number; busy: boolean; onUpdate: (id: string, revision: number, change: {source_type?: SourceType; is_active?: boolean}) => Promise<boolean>}) {
  const api = useMemo(() => new ApiClient(), []);
  const [data, setData] = useState<CourseDocuments | null>(null);
  const [error, setError] = useState('');
  const [version, setVersion] = useState(0);
  const [confirmation, setConfirmation] = useState('');
  useEffect(() => {const controller = new AbortController(); setError(''); setData(null); if (courseId) void api.documents(courseId, controller.signal).then(result => {if (!controller.signal.aborted) setData(result);}).catch(cause => {if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '资料暂时无法读取。');}); return () => controller.abort();}, [api, courseId, revision, version]);
  return <section className="material-panel material-library" aria-label="原文件与资料归档">
    <div className="material-section-heading"><div><span className="material-eyebrow">YOUR SOURCE FILES</span><h2>原文件与资料归档</h2><p>对照原文核实提取结果。移出分析后，用户确认与原文件会继续保留。</p></div><button type="button" className="button-quiet" disabled={busy} onClick={()=>setVersion(value=>value+1)}>刷新资料 <span aria-hidden="true">↻</span></button></div>
    <div className="material-library-guide"><span aria-hidden="true">↗</span><p>随时打开或下载原文件。需要更新版本？<a href="#course-materials">在上传区选择“替换”</a>；修改来源可展开上方已上传资料。</p></div>
    {error&&<p role="alert" className="mt-4 text-xs text-red-700">{error}</p>}
    {!data&&!error&&courseId&&<p role="status" className="material-library-loading">正在读取资料…</p>}
    <div className="material-library-list">{data?.documents.map(document=><article key={document.id} className={`material-library-file ${document.is_active?'':'is-archived'}`}>
      <div className="material-library-file-row"><span className="material-file-icon" aria-hidden="true">{document.filename.split('.').at(-1)?.toUpperCase().slice(0,4)||'FILE'}</span><div className="material-file-copy"><h3>{document.filename}</h3><div className="material-file-meta"><span>{sourceLabels[document.source_type as SourceType]||'来源待确认'}</span><span className={document.is_active?'is-active':''}><i aria-hidden="true"/>{document.is_active?'参与范围分析':'已归档，不参与分析'}</span></div></div><div className="material-file-actions"><a className="button-secondary" href={`/api/documents/${encodeURIComponent(document.id)}/file`} target="_blank" rel="noopener noreferrer">打开原文件 ↗</a><a className="button-secondary material-file-download" href={`/api/documents/${encodeURIComponent(document.id)}/file?download=1`} download>下载 ↓</a><button type="button" className="button-quiet" disabled={busy} onClick={()=>document.is_active?setConfirmation(document.id):void onUpdate(document.id,document.revision,{is_active:true}).then(ok=>{if(ok)setVersion(value=>value+1);})}>{document.is_active?'移出分析':'恢复资料'}</button></div></div>
      {confirmation===document.id&&<div className="mt-3 rounded-lg bg-amber-50 p-3 text-xs leading-6 text-amber-800">确认将这份资料移出当前分析？原文件和已作出的范围确认会保留。<div className="mt-2 flex gap-2"><button type="button" className="button-secondary" disabled={busy} onClick={async()=>{if(await onUpdate(document.id,document.revision,{is_active:false})){setConfirmation('');setVersion(value=>value+1);}}}>确认移出</button><button type="button" className="button-quiet" onClick={()=>setConfirmation('')}>取消</button></div></div>}
    </article>)}</div>
    {data&&!data.documents.length&&<div className="material-library-empty"><span aria-hidden="true">▤</span><p>还没有上传资料。</p><a href="#course-materials">从添加第一份课件开始 ↑</a></div>}
  </section>;
}
