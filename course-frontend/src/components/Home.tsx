import { useEffect, useRef, useState, type ReactNode } from 'react';
import type { useSession } from '../useSession';
import { emailAddressSchema, emailApi } from '../emailApi';
import './home.css';

export function Brand({light = false}: {light?: boolean}) {
  return <span className={`exam-brand${light ? ' exam-brand-light' : ''}`}><span className="exam-brand-symbol" aria-hidden="true"><span>考</span><svg viewBox="0 0 36 36" fill="none"><path d="M27 6v8h-8" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"/><path d="m19 14 9-9" stroke="currentColor" strokeWidth="2" strokeLinecap="round"/></svg></span><span><span className="exam-brand-name">考前搭子</span><span className="exam-brand-en">EXAM MATE</span></span></span>;
}

type HomeProps = {onDemo: () => void; onWorkspace: () => void; session: ReturnType<typeof useSession>; demoOnly: boolean; initialLoginOpen?: boolean; mascot?: ReactNode};
export function Home({onDemo, onWorkspace, session, demoOnly, initialLoginOpen = false, mascot}: HomeProps) {
  const [loginOpen, setLoginOpen] = useState(initialLoginOpen);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [registration, setRegistration] = useState(false);
  const [forgot, setForgot] = useState(false);
  const modal = useRef<HTMLDivElement>(null);
  const sessionBusy = useRef(session.busy); sessionBusy.current = session.busy;
  const visible = !demoOnly && loginOpen && !session.authenticated;
  function closeLogin() {if (!session.busy) {setLoginOpen(false); setPassword(''); setForgot(false);}}
  function developer() {if (session.authenticated) onWorkspace(); else {setForgot(false); setLoginOpen(true);}}
  const start = demoOnly ? onDemo : developer;

  useEffect(() => {
    if (!visible) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    modal.current?.querySelector<HTMLInputElement>('input')?.focus();
    const keydown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !sessionBusy.current) {event.preventDefault(); setLoginOpen(false); setPassword(''); setForgot(false);}
      if (event.key !== 'Tab') return;
      const elements = Array.from(modal.current?.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), a[href], [tabindex="0"]') ?? []);
      const first = elements[0], last = elements[elements.length - 1];
      if (!first || !last) {event.preventDefault(); modal.current?.focus(); return;}
      if (event.shiftKey && (document.activeElement === first || !modal.current?.contains(document.activeElement))) {event.preventDefault(); last.focus();}
      else if (!event.shiftKey && (document.activeElement === last || !modal.current?.contains(document.activeElement))) {event.preventDefault(); first.focus();}
    };
    document.addEventListener('keydown', keydown);
    return () => {document.body.style.overflow = overflow; document.removeEventListener('keydown', keydown); if (previous?.isConnected) previous.focus();};
  }, [visible]);
  useEffect(() => {if (visible) modal.current?.querySelector<HTMLInputElement>('input')?.focus();}, [forgot, registration, visible]);

  return <div className="exam-home"><div aria-hidden={visible || undefined}>
    <a href="#home-main" className="eh-skip">跳转到主要内容</a>
    <div className="eh-night"><div className="eh-aurora eh-aurora-violet" aria-hidden="true"/><div className="eh-aurora eh-aurora-lime" aria-hidden="true"/>
      <header className="eh-header"><a href="#home-main" aria-label="考前搭子首页"><Brand light/></a><nav aria-label="首页导航"><a href="#how-it-works">如何使用</a><a href="#scope-boundaries">范围与边界</a><a href="#home-faq">常见问题</a><button type="button" className="eh-nav-cta" disabled={session.loading} onClick={start}>{demoOnly ? '打开本地工作台 ↗' : session.loading ? '检查会话…' : session.authenticated ? '进入工作台 ↗' : '真实分析入口 ↗'}</button></nav></header>
      <main id="home-main"><section className="eh-hero" aria-labelledby="eh-title"><div className="eh-hero-copy"><span className="eh-kicker"><span/>{demoOnly ? '本地交互示例 · 无需连接模型' : '为每一门大学课程，找到复习的方向'}</span><h1 id="eh-title">期末不迷路，<br/>复习有<span className="eh-title-mark">搭子<svg viewBox="0 0 160 18" fill="none" aria-hidden="true"><path d="M4 12C46 2 99 2 155 10" stroke="currentColor" strokeWidth="6" strokeLinecap="round"/></svg></span>。</h1><p className="eh-hero-description">课件一大堆，重点在哪里？<br/>带上课程资料，让 AI 帮你厘清授课范围，<br className="eh-wide-break"/>再把确定的内容，变成有依据的练习。</p><div className="eh-hero-actions"><button type="button" className="eh-btn eh-btn-lime" disabled={session.loading} onClick={start}>{demoOnly ? '体验课程范围定位' : '开始真实分析'} <span aria-hidden="true">↗</span></button><button type="button" className="eh-btn eh-btn-ghost" onClick={onDemo}>先看交互示例 <span aria-hidden="true">▷</span></button></div><div className="eh-hero-trust"><span>✧ 以资料为依据</span><span>↶ 决定可纠正</span><span>◎ 随时暂停继续</span></div></div>
        <div className="eh-constellation"><svg className="eh-orbit-lines" viewBox="0 0 640 540" fill="none" aria-hidden="true"><ellipse cx="321" cy="271" rx="282" ry="185" transform="rotate(-24 321 271)"/><ellipse cx="321" cy="271" rx="260" ry="153" transform="rotate(30 321 271)"/><path d="m94 133 185 78 225-113M279 211l189 180M279 211 124 408"/><circle cx="279" cy="211" r="12"/></svg><div className="eh-star eh-star-one" aria-hidden="true">✦</div><div className="eh-star eh-star-two" aria-hidden="true">✧</div><div className="eh-mascot-stage">{mascot ?? <div className="eh-original-book" aria-hidden="true"><span>考</span><i /><i /></div>}</div><div className="eh-topic-node eh-node-list"><span>01</span>线性表<i/></div><div className="eh-topic-node eh-node-tree"><span>02</span>树与搜索<i/></div><div className="eh-topic-node eh-node-graph"><span>03</span>图与路径<i/></div><div className="eh-floating-file"><span className="eh-file-icon">P</span><div>课堂课件.pptx<small>一份资料，一个起点</small></div><span className="eh-file-tick">✓</span></div><span className="eh-hero-caption">你的课程，正在连接成一张清晰的地图。</span></div>
      </section><div className="eh-night-bottom"><span>LESS GUESSING. MORE DIRECTION.</span><a href="#how-it-works">向下探索 <span aria-hidden="true">↓</span></a><span>资料 → 范围 → 练习</span></div></main>
    </div>

    <section className="eh-live-demo" aria-labelledby="eh-demo-title"><div><span className="eh-overline">TRY A LITTLE. SEE THE DIFFERENCE.</span><h2 id="eh-demo-title">先试一小步，<br/>看看范围如何<span>变清楚。</span></h2><p>点点右边的“资料、范围、练习”，<br/>也可以亲手回答一个示例问题。</p><p className="eh-live-demo-note"><span>✧</span>这里的一切只是示例。<br/>不修改真实课程，不消耗模型额度。</p><button type="button" className="eh-text-action" onClick={onDemo}>进入完整交互示例 <span aria-hidden="true">↗</span></button></div><CoursePreview/></section>
    <section id="how-it-works" className="eh-story" aria-labelledby="eh-story-title"><div className="eh-section-heading"><span className="eh-overline">FROM A PILE OF FILES TO A CLEAR PLAN</span><h2 id="eh-story-title">把散落的资料，<br/>串成复习的<span>路线图。</span></h2><p>不用先整理好整门课。先迈出一小步，<br/>剩下的，一起慢慢理清。</p></div><div className="eh-journey"><div className="eh-journey-line" aria-hidden="true"/>{[
      ['01', '带上你的资料', '上传课件、笔记或教材，并说明资料来源。候选内容从这里开始。', 'FILE'],
      ['02', '先圈定章节范围', '先问一章、一份课件讲了多少。补充截止位置和例外，不用逐个勾知识点。', 'SCOPE'],
      ['03', '再确认关键细节', '优先核实有助于缩小不确定范围的问题；记不清，也可以如实保留。', 'FOCUS'],
      ['04', '留下一份阶段大纲', '随时暂停，查看已有依据。确认、未讲、未知和冲突都有自己的位置。', 'OUTLINE'],
      ['05', '按范围开始练习', '选择题型、难度与模型档次；可加历年题参考风格，再进入自己的试卷页。', 'PRACTICE'],
    ].map(([number, title, detail, label]) => <article className="eh-journey-step" key={number}><div className="eh-step-orb"><span>{number}</span></div><span className="eh-step-label">{label}</span><h3>{title}</h3><p>{detail}</p></article>)}</div><button type="button" className="eh-text-action" onClick={onDemo}>把这条路线亲自走一遍 <span aria-hidden="true">↗</span></button></section>

    <section className="eh-feature-band" aria-labelledby="eh-feature-title"><div className="eh-feature-inner"><div className="eh-feature-visual" aria-hidden="true"><div className="eh-paper-stack eh-paper-back"/><div className="eh-paper-stack eh-paper-front"><div className="eh-paper-header"><span>COURSE OUTLINE</span><span>↗</span></div><h3>一眼看清，<br/>每一步的依据。</h3><div className="eh-paper-item"><i/>栈与队列 <span>明确讲过</span></div><div className="eh-paper-item"><i/>树与搜索 <span>范围推定</span></div><div className="eh-paper-item eh-paper-item-unknown"><i/>红黑树 <span>仍待确认</span></div><div className="eh-paper-source">↗ 来源：课堂课件 · 示例第 12 页</div></div><span className="eh-feature-spark">✦</span></div><div className="eh-feature-copy"><span className="eh-overline">CLARITY, WITH A PAPER TRAIL</span><h2 id="eh-feature-title">不只给你一份大纲，<br/>还把<span>为什么</span>留下。</h2><p>知识点能回到资料原文，范围决定能回到你的回答。资料更新时保留历史，遇到冲突再一起澄清。</p><ul><li><span>↗</span><div><strong>资料有出处</strong><p>可以查看引用与原文件，核对内容从哪里来。</p></div></li><li><span>↶</span><div><strong>决定可修改</strong><p>纠正、撤销都有记录，新的资料不会悄悄改掉你的确认。</p></div></li><li><span>◎</span><div><strong>进度由你掌握</strong><p>一批问题连续回答，随时暂停；阶段性大纲也值得带走。</p></div></li></ul></div></div></section>

    <section id="scope-boundaries" className="eh-boundaries"><div className="eh-section-heading"><span className="eh-overline">A GOOD PARTNER KNOWS ITS BOUNDARIES</span><h2>陪你理清范围，<br/>也把<span>边界说清楚。</span></h2></div><div className="eh-boundary-lines"><article><span>01</span><h3>教材出现，<br/>不等于老师讲过。</h3><p>教材会带来更多候选内容；课堂证据与本人的确认，才帮助判断授课范围。</p></article><article><span>02</span><h3>授课范围，<br/>不等于官方考纲。</h3><p>工具整理当前已识别的课程内容。考试范围与要求，仍以老师明确说明为准。</p></article><article><span>03</span><h3>AI 给出参考，<br/>也需要你的核对。</h3><p>生成的练习与答案可能有误。模型档次与题目难度可以分别选择，不保证一定命中考题。</p></article></div></section>

    <section id="home-faq" className="eh-faq"><div><span className="eh-overline">BEFORE WE START</span><h2>你可能还想问。</h2><p>说清楚，再出发。</p><span className="eh-faq-deco" aria-hidden="true">?</span></div><div className="eh-faq-list">{[
      ['需要把所有资料都传完吗？', '不需要。可以先上传已有资料，再逐步补充。资料较少时会保留未知范围，阶段性大纲也不会被当成完整官方考纲。'],
      ['会不会让我确认每一个知识点？', '先按章节或课件专题问整体范围，再挑关键细节核实。范围回答形成单独标记的推定，不会自动把所有子知识点变成逐项已确认；你可以随时停止。'],
      ['可以直接出模拟卷吗？', '已确定的范围可以用于练习和模拟卷。选择题量、题型、难度与模型档次，可额外上传参考题校准风格；提交后再查看参考答案。'],
      ['首页的示例会消耗模型额度吗？', '不会。首页三个切换页与答案按钮只改变本页示例状态，不上传文件、不修改真实课程，也不发起模型请求。真实分析与出题会使用网站配置的模型服务，具体费用以确认页面为准。'],
      ['我的课程记录能保存吗？', '登录后，课程资料、范围确认、历史记录与试卷按账号保存。账号与安全页面可绑定验证邮箱用于找回密码；发信可用性以网站配置为准。'],
    ].map(([question, answer]) => <details key={question}><summary>{question}<span aria-hidden="true">+</span></summary><p>{answer}</p></details>)}</div></section>

    <section id="developer-login" className="eh-final-cta"><div className="eh-final-orbit" aria-hidden="true"/><span className="eh-overline">ONE COURSE. ONE CLEARER START.</span><h2>这次期末，<br/>带上你的<span>复习搭子。</span></h2><p>{demoOnly ? '从交互示例开始，看看一份资料如何变成清晰的课程范围。' : '从一门课、一份课件开始。你的复习路线，就从这里展开。'}</p><button type="button" className="eh-btn eh-btn-dark" disabled={session.loading} onClick={start}>{demoOnly ? '进入本地试用 →' : session.authenticated ? '进入工作台 →' : '登录 / 注册 →'}</button>{!demoOnly && !visible && session.error && <p className="eh-service-error">账号服务暂时无法连接，请稍后重试；也可以先体验上方的交互示例。</p>}</section>
    <footer className="eh-footer"><Brand/><p>以资料为线索，以确认定边界。</p><span>{demoOnly ? '本地交互示例' : '大学课程范围定位与复习'} · 考前搭子</span></footer>
  </div>
  {visible && <div className="eh-modal-backdrop" onMouseDown={event => {if (event.target === event.currentTarget) closeLogin();}}><div ref={modal} className="eh-login-modal" role="dialog" aria-modal="true" aria-labelledby="eh-login-title" tabIndex={-1}><button type="button" className="eh-modal-close" aria-label="关闭登录窗口" disabled={session.busy} onClick={closeLogin}>×</button><div className="eh-login-intro"><Brand/><span className="eh-login-orbit" aria-hidden="true"/><p>一门课，<br/>一个更清晰的开始。</p><span>YOUR NEXT CHAPTER STARTS HERE.</span></div><div className="eh-login-content">{forgot ? <ForgotPasswordForm onBack={() => setForgot(false)}/> : <form onSubmit={async event => {event.preventDefault(); if (session.busy) return; const ok = registration ? await session.register(username, password, displayName) : await session.login(username, password); if (ok) {setPassword(''); onWorkspace();}}}><span className="eh-overline">YOUR PERSONAL WORKSPACE</span><h2 id="eh-login-title">{registration ? '创建你的账号' : '欢迎回来'}</h2><p className="eh-login-subtitle">{registration ? '为每门课程留一个属于自己的空间。' : '你的资料、范围与复习记录，都在这里。'}</p><label>用户名<input className="eh-form-input" name="username" autoComplete="username" value={username} disabled={session.busy} onChange={event => setUsername(event.target.value)} placeholder="3–32 位字母、数字或下划线" required pattern="[A-Za-z0-9_]{3,32}" minLength={3} maxLength={32}/></label>{registration && <label>显示名称<input className="eh-form-input" name="display_name" autoComplete="nickname" value={displayName} disabled={session.busy} onChange={event => setDisplayName(event.target.value)} placeholder="怎么称呼你（可选）" maxLength={80}/></label>}<label>密码<input className="eh-form-input" type="password" name="password" autoComplete={registration ? 'new-password' : 'current-password'} value={password} disabled={session.busy} onChange={event => setPassword(event.target.value)} placeholder={registration ? '至少 10 位，建议使用独立密码' : '输入你的密码'} required minLength={registration ? 10 : 1} maxLength={128}/></label>{session.error && <p className="eh-form-error" role="alert">{session.error}</p>}<button className="eh-btn eh-btn-purple eh-login-submit" disabled={session.busy || !username.trim() || !password}>{session.busy ? '正在处理…' : registration ? '注册并进入工作台' : '登录工作台'}<span aria-hidden="true">↗</span></button><div className="eh-login-links">{session.registration_enabled && <button type="button" disabled={session.busy} onClick={() => {setRegistration(!registration); setPassword('');}}>{registration ? '已有账号？去登录' : '没有账号？注册'}</button>}{!registration && <button type="button" disabled={session.busy} onClick={() => {setPassword(''); setForgot(true);}}>忘记密码</button>}</div><p className="eh-login-footnote">未绑定验证邮箱时可联系管理员重置。首次使用临时密码需要先修改密码。</p></form>}</div></div></div>}
  </div>;
}

