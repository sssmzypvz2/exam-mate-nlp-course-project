// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CourseManager } from './components/CourseManager';
import type { CourseSelection } from './types';

afterEach(cleanup);
const courses: CourseSelection[] = [
  {id: 'c2', name: 'TCP 课程 2', archived: false, created_at: '2026-10-17T05:00:00Z'},
  {id: 'c10', name: 'TCP 课程 10', archived: false, created_at: '2026-10-19T05:00:00Z'},
  {id: 'old', name: '归档课程', archived: true, created_at: '2026-10-18T05:00:00Z'},
  {id: 'legacy', name: '未标日期课程', archived: false},
];
function setup(overrides: Partial<Parameters<typeof CourseManager>[0]> = {}) {
  const props = {courses, loading: false, busy: false, onCreate: vi.fn().mockResolvedValue(true),
    onUpdate: vi.fn().mockResolvedValue(true), onOpen: vi.fn(), ...overrides};
  return {props, ...render(<CourseManager {...props}/>)};
}
const displayed = () => screen.queryAllByRole('article').map(card => card.getAttribute('aria-label'));

describe('course collection filtering and safe ordering', () => {
  it('orders by real creation dates or natural names without mutating input, and filters normalized names', () => {
    const originalOrder = courses.map(course => course.id);
    setup();
    expect(displayed()).toEqual(['TCP 课程 10', 'TCP 课程 2', '未标日期课程']);
    fireEvent.click(screen.getByRole('button', {name: '名称排序'}));
    expect(displayed().filter(name => name?.startsWith('TCP'))).toEqual(['TCP 课程 2', 'TCP 课程 10']);
    expect(courses.map(course => course.id)).toEqual(originalOrder);
    fireEvent.change(screen.getByRole('searchbox', {name: '搜索课程名称'}), {target: {value: '  ｔｃｐ 课程 ２  '}});
    expect(displayed()).toEqual(['TCP 课程 2']);
    fireEvent.change(screen.getByRole('searchbox'), {target: {value: '不存在'}});
    expect(screen.getByText('没有找到这门课程')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', {name: '清空搜索', exact: true}));
    expect(screen.getByRole('searchbox').getAttribute('value')).toBe('');
    expect(displayed()).toHaveLength(3);
    expect(screen.queryByRole('combobox')).toBeNull();
  });

  it('switches current and archived views, preserves searching, and restores with the original id', async () => {
    const {props} = setup();
    fireEvent.change(screen.getByRole('searchbox'), {target: {value: '归档'}});
    fireEvent.click(screen.getByRole('button', {name: '已归档 1'}));
    expect(displayed()).toEqual(['归档课程']);
    expect(within(screen.getByRole('article', {name: '归档课程'})).queryByRole('button', {name: '进入课程'})).toBeNull();
    fireEvent.click(screen.getByRole('button', {name: '恢复'}));
    expect(props.onUpdate).toHaveBeenCalledWith('old', {archived: false});
    expect(props.onOpen).not.toHaveBeenCalled();
  });

  it('separates loading, first-course, archived-empty and filtered-empty states', () => {
    const {rerender, props} = setup({courses: [], loading: true});
    expect(screen.getByRole('status').textContent).toContain('正在读取课程');
    expect(screen.queryByText('从你的第一门课开始')).toBeNull();
    rerender(<CourseManager {...props} loading={false}/>);
    fireEvent.click(screen.getByRole('button', {name: '新建第一门课程'}));
    expect(document.activeElement).toBe(screen.getByLabelText(/^课程名称/));
    fireEvent.click(screen.getByRole('button', {name: '已归档 0'}));
    expect(screen.getByText('这里还没有归档课程')).toBeTruthy();
    expect(screen.queryByRole('button', {name: '新建第一门课程'})).toBeNull();
  });
});

describe('course mutations retain existing boundaries', () => {
  it('opens only the selected course and archives only after explicit confirmation', async () => {
    const {props} = setup();
    const card = within(screen.getByRole('article', {name: 'TCP 课程 2'}));
    fireEvent.click(card.getByRole('button', {name: '进入课程'}));
    expect(props.onOpen).toHaveBeenCalledWith('c2');
    fireEvent.click(card.getByRole('button', {name: '归档', exact: true}));
    expect(props.onUpdate).not.toHaveBeenCalled();
    expect(card.getByText(/资料与确认历史都会保留/)).toBeTruthy();
    fireEvent.click(card.getByRole('button', {name: '取消'}));
    expect(card.queryByRole('button', {name: '确认归档'})).toBeNull();
    fireEvent.click(card.getByRole('button', {name: '归档', exact: true}));
    fireEvent.click(card.getByRole('button', {name: '确认归档'}));
    await waitFor(() => expect(card.queryByRole('button', {name: '确认归档'})).toBeNull());
    expect(props.onUpdate).toHaveBeenCalledWith('c2', {archived: true});
  });

  it('keeps a failed rename for retry, trims successful names, and supports Escape cancellation', async () => {
    const onUpdate = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    setup({onUpdate});
    const card = within(screen.getByRole('article', {name: 'TCP 课程 2'}));
    fireEvent.click(card.getByRole('button', {name: '重命名'}));
    fireEvent.change(card.getByLabelText('新课程名称'), {target: {value: '  计算机网络  '}});
    fireEvent.click(card.getByRole('button', {name: '保存'}));
    await waitFor(() => expect(onUpdate).toHaveBeenCalledTimes(1));
    expect(card.getByLabelText('新课程名称')).toBeTruthy();
    fireEvent.click(card.getByRole('button', {name: '保存'}));
    await waitFor(() => expect(card.queryByLabelText('新课程名称')).toBeNull());
    expect(onUpdate).toHaveBeenLastCalledWith('c2', {name: '计算机网络'});
    fireEvent.click(card.getByRole('button', {name: '重命名'}));
    fireEvent.keyDown(card.getByLabelText('新课程名称'), {key: 'Escape'});
    expect(card.queryByLabelText('新课程名称')).toBeNull();
    expect(onUpdate).toHaveBeenCalledTimes(2);
  });

  it('retains a failed creation and clears only after successful creation', async () => {
    const onCreate = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    setup({onCreate});
    const input = screen.getByLabelText(/^课程名称/) as HTMLInputElement;
    const create = screen.getByRole('button', {name: '创建并进入课程'});
    expect(create.hasAttribute('disabled')).toBe(true);
    fireEvent.change(input, {target: {value: '  数据结构  '}});
    fireEvent.click(create);
    await waitFor(() => expect(onCreate).toHaveBeenCalledTimes(1));
    expect(input.value).toBe('  数据结构  ');
    fireEvent.click(create);
    await waitFor(() => expect(input.value).toBe(''));
    expect(onCreate).toHaveBeenLastCalledWith('数据结构');
  });

  it('disables mutations while busy and rejects forced whitespace submissions', () => {
    const {props, rerender} = setup();
    const input = screen.getByLabelText(/^课程名称/);
    fireEvent.change(input, {target: {value: '   '}});
    fireEvent.submit(input.closest('form')!);
    expect(props.onCreate).not.toHaveBeenCalled();
    rerender(<CourseManager {...props} busy/>);
    for (const button of screen.getAllByRole('button', {name: /^(进入课程|重命名|归档|创建并进入课程)$/})) {
      expect(button.hasAttribute('disabled')).toBe(true);
      fireEvent.click(button);
    }
    expect(input.hasAttribute('disabled')).toBe(true);
    expect(props.onOpen).not.toHaveBeenCalled();
    expect(props.onUpdate).not.toHaveBeenCalled();
  });
});
