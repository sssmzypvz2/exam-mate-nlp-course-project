import { useCallback, useEffect, useRef, useState } from 'react';
import type { PreviewCourse, PreviewDocument } from '../previewTypes';
import { sourceLabels, sourceTypes } from '../types';
import type { SourceType } from '../types';

interface Props {
  course: PreviewCourse;
  busy: boolean;
  onAdd: (items: { file: File; sourceType: SourceType }[], replacementId?: string) => void;
  onUpdate: (id: string, change: { sourceType?: SourceType; isActive?: boolean }) => void;
  onDelete: (id: string) => void;
  onAnalyze: (complete: boolean, fail?: boolean) => void;
  onCancel: () => void;
}

interface StagedFile {
  key: string;
  file: File;
  sourceType: SourceType;
}

const MAX_BYTES = 30 * 1024 * 1024;
const EXTENSIONS = new Set(['pdf', 'ppt', 'pptx', 'png', 'jpg', 'jpeg', 'webp', 'tif', 'tiff']);
const MIME_TYPES = new Set([
  'application/pdf', 'application/vnd.ms-powerpoint',
  'application/vnd.openxmlformats-officedocument.presentationml.presentation',
  'image/png', 'image/jpeg', 'image/webp', 'image/tiff', 'application/octet-stream',
]);
const ACCEPT = '.pdf,.ppt,.pptx,.png,.jpg,.jpeg,.webp,.tif,.tiff';
const STEPS = ['检查本地资料', '模拟读取页面', '整理示例候选', '生成演示提问', '更新范围大纲'];
const STATUS_LABELS: Record<PreviewDocument['status'], string> = {
  PENDING: '待演示分析', RUNNING: '演示分析中', SUCCEEDED: '已完成演示分析', FAILED: '演示失败 · 可重试',
};

function extension(name: string): string {
  return name.toLowerCase().split('.').pop() || '';
}

