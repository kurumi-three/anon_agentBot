import { useEffect, useState, type ReactNode } from 'react';
import {
  consumeInitialWebToken,
  isHttpBrowserSurface,
  probeWebBackend,
  saveWebToken,
  verifyWebToken,
} from './bridge/http';

type GateState = 'checking' | 'ready' | 'login';

export function WebAuthGate({ children }: { children: ReactNode }) {
  const isWeb = isHttpBrowserSurface() && !(typeof window !== 'undefined' && window.qt?.webChannelTransport);
  const [state, setState] = useState<GateState>(() => (isWeb ? 'checking' : 'ready'));
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!isWeb) return;
    let active = true;
    const onUnauthorized = () => {
      if (!active) return;
      setError('访问令牌已失效，请重新输入。');
      setState('login');
    };
    window.addEventListener('personai:web-unauthorized', onUnauthorized);

    void (async () => {
      const token = consumeInitialWebToken();
      if (token) {
        const check = await verifyWebToken(token);
        if (!active) return;
        if (check.ok) {
          setState('ready');
          return;
        }
        saveWebToken('');
        setError(check.error || '访问令牌无效，请重新输入。');
        setState('login');
        return;
      }
      const backendAlive = await probeWebBackend();
      if (!active) return;
      // Pure Vite dev preview without backend falls through to offline mock mode.
      setState(backendAlive ? 'login' : 'ready');
    })();

    return () => {
      active = false;
      window.removeEventListener('personai:web-unauthorized', onUnauthorized);
    };
  }, [isWeb]);

  if (state === 'ready') return <>{children}</>;
  if (state === 'checking') {
    return (
      <div className="web-auth-gate">
        <div className="web-auth-card checking">正在连接 PersonAI 工作台…</div>
      </div>
    );
  }

  return (
    <div className="web-auth-gate">
      <form
        className="web-auth-card"
        onSubmit={async event => {
          event.preventDefault();
          setBusy(true);
          setError('');
          const check = await verifyWebToken(draft);
          setBusy(false);
          if (!check.ok) {
            setError(check.error || '验证失败');
            return;
          }
          saveWebToken(draft.trim());
          setDraft('');
          setState('ready');
        }}
      >
        <div className="web-auth-head">
          <span className="web-auth-badge">P</span>
          <div>
            <h1>PersonAI 工作台</h1>
            <p>直接使用启动终端打印的带令牌链接打开，或在下方粘贴访问令牌。</p>
          </div>
        </div>
        <label className="web-auth-field">
          <span>访问令牌 (Bearer Token)</span>
          <input
            type="password"
            autoComplete="off"
            autoFocus
            placeholder="粘贴 agent-api-token 或完整 #token=... 链接"
            value={draft}
            onChange={e => setDraft(e.target.value)}
            disabled={busy}
          />
        </label>
        {error && <p className="web-auth-error" role="alert">{error}</p>}
        <button className="web-auth-submit" type="submit" disabled={busy || !draft.trim()}>
          {busy ? '验证中…' : '进入工作台'}
        </button>
      </form>
    </div>
  );
}
