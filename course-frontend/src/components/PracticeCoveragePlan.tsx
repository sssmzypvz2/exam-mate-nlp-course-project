import type { PracticeCoverage } from '../practiceTypes';

export function PracticeCoveragePlan({coverage,saved=false}:{coverage:PracticeCoverage|null|undefined;saved?:boolean}){
  if(!coverage)return null;
  return <section className="practice-coverage-plan" aria-label={saved?'本次命题计划':'命题覆盖计划'}>
    <p className="practice-coverage-title">{saved?'本次命题计划':'命题覆盖计划'}</p>
    <p className="practice-coverage-chapters">计划覆盖 {coverage.covered_chapter_count} / {coverage.chapter_count} 个章节</p>
    <p className="practice-coverage-topics">本次选取 {coverage.selected_topic_count} 个知识点（可用 {coverage.topic_count}）</p>
    {coverage.uncovered_chapters.length>0&&<details className="practice-coverage-excluded"><summary>本次未安排：{coverage.uncovered_chapters.length} 个章节</summary><ul>{coverage.uncovered_chapters.map((chapter,index)=><li key={`${chapter}:${index}`}>{chapter}</li>)}</ul><p>增加题量可安排更多章节；本次不要求逐个知识点全部出题。</p></details>}
    {saved&&<p className="practice-coverage-note">按提交出题时的范围保存，仅表示命题安排。</p>}
  </section>;
}
