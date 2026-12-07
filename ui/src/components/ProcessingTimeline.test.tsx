
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { groupToolActivities, parseWebSearchResults, thoughtSummaryLine, toolActivitySummary, toolActivitySubject } from '../lib/tool-evidence';
import { TurnProcess } from './ToolExecutionPanel';
import { WidgetCard } from './SandboxWidget';
import { ChatView, LiveProgress } from './ChatView';
import { friendlySessionError } from '../lib/derive';
import type { AgentSessionCard, ToolExecution } from '../types';
import type { StageSync } from '../lib/stage';

function row(sequence: number, fields: Partial<ToolExecution> = {}): ToolExecution {
  return { id: 'tool-' + sequence, sequence, session_id:'s1', turn_id:'t1',
    call_id:'call-' + sequence, tool_name:'read_file', round_number:0, status:'completed',
    arguments:{path:'src/module-' + sequence + '.py'}, result_summary:'private excerpt ' + sequence,
    error:'', executed:true, duration_ms:20, created_at:'2026-10-25T01:00:00Z',
    updated_at:'2026-10-25T01:00:01Z', completed_at:'2026-10-25T01:00:01Z', ...fields };
}
const stage: StageSync = {phase:'failed',round:0,maxRound:0,moderatorReason:null,activeSpeakerId:null,
  activeThinking:false,speakerMessageId:null,speakerText:'',spokenIds:[],summaryReady:false,
  agentStates:{},handoffs:[],resources:[]};

function chat(overrides: Partial<Parameters<typeof ChatView>[0]> = {}) {
  return renderToStaticMarkup(createElement(ChatView, {
    card: {id:'s1',kind:'chat',status:'failed',latestTurnId:'t2',agent_target_id:'pet',title:'Synthetic task',
      participants:[]} as unknown as AgentSessionCard,
    items:[
      {type:'error',id:'old',turnId:'t1',text:'Previous failed attempt',raw:'Synthetic old failure',time:''},
      {type:'error',id:'latest',turnId:'t2',text:'Current failed attempt',raw:'Synthetic current failure',time:''},
    ], stage,assistantName:'Helper',detailLoading:false,pinned:true,followLatest:false,
    onToggleFollow:()=>{},hasRunningElsewhere:false,onBackToLive:()=>{},onStop:()=>{},
    stopBusy:false,cancellable:false,onRetryAsTask:()=>{},onRetryTurn:()=>{},retryBusy:false,
    onOpenComposer:()=>{},bridgeReady:true,unreadCount:0,readThroughVersion:0,onMarkSeen:()=>{},...overrides,
  }));
}