function CoursePreview() {
  const [tab, setTab] = useState<'materials' | 'scope' | 'practice'>('scope');
  const [answer, setAnswer] = useState('');
  const [showAnswer, setShowAnswer] = useState(false);
  const tabs = [{id: 'materials' as const, label: '资料'}, {id: 'scope' as const, label: '范围'}, {id: 'practice' as const, label: '练习'}];
  return <div className="eh-preview"><div className="eh-preview-bar"><span className="eh-window-dots"><i/><i/><i/></span><span>数据结构与算法</span><span className="eh-demo-badge">交互示例</span></div><div className="eh-preview-main"><div className="eh-preview-tabs" role="tablist" aria-label="首页交互示例">{tabs.map(item => <button key={item.id} id={`eh-tab-${item.id}`} role="tab" type="button" aria-selected={tab === item.id} aria-controls={`eh-panel-${item.id}`} tabIndex={tab === item.id ? 0 : -1} onClick={() => setTab(item.id)} onKeyDown={event => {const index = tabs.findIndex(option => option.id === tab); const next = event.key === 'ArrowRight' ? (index + 1) % tabs.length : event.key === 'ArrowLeft' ? (index + tabs.length - 1) % tabs.length : event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : -1; if (next >= 0) {event.preventDefault(); setTab(tabs[next].id); document.getElementById(`eh-tab-${tabs[next].id}`)?.focus();}}}>{item.label}</button>)}<span>COURSE SPACE ↗</span></div>
    {tab === 'materials' && <div className="eh-preview-panel" id="eh-panel-materials" role="tabpanel" aria-labelledby="eh-tab-materials"><div className="eh-mini-heading"><span>课程线索</span><strong>从课堂资料开始</strong></div><div className="eh-mini-files">{[['P', 'lecture_01 · 线性表', '教师课件'], ['P', 'lecture_02 · 树', '教师课件'], ['B', '数据结构教材', '教材 / 参考书']].map(([icon, name, type]) => <div key={name}><span>{icon}</span><div>{name}<small>{type} · 示例资料</small></div><i>✓</i></div>)}</div><p className="eh-mini-note">教材里出现的内容，仍需核实课堂是否讲过。</p></div>}
    {tab === 'scope' && <div className="eh-preview-panel" id="eh-panel-scope" role="tabpanel" aria-labelledby="eh-tab-scope"><div className="eh-mini-heading"><span>当前课堂范围确定度 · 示例</span><strong>{answer && answer !== '不确定' ? '82' : '68'}<small>%</small></strong></div><div className="eh-mini-progress"><i style={{width: answer && answer !== '不确定' ? '82%' : '68%'}}/></div><div className="eh-mini-question"><span className="eh-question-label"><i/>关键细节</span><h3>老师是否讲过红黑树？</h3><p>教材里有，但目前课堂资料中缺少支持。</p><div className="eh-mini-options">{['详细讲过', '简单提过', '没有讲', '不确定'].map(option => <button key={option} type="button" aria-pressed={answer === option} onClick={() => setAnswer(option)}>{option}</button>)}</div></div><p className="eh-mini-note" role="status">{answer ? `示例已选择“${answer}”，${answer === '不确定' ? '保留未知，不当作没有讲。' : '这项决定已在本页示例中记录。'}` : '章节先定范围，再核实少量关键细节。'}</p></div>}
    {tab === 'practice' && <div className="eh-preview-panel" id="eh-panel-practice" role="tabpanel" aria-labelledby="eh-tab-practice"><div className="eh-mini-heading"><span>专项练习 · 示例</span><strong>从范围到题目</strong></div><div className="eh-example-question"><span>基础概念 · 栈与队列</span><h3>哪一种结构遵循“后进先出”？</h3><div><span>A. 队列</span><span>B. 栈</span></div><button type="button" onClick={() => setShowAnswer(!showAnswer)}>{showAnswer ? '收起示例解答' : '查看示例解答'} <span aria-hidden="true">↗</span></button>{showAnswer && <p role="status">B. 栈。最后入栈的元素最先出栈。</p>}</div></div>}
    <div className="eh-preview-footer"><span><i/>仅本页示例，不修改真实课程</span><span>不调用模型</span></div></div></div>;
}

