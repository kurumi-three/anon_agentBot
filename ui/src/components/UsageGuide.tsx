import './UsageGuide.css';
import { formatPercent } from '../lib/usage';

type Counters = { promptTokens: number; completionTokens: number; cachedTokens: number; reasoningTokens?: number;
  cacheReportedCalls?: number; cacheInputTokens?: number; cacheMissTokens?: number; estimatedCalls?: number; unpricedCalls?: number };
const count = (value: number | undefined) => Math.max(0, Number.isFinite(value) ? Number(value) : 0);
const fmt = (value: number) => value.toLocaleString('zh-CN');

export function usageBreakdown(t: Counters) {
  const input = count(t.promptTokens), output = count(t.completionTokens), cached = Math.min(input, count(t.cachedTokens));
  const known = t.cacheInputTokens === undefined ? null : Math.max(cached, Math.min(input, count(t.cacheInputTokens)));
  return { input, output, cached, total: input + output, known, miss: known === null ? null : known - cached,
    unknown: known === null ? null : input - known, rate: known && known > 0 ? cached / known : null };
}

export function UsageGuide({ totals }: { totals: Counters }) {
  const b = usageBreakdown(totals);
  return <section className="usage-guide" aria-label="Token 与缓存说明">
    <h3>这些数字怎么算？</h3>
    <p>Token 是模型处理文本的计量单位，<strong>不等于字数，也不等于消息条数</strong>。</p>
    <div className="usage-guide-grid"><div><strong>输入：模型读了多少</strong><p>包括你的消息、历史对话、系统与 Skill 说明、工具描述和工具结果。同一段历史再次发送，也会计入那次请求的输入。</p></div>
      <div><strong>输出：模型生成了多少</strong><p>包括回复和服务商计入输出的推理内容。已报告的推理为 {fmt(count(totals.reasoningTokens))} token；没有报告时无法据此判断是否思考。</p></div></div>
    <div className="usage-equation"><strong>总量 {fmt(b.total)} = 输入 {fmt(b.input)} + 输出 {fmt(b.output)}</strong><span>缓存是输入的一部分，推理通常是输出的一部分，不再重复相加。</span></div>
    <h4>输入中的缓存</h4>
    <p>这是<strong>模型服务商复用输入</strong>的缓存，不是浏览器或本地聊天缓存。是否命中、是否优惠由服务商决定。</p>
    <div className="usage-cache-bar" role="img" aria-label={`输入 ${b.input}，已知缓存命中 ${b.cached}，已报告未命中 ${b.miss ?? '未知'}，报告不明 ${b.unknown ?? '未知'}`}>
      <i className="cache-hit" style={{ width: `${b.input ? 100 * b.cached / b.input : 0}%` }} />
      <i className="cache-miss" style={{ width: `${b.input && b.miss !== null ? 100 * b.miss / b.input : 0}%` }} />
      <i className="cache-unknown" style={{ flex: 1 }} />
    </div>
    <ul className="usage-cache-legend"><li><i className="cache-hit" />已报告命中：{fmt(b.cached)}</li><li><i className="cache-miss" />已报告未命中：{b.miss === null ? '未知' : fmt(b.miss)}</li><li><i className="cache-unknown" />缓存情况未知：{b.unknown === null ? '未知' : fmt(b.unknown)}</li></ul>
    <p>{b.rate === null ? '尚无可计算缓存命中率的输入。' : `已报告请求的缓存命中率：${formatPercent(b.rate)}（${fmt(b.cached)} ÷ ${fmt(b.known!)}）。`}
      {totals.cacheReportedCalls !== undefined && ` ${fmt(totals.cacheReportedCalls)} 次调用提供了可识别的缓存信息。`} 未报告或无法区分的旧记录不会被当成确定未命中。</p>
    <details><summary>为什么说一句话会有多次调用？费用怎么算？</summary>
      <p>一次对话可能包含选择工具、读取结果后继续回复等多次模型请求。这里统计请求次数，不是你发消息的次数。</p>
      <p>费用按“普通输入 × 普通输入单价 + 缓存输入 × 缓存单价 + 输出 × 输出单价”估算；单价以每百万 token 计时，再除以一百万。单价默认取模型原厂在 models.dev 公布的价格（美元，按汇率换成人民币），中转站再乘你填的倍率；你自己填了单价的服务按你填的算。缓存命中率不是费用节省比例。缓存情况未知的输入目前按普通输入单价估算，可能与实际账单不同。</p>
      <p>例如输入 10,000，其中缓存 8,000，输出 1,000：总量是 11,000；计价分成 2,000 普通输入、8,000 缓存输入和 1,000 输出。</p>
      <p>{fmt(count(totals.estimatedCalls))} 次调用的 token 为本地估算；{fmt(count(totals.unpricedCalls))} 次找不到模型标价，未计入金额，<strong>不代表免费</strong>。费用还可能受缓存写入价、阶梯价等影响，最终以服务商账单为准。</p>
    </details>
  </section>;
}