describe('compact factual processing timeline', () => {
  it('keeps the running turn folded to one live line, and renders command output once opened', () => {
    const html = renderToStaticMarkup(createElement(TurnProcess, {
      items: [row(1, { tool_name: 'run_command', status: 'running' })],
      assistantName: 'aono', running: true, commandOutput: 'building <fixture>',
    }));
    // 默认折叠：运行中只留一行实时动作，命令输出留给用户点开后再看。
    expect(html).not.toContain(' open=');
    expect(html).toContain('process-preview');
    expect(html).not.toContain('building &lt;fixture&gt;');
  });
  it('groups large file reads without rendering hundreds of raw results', () => {
    const rows = Array.from({length:500},(_,index)=>row(index+1));
    expect(groupToolActivities(rows)).toHaveLength(1);
    expect(toolActivitySummary(rows)).toContain('已读取 500 个文件');
    const html=renderToStaticMarkup(createElement(TurnProcess,{
      items:rows,assistantName:'aono',running:false,
      turn:{id:'t1',session_id:'s1',status:'completed',started_at:'2026-11-12T09:05:02Z',completed_at:'2026-11-12T09:05:44Z'},
    }));
    expect(html).toContain('已读取 500 个文件');
    expect(html).not.toContain('private excerpt');
    expect(html.length).toBeLessThan(12000);
  });
  it('keeps ordering and failed calls available within a turn', () => {
    const rows=[row(1),row(2,{status:'failed',error:'Synthetic missing file'}),
      row(3,{tool_name:'search_workspace'}),row(4,{turn_id:'t2'})];
    const groups=groupToolActivities([...rows].reverse());
    expect(groups.map(group=>group.items.map(item=>item.id))).toEqual([
      ['tool-1','tool-2'],['tool-3'],['tool-4'],
    ]);
    expect(groups[0].items[1].error).toBe('Synthetic missing file');
  });
  it('heads each turn like a reply: name, outcome and time, closed when finished', () => {
    const turn={id:'t1',session_id:'s1',status:'completed',started_at:'2026-11-12T09:05:02Z',
      completed_at:'2026-11-12T09:05:44Z'};
    const html=renderToStaticMarkup(createElement(TurnProcess,{turn,items:[row(1)],assistantName:'aono',running:false}));
    expect(html).toContain('aono');
    expect(html).toContain('已完成 42s');
    expect(html).not.toContain(' open=');
    expect(html).not.toContain('次尝试');
    const long={...turn,completed_at:'2026-11-12T09:08:24Z'};
    expect(renderToStaticMarkup(createElement(TurnProcess,{turn:long,items:[row(1)],assistantName:'aono',running:false})))
      .toContain('3m22s');
  });
  it('folds a running turn to one line, and labels the outcome once it settles', () => {
    const turn={id:'t1',session_id:'s1',status:'running',started_at:''};
    const html=renderToStaticMarkup(createElement(TurnProcess,{turn,items:[row(1)],assistantName:'aono',running:true}));
    // 运行中默认折叠成一行，回复不会被步骤流挤出视野。
    expect(html).not.toContain(' open=');
    expect(html).toContain('处理中');
    for (const [status,label] of [['cancelled','已停止'],['interrupted','已中断'],['failed','未完成']]) {
      // A stopped turn's end time is when it was settled, not how long it worked.
      const html=renderToStaticMarkup(createElement(TurnProcess,{turn:{...turn,status,
        started_at:'2026-11-12T09:05:02Z',completed_at:'2026-11-12T09:49:07Z'},items:[row(1)],assistantName:'aono',running:false}));
      expect(html).toContain(label);
      expect(html).not.toContain('44m');
    }
    const shell=renderToStaticMarkup(createElement(TurnProcess,{turn:{...turn,status:'completed'},
      items:[row(1,{tool_name:'run_command',arguments:{command:'Get-Date'}})],assistantName:'aono',running:false}));
    expect(shell).toContain('运行命令 1 次');
  });
  it('says so when a stopped turn ran nothing, and shows nothing for a plain reply', () => {
    const stopped=renderToStaticMarkup(createElement(TurnProcess,{turn:{id:'t1',session_id:'s1',status:'cancelled',started_at:''},
      items:[],assistantName:'aono',running:false}));
    expect(stopped).toContain('已停止');
    expect(stopped).toContain('未执行工具操作');
    expect(renderToStaticMarkup(createElement(TurnProcess,{turn:{id:'t1',session_id:'s1',status:'completed',started_at:''},
      items:[],assistantName:'aono',running:false}))).toBe('');
  });
  it('does not miscount repeated or unsuccessful file reads', () => {
    expect(toolActivitySummary([row(1),row(2,{arguments:{path:'src/module-1.py'}}),
      row(3,{status:'failed'})])).toBe('已读取 1 个文件');
    expect(toolActivitySubject(row(4,{arguments:null}))).toBe('');
    expect(toolActivitySubject(row(4,{arguments:['untrusted']}))).toBe('');
  });
});
describe('each message carries its own processing record', () => {
  it('renders a turn right under the message that started it, before the next message', () => {
    const turnRecords={header:null,render:(turnId:string)=>createElement('div',{className:'turn-process'},'RECORD-'+turnId)};
    const html=chat({turnRecords,card:{id:'s1',kind:'chat',status:'completed',latestTurnId:'t2',agent_target_id:'pet',
      title:'x',participants:[]} as unknown as AgentSessionCard,items:[
      {type:'mine',id:'m1',text:'FIRST-ASK',time:'',turnId:'t1'},
      {type:'member',id:'a1',agentId:'pet',name:'aono',tint:'',text:'FIRST-REPLY',time:'',streaming:false,thinking:false,failed:false,toolText:'',internal:false},
      {type:'mine',id:'m2',text:'SECOND-ASK',time:'',turnId:'t2'},
      {type:'mine',id:'m3',text:'ADDED-REQUEST',time:''},
    ]});
    const at=(text:string)=>html.indexOf(text);
    expect(at('FIRST-ASK')).toBeLessThan(at('RECORD-t1'));
    expect(at('RECORD-t1')).toBeLessThan(at('FIRST-REPLY'));
    expect(at('SECOND-ASK')).toBeLessThan(at('RECORD-t2'));
    expect(at('RECORD-t2')).toBeLessThan(at('ADDED-REQUEST'));
    expect(html.match(/RECORD-/g)).toHaveLength(2);
  });
});
describe('live progress on a reply in progress', () => {
  it('shows elapsed time and what it is doing', () => {
    const at = new Date('2026-11-12T10:15:00Z').getTime();
    const html = renderToStaticMarkup(createElement(LiveProgress,
      { startedAt: '2026-11-12T10:14:57Z', activity: '思考中', now: at }));
    expect(html).toContain('已处理 3s');
    expect(html).toContain('思考中');
    expect(renderToStaticMarkup(createElement(LiveProgress,
      { startedAt: '2026-11-12T10:12:40Z', activity: '', now: at }))).toContain('已处理 2m20s');
    expect(renderToStaticMarkup(createElement(LiveProgress, { now: at }))).toContain('已收到');
  });

  it('appears in the chat for a streaming reply, without the old empty dots', () => {
    const html = chat({ card: {id:'s1',kind:'chat',status:'running',latestTurnId:'t1',agent_target_id:'pet',
      title:'x',participants:[]} as unknown as AgentSessionCard, items: [
      {type:'mine',id:'m1',text:'11',time:'',turnId:'t1'},
      {type:'member',id:'live',agentId:'pet',name:'aono',tint:'',text:'',time:'',streaming:true,thinking:true,
        failed:false,toolText:'',internal:false,startedAt:new Date().toISOString(),activity:'思考中'},
    ]});
    expect(html).toContain('已处理');
    expect(html).toContain('思考中');
    expect(html).not.toContain('typing-dots');
  });
});
describe('same-conversation retry presentation', () => {
  it('keeps old errors and offers retry only for the latest failed attempt', () => {
    const html=chat();
    expect(html).toContain('Synthetic old failure');
    expect(html).toContain('Synthetic current failure');
    expect(html.match(/在此会话重试/g)).toHaveLength(1);
    expect(html).not.toContain('创建重试任务');
    expect(html).toContain('historical-error');
  });
  it('presents a budget boundary as resumable progress rather than a failure alert', () => {
    const text=friendlySessionError('tool_round_limit: Synthetic limit');
    const html=chat({items:[{type:'error',id:'budget',turnId:'t2',budget:true,text,time:''}],
      card:{id:'s1',kind:'chat',status:'interrupted',latestTurnId:'t2',agent_target_id:'pet',
        errorReason:'tool_budget',participants:[]} as unknown as AgentSessionCard});
    expect(html).toContain('已保存当前进度');
    expect(html).toContain('继续执行');
    expect(html).not.toContain('role="alert"');
    expect(html).not.toContain('检查模型设置');
  });
  it('does not let archived failures trigger a retry while a later attempt is running', () => {
    const html=chat({card:{id:'s1',kind:'chat',status:'running',latestTurnId:'t3',
      agent_target_id:'pet',participants:[]} as unknown as AgentSessionCard});
    expect(html).not.toContain('在此会话重试');
    expect(html).not.toContain('创建后续任务');
  });
});

