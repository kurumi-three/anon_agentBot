export type HealthIncident = {
  id: string;
  title: string;
  message: string;
  actionPage: string;
  fresh: boolean;
  lastObservedAt?: string;
};

export type HealthSnapshot = { checkedAt: string; incidents: HealthIncident[] };

export function HealthIncidents({ health }: { health?: HealthSnapshot }) {
  if (!health?.incidents.length) return null;
  return <section className="panel" aria-label="待处理异常">
    <h2>待处理异常</h2>
    {health.incidents.map(incident => <div className="notice error" key={incident.id}>
      <strong>{incident.title}</strong>
      <p>{incident.message}</p>
      {!incident.fresh && <p className="muted">暂时无法确认最新状态，保留上次异常。{incident.lastObservedAt && <time dateTime={incident.lastObservedAt}>{new Date(incident.lastObservedAt).toLocaleString()}</time>}</p>}
      <button type="button" onClick={() => window.dispatchEvent(
        new CustomEvent('personai:admin-navigate', { detail: incident.actionPage }),
      )}>处理异常</button>
    </div>)}
  </section>;
}
