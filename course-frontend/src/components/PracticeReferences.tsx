import { useEffect,useRef,useState } from 'react';
import { practiceApi } from '../practiceApi';
import type { PracticeProfile,PracticeReference,PracticeSelection } from '../practiceTypes';
import { courseLevelNames as levelNames,difficultyNames,examStyleNames as examNames,referenceDifficultyNames as relativeDifficulty } from '../practice';

const defaultProfile:PracticeProfile={course_level:'UNDERGRADUATE',exam_style:'MIXED'};
const kindNames={PAST_EXAM:'历年真题',REFERENCE:'参考题'};
const statusNames={QUEUED:'排队解析',RUNNING:'正在解析',SUCCEEDED:'可选用',FAILED:'解析未完成'};
const busyReference=(reference:PracticeReference)=>reference.is_active&&['QUEUED','RUNNING'].includes(reference.status);
function OptionRow<T extends string>({label,value,items,disabled,onChange}:{label:string;value:T;items:{value:T;label:string}[];disabled:boolean;onChange:(value:T)=>void}){
  return <fieldset disabled={disabled}><legend className="mb-2 text-xs text-slate-500">{label}</legend><div className="flex flex-wrap gap-2">{items.map(item=><button type="button" key={item.value} aria-pressed={value===item.value} className={`min-h-10 rounded-lg border px-4 py-2 text-xs disabled:opacity-40 ${value===item.value?'border-blue-500 bg-blue-50 font-medium text-blue-700':'border-slate-200 bg-white text-slate-600 hover:border-blue-300'}`} onClick={()=>onChange(item.value)}>{item.label}</button>)}</div></fieldset>;
}
export function PracticeReferences({courseId,selection,disabled,onChange}:{courseId:string;selection:PracticeSelection;disabled:boolean;onChange:(changes:Partial<PracticeSelection>)=>void}){
  const [open,setOpen]=useState(false);const [items,setItems]=useState<PracticeReference[]>([]);const [kind,setKind]=useState<'PAST_EXAM'|'REFERENCE'>('PAST_EXAM');
  const [loading,setLoading]=useState(true);const [uploading,setUploading]=useState(false);const [error,setError]=useState('');const [refresh,setRefresh]=useState(0);
  const action=useRef<AbortController|null>(null);const archiveKeys=useRef(new Map<string,string>());const onChangeRef=useRef(onChange);onChangeRef.current=onChange;
  const selected=selection.reference_ids||[];const profile=selection.profile||defaultProfile;
  const profileChange=<K extends keyof PracticeProfile>(field:K,value:PracticeProfile[K])=>onChange({profile:{...profile,[field]:value}});
  useEffect(()=>()=>action.current?.abort(),[]);
  useEffect(()=>{
    if(loading)return;const valid=selected.filter(id=>items.some(item=>item.id===id&&item.is_active&&item.status==='SUCCEEDED'));
    if(valid.length!==selected.length)onChangeRef.current({reference_ids:valid});
  },[items,loading,selected.join('|')]);
  useEffect(()=>{
    const controller=new AbortController();let timer:ReturnType<typeof setTimeout>|undefined;setLoading(true);
    const load=()=>{void practiceApi.references(courseId,controller.signal).then(result=>{
      if(controller.signal.aborted)return;if(result.references.some(item=>item.course_id!==courseId))throw new Error('参考题记录与当前课程不一致，请刷新后重新选择。');
      setItems(result.references);setError('');if(result.references.some(busyReference))timer=setTimeout(load,2000);
    }).catch(error=>{if(!controller.signal.aborted){setError(error instanceof Error?error.message:'暂时无法读取参考题，请重试。');timer=setTimeout(load,5000);}}).finally(()=>{if(!controller.signal.aborted)setLoading(false);});};load();
    return()=>{clearTimeout(timer);controller.abort();};
  },[courseId,refresh]);
  const upload=async(file:File)=>{
    if(file.size>30*1024*1024){setError('参考题文件请控制在 30 MB 以内。');return;}
    if(!/\.(pdf|ppt|pptx|png|jpe?g|webp|tiff?)$/i.test(file.name)){setError('请上传 PDF、PPT 或图片格式的真题与参考题。');return;}
    action.current?.abort();const controller=new AbortController();action.current=controller;setUploading(true);setError('');
    try{const value=await practiceApi.uploadReference(courseId,file,kind,controller.signal);if(controller.signal.aborted)return;if(value.course_id!==courseId)throw new Error('上传结果与当前课程不一致。');setItems(current=>[value,...current.filter(item=>item.id!==value.id)]);setOpen(true);setRefresh(value=>value+1);}
    catch(error){if(!controller.signal.aborted)setError(error instanceof Error?error.message:'上传未完成，请重试。');}finally{if(!controller.signal.aborted)setUploading(false);}
  };
  const archive=async(id:string)=>{
    action.current?.abort();const controller=new AbortController();action.current=controller;setUploading(true);setError('');
    if(!archiveKeys.current.has(id))archiveKeys.current.set(id,crypto.randomUUID());
    try{const result=await practiceApi.archiveReference(id,archiveKeys.current.get(id)!,controller.signal);if(controller.signal.aborted)return;if(result.course_id!==courseId)throw new Error('参考题记录与当前课程不一致。');setItems(current=>current.map(item=>item.id===id?result:item));onChangeRef.current({reference_ids:selected.filter(value=>value!==id)});}
    catch(error){if(!controller.signal.aborted)setError(error instanceof Error?error.message:'移除未完成，请重试。');}finally{if(!controller.signal.aborted)setUploading(false);}
  };
  const selectedActive=items.filter(item=>selected.includes(item.id)&&item.is_active&&item.status==='SUCCEEDED');
  const hasReferences=selectedActive.length>0;
  return <details open={open} className="mt-6 rounded-xl border border-slate-200" aria-label="出题参考"><summary className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-2 px-4 py-4" onClick={event=>{event.preventDefault();setOpen(current=>!current);}}><span className="text-sm font-medium text-slate-700">出题参考 <span className="ml-1 text-[10px] font-normal text-slate-400">可选</span></span><span className="text-[11px] text-slate-400">{hasReferences?`已选 ${selectedActive.length} 份 · ${relativeDifficulty[selection.difficulty]}`:`无样题 · ${levelNames[profile.course_level]} · ${difficultyNames[selection.difficulty]}`} <span aria-hidden="true" className="ml-2">{open?'−':'+'}</span></span></summary>
    {open&&<div className="space-y-5 border-t border-slate-100 px-4 py-5"><p className="text-xs leading-6 text-slate-500">有真题就参考题型、风格与难度；没有也可以直接出题。样题不会扩大已定位的授课范围，也不代表今年考试范围。</p>
      <div><OptionRow label="上传资料类型" value={kind} items={[{value:'PAST_EXAM',label:'历年真题'},{value:'REFERENCE',label:'参考题'}]} disabled={disabled||uploading} onChange={setKind}/><label className="mt-3 block text-xs text-slate-500">上传真题或参考题<input type="file" aria-label="上传真题或参考题" className="field mt-2 !text-xs" accept=".pdf,.ppt,.pptx,.png,.jpg,.jpeg,.webp,.tif,.tiff" disabled={disabled||uploading} onChange={event=>{const file=event.target.files?.[0];event.target.value='';if(file)void upload(file);}}/></label><p className="mt-2 text-[10px] leading-6 text-slate-400">PDF / PPT / 图片，单份最多 30 MB、40 页或张。扫描图片需要云 OCR，会消耗部署者的 API 额度；每份最多处理 20 次 OCR。</p>{uploading&&<p role="status" className="mt-2 text-xs text-blue-700">正在保存资料…</p>}</div>
      {error&&<p role="alert" className="rounded-lg bg-amber-50 px-3 py-2 text-xs leading-6 text-amber-800">{error}<button type="button" className="ml-2 underline" disabled={uploading} onClick={()=>setRefresh(value=>value+1)}>重新读取</button></p>}
      {items.some(item=>item.is_active)&&<div><div className="mb-2 flex flex-wrap items-center justify-between gap-2"><p className="text-xs text-slate-500">选用参考 · 最多 3 份</p><button type="button" className="button-quiet !py-1 !text-[10px]" disabled={disabled||uploading||!selected.length} onClick={()=>onChange({reference_ids:[]})}>不使用样题</button></div><ul className="space-y-2">{items.filter(item=>item.is_active).map(item=>{const chosen=selected.includes(item.id);const available=item.status==='SUCCEEDED';return <li key={item.id} className="rounded-lg border border-slate-200 px-3 py-3"><div className="flex flex-wrap items-start justify-between gap-2"><button type="button" disabled={disabled||uploading||!available||(!chosen&&selected.length>=3)} aria-pressed={chosen} className={`min-h-10 min-w-0 flex-1 rounded-lg px-3 py-2 text-left text-xs leading-6 disabled:opacity-50 ${chosen?'bg-blue-50 font-medium text-blue-700':'bg-slate-50 text-slate-600'}`} onClick={()=>onChange({reference_ids:chosen?selected.filter(value=>value!==item.id):[...selected,item.id]})}><span className="block break-words">{item.filename}</span><span className="text-[10px] font-normal text-slate-400">{kindNames[item.kind]} · {statusNames[item.status]}{item.page_count?` · ${item.page_count} 页/张`:''}</span></button><button type="button" className="button-quiet !px-2 !text-[10px]" disabled={disabled||uploading} aria-label={`移除参考题 ${item.filename}`} onClick={()=>void archive(item.id)}>移除</button></div>{item.progress?.message&&item.status!=='SUCCEEDED'&&<p role="status" className="mt-2 text-[11px] leading-6 text-slate-500">{item.progress.message}</p>}{item.warnings.map((warning,index)=><p key={index} className="mt-2 text-[10px] leading-6 text-amber-700">{warning}</p>)}{item.summary&&<details className="mt-2 text-[11px] text-slate-400"><summary className="cursor-pointer">查看解析摘要</summary><p className="mt-2 max-h-36 overflow-y-auto whitespace-pre-wrap break-words leading-6">{item.summary}</p></details>}</li>;})}</ul></div>}
      {loading&&!items.length&&<p className="text-xs text-slate-400">正在读取本课程参考题…</p>}
      <div className="space-y-4 border-t border-slate-100 pt-5"><p className="text-xs leading-6 text-slate-500">{hasReferences?'已选样题会帮助校准风格，下面的要求可以继续补充。':'没样题也没关系，按课程内容和下面的要求估计；不确定时可保留默认值。'}</p><OptionRow label="课程层次" value={profile.course_level} items={Object.entries(levelNames).map(([value,label])=>({value:value as PracticeProfile['course_level'],label}))} disabled={disabled} onChange={value=>profileChange('course_level',value)}/><OptionRow label="考试侧重" value={profile.exam_style} items={Object.entries(examNames).map(([value,label])=>({value:value as PracticeProfile['exam_style'],label}))} disabled={disabled} onChange={value=>profileChange('exam_style',value)}/>
      <div className="grid gap-4 sm:grid-cols-[1fr_10rem]"><label className="block text-xs text-slate-500">院校 / 专业背景 · 可选<input className="field mt-2" aria-label="院校与专业背景" maxLength={120} disabled={disabled} placeholder="例如：某校计算机专业，大二课程" value={profile.institution_context||''} onChange={event=>profileChange('institution_context',event.target.value)}/><span className="mt-1 block text-[10px] leading-6 text-slate-400">只作课程背景，不按学校名气判断题目难度。</span></label><label className="block text-xs text-slate-500">考试时长 · 可选<input type="number" className="field mt-2" aria-label="考试时长（分钟）" min={15} max={240} step={1} disabled={disabled} placeholder="15–240 分钟" value={profile.duration_minutes??''} onChange={event=>{const value=event.target.value;profileChange('duration_minutes',value?Number(value):undefined);}}/></label></div><label className="block text-xs text-slate-500">老师的出题要求 · 可选<textarea className="field mt-2 min-h-24 text-xs leading-7" aria-label="老师的出题要求" maxLength={1000} disabled={disabled} placeholder="例如：重理解、计算题要写过程，不要求超出课堂的技巧。" value={profile.instructor_requirements||''} onChange={event=>profileChange('instructor_requirements',event.target.value)}/></label></div>
    </div>}
  </details>;
}



