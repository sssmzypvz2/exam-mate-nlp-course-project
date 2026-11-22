// @vitest-environment jsdom
import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { readWorkspaceRoute, useWorkspaceNavigation } from './workspaceNavigation';
import type { WorkspaceView } from './workspaceNavigation';

const paper = 'c34bb660-4dda-4c41-9ce8-6a9eb474a245';
const otherPaper = '3de3fcc3-b09b-481a-8c0d-4e157c91b698';
const course = '2b604a40-d388-4be0-bd4c-c137f53c8226';

beforeEach(() => window.history.replaceState(null, '', '/?workspace=1&view=map'));
afterEach(() => {cleanup(); vi.restoreAllMocks();});

describe('workspace URL parsing', () => {
  it('defaults missing, unknown or ambiguous views to map', () => {
    for (const query of ['', '?x=1', '?view=', '?view=../../bad', '?view=map&view=admin']) {
      expect(readWorkspaceRoute(query)).toEqual({view: 'map'});
    }
  });

  it.each<WorkspaceView>(['courses', 'map', 'materials', 'syllabus', 'practice', 'papers',
    'details', 'history', 'account', 'admin'])('reads the supported %s view', view => {
    expect(readWorkspaceRoute(`?view=${view}`)).toEqual({view});
  });

  it('reads and normalizes a refreshable paper/course deep link', () => {
    expect(readWorkspaceRoute(`?workspace=1&view=paper&paper=${paper.toUpperCase()}&course=${course}`))
      .toEqual({view: 'paper', paperId: paper, courseId: course});
    expect(readWorkspaceRoute(`view=practice&course=${course}`)).toEqual({view: 'practice', courseId: course});
    expect(readWorkspaceRoute(`?view=papers&course=${course}`)).toEqual({view: 'papers', courseId: course});
  });

  it('falls back to the library when a paper ID is absent or invalid', () => {
    for (const value of ['', 'not-a-uuid', `${paper}x`, `../${paper}`, `${paper}%20`]) {
      expect(readWorkspaceRoute(`?view=paper&paper=${value}&course=${course}`))
        .toEqual({view: 'papers', courseId: course});
    }
  });

  it('never confuses a course ID with a missing paper ID', () => {
    expect(readWorkspaceRoute(`?view=paper&course=${course}`)).toEqual({view: 'papers', courseId: course});
    expect(readWorkspaceRoute(`?view=papers&paper=${paper}&course=bad`)).toEqual({view: 'papers'});
  });

  it('rejects conflicting duplicate IDs and accepts identical normalized duplicates', () => {
    expect(readWorkspaceRoute(`?view=paper&paper=${paper}&paper=${otherPaper}`)).toEqual({view: 'papers'});
    expect(readWorkspaceRoute(`?view=papers&course=${course}&course=${otherPaper}`)).toEqual({view: 'papers'});
    expect(readWorkspaceRoute(`?view=paper&paper=${paper}&paper=bad&course=${course}`))
      .toEqual({view: 'papers', courseId: course});
    expect(readWorkspaceRoute(`?view=paper&paper=${paper}&paper=${paper.toUpperCase()}`))
      .toEqual({view: 'paper', paperId: paper});
  });

  it('decodes legal URL values without accepting encoded query injection', () => {
    expect(readWorkspaceRoute(`?view=%70aper&paper=${paper.replace('c', '%63')}`))
      .toEqual({view: 'paper', paperId: paper});
    expect(readWorkspaceRoute(`?view=paper&paper=${paper}%26course%3D${course}`)).toEqual({view: 'papers'});
  });
});

