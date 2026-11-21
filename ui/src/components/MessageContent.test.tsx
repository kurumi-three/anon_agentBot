import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { MessageContent } from './MessageContent';

const render = (text: string) => renderToStaticMarkup(<MessageContent text={text} />);

describe('assistant Markdown content', () => {
  it('renders the project summary with headings, emphasis, paths and nested lists', () => {
    const html = render('## 项目概览\n\n**博客模块**\n\n`E:\\sample\\demo`\n\n- 文章\n  - 评论\n\n1. 检查路由\n2. 阅读配置');
    expect(html).toContain('<h2>项目概览</h2>');
    expect(html).toContain('<strong>博客模块</strong>');
    expect(html).toContain('<code>E:\\sample\\demo</code>');
    expect(html).toContain('<ul>');
    expect(html).toContain('<ol>');
    expect(html).not.toContain('## 项目概览');
    expect(html).not.toContain('**博客模块**');
  });

  it('preserves code indentation, symbols, and incomplete streaming fences', () => {
    const code = '```python\nif value < 2:\n    print("**literal**")';
    const html = render(code);
    expect(html).toContain('<pre><code class="language-python">');
    expect(html).toContain('    print(&quot;**literal**&quot;)');
    expect(html).toContain('value &lt; 2:');
    expect(render(code + '\n```')).toContain('**literal**');
    expect(render('正在输出 **未完成')).toContain('正在输出');
  });

  it('renders GFM tables and disabled task checkboxes', () => {
    const html = render('| 模块 | 状态 |\n| --- | --- |\n| news | 可用 |\n\n- [x] 检查完成');
    expect(html).toContain('class="message-table-scroll"');
    expect(html).toContain('<table>');
    expect(html).toContain('<td>news</td>');
    expect(html).toMatch(/<input[^>]*disabled/);
  });

  it('does not execute HTML or load model-supplied remote and local resources', () => {
    const html = render('<script>alert(1)</script>\n\n<img src="https://example.invalid/track" onerror="alert(1)">\n\n![示意](https://example.invalid/pixel)\n\n[x](javascript:alert%281%29) [local](file:///E:/secret) [data](data:text/html,test)');
    expect(html).not.toMatch(/<(script|img|iframe)\b/);
    expect(html).not.toContain('src=');
    expect(html).not.toContain('href=');
    expect(html).toContain('[图片：示意]');
    expect(render('[文档](https://example.invalid/docs)')).toContain('rel="noopener noreferrer"');
    expect(render('[文档](https://example.invalid/docs)')).toContain('href="https://example.invalid/docs"');
  });
});
