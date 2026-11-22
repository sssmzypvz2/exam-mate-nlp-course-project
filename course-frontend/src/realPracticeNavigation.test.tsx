// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { PracticePaper } from './practiceTypes';

const ids = vi.hoisted(() => ({
  user: 'e502ba01-d1d8-4383-981f-8fb840eea12e',
  course: '2b604a40-d388-4be0-bd4c-c137f53c8226',
  secondCourse: '4cec5f11-536d-4679-9c07-77e222b1a628',
  archivedCourse: '512b7f1f-7ac0-4f56-9cbd-14e5bfd885ff',
  foreignCourse: '7c0b8c63-fb27-4319-8312-cb916cdb565d',
  createdPaper: 'c34bb660-4dda-4c41-9ce8-6a9eb474a245',
  otherPaper: '3de3fcc3-b09b-481a-8c0d-4e157c91b698',
}));
const mocks = vi.hoisted(() => ({
  session: vi.fn(), course: vi.fn(), selectCourse: vi.fn(),
  settingsRendered: [] as string[], detailRendered: [] as string[],
}));
vi.mock('./useSession', () => ({useSession: mocks.session}));
vi.mock('./useCourse', () => ({useCourse: mocks.course}));
vi.mock('./components/Home', () => ({Brand: () => <span>考前搭子</span>, Home: () => <p>登录首页</p>}));
vi.mock('./components/ScopeProgress', () => ({ScopeProgress: () => <p>范围进度</p>}));
vi.mock('./components/AnalysisProgress', () => ({AnalysisProgress: () => <p>分析进度</p>}));
vi.mock('./components/AgentQuestion', () => ({AgentQuestion: () => <p>范围提问</p>}));
vi.mock('./components/CourseManager', () => ({CourseManager: () => <p>我的课程列表</p>}));
vi.mock('./components/PracticePanel', () => ({
  PracticePanel: ({courseId, onCreated, onLibrary}: {
    courseId: string; userId: string; onCreated: (paper: PracticePaper) => void; onLibrary: () => void;
  }) => {
    mocks.settingsRendered.push(courseId);
    return <section aria-label="模拟新建试卷页"><h1>新建设置：{courseId}</h1>
      <button type="button" onClick={() => onCreated({id: ids.createdPaper, course_id: courseId,
        status: 'QUEUED'} as PracticePaper)}>模拟 202 已保存任务</button>
      <button type="button" onClick={onLibrary}>设置页返回我的试卷</button>
    </section>;
  },
}));
vi.mock('./components/PracticePaperPage', () => ({
  PracticePaperPage: ({paperId, onLibrary, onCreate}: {
    paperId: string; userId: string; onLibrary: () => void; onCreate: (courseId: string) => void;
  }) => {
    mocks.detailRendered.push(paperId);
    return <section aria-label="模拟固定试卷详情"><h1>固定试卷：{paperId}</h1>
      <button type="button" onClick={onLibrary}>详情返回我的试卷</button>
      <button type="button" onClick={() => onCreate(ids.secondCourse)}>详情新建课程二试卷</button>
    </section>;
  },
}));
vi.mock('./components/PracticeLibrary', () => ({
  PracticeLibrary: ({courseId, filters, onFilters, onCourse, onOpen, onCreate}: {
    courseId?: string; courses: unknown[]; filters: {q: string; status: ''; offset: number};
    onFilters: (filters: {q: string; status: ''; offset: number}) => void;
    onCourse: (id?: string) => void; onOpen: (id: string) => void; onCreate: () => void;
  }) => <section aria-label="模拟我的试卷列表"><h1>查询列表</h1><p>课程筛选：{courseId || '全部'}</p>
    <input aria-label="模拟标题查询" value={filters.q}
      onChange={event => onFilters({...filters, q: event.target.value})}/>
    <button type="button" onClick={() => onOpen(ids.otherPaper)}>打开任意历史试卷</button>
    <button type="button" onClick={() => onCourse(ids.secondCourse)}>筛选课程二</button>
    <button type="button" onClick={() => onCourse()}>筛选全部课程</button>
    <button type="button" onClick={onCreate}>列表新建试卷</button>
  </section>,
}));

import RealApp from './RealApp';