function fileSize(bytes: number): string {
  if (bytes <= 0) return '未记录大小';
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function sampleExcerpt(file: PreviewDocument): string {
  if (/lecture\s*1|线性表/i.test(file.filename)) {
    return '第 1 讲 · 线性表\n顺序存储与链式存储是线性表的两种表示方式。本讲比较基本操作以及相应的时间复杂度。';
  }
  if (/lecture\s*2|树/i.test(file.filename) && file.sourceType !== 'TEXTBOOK') {
    return '第 2 讲 · 树与二叉树\n讨论树的基本术语、二叉树的存储和遍历。确认“树讲过”并不代表所有平衡树算法及其证明都已讲授。';
  }
  if (/lecture\s*3|图/i.test(file.filename) && file.sourceType !== 'TEXTBOOK') {
    return '第 3 讲 · 图\n介绍图的表示、遍历和最短路径。具体算法与问题类别的粒度需要分别判断，不能将 Dijkstra 与单源最短路径强行视为同义词。';
  }
  if (file.sourceType === 'TEXTBOOK' || /教材|textbook/i.test(file.filename)) {
    return '教材拓展 · 红黑树\n教材介绍红黑树的性质及相关调整操作。这是教材中的候选内容；当前示例课堂资料缺乏支持，不能据此确认老师讲过，更不能推断考试会考。';
  }
  return '示例资料片段\n课程资料用于发现候选知识点。授课范围由课堂证据与用户明确回答逐步核实；未讲、不确定和证据冲突都会保留。';
}

function SourceSelect({ value, onChange, disabled, label }: {
  value: SourceType; onChange: (source: SourceType) => void; disabled?: boolean; label: string;
}) {
  return <label className="block min-w-0 text-[11px] text-slate-500">
    <span className="sr-only">{label}</span>
    <select className="field w-full !py-2 !text-xs" value={value} disabled={disabled}
      onChange={event => onChange(event.target.value as SourceType)}>
      {sourceTypes.map(source => <option key={source} value={source}>{sourceLabels[source]}</option>)}
    </select>
  </label>;
}

function MaterialPreview({ file, onClose }: { file: PreviewDocument; onClose: () => void }) {
  const closeButton = useRef<HTMLButtonElement>(null);
  const dialog = useRef<HTMLElement>(null);
  useEffect(() => {
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    closeButton.current?.focus();
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
      if (event.key === 'Tab' && dialog.current) {
        const controls = dialog.current.querySelectorAll<HTMLElement>('button:not([disabled]), iframe, a[href], [tabindex="0"]');
        const first = controls[0];
        const last = controls[controls.length - 1];
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
      }
    };
    const keepFocusInside = (event: FocusEvent) => {
      if (event.target instanceof Node && dialog.current && !dialog.current.contains(event.target)) closeButton.current?.focus();
    };
    window.addEventListener('keydown', handleKey);
    window.addEventListener('focusin', keepFocusInside);
    return () => {
      window.removeEventListener('keydown', handleKey);
      window.removeEventListener('focusin', keepFocusInside);
      previousFocus?.focus();
    };
  }, [onClose]);

  const ext = extension(file.filename);
  // Only URLs created by the parent for a file selected in this browser session
  // are embedded. Never fetch a URL supplied through persisted metadata.
  const localUrl = file.previewUrl?.startsWith('blob:') ? file.previewUrl : undefined;
  const image = ['png', 'jpg', 'jpeg', 'webp', 'tif', 'tiff'].includes(ext);
  return <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/45 p-3 sm:p-6"
    onClick={event => { if (event.target === event.currentTarget) onClose(); }}>
    <section ref={dialog} role="dialog" aria-modal="true" aria-labelledby="material-preview-title"
      className="flex max-h-[90dvh] w-full max-w-4xl flex-col overflow-hidden rounded-2xl bg-white shadow-xl">
      <div className="flex items-start justify-between gap-4 border-b border-slate-100 px-5 py-4">
        <div className="min-w-0"><p className="text-[10px] font-medium tracking-wider text-blue-600">资料预览</p>
          <h3 id="material-preview-title" className="mt-1 break-words text-sm font-semibold text-slate-900">{file.filename}</h3>
          <p className="mt-2 text-[11px] leading-5 text-slate-500">{sourceLabels[file.sourceType]} · {fileSize(file.size)} · {file.isActive ? '当前参与范围整理' : '已归档'}</p></div>
        <button ref={closeButton} type="button" className="button-secondary shrink-0 !px-3 !py-2" onClick={onClose} aria-label="关闭资料预览">关闭 ×</button>
      </div>
      <div className="min-h-0 overflow-auto p-4 sm:p-5">
        {file.isSample ? <>
          <p className="rounded-lg border border-amber-100 bg-amber-50 px-3 py-2 text-[11px] leading-6 text-amber-800">预置示例片段 · 以下内容用于说明交互，不是你的文件原文，也不是实时 OCR 或模型提取结果。</p>
          <pre className="mt-4 whitespace-pre-wrap break-words rounded-xl border border-slate-200 bg-slate-50 p-5 font-sans text-sm leading-8 text-slate-700">{sampleExcerpt(file)}</pre>
        </> : <>
          <p className="mb-4 rounded-lg border border-blue-100 bg-blue-50 px-3 py-2 text-[11px] leading-6 text-blue-800">本次选择的本机原文件 · 仅由浏览器显示，不上传、不调用模型。它的内容尚未用于生成候选知识点。</p>
          {localUrl && ext === 'pdf' ? <iframe src={localUrl} title={`${file.filename} 本机PDF预览`}
            className="h-[55dvh] min-h-72 w-full rounded-xl border border-slate-200 bg-slate-50" />
            : localUrl && image ? <div className="rounded-xl border border-slate-200 bg-slate-50 p-3"><img src={localUrl} alt={`${file.filename} 本机图片预览`} className="mx-auto max-h-[60dvh] max-w-full object-contain" />
              {['tif', 'tiff'].includes(ext) && <p className="mt-3 text-xs leading-6 text-slate-500">部分浏览器不支持 TIFF 预览。无法显示时，请在本机图片查看器中打开原文件。</p>}</div>
              : <div className="rounded-xl border border-dashed border-slate-200 bg-slate-50 p-6 text-sm leading-7 text-slate-600">
                {['ppt', 'pptx'].includes(ext)
                  ? '此处只展示演示文稿的文件信息，不在线转换 PPT / PPTX，也不读取其中内容。请用本机演示文稿软件查看原文件。'
                  : '这份资料当前只有浏览器中保存的文件信息。原文件未持久化，刷新页面或重新打开后可能无法继续预览；需要时请重新选择或替换本机文件。'}
              </div>}
        </>}
      </div>
      <p className="border-t border-slate-100 px-5 py-3 text-[10px] leading-5 text-slate-400">文件信息可保存在浏览器；原文件与本机预览地址不会持久化。这里只能核对资料，不代表系统已经读取或理解它。</p>
    </section>
  </div>;
}

