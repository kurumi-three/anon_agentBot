
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { groupToolActivities, toolActivitySummary, toolActivitySubject } from '../lib/tool-evidence';
import { TurnProcess } from './ToolExecutionPanel';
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
  it('groups large file reads without rendering hundreds of raw results', () => {
    const rows = Array.from({length:500},(_,index)=>row(index+1));
    expect(groupToolActivities(rows)).toHaveLength(1);
    expect(toolActivitySummary(rows)).toContain('已读取 500 个文件');
    const html=renderToStaticMarkup(createElement(TurnProcess,{
      items:rows,assistantName:'aono',running:true,
    }));
    expect(html).toContain('500 次');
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
  it('opens the running turn and labels its outcome', () => {
    const turn={id:'t1',session_id:'s1',status:'running',started_at:''};
    const html=renderToStaticMarkup(createElement(TurnProcess,{turn,items:[row(1)],assistantName:'aono',running:true}));
    expect(html).toContain(' open=');
    expect(html).toContain('处理中');
    for (const [status,label] of [['cancelled','已停止'],['interrupted','已中断'],['failed','未完成']]) {
      // A stopped turn's end time is when it was settled, not how long it worked.
      const html=renderToStaticMarkup(createElement(TurnProcess,{turn:{...turn,status,
        started_at:'2026-11-12T09:05:02Z',completed_at:'2026-11-12T09:49:07Z'},items:[row(1)],assistantName:'aono',running:false}));
      expect(html).toContain(label);
      expect(html).not.toContain('44m');
    }
    const shell=renderToStaticMarkup(createElement(TurnProcess,{turn:{...turn,status:'completed'},
      items:[row(1,{tool_name:'run_shell',arguments:{command:'Get-Date'}})],assistantName:'aono',running:false}));
    expect(shell).toContain('运行命令 1 次');
  });
  it('says so when a stopped turn ran nothing, and shows nothing for a plain reply', () => {
    const stopped=renderToStaticMarkup(createElement(TurnProcess,{turn:{id:'t1',session_id:'s1',status:'cancelled',started_at:''},
      items:[],assistantName:'aono',running:false}));
    expect(stopped).toContain('已停止');
    expect(stopped).toContain('没有执行任何操作');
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
