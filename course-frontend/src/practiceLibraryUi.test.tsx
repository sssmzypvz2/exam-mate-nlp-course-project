// @vitest-environment jsdom
import { useState } from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PracticeLibrary } from './components/PracticeLibrary';
import type { LibraryFilters } from './components/PracticeLibrary';
import { ApiError } from './api';
import { practiceApi } from './practiceApi';
import { weakModelNotice } from './practice';
import type { PracticeLibrary as LibraryData, PracticeLibraryItem } from './practiceTypes';

const courses = [{id: 'c1', name: '我的数学课', archived: false}, {id: 'c2', name: '我的网络课', archived: false},
  {id: 'old', name: '我的旧课程', archived: true}];
function paper(overrides: Partial<PracticeLibraryItem> = {}): PracticeLibraryItem {
  return {id: 'fixed-paper', course_id: 'c1', course_name: '我的数学课', title: '积分模拟卷', status: 'SUCCEEDED',
    tier_id: 'basic', model: 'current-model', mode: 'MOCK', difficulty: 'STANDARD', question_count: 5,
    created_at: '2026-10-17T05:00:00Z', answers_revealed: false, progress: null, ...overrides};
}
function data(papers: PracticeLibraryItem[] = [], total = papers.length, offset = 0): LibraryData {
  return {papers, total, offset, limit: 12};
}
const callbacks = {onFilters: vi.fn(), onCourse: vi.fn(), onOpen: vi.fn(), onCreate: vi.fn()};
function Harness({initial = {q: '', status: '', offset: 0}, selectedCourse}: {initial?: LibraryFilters; selectedCourse?: string}) {
  const [filters, setFilters] = useState<LibraryFilters>(initial);
  const [courseId, setCourseId] = useState(selectedCourse);
  return <PracticeLibrary courses={courses} courseId={courseId} filters={filters}
    onFilters={next => {callbacks.onFilters(next); setFilters(next);}}
    onCourse={next => {callbacks.onCourse(next); setCourseId(next); setFilters(current => ({...current, offset: 0}));}}
    onOpen={callbacks.onOpen} onCreate={callbacks.onCreate}/>;
}
beforeEach(() => {
  Object.values(callbacks).forEach(callback => callback.mockReset());
  vi.spyOn(practiceApi, 'library').mockResolvedValue(data());
});
afterEach(() => {cleanup(); vi.useRealTimers(); vi.restoreAllMocks();});

