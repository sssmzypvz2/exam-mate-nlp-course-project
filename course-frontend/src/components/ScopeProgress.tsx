import type { Syllabus } from '../types';
import { scopeCertainty } from '../questionPresentation';
import { rangeCertainty } from '../scopePresentation';
export function ScopeProgress({data,paused,busy,onPause,onResume}:{data:Syllabus|null;paused:boolean;busy:boolean;onPause:()=>void;onResume:()=>void}) {
  const ratio=Math.max(0,Math.min(1,rangeCertainty(data,scopeCertainty)));
  const percent=Math.round(ratio*1000)/10;
  return <section className="scope-progress-panel no-print mb-7" aria-label="范围定位程度"><div className="flex items-center justify-between gap-3"><div className="flex items-baseline gap-3"><h2 className="text-sm font-medium text-slate-700">范围定位程度</h2><span className="text-lg font-semibold tabular-nums text-slate-800">{percent.toFixed(1)}%</span></div><button className={paused?'button-primary':'button-secondary'} disabled={busy} onClick={paused?onResume:onPause}>{busy?'正在保存…':paused?'继续确认 →':'暂停确认'}</button></div><div className="mt-4 h-2 overflow-hidden rounded-full bg-slate-200/70" role="progressbar" aria-label="课程范围定位程度" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}><div className="h-full rounded-full bg-blue-500 transition-[width] duration-500" style={{width:`${ratio*100}%`}}/></div><details className="mt-2 text-[10px] text-slate-400"><summary className="cursor-pointer">进度说明</summary><p className="mt-2 leading-5">范围定位综合直接确认与范围推定。直接确认来自逐项回答，范围推定来自章节或专题回答，有单独标签，可追溯和撤销，不替代逐项确认，也不代表考试范围。</p></details></section>;
}

