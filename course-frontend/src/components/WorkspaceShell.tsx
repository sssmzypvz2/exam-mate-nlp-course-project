import { useEffect, useRef, type ReactNode } from 'react';
import { Brand } from './Home';
import '../workspace.css';

export type WorkspaceIcon = 'courses' | 'materials' | 'map' | 'syllabus' | 'practice' | 'papers' | 'details' | 'history' | 'account' | 'admin' | 'usage';
export type WorkspaceNavItem = { id: string; label: string; icon: WorkspaceIcon; disabled?: boolean; badge?: number };
export type WorkspaceNavGroup = { label: string; items: WorkspaceNavItem[] };

function NavIcon({name}: {name: WorkspaceIcon}) {
  const paths: Record<WorkspaceIcon, ReactNode> = {
    courses: <><rect x="3" y="3" width="7" height="7" rx="2"/><rect x="14" y="3" width="7" height="7" rx="2"/><rect x="3" y="14" width="7" height="7" rx="2"/><rect x="14" y="14" width="7" height="7" rx="2"/></>,
    materials: <><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9Z"/><path d="M14 3v6h6M8 13h8M8 17h5"/></>,
    map: <><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4"/><path d="m17 7 4-4M17 3h4v4"/></>,
    syllabus: <><path d="m4 6 1 1 2-2m-3 7 1 1 2-2m-3 7 1 1 2-2M11 6h9M11 12h9M11 18h9"/></>,
    practice: <><path d="m16 3 5 5-12 12-6 1 1-6ZM13 6l5 5M4 4h4M6 2v4"/></>,
    papers: <><path d="M7 3h12a2 2 0 0 1 2 2v12M15 7H5a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2ZM7 12h6M7 16h4"/></>,
    details: <><circle cx="10.5" cy="10.5" r="7.5"/><path d="m16 16 5 5M7 8h7M7 12h5"/></>,
    history: <><path d="M3 11a9 9 0 1 1 2.7 7M3 5v6h6M12 7v5l3 2"/></>,
    account: <><circle cx="12" cy="8" r="4"/><path d="M4 21v-2a8 8 0 0 1 16 0v2"/></>,
    admin: <><path d="m12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6ZM9 12l2 2 4-4"/></>,
    usage: <><circle cx="12" cy="12" r="9"/><path d="M9.7 8.3a2.5 2.5 0 1 1 4.6 1.4c-.8 1-2.3 1.1-2.3 2.8M12 16h.01"/></>,
  };
  return <svg aria-hidden="true" width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round">{paths[name]}</svg>;
}

export function WorkspaceShell({children, current, groups, onNavigate, onHome, busy = false, title, subtitle, eyebrow = 'YOUR STUDY SPACE', courseControl, userName, mode = 'real', onLogout, logoutDisabled = false, headerAction, sidebarExtra, footer, mainId = 'main-content', compact = false}: {
  children: ReactNode; current: string; groups: WorkspaceNavGroup[]; onNavigate: (id: string) => void;
  onHome: () => void; busy?: boolean; title: string; subtitle: string; eyebrow?: string;
  courseControl?: ReactNode; userName: string; mode?: 'real' | 'demo'; onLogout?: () => void;
  logoutDisabled?: boolean; headerAction?: ReactNode; sidebarExtra?: ReactNode; footer: string;
  mainId?: string; compact?: boolean;
}) {
  const active = current === 'paper' ? 'papers' : current;
  const navigation = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!window.matchMedia?.('(max-width: 899px)').matches) return;
    navigation.current?.querySelector<HTMLElement>('[aria-current="page"]')?.scrollIntoView?.({block:'nearest',inline:'center',behavior:'auto'});
  }, [active]);
  return <div className={`workspace-shell ${mode === 'demo' ? 'workspace-shell--demo' : ''}`}>
    <a href={`#${mainId}`} className="workspace-skip">跳转到主要内容</a>
    <aside className="workspace-sidebar no-print">
      <button type="button" className="workspace-brand" aria-label="考前搭子首页" disabled={busy} onClick={onHome}><Brand/></button>
      <div className="workspace-sidebar-caption"><span/> {mode === 'demo' ? '交互演示空间' : '我的复习工作台'}</div>
      <nav ref={navigation} className="workspace-navigation" aria-label="网站导航">
        {groups.map(group => <div className="workspace-nav-group" key={group.label}>
          <p className="workspace-nav-heading">{group.label}</p>
          {group.items.map(item => <button type="button" key={item.id} disabled={busy || item.disabled} className={`workspace-nav-link ${active === item.id ? 'is-active' : ''}`} aria-current={active === item.id ? 'page' : undefined} onClick={() => onNavigate(item.id)}>
            <span className="workspace-nav-icon"><NavIcon name={item.icon}/></span><span>{item.label}</span>
            {!!item.badge && <span className="workspace-nav-count">{item.badge > 99 ? '99+' : item.badge}</span>}
            {active === item.id && <span className="workspace-nav-active-dot" aria-hidden="true"/>}
          </button>)}
        </div>)}
      </nav>
      <div className="workspace-sidebar-bottom">
        {sidebarExtra}
        <div className="workspace-mini-note"><span aria-hidden="true">✦</span><p>范围清楚一点，<br/>复习从容一点。</p></div>
        <div className="workspace-account"><span className="workspace-avatar" aria-hidden="true">{userName.slice(0,1).toUpperCase() || '我'}</span><span className="workspace-account-name"><strong>{userName}</strong><small>{mode === 'demo' ? '仅此浏览器 · 未连接模型' : '个人课程空间'}</small></span>{onLogout && <button type="button" aria-label="退出登录" title="退出登录" disabled={busy || logoutDisabled} onClick={onLogout}><svg aria-hidden="true" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d="M9 5H5v14h4M14 8l4 4-4 4M9 12h12"/></svg></button>}</div>
      </div>
    </aside>
    <div className="workspace-body">
      <header className="workspace-topbar no-print"><div className="workspace-breadcrumb"><span>工作空间</span><span aria-hidden="true">/</span><strong>{title}</strong></div><div className="workspace-topbar-actions">{headerAction}<span className={`workspace-mode ${mode === 'demo' ? 'is-demo' : ''}`}><span/>{mode === 'demo' ? '本地演示' : '私人空间'}</span><span className="workspace-topbar-avatar" title={userName} aria-label={`当前用户：${userName}`}>{userName.slice(0,1).toUpperCase() || '我'}</span></div></header>
      <main id={mainId} className={`workspace-main ${compact ? 'workspace-main--compact' : ''}`}>
        <div className="workspace-page-heading no-print"><div className="workspace-page-intro"><p className="workspace-eyebrow">{eyebrow}</p><h1>{title}<span aria-hidden="true">.</span></h1><p className="workspace-page-subtitle">{subtitle}</p></div>{courseControl && <div className="workspace-course-control">{courseControl}</div>}</div>
        {children}
        <footer className="workspace-footer no-print"><span className="workspace-footer-star" aria-hidden="true">✦</span>{footer}</footer>
      </main>
    </div>
  </div>;
}
