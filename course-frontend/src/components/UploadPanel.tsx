import { useEffect, useRef, useState } from 'react';
import type { SourceType, Syllabus } from '../types';
import { sourceLabels, sourceTypes } from '../types';
import { describeJob } from '../analysisProgress';
import './material-experience.css';
interface Props {
  data: Syllabus | null; demo: boolean; busy: string | null; progress: {done: number; total: number};
  onUpload: (files: File[], name: string, sourceType: SourceType, supersedesId?: string) => Promise<boolean>;
  onAnalyze: (complete: boolean, force?: boolean) => void;
  onUpdate: (id: string, revision: number, change: {source_type?: SourceType; is_active?: boolean}) => Promise<boolean>;
}
const sourceOptions = sourceTypes.map(type => <option key={type} value={type}>{sourceLabels[type]}</option>);
const sourceHints:Record<SourceType,string>={TEACHER_SLIDES:'老师授课使用的幻灯片',BOARD_PHOTO:'课堂板书与随堂照片',PERSONAL_NOTES:'自己记录的课堂内容',TEXTBOOK:'只作参考，不等于老师讲过',ASSIGNMENT:'课程作业与习题',OTHER:'其他课程相关材料',UNKNOWN:'保留待确认的来源'};
export function UploadPanel({data, demo, busy, progress, onUpload, onAnalyze, onUpdate}: Props) {
  const input = useRef<HTMLInputElement>(null);
  const [name, setName] = useState('');
  const [sourceType, setSourceType] = useState<SourceType>('TEACHER_SLIDES');
  const [complete, setComplete] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [staged, setStaged] = useState<File[]>([]);
  const [replacement, setReplacement] = useState('');
  useEffect(() => {setComplete(data?.material_completeness === 'COMPLETE');}, [data?.material_completeness]);
  const files = data?.documents || [];
  const analyzing = files.some(item => ['QUEUED', 'RUNNING'].includes(item.latest_job?.status || ''));
  const hasFailed = files.some(item => item.latest_job?.status === 'FAILED');
  const choose = (items: File[]) => {if (!busy && !demo) setStaged(items);};
  return <section id="course-materials" className="material-panel no-print scroll-mt-5" aria-label="上传课程资料">
    <div className="material-section-heading"><div><span className="material-eyebrow">COURSE MATERIALS</span><h2>从课程资料，开始整理</h2><p>分清课件与教材，才能区分“资料里有”和“老师讲过”。</p></div><span className="material-count">{files.length} 份资料</span></div>
    {!demo && <div className="material-upload-settings">
      {!data && <label className="text-xs text-slate-600">课程名称<input className="field mt-2" value={name} maxLength={200} onChange={event => setName(event.target.value)} placeholder="例如：数据结构与算法" disabled={!!busy} /></label>}
      <fieldset className="material-source-picker"><legend>本批文件的来源 <span>来源不同，请分批上传</span></legend><div className="material-source-options">{sourceTypes.map(type=><button type="button" key={type} aria-pressed={sourceType===type} title={sourceHints[type]} disabled={!!busy} onClick={()=>setSourceType(type)}>{sourceLabels[type]}{sourceType===type&&<span aria-hidden="true">✓</span>}</button>)}</div><p className="material-source-hint">{sourceHints[sourceType]}</p></fieldset>
      {!!files.length && <label className="material-replacement">上传方式<select className="field mt-2" value={replacement} disabled={!!busy} onChange={event => {setReplacement(event.target.value); setStaged([]);}}>
        <option value="">添加新资料</option>{files.map(file => <option key={file.document_id} value={file.document_id}>替换：{file.filename}</option>)}</select></label>}
    </div>}
    {!demo && <><div onDragOver={event => {event.preventDefault(); if (!busy) setDragging(true);}} onDragLeave={() => setDragging(false)}
      onDrop={event => {event.preventDefault(); setDragging(false); choose(Array.from(event.dataTransfer.files));}}
      className={`material-dropzone ${dragging ? 'is-dragging' : ''} ${busy?'is-disabled':''}`}>
      <span aria-hidden="true" className="material-upload-icon"><svg viewBox="0 0 32 32" width="27" height="27" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"><path d="M10 24H8a5 5 0 0 1-1-9.9A9 9 0 0 1 24 11a6.5 6.5 0 0 1 0 13h-2M16 26V14m-5 5 5-5 5 5"/></svg></span><div className="material-drop-copy"><p>{replacement?'拖入新版资料，替换选中的文件':'将课程资料拖到这里'}</p><span>PDF · PPTX · 图片，每份不超过 30 MB</span><small>旧 PPT 请先转换为 PPTX</small></div>
      <button type="button" className="button-secondary material-choose-button" disabled={!!busy} onClick={() => input.current?.click()}>选择文件 <span aria-hidden="true">↗</span></button>
      <input ref={input} type="file" multiple={!replacement} accept=".pdf,.pptx,.png,.jpg,.jpeg,.webp,.tif,.tiff" aria-label="选择课程资料文件" className="hidden"
        onChange={event => {choose(Array.from(event.target.files || [])); event.target.value = '';}} /></div>
      {!!staged.length && <div className="material-staging"><p className="material-staging-title"><span aria-hidden="true">✓</span>准备上传 <span>{staged.length} 份 · {sourceLabels[sourceType]}</span></p>
        <ul className="mt-2 max-h-32 space-y-2 overflow-auto">{staged.map((file, index) => <li key={index} className="flex items-center justify-between gap-3 text-xs"><span className="min-w-0 truncate">{file.name} · {(file.size / 1024 / 1024).toFixed(1)} MB</span><button className="shrink-0 text-slate-500" disabled={!!busy} onClick={() => setStaged(current => current.filter((_, i) => i !== index))}>移除</button></li>)}</ul>
        <p className="mt-3 text-[11px] leading-5 text-slate-500">{replacement ? '新文件将替换原资料参与后续分析；已确认的讲授状态会保留，出现冲突后再澄清。' : '同一批文件按上面选择的来源处理。来源不同时请分批上传。'}</p>
        <button type="button" className="button-primary mt-3" disabled={!!busy || (!data && !name.trim())} onClick={async () => {if (await onUpload(staged, name, sourceType, replacement || undefined)) {setStaged([]); setReplacement('');}}}>确认上传 {staged.length} 份资料 <span aria-hidden="true">↑</span></button>
      </div>}
    </>}
    {busy === 'upload' && <p role="status" className="mt-3 text-sm text-blue-700">正在上传 {progress.done} / {progress.total} 份资料…</p>}
    {files.length > 0 && <details className="material-existing-files"><summary>已上传 {files.length} 份资料 <span>查看处理状态 / 修改来源 <span aria-hidden="true">⌄</span></span></summary><ul className="mt-1 divide-y divide-slate-100" aria-label="已上传文件">{files.map(file => <li key={file.document_id} className="py-3">
      <div className="flex flex-wrap items-center justify-between gap-3"><div className="min-w-0 flex-1"><p className="break-words text-xs font-medium text-slate-700">{file.filename}</p><p className={`mt-1 text-[11px] ${file.latest_job?.status === 'FAILED' ? 'text-red-700' : 'text-slate-400'}`}>
        {!file.latest_job ? '待分析' : describeJob(file.latest_job).label}{file.latest_job?.status === 'RUNNING' && describeJob(file.latest_job).count ? ` · ${describeJob(file.latest_job).count}` : ''}</p></div>
      {demo ? <span className="rounded-lg bg-slate-100 px-3 py-2 text-[11px] text-slate-500">{sourceLabels[file.source_type as SourceType] || '示例资料'}</span>
        : <label className="max-w-full"><span className="sr-only">修改{file.filename}的来源</span><select className="field max-w-44 !py-2 !text-xs" value={file.source_type} disabled={!!busy} onChange={event => void onUpdate(file.document_id, file.revision, {source_type: event.target.value as SourceType})}>{sourceOptions}</select></label>}
      </div>
      {!!file.latest_job?.warnings.length && <details className="mt-2 text-[11px] text-amber-700"><summary className="cursor-pointer">查看提取提醒</summary><p className="mt-1 break-words leading-5">部分页面的提取可能不完整。请对照原文核实，必要时补充清晰资料。</p></details>}
    </li>)}</ul></details>}
    <div className="material-analysis-action"><label><input type="checkbox" checked={complete} onChange={event => setComplete(event.target.checked)} disabled={!!busy || demo} />这是我目前全部的课程资料</label>
      {!demo && <button type="button" className="button-primary" disabled={!files.length || !!busy || analyzing} onClick={() => onAnalyze(complete, hasFailed)}>{busy === 'analyze' || analyzing ? '正在分析…' : hasFailed ? '重试分析' : '开始分析'} <span aria-hidden="true">→</span></button>}</div>
    <p className="mt-3 text-[11px] leading-5 text-slate-400">{demo ? '本页为本地演示，资料与分析结果均为预置示例，不上传文件或调用模型。' : '资料保存在当前账号的课程中。分析时会提交到网站配置的模型服务，请使用你有权处理的课程资料。'}</p>
  </section>;
}