const courses = [
  {id: ids.course, name: '课程一', archived: false},
  {id: ids.secondCourse, name: '课程二', archived: false},
  {id: ids.archivedCourse, name: '旧课程', archived: true},
];
let courseState: {
  courseId: string | null; selection: typeof courses[number] | null;
  courses: typeof courses; coursesLoading: boolean; data: {course: string} | null;
  busy: null; error: string; notice: string; questions: null; selectCourse: typeof mocks.selectCourse;
};
function url(view: string, values: Record<string, string> = {}) {
  window.history.replaceState(null, '', `/?${new URLSearchParams({workspace: '1', view, ...values})}`);
}
function query() {return new URLSearchParams(window.location.search);}
function select(id: string | null) {
  const selection = courses.find(course => course.id === id) || null;
  courseState.courseId = id;
  courseState.selection = selection;
  courseState.data = selection ? {course: selection.name} : null;
}
function navigation() {return within(screen.getByRole('navigation', {name: '网站导航'}));}

beforeEach(() => {
  url('papers');
  mocks.settingsRendered.length = 0; mocks.detailRendered.length = 0;
  mocks.selectCourse.mockReset(); mocks.selectCourse.mockImplementation((id: string) => select(id));
  courseState = {courseId: ids.course, selection: courses[0], courses, coursesLoading: false,
    data: {course: '课程一'}, busy: null, error: '', notice: '', questions: null,
    selectCourse: mocks.selectCourse};
  mocks.course.mockReturnValue(courseState);
  mocks.session.mockReturnValue({authenticated: true, user: {id: ids.user, role: 'STUDENT',
    must_change_password: false, display_name: '测试用户'}, busy: false, logout: vi.fn(), check: vi.fn()});
  vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
});
afterEach(() => {cleanup(); vi.restoreAllMocks();});