describe('interleaved thinking, web search cards, and inline sandbox widgets', () => {
  it('interleaves reasoning blocks and web search/fetch cards in round order', () => {
    const searchSummary = [
      "搜索 '成都天气 今天 实时' 的结果：",
      '',
      '[1] 墨迹天气',
      '    https://tianqi.moji.com/weather/china/sichuan/chengdu',
      '    小雨转阴 9~15℃',
      '',
      '[2] 危险协议应被丢弃',
      '    javascript:alert(1)',
      '    ignored',
      '',
      '提示：需要细节时用 web_fetch 读上面某个链接的正文。',
    ].join('\n');
    const hits = parseWebSearchResults(searchSummary);
    expect(hits).toHaveLength(1);
    expect(hits[0].host).toBe('tianqi.moji.com');

    const html = renderToStaticMarkup(createElement(TurnProcess, {
      assistantName: 'aono',
      running: false,
      turn: { id: 't1', session_id: 's1', status: 'failed', started_at: '2026-11-24T12:00:00Z' },
      thoughts: [
        { turn_id: 't1', session_id: 's1', round_number: 0, content: '先查实时天气来源。\n对比多个站点。' },
        { turn_id: 't1', session_id: 's1', round_number: 1, content: 'CMA 页面较旧，采用最新实况汇总。', streaming: true },
      ],
      items: [
        row(1, { tool_name: 'web_search', round_number: 0, arguments: { query: '成都天气 今天 实时' }, result_summary: searchSummary }),
        row(2, { tool_name: 'web_fetch', round_number: 0, arguments: { url: 'https://weather.cma.cn' }, result_summary: '来源：https://weather.cma.cn\n阴 11℃' }),
      ],
    }));

    expect(html.indexOf('先查实时天气来源')).toBeLessThan(html.indexOf('墨迹天气'));
    expect(html.indexOf('墨迹天气')).toBeLessThan(html.indexOf('weather.cma.cn'));
    expect(html.indexOf('weather.cma.cn')).toBeLessThan(html.indexOf('CMA 页面较旧'));
    expect(html).toContain('href="https://tianqi.moji.com/weather/china/sichuan/chengdu"');
    expect(html).not.toContain('javascript:');
  });

  it('shows pure deep thinking on turns without tool calls and tracks streaming summary lines', () => {
    expect(thoughtSummaryLine('**第一行结论**\n第二行最新进展', false)).toBe('第一行结论');
    expect(thoughtSummaryLine('**第一行结论**\n第二行最新进展', true)).toBe('第二行最新进展');
    const turn = { id: 't1', session_id: 's1', status: 'completed', started_at: '2026-11-24T12:00:00Z', completed_at: '2026-11-24T12:00:08Z' };
    const html = renderToStaticMarkup(createElement(TurnProcess, {
      turn,
      items: [],
      thoughts: [{ turn_id: 't1', session_id: 's1', round_number: 0, content: '纯推理分析问题根因' }],
      assistantName: 'aono',
      running: false,
    }));
    expect(html).toContain('已完成 8s');
    expect(html).toContain('深度思考');
  });

  it('places inline sandbox widgets directly beneath the assistant reply bubble', () => {
    const widget = {
      id: 'w1', session_id: 's1', turn_id: 't1', round_number: 1,
      title: '成都天气_11月24日', html: '<div>11°C 阴</div>', created_at: '2026-11-24T12:00:05Z',
    };
    const turnRecords = {
      header: null,
      render: (turnId: string) => createElement('div', { className: 'turn-process' }, 'PROC-' + turnId),
      renderWidgets: (turnId: string) => turnId === 't1' ? createElement(WidgetCard, { widget }) : null,
    };
    const html = chat({
      turnRecords,
      card: { id: 's1', kind: 'chat', status: 'completed', latestTurnId: 't1', agent_target_id: 'pet', title: '天气', participants: [] } as unknown as AgentSessionCard,
      items: [
        { type: 'mine', id: 'm1', text: '今天成都天气', time: '', turnId: 't1' },
        { type: 'member', id: 'a1', agentId: 'pet', name: 'aono', tint: '', text: '今晚阴 11°C。', time: '', streaming: false, thinking: false, failed: false, toolText: '', internal: false, turnId: 't1' },
      ],
    });
    expect(html.indexOf('PROC-t1')).toBeLessThan(html.indexOf('今晚阴 11°C。'));
    expect(html.indexOf('今晚阴 11°C。')).toBeLessThan(html.indexOf('成都天气_11月24日'));
    expect(html).toContain('sandbox="allow-scripts"');
    expect(html).not.toContain('allow-same-origin');
  });
});


it('shows a historical remaining range and stops counting down when overdue', () => {
  const start = '2026-12-04T00:00:00Z';
  const durationEstimate = { turnId: 't1', lowerMs: 20000, upperMs: 40000, sampleCount: 5 };
  const render = (ms: number) => renderToStaticMarkup(createElement(LiveProgress,
    { startedAt: start, now: Date.parse(start) + ms, durationEstimate }));
  expect(render(5000)).toContain('预计还需 15～35 秒');
  expect(render(25000)).toContain('预计还需 15 秒内');
  expect(render(40000)).toContain('本次比以往更久');
  expect(render(45000)).not.toContain('预计还需');
  expect(renderToStaticMarkup(createElement(LiveProgress,
    { startedAt: start, now: Date.parse(start), durationEstimate: { ...durationEstimate, sampleCount: 4 } }))).not.toContain('预计还需');
});