function ForgotPasswordForm({onBack}: {onBack: () => void}) {
  const [email, setEmail] = useState(''); const [error, setError] = useState(''); const [notice, setNotice] = useState(''); const [busy, setBusy] = useState(false); const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  const submit = async () => {
    setError(''); setNotice(''); if (!emailAddressSchema.safeParse(email.trim()).success) {setError('请填写有效的邮箱地址。'); return;}
    request.current?.abort(); const controller = new AbortController(); request.current = controller; setBusy(true);
    try {const result = await emailApi.forgot(email.trim(), controller.signal); if (!controller.signal.aborted) {setNotice(result.message); setEmail('');}}
    catch (error) {if (!controller.signal.aborted) setError(error instanceof Error ? error.message : '暂时无法申请找回密码，请稍后重试。');}
    finally {if (!controller.signal.aborted) setBusy(false);}
  };
  return <form aria-label="找回密码" onSubmit={event => {event.preventDefault(); if (!busy) void submit();}}><span className="eh-overline">BACK TO YOUR WORKSPACE</span><h2 id="eh-login-title">找回密码</h2><p className="eh-login-subtitle">填写之前已绑定并验证的邮箱。是否收到邮件取决于邮箱绑定状态与网站发信服务。</p><label>找回邮箱<input type="email" className="eh-form-input" aria-label="找回密码的邮箱" autoComplete="email" maxLength={254} required disabled={busy} value={email} onChange={event => setEmail(event.target.value)}/></label>{error && <p role="alert" className="eh-form-error">{error}</p>}{notice && <p role="status" className="eh-form-notice">{notice}</p>}<button type="submit" className="eh-btn eh-btn-purple eh-login-submit" disabled={busy || !email.trim()}>{busy ? '正在申请…' : '申请密码重置邮件'}</button><button type="button" className="eh-back-login" onClick={onBack}>返回登录</button></form>;
}