describe('RealApp practice page routing', () => {
  it('opens new settings and immediately deep-links a queued 202 task without waiting for generation', async () => {
    render(<RealApp/>);
    fireEvent.click(navigation().getByRole('button', {name: '新建试卷'}));
    await screen.findByRole('region', {name: '模拟新建试卷页'});
    expect(query().get('view')).toBe('practice');
    fireEvent.click(screen.getByRole('button', {name: '模拟 202 已保存任务'}));
    expect(query().get('view')).toBe('paper'); expect(query().get('paper')).toBe(ids.createdPaper);
    expect(query().get('course')).toBe(ids.course);
    await screen.findByText(`固定试卷：${ids.createdPaper}`);
    expect(screen.queryByRole('region', {name: '模拟新建试卷页'})).toBeNull();
  });

  it('keeps a separate library entry and returns to it from the fixed detail page', async () => {
    url('paper', {paper: ids.createdPaper, course: ids.course});
    render(<RealApp/>);
    await screen.findByText(`固定试卷：${ids.createdPaper}`);
    expect(navigation().getByRole('button', {name: '我的试卷'}).getAttribute('aria-current')).toBe('page');
    fireEvent.click(screen.getByRole('button', {name: '详情返回我的试卷'}));
    expect(query().get('view')).toBe('papers'); expect(query().has('paper')).toBe(false);
    expect(query().get('course')).toBe(ids.course);
    expect(screen.getByText(`课程筛选：${ids.course}`)).toBeTruthy();
    fireEvent.click(navigation().getByRole('button', {name: '新建试卷'}));
    await screen.findByRole('region', {name: '模拟新建试卷页'});
    fireEvent.click(screen.getByRole('button', {name: '设置页返回我的试卷'}));
    expect(query().get('view')).toBe('papers'); expect(screen.getByText('查询列表')).toBeTruthy();
  });

  it.each([ids.course, null])('opens an arbitrary queried paper independently of selected course %s', async selected => {
    select(selected); render(<RealApp/>);
    fireEvent.click(screen.getByRole('button', {name: '打开任意历史试卷'}));
    expect(query().get('paper')).toBe(ids.otherPaper); expect(query().has('course')).toBe(false);
    await screen.findByText(`固定试卷：${ids.otherPaper}`);
    expect(mocks.selectCourse).not.toHaveBeenCalled();
    expect(mocks.settingsRendered).toEqual([]);
  });

  it('preserves a library course filter and title query when returning from another course paper', async () => {
    render(<RealApp/>);
    fireEvent.change(screen.getByLabelText('模拟标题查询'), {target: {value: '积分'}});
    fireEvent.click(screen.getByRole('button', {name: '筛选课程二'}));
    expect(query().get('course')).toBe(ids.secondCourse);
    fireEvent.click(screen.getByRole('button', {name: '打开任意历史试卷'}));
    await screen.findByText(`固定试卷：${ids.otherPaper}`);
    expect(query().get('course')).toBe(ids.secondCourse);
    expect(mocks.selectCourse).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', {name: '详情返回我的试卷'}));
    expect(screen.getByText(`课程筛选：${ids.secondCourse}`)).toBeTruthy();
    expect((screen.getByLabelText('模拟标题查询') as HTMLInputElement).value).toBe('积分');
    expect(courseState.courseId).toBe(ids.course);
  });

  it('reopens a refreshed paper deep link with no selected course and without fetching through the course hook', async () => {
    select(null); url('paper', {paper: ids.otherPaper});
    const fetch = vi.spyOn(globalThis, 'fetch');
    const first = render(<RealApp/>);
    await screen.findByText(`固定试卷：${ids.otherPaper}`);
    first.unmount();
    render(<RealApp/>);
    await screen.findByText(`固定试卷：${ids.otherPaper}`);
    expect(query().get('paper')).toBe(ids.otherPaper); expect(mocks.settingsRendered).toEqual([]);
    expect(mocks.selectCourse).not.toHaveBeenCalled(); expect(fetch).not.toHaveBeenCalled();
  });

  it('uses the paper course callback when starting another paper rather than the prior selection', async () => {
    url('paper', {paper: ids.otherPaper}); render(<RealApp/>);
    await screen.findByText(`固定试卷：${ids.otherPaper}`);
    fireEvent.click(screen.getByRole('button', {name: '详情新建课程二试卷'}));
    await screen.findByText(`新建设置：${ids.secondCourse}`);
    expect(mocks.selectCourse).toHaveBeenCalledWith(ids.secondCourse);
    expect(query().get('view')).toBe('practice'); expect(query().get('course')).toBe(ids.secondCourse);
    expect(query().has('paper')).toBe(false); expect(mocks.settingsRendered).not.toContain(ids.course);
  });

  it('follows back and forward across library, new settings and a queued fixed paper', async () => {
    render(<RealApp/>);
    fireEvent.click(navigation().getByRole('button', {name: '新建试卷'}));
    await screen.findByRole('region', {name: '模拟新建试卷页'});
    fireEvent.click(screen.getByRole('button', {name: '模拟 202 已保存任务'}));
    await screen.findByText(`固定试卷：${ids.createdPaper}`);
    const push = vi.spyOn(window.history, 'pushState');
    act(() => window.history.back());
    await screen.findByRole('region', {name: '模拟新建试卷页'});
    expect(query().get('view')).toBe('practice');
    act(() => window.history.back());
    await screen.findByText('查询列表'); expect(query().get('view')).toBe('papers');
    act(() => window.history.forward());
    await screen.findByRole('region', {name: '模拟新建试卷页'});
    act(() => window.history.forward());
    await screen.findByText(`固定试卷：${ids.createdPaper}`);
    expect(push).not.toHaveBeenCalled();
  });

  it.each([
    [ids.foreignCourse, '当前账号无法打开这门课程'],
    [ids.archivedCourse, '这门课程已归档'],
  ])('never renders unrelated settings for an unavailable new-paper URL course %s', async (courseId, heading) => {
    url('practice', {course: courseId}); render(<RealApp/>);
    await screen.findByRole('heading', {name: heading});
    expect(mocks.settingsRendered).toEqual([]); expect(mocks.selectCourse).not.toHaveBeenCalled();
    expect(screen.queryByRole('region', {name: '模拟新建试卷页'})).toBeNull();
    expect(screen.queryByRole('combobox', {name: '切换课程'})).toBeNull();
    expect(courseState.courseId).toBe(ids.course);
  });

  it('waits for an explicit different course before exposing new-paper settings', async () => {
    url('practice', {course: ids.secondCourse});
    const view = render(<RealApp/>);
    expect(mocks.settingsRendered).not.toContain(ids.course);
    expect(mocks.selectCourse).toHaveBeenCalledWith(ids.secondCourse);
    view.rerender(<RealApp/>);
    await screen.findByText(`新建设置：${ids.secondCourse}`);
    expect(mocks.settingsRendered).not.toContain(ids.course);
  });

  it('lets a popstate paper deep link render without changing the selected course', async () => {
    render(<RealApp/>);
    act(() => {
      window.history.pushState(null, '', `/?workspace=1&view=paper&paper=${ids.otherPaper}&course=${ids.secondCourse}`);
      window.dispatchEvent(new PopStateEvent('popstate'));
    });
    await screen.findByText(`固定试卷：${ids.otherPaper}`);
    await waitFor(() => expect(mocks.selectCourse).not.toHaveBeenCalled());
    expect(courseState.courseId).toBe(ids.course);
  });
});