export function PreviewMaterials({ course, busy, onAdd, onUpdate, onDelete, onAnalyze, onCancel }: Props) {
  const input = useRef<HTMLInputElement>(null);
  const [staged, setStaged] = useState<StagedFile[]>([]);
  const [replacement, setReplacement] = useState('');
  const [dragging, setDragging] = useState(false);
  const [errors, setErrors] = useState<string[]>([]);
  const [complete, setComplete] = useState(course.syllabus.material_completeness === 'COMPLETE');
  const [simulateFailure, setSimulateFailure] = useState(false);
  const [previewId, setPreviewId] = useState<string | null>(null);
  const [deleteId, setDeleteId] = useState<string | null>(null);
  const closePreview = useCallback(() => setPreviewId(null), []);
  const task = course.task;
  const running = task?.status === 'RUNNING';
  const locked = busy || running || course.archived;
  const activeDocuments = course.documents.filter(file => file.isActive);
  const archivedCount = course.documents.length - activeDocuments.length;
  const previewFile = course.documents.find(file => file.id === previewId);
  const replacementFile = activeDocuments.find(file => file.id === replacement);
  const progress = task ? Math.max(0, Math.min(100, Number.isFinite(task.progress) ? task.progress : 0)) : 0;

  useEffect(() => {
    setStaged([]); setReplacement(''); setDragging(false); setErrors([]);
    setComplete(course.syllabus.material_completeness === 'COMPLETE');
    setSimulateFailure(false); setPreviewId(null); setDeleteId(null);
    // A new course has a separate staging area. Metadata updates must not clear it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [course.id]);

  function chooseFiles(files: File[]) {
    if (locked) return;
    const nextErrors: string[] = [];
    if (replacement && files.length !== 1) {
      setErrors(['替换资料时请只选择一份新文件；若要添加多份，请先切换为“添加新资料”。']);
      return;
    }
    const accepted: StagedFile[] = [];
    for (const file of files) {
      if (!EXTENSIONS.has(extension(file.name)) || (file.type && !MIME_TYPES.has(file.type))) {
        nextErrors.push(`${file.name}：格式暂不支持，请选择 PDF、PPT/PPTX 或 PNG/JPG/WebP/TIFF 图片。`);
      } else if (file.size > MAX_BYTES) {
        nextErrors.push(`${file.name}：超过 30 MB，请先在本机压缩或拆分。`);
      } else if (file.size === 0) {
        nextErrors.push(`${file.name}：文件为空，请重新选择。`);
      } else {
        accepted.push({ key: `${Date.now()}-${Math.random().toString(36).slice(2)}`, file,
          sourceType: replacementFile?.sourceType || 'UNKNOWN' });
      }
    }
    setErrors(nextErrors);
    if (accepted.length) setStaged(current => replacement ? accepted : [...current, ...accepted]);
  }

  function startReplacement(file: PreviewDocument) {
    setReplacement(file.id); setStaged([]); setErrors([]); setDeleteId(null);
    input.current?.click();
  }

  function addFiles() {
    if (locked || !staged.length) return;
    if (replacement && (!replacementFile || staged.length !== 1)) {
      setErrors(['原资料已变化，请重新选择要替换的资料。']);
      return;
    }
    onAdd(staged.map(({ file, sourceType }) => ({ file, sourceType })), replacement || undefined);
    setStaged([]); setReplacement(''); setErrors([]);
  }

  return <section id="course-materials" aria-label="本地试用资料中心"
    className="no-print scroll-mt-5 rounded-2xl border border-slate-200 bg-white p-4 sm:p-6">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div><span className="eyebrow">01 / COURSE MATERIALS</span>
        <h2 className="mt-1 text-lg font-semibold text-slate-900">这门课的资料</h2>
        <p className="mt-2 max-w-2xl text-xs leading-6 text-slate-500">课件、笔记和教材分别标记来源，避免把“资料里有”当成“老师讲过”。</p></div>
      <span className="rounded-full bg-blue-50 px-3 py-1.5 text-[11px] text-blue-700">{activeDocuments.length} 份使用中{archivedCount > 0 ? ` · ${archivedCount} 份已归档` : ''}</span>
    </div>

    <div className="mt-4 rounded-xl border border-blue-100 bg-[#f0f5fc] px-4 py-3 text-[11px] leading-6 text-blue-800">
      <strong className="font-semibold">本地试用 · 不上传原文件。</strong> 这里保存文件名、来源等信息并演示处理流程；候选知识点仍来自预置示例，不读取你的文件做 OCR 或模型分析。原文件仅在本次页面中可预览，刷新后需重新选择。
    </div>
    {course.archived && <p role="status" className="mt-3 rounded-lg bg-slate-100 px-3 py-2 text-xs leading-6 text-slate-600">这门课程已归档，可查看资料信息；恢复课程后才能添加、修改或运行演示分析。</p>}

    <div className="mt-5 grid gap-3 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-end">
      <label className="block text-xs text-slate-600">添加方式
        <select className="field mt-2" value={replacement} disabled={locked}
          onChange={event => { setReplacement(event.target.value); setStaged([]); setErrors([]); }}>
          <option value="">添加新资料</option>
          {activeDocuments.map(file => <option key={file.id} value={file.id}>替换：{file.filename}</option>)}
        </select>
      </label>
      {replacement && <button type="button" className="button-quiet" disabled={locked}
        onClick={() => { setReplacement(''); setStaged([]); setErrors([]); }}>取消替换</button>}
    </div>

    <div onDragOver={event => { event.preventDefault(); if (!locked) setDragging(true); }}
      onDragLeave={event => { if (!(event.relatedTarget instanceof Node) || !event.currentTarget.contains(event.relatedTarget)) setDragging(false); }}
      onDrop={event => { event.preventDefault(); setDragging(false); chooseFiles(Array.from(event.dataTransfer.files)); }}
      className={`mt-3 flex flex-wrap items-center justify-between gap-4 rounded-xl border border-dashed p-4 transition-colors sm:p-5 ${dragging && !locked ? 'border-blue-500 bg-blue-50' : 'border-slate-300 bg-slate-50/70'} ${locked ? 'opacity-60' : ''}`}>
      <div className="flex min-w-0 items-center gap-3"><span aria-hidden="true" className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-white text-2xl text-blue-600 shadow-sm">↑</span>
        <div><p className="text-sm font-medium text-slate-700">{replacement ? '选择一份本机文件替换资料' : '拖入资料，或从本机选择'}</p>
          <p className="mt-1 text-[11px] leading-5 text-slate-500">PDF · PPT/PPTX · 图片，每份最多 30 MB</p></div></div>
      <button type="button" className="button-secondary" disabled={locked} onClick={() => input.current?.click()}>选择文件</button>
      <input ref={input} type="file" className="hidden" accept={ACCEPT} multiple={!replacement} disabled={locked}
        aria-label={replacement ? '选择本机替换文件' : '选择本机课程资料'}
        onChange={event => { chooseFiles(Array.from(event.target.files || [])); event.target.value = ''; }} />
    </div>
    {errors.length > 0 && <div role="alert" className="mt-3 rounded-xl border border-red-200 bg-red-50 p-3 text-xs leading-6 text-red-700">
      <ul className="space-y-1">{errors.map((error, index) => <li className="break-words" key={`${index}-${error}`}>{error}</li>)}</ul>
      <p className="mt-1 text-[11px]">未通过校验的文件不会加入；其他有效文件可以继续处理。校验仅检查格式和大小，不验证文档内容。</p>
    </div>}

    {staged.length > 0 && <div className="mt-3 rounded-xl border border-blue-100 bg-blue-50/40 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2"><h3 className="text-xs font-semibold text-slate-800">准备加入 · {staged.length} 份</h3>
        <button type="button" className="text-xs text-slate-500 underline underline-offset-4" disabled={locked} onClick={() => setStaged([])}>清空选择</button></div>
      <ul className="mt-3 max-h-72 divide-y divide-blue-100/70 overflow-y-auto">
        {staged.map(item => <li key={item.key} className="grid gap-2 py-3 sm:grid-cols-[minmax(0,1fr)_180px_auto] sm:items-center">
          <div className="min-w-0"><p className="break-words text-xs font-medium text-slate-700">{item.file.name}</p><p className="mt-1 text-[11px] text-slate-400">{fileSize(item.file.size)} · 仅本机文件</p></div>
          <SourceSelect label={`${item.file.name}的资料来源`} value={item.sourceType} disabled={locked}
            onChange={sourceType => setStaged(current => current.map(file => file.key === item.key ? { ...file, sourceType } : file))} />
          <button type="button" className="justify-self-start text-xs text-slate-500 underline underline-offset-4 sm:justify-self-end" disabled={locked}
            aria-label={`移除待加入的${item.file.name}`} onClick={() => setStaged(current => current.filter(file => file.key !== item.key))}>移除</button>
        </li>)}
      </ul>
      <p className="mt-3 text-[11px] leading-6 text-slate-500">{replacementFile
        ? `将替换“${replacementFile.filename}”。旧资料归档并保留替换关系；这个操作不会读取新文件或自动确认知识点。`
        : '请逐份确认来源；拿不准时保留“暂不清楚”，不要仅凭文件名认定它是课堂课件。'}</p>
      <button type="button" className="button-primary mt-3" disabled={locked} onClick={addFiles}>{replacement ? '确认替换本地资料' : `加入本地资料 · ${staged.length} 份`}</button>
    </div>}

    {course.documents.length ? <ul className="mt-5 divide-y divide-slate-100" aria-label="本地课程资料列表">
      {course.documents.map(file => <li key={file.id} className={`py-4 ${file.isActive ? '' : 'bg-slate-50/60'}`}>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0 flex-1"><div className="flex flex-wrap items-center gap-2"><p className="break-words text-xs font-semibold text-slate-800">{file.filename}</p>
            <span className={`rounded-full px-2 py-0.5 text-[10px] ${file.isSample ? 'bg-amber-50 text-amber-700' : 'bg-blue-50 text-blue-700'}`}>{file.isSample ? '预置示例' : '本机文件信息'}</span>
            {!file.isActive && <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] text-slate-500">已归档</span>}</div>
            <p className={`mt-2 text-[11px] leading-5 ${file.status === 'FAILED' ? 'text-red-600' : 'text-slate-400'}`}>{fileSize(file.size)} · {STATUS_LABELS[file.status]}</p>
            {file.supersedesId && <p className="mt-1 text-[10px] leading-5 text-blue-600">替换自：{course.documents.find(item => item.id === file.supersedesId)?.filename || '原资料（已移除）'}</p>}
          </div>
          <div className="w-full sm:w-44"><SourceSelect label={`修改${file.filename}的资料来源`} value={file.sourceType} disabled={locked}
            onChange={sourceType => onUpdate(file.id, { sourceType })} /></div>
        </div>
        <div className="mt-3 flex flex-wrap gap-x-4 gap-y-2 text-xs">
          <button type="button" className="text-blue-700 hover:underline" onClick={() => setPreviewId(file.id)}>{file.isSample ? '查看示例片段' : '查看文件 / 信息'}</button>
          {file.isActive && <button type="button" className="text-slate-500 hover:underline disabled:opacity-50" disabled={locked} onClick={() => startReplacement(file)}>替换资料</button>}
          <button type="button" className="text-slate-500 hover:underline disabled:opacity-50" disabled={locked}
            onClick={() => { onUpdate(file.id, { isActive: !file.isActive }); setDeleteId(null); }}>{file.isActive ? '归档' : '恢复使用'}</button>
          <button type="button" className="text-red-600 hover:underline disabled:opacity-50" disabled={locked} onClick={() => setDeleteId(file.id)}>删除</button>
        </div>
        {deleteId === file.id && <div role="alert" className="mt-3 rounded-lg border border-red-100 bg-red-50 p-3">
          <p className="text-xs font-medium text-red-800">删除“{file.filename}”的本地资料记录？</p>
          <p className="mt-1 text-[11px] leading-6 text-red-700">删除后无法从资料列表恢复；如只是暂时不使用，选择归档即可。本机原始文件不会被删除。</p>
          <div className="mt-2 flex flex-wrap gap-3"><button type="button" disabled={locked} className="rounded-lg bg-red-600 px-3 py-2 text-xs font-medium text-white disabled:opacity-50"
            onClick={() => { onDelete(file.id); setDeleteId(null); }}>确认删除记录</button>
            <button type="button" className="button-secondary !py-2" onClick={() => setDeleteId(null)}>保留资料</button></div>
        </div>}
      </li>)}
    </ul> : <div className="mt-5 rounded-xl bg-slate-50 px-4 py-6 text-center"><p className="text-sm text-slate-600">先加入第一份课程资料</p><p className="mt-2 text-xs leading-6 text-slate-400">可以先试一份课件，再加入教材，比较它们的来源角色。</p></div>}

    <div className="mt-5 border-t border-slate-100 pt-4">
      <label className="flex items-start gap-2 text-xs leading-6 text-slate-600"><input type="checkbox" className="mt-1.5 accent-blue-600" checked={complete} disabled={locked}
        onChange={event => setComplete(event.target.checked)} />我已添加目前能找到的全部课程资料（演示设置）</label>
      <p className="ml-5 text-[10px] leading-6 text-slate-400">资料完整与授课范围已确定是两件事；更不代表已经得到官方考试范围。</p>
      <div className="mt-3 flex flex-wrap items-center justify-between gap-3">
        <label className="flex items-center gap-2 text-[11px] text-slate-500"><input type="checkbox" checked={simulateFailure} disabled={locked} className="accent-blue-600"
          onChange={event => setSimulateFailure(event.target.checked)} />这次模拟分析失败，体验恢复流程</label>
        <button type="button" className="button-primary" disabled={locked || !activeDocuments.length || staged.length > 0}
          onClick={() => onAnalyze(complete, simulateFailure)}>{running ? '演示分析进行中…' : '运行演示分析 →'}</button>
      </div>
      {staged.length > 0 && <p className="mt-2 text-[11px] leading-6 text-amber-700">还有待加入的文件，请先加入或清空选择，再运行演示分析。</p>}
    </div>

    {task && <div className={`mt-4 rounded-xl border p-4 ${task.status === 'FAILED' ? 'border-red-100 bg-red-50/70' : 'border-blue-100 bg-blue-50/50'}`} aria-label="演示分析任务">
      <div className="flex flex-wrap items-start justify-between gap-3"><div><h3 className="text-xs font-semibold text-slate-800">{running ? '正在运行演示任务' : task.status === 'FAILED' ? '演示任务失败' : task.status === 'CANCELLED' ? '演示任务已取消' : '演示任务已完成'}</h3>
        <p role="status" className="mt-2 text-xs leading-6 text-slate-600">{task.message}</p></div>
        {running && <button type="button" className="button-secondary !py-2" onClick={onCancel}>取消演示任务</button>}</div>
      <div className="mt-3 flex items-center gap-3"><div className="h-2 flex-1 overflow-hidden rounded-full bg-white" role="progressbar" aria-label="演示任务进度" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(progress)}>
        <div className={`h-full rounded-full transition-all duration-500 ${task.status === 'FAILED' ? 'bg-red-400' : 'bg-blue-500'}`} style={{ width: `${progress}%` }} /></div>
        <span className="w-10 text-right text-xs tabular-nums text-slate-500">{Math.round(progress)}%</span></div>
      <ol className="mt-4 grid gap-2 text-[10px] sm:grid-cols-5">{STEPS.map((step, index) => {
        const done = task.status === 'SUCCEEDED' || index < task.stage;
        const current = running && index === task.stage;
        return <li key={step} aria-current={current ? 'step' : undefined} className={`flex items-center gap-2 rounded-lg px-2 py-2 ${current ? 'bg-white text-blue-700' : done ? 'text-blue-700' : 'text-slate-400'}`}>
          <span aria-hidden="true" className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-full ${done ? 'bg-blue-100' : 'bg-white'}`}>{done ? '✓' : index + 1}</span>{step}</li>;
      })}</ol>
      {task.status === 'FAILED' && <div className="mt-3 border-t border-red-100 pt-3"><p className="text-[11px] leading-6 text-red-700">这是主动触发的失败示例，不是 OCR 或供应商故障。已有范围决定保留；可以重新运行演示，真实服务仍需另外配置和验收。</p>
        <button type="button" className="button-secondary mt-2 !py-2" disabled={locked || !activeDocuments.length || staged.length > 0} onClick={() => { setSimulateFailure(false); onAnalyze(complete, false); }}>重试演示分析</button></div>}
      {task.status === 'CANCELLED' && <p className="mt-3 text-[11px] leading-6 text-slate-500">这次模拟已停止；资料信息仍在。可以点击“运行演示分析”重新开始，不会后台继续调用模型。</p>}
      {task.status === 'SUCCEEDED' && <p className="mt-3 text-[11px] leading-6 text-blue-700">演示流程完成，可以继续体验范围提问。即使加入了自己的文件，当前候选和来源内容仍为示例，不能用作真实课程结论。</p>}
    </div>}
    {previewFile && <MaterialPreview file={previewFile} onClose={closePreview} />}
  </section>;
}