describe('practice library queries and metadata', () => {
  it('keeps a warning-delivered paper accessible and displays its warning summary',async()=>{
    vi.mocked(practiceApi.library).mockResolvedValue(data([paper({progress:{stage:'COMPLETED_WITH_WARNINGS',message:'试卷已生成，部分题目仍需核对；请留意逐题提示',updated_at:'2026-10-17T05:02:00Z'}})]));
    render(<Harness/>);await screen.findByText(weakModelNotice);expect(screen.getByText('待作答')).toBeTruthy();expect(screen.queryByText(/部分题目仍需核对/)).toBeNull();
    expect(screen.queryByText('试卷已准备好，可以开始作答。')).toBeNull();fireEvent.click(screen.getByRole('button',{name:/开始作答/}));expect(callbacks.onOpen).toHaveBeenCalledWith('fixed-paper');
  });
  it('shows account-scoped course/title metadata and opens only the selected summary ID', async () => {
    vi.mocked(practiceApi.library).mockResolvedValue(data([paper()]));
    const read = vi.spyOn(practiceApi, 'read');
    render(<Harness/>); await screen.findByRole('button', {name: '积分模拟卷'});
    expect(screen.getByLabelText('试卷查询结果')).toBeTruthy();
    expect(screen.getAllByText('我的数学课').length).toBeGreaterThan(0);
    expect(screen.getByText('模拟卷 · 5 题 · 基础 · 标准')).toBeTruthy();
    expect(screen.queryByText('参考答案')).toBeNull(); expect(read).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', {name: '积分模拟卷'}));
    expect(callbacks.onOpen).toHaveBeenCalledWith('fixed-paper');
  });

  it('submits trimmed title search only on form submission and resets the page', async () => {
    vi.mocked(practiceApi.library).mockResolvedValue(data([paper()], 30, 12));
    render(<Harness initial={{q: '旧关键词', status: 'FAILED', offset: 12}}/>);
    await screen.findByRole('button', {name: '积分模拟卷'});
    fireEvent.change(screen.getByLabelText('搜索试卷标题'), {target: {value: '  新积分题 & 计算  '}});
    expect(practiceApi.library).toHaveBeenCalledTimes(1);
    vi.mocked(practiceApi.library).mockResolvedValue(data());
    fireEvent.submit(screen.getByLabelText('搜索试卷标题').closest('form')!);
    await waitFor(() => expect(practiceApi.library).toHaveBeenLastCalledWith({
      course_id: undefined, q: '新积分题 & 计算', status: 'FAILED', offset: 0, limit: 12,
    }, expect.any(AbortSignal)));
    expect(callbacks.onFilters).toHaveBeenCalledWith({q: '新积分题 & 计算', status: 'FAILED', offset: 0});
  });

  it('uses direct status and course options while retaining title and resetting pagination', async () => {
    render(<Harness initial={{q: '积分', status: '', offset: 0}}/>);
    await screen.findByText('没有符合条件的试卷');
    fireEvent.click(screen.getByRole('button', {name: '生成中', exact: true}));
    await waitFor(() => expect(practiceApi.library).toHaveBeenLastCalledWith(expect.objectContaining({q: '积分', status: 'RUNNING', offset: 0}), expect.any(AbortSignal)));
    fireEvent.click(screen.getByRole('button', {name: '我的网络课', exact: true}));
    await waitFor(() => expect(practiceApi.library).toHaveBeenLastCalledWith(expect.objectContaining({course_id: 'c2', q: '积分', status: 'RUNNING', offset: 0}), expect.any(AbortSignal)));
    expect(screen.getByRole('button', {name: '我的网络课', exact: true}).getAttribute('aria-pressed')).toBe('true');
    expect(screen.getByRole('button', {name: '我的旧课程 · 已归档'})).toBeTruthy();
    fireEvent.click(screen.getByRole('button', {name: '清除筛选'}));
    await waitFor(() => expect(practiceApi.library).toHaveBeenLastCalledWith({course_id: undefined, q: '', status: undefined, offset: 0, limit: 12}, expect.any(AbortSignal)));
    expect((screen.getByLabelText('搜索试卷标题') as HTMLInputElement).value).toBe('');
    expect(screen.queryByRole('combobox')).toBeNull();
  });

  it('pages on the server and clamps an emptied last page after deletion', async () => {
    vi.mocked(practiceApi.library).mockResolvedValueOnce(data([paper()], 25))
      .mockResolvedValueOnce(data([paper({id: 'second-page', title: '第二页试卷'})], 25, 12))
      .mockResolvedValueOnce(data([], 13, 24))
      .mockResolvedValueOnce(data([paper({id: 'last-remains', title: '保留试卷'})], 13, 12));
    render(<Harness/>); await screen.findByRole('button', {name: '积分模拟卷'});
    expect(screen.getByRole('button', {name: '上一页'}).hasAttribute('disabled')).toBe(true);
    fireEvent.click(screen.getByRole('button', {name: '下一页'}));
    await screen.findByRole('button', {name: '第二页试卷'});
    expect(screen.getByText('第 2 / 3 页')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', {name: '下一页'}));
    await screen.findByRole('button', {name: '保留试卷'});
    expect(practiceApi.library).toHaveBeenLastCalledWith(expect.objectContaining({offset: 12, limit: 12}), expect.any(AbortSignal));
    expect(screen.getByRole('button', {name: '下一页'}).hasAttribute('disabled')).toBe(true);
  });

  it('offers creation in an empty library and keeps a filtered-empty result separate', async () => {
    const view = render(<Harness/>); await screen.findByText('还没有出题记录');
    fireEvent.click(screen.getByRole('button', {name: '创建第一份试卷'}));
    expect(callbacks.onCreate).toHaveBeenCalledOnce(); view.unmount();
    render(<Harness selectedCourse="c1"/>); await screen.findByText('没有符合条件的试卷');
    expect(screen.queryByRole('button', {name: '创建第一份试卷'})).toBeNull();
    expect(screen.getByRole('button', {name: '清除筛选'})).toBeTruthy();
  });

  it('rejects metadata from a different course under an explicit course filter', async () => {
    vi.mocked(practiceApi.library).mockResolvedValue(data([paper({course_id: 'c2', title: '不应出现的课程二'})]));
    render(<Harness selectedCourse="c1"/>);
    await screen.findByRole('alert'); expect(screen.queryByText('不应出现的课程二')).toBeNull();
    expect(screen.getByRole('alert').textContent).toContain('试卷记录与查询条件不一致');
  });
});

describe('practice library pending tasks and request isolation', () => {
  it('shows a repair stage as the same saved pending paper and opens its progress without requesting new generation',async()=>{
    vi.useFakeTimers();vi.mocked(practiceApi.library).mockResolvedValue(data([paper({status:'RUNNING',progress:{stage:'REPAIR_1',message:'正在调整第 1 轮，已保留通过核对的题目',updated_at:'2026-10-17T05:02:00Z'}})]));
    const create=vi.spyOn(practiceApi,'create');const read=vi.spyOn(practiceApi,'read');
    render(<Harness/>);await act(async()=>{});
    expect(screen.getByText('正在调整第 1 轮，已保留通过核对的题目')).toBeTruthy();fireEvent.click(screen.getByRole('button',{name:/查看进度/}));
    expect(callbacks.onOpen).toHaveBeenCalledWith('fixed-paper');expect(create).not.toHaveBeenCalled();expect(read).not.toHaveBeenCalled();
  });
  it('polls saved pending progress and opens the same paper ID before and after readiness', async () => {
    vi.useFakeTimers();
    const pending = paper({status: 'RUNNING', progress: {stage: 'GENERATION', message: '真实生成阶段', updated_at: '2026-10-17T05:00:00Z'}});
    vi.mocked(practiceApi.library).mockResolvedValueOnce(data([pending])).mockResolvedValueOnce(data([paper()]));
    render(<Harness/>); await act(async () => {await Promise.resolve();});
    expect(screen.getByText('真实生成阶段')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', {name: /查看进度/}));
    expect(callbacks.onOpen).toHaveBeenLastCalledWith('fixed-paper');
    await act(async () => {await vi.advanceTimersByTimeAsync(4000);});
    expect(screen.queryByText('真实生成阶段')).toBeNull();
    fireEvent.click(screen.getByRole('button', {name: /开始作答/}));
    expect(callbacks.onOpen).toHaveBeenLastCalledWith('fixed-paper');
    expect(practiceApi.library).toHaveBeenCalledTimes(2);
    await act(async () => {await vi.advanceTimersByTimeAsync(8000);});
    expect(practiceApi.library).toHaveBeenCalledTimes(2);
  });

  it('aborts an obsolete filter request and ignores its late result without exposing an old title', async () => {
    let releaseOld!: (value: LibraryData) => void;
    vi.mocked(practiceApi.library).mockImplementationOnce(() => new Promise(resolve => {releaseOld = resolve;}))
      .mockResolvedValueOnce(data([paper({title: '新筛选结果'})]));
    const props = {courses, onFilters: callbacks.onFilters, onCourse: callbacks.onCourse,
      onOpen: callbacks.onOpen, onCreate: callbacks.onCreate};
    const view = render(<PracticeLibrary {...props} filters={{q: 'old', status: '', offset: 0}}/>);
    const oldSignal = vi.mocked(practiceApi.library).mock.calls[0][1]!;
    view.rerender(<PracticeLibrary {...props} filters={{q: 'new', status: '', offset: 0}}/>);
    await screen.findByRole('button', {name: '新筛选结果'}); expect(oldSignal.aborted).toBe(true);
    await act(async () => {releaseOld(data([paper({title: '迟到旧私有结果'})]));});
    expect(screen.queryByText('迟到旧私有结果')).toBeNull();
    expect(screen.getByRole('button', {name: '新筛选结果'})).toBeTruthy();
  });

  it('does not endlessly retry a 404 but permits an explicit refresh', async () => {
    vi.useFakeTimers();
    vi.mocked(practiceApi.library).mockRejectedValueOnce(new ApiError('没有找到这门课程', 404)).mockResolvedValueOnce(data());
    render(<Harness selectedCourse="c1"/>); await act(async () => {await Promise.resolve();});
    expect(screen.getByRole('alert').textContent).toContain('没有找到这门课程');
    await act(async () => {await vi.advanceTimersByTimeAsync(24_000);});
    expect(practiceApi.library).toHaveBeenCalledTimes(1);
    fireEvent.click(within(screen.getByRole('alert')).getByRole('button', {name: '重新查询'}));
    await act(async () => {await Promise.resolve();});
    expect(practiceApi.library).toHaveBeenCalledTimes(2); expect(screen.getByText('没有符合条件的试卷')).toBeTruthy();
  });
});
