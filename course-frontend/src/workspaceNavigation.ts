import { useCallback, useEffect, useState } from 'react';

export type WorkspaceView = 'courses' | 'map' | 'materials' | 'syllabus' | 'practice' |
  'papers' | 'paper' | 'details' | 'history' | 'account' | 'admin';

export type WorkspaceRoute = {view: WorkspaceView; paperId?: string; courseId?: string};

const views: ReadonlySet<string> = new Set<WorkspaceView>([
  'courses', 'map', 'materials', 'syllabus', 'practice', 'papers', 'paper', 'details',
  'history', 'account', 'admin',
]);
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function identifier(params: URLSearchParams, name: string): string | undefined {
  const values = params.getAll(name);
  if (!values.length || values.some(value => !uuid.test(value))) return undefined;
  const unique = new Set(values.map(value => value.toLowerCase()));
  return unique.size === 1 ? [...unique][0] : undefined;
}

/** Parse URL data only. Conflicting duplicate IDs are never selected arbitrarily. */
export function readWorkspaceRoute(search: string): WorkspaceRoute {
  const params = new URLSearchParams(search);
  const requestedViews = [...new Set(params.getAll('view'))];
  const requested = requestedViews.length === 1 ? requestedViews[0] : '';
  const view = views.has(requested) ? requested as WorkspaceView : 'map';
  const paperId = view === 'paper' ? identifier(params, 'paper') : undefined;
  const courseId = identifier(params, 'course');
  return {
    view: view === 'paper' && !paperId ? 'papers' : view,
    ...(paperId ? {paperId} : {}),
    ...(courseId ? {courseId} : {}),
  };
}

function normalizedRoute(route: WorkspaceRoute): WorkspaceRoute {
  const params = new URLSearchParams();
  params.set('view', route.view);
  if (route.paperId) params.set('paper', route.paperId);
  if (route.courseId) params.set('course', route.courseId);
  return readWorkspaceRoute(params.toString());
}

function sameRoute(left: WorkspaceRoute, right: WorkspaceRoute): boolean {
  return left.view === right.view && left.paperId === right.paperId && left.courseId === right.courseId;
}

/** URL-backed workspace navigation: no API access or optional browser storage. */
export function useWorkspaceNavigation() {
  const [route, setRoute] = useState<WorkspaceRoute>(() =>
    typeof window === 'undefined' ? {view: 'map'} : readWorkspaceRoute(window.location.search));

  useEffect(() => {
    const onPopState = () => {
      const next = readWorkspaceRoute(window.location.search);
      setRoute(current => sameRoute(current, next) ? current : next);
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, []);

  const navigate = useCallback((requested: WorkspaceRoute, replace = false) => {
    if (typeof window === 'undefined') return;
    const next = normalizedRoute(requested);
    const url = new URL(window.location.href);
    url.searchParams.set('workspace', '1');
    url.searchParams.delete('demo');
    url.searchParams.set('view', next.view);
    url.searchParams.delete('paper');
    url.searchParams.delete('course');
    if (next.paperId) url.searchParams.set('paper', next.paperId);
    if (next.courseId) url.searchParams.set('course', next.courseId);
    if (url.href !== window.location.href) {
      if (replace) window.history.replaceState(window.history.state, '', url);
      else window.history.pushState(window.history.state, '', url);
    }
    setRoute(current => sameRoute(current, next) ? current : next);
  }, []);

  return {route, navigate};
}