describe('workspace browser navigation', () => {
  it('initializes from the refresh URL without rewriting history, storage or network', () => {
    window.history.replaceState(null, '', `/?workspace=1&view=paper&paper=${paper}&course=${course}`);
    const push = vi.spyOn(window.history, 'pushState');
    const replace = vi.spyOn(window.history, 'replaceState');
    const storage = vi.spyOn(Storage.prototype, 'getItem');
    const fetch = vi.spyOn(globalThis, 'fetch');
    const {result} = renderHook(() => useWorkspaceNavigation());
    expect(result.current.route).toEqual({view: 'paper', paperId: paper, courseId: course});
    expect(push).not.toHaveBeenCalled(); expect(replace).not.toHaveBeenCalled();
    expect(storage).not.toHaveBeenCalled(); expect(fetch).not.toHaveBeenCalled();
  });

  it('pushes user navigation, preserving unrelated query values, path and hash', () => {
    window.history.replaceState({externalState: 7}, '', '/workspace?demo=1&tag=%E4%B8%AD%E6%96%87&tag=second#section');
    const push = vi.spyOn(window.history, 'pushState');
    const replace = vi.spyOn(window.history, 'replaceState');
    const {result} = renderHook(() => useWorkspaceNavigation());
    act(() => result.current.navigate({view: 'paper', paperId: paper, courseId: course}));
    const params = new URLSearchParams(window.location.search);
    expect(params.get('workspace')).toBe('1'); expect(params.has('demo')).toBe(false);
    expect(params.getAll('tag')).toEqual(['中文', 'second']);
    expect(params.get('paper')).toBe(paper); expect(params.get('course')).toBe(course);
    expect(window.location.pathname).toBe('/workspace'); expect(window.location.hash).toBe('#section');
    expect(window.history.state).toEqual({externalState: 7});
    expect(push).toHaveBeenCalledTimes(1); expect(replace).not.toHaveBeenCalled();
    expect(result.current.route).toEqual({view: 'paper', paperId: paper, courseId: course});
  });

  it('removes paper when leaving it and removes course when no course was requested', () => {
    window.history.replaceState(null, '', `/?workspace=1&view=paper&paper=${paper}&course=${course}`);
    const {result} = renderHook(() => useWorkspaceNavigation());
    act(() => result.current.navigate({view: 'papers', courseId: course}));
    expect(new URLSearchParams(window.location.search).has('paper')).toBe(false);
    expect(result.current.route).toEqual({view: 'papers', courseId: course});
    act(() => result.current.navigate({view: 'practice'}));
    expect(new URLSearchParams(window.location.search).has('course')).toBe(false);
    expect(result.current.route).toEqual({view: 'practice'});
  });

  it('does not add history entries for repeated identical navigation', () => {
    const push = vi.spyOn(window.history, 'pushState');
    const {result} = renderHook(() => useWorkspaceNavigation());
    act(() => result.current.navigate({view: 'paper', paperId: paper, courseId: course}));
    const state = result.current.route;
    act(() => result.current.navigate({view: 'paper', paperId: paper, courseId: course}));
    expect(push).toHaveBeenCalledTimes(1); expect(result.current.route).toBe(state);
  });

  it('uses replaceState only when explicitly requested', () => {
    const push = vi.spyOn(window.history, 'pushState');
    const replace = vi.spyOn(window.history, 'replaceState');
    const {result} = renderHook(() => useWorkspaceNavigation());
    act(() => result.current.navigate({view: 'courses'}, true));
    expect(replace).toHaveBeenCalledTimes(1); expect(push).not.toHaveBeenCalled();
    act(() => result.current.navigate({view: 'courses'}, true));
    expect(replace).toHaveBeenCalledTimes(1);
  });

  it('updates for back and forward without writing a new history entry', async () => {
    const {result} = renderHook(() => useWorkspaceNavigation());
    act(() => result.current.navigate({view: 'papers', courseId: course}));
    act(() => result.current.navigate({view: 'paper', paperId: paper, courseId: course}));
    const push = vi.spyOn(window.history, 'pushState');
    const replace = vi.spyOn(window.history, 'replaceState');
    act(() => window.history.back());
    await waitFor(() => expect(result.current.route).toEqual({view: 'papers', courseId: course}));
    act(() => window.history.forward());
    await waitFor(() => expect(result.current.route).toEqual({view: 'paper', paperId: paper, courseId: course}));
    expect(push).not.toHaveBeenCalled(); expect(replace).not.toHaveBeenCalled();
  });

  it('reacts to external popstate URLs and cleans up the listener', () => {
    const added = vi.spyOn(window, 'addEventListener');
    const removed = vi.spyOn(window, 'removeEventListener');
    const {result, unmount} = renderHook(() => useWorkspaceNavigation());
    const listener = added.mock.calls.find(([type]) => type === 'popstate')?.[1];
    window.history.replaceState(null, '', '?workspace=1&view=paper&paper=broken');
    act(() => window.dispatchEvent(new PopStateEvent('popstate')));
    expect(result.current.route).toEqual({view: 'papers'});
    unmount();
    expect(removed).toHaveBeenCalledWith('popstate', listener);
  });

  it('canonicalizes conflicting ID query values when the user navigates', () => {
    window.history.replaceState(null, '', `/?workspace=1&view=paper&paper=${paper}&paper=${otherPaper}&course=bad&extra=keep`);
    const {result} = renderHook(() => useWorkspaceNavigation());
    expect(result.current.route).toEqual({view: 'papers'});
    act(() => result.current.navigate({view: 'paper', paperId: paper.toUpperCase(), courseId: course}));
    const params = new URLSearchParams(window.location.search);
    expect(params.getAll('paper')).toEqual([paper]); expect(params.getAll('course')).toEqual([course]);
    expect(params.get('extra')).toBe('keep');
  });
});
