import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { ChatView } from './ChatView';
import { MemberRail } from './MemberRail';
import { emptyLiveRuns, runtimeEventReducer } from '../lib/derive';
import type { AgentPendingInteraction, AgentSessionCard } from '../types';
import type { StageSync } from '../lib/stage';

// Text the tool loop sends for run_shell (personai/tools/shell.py confirmation_message + notes).
const SHELL_MESSAGE = [
  '这条命令将以你的系统用户身份运行：可以读写你能访问的所有文件、可以联网，执行后无法撤销。',
  '命令：',
  'Write-Output "a <b> & c"; Get-Date',
  '工作目录：E:\\work',
  'Shell：C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe',
  '最长 60 秒，错误输出会并入结果。仅允许这一次。',
  '',
  '去向：这个操作返回的文本会加入对话。',
].join('\n');

const stage: StageSync = {phase:'idle',round:0,maxRound:0,moderatorReason:null,activeSpeakerId:null,
  activeThinking:false,speakerMessageId:null,speakerText:'',spokenIds:[],summaryReady:false,
  agentStates:{},handoffs:[],resources:[]};
const card = {id:'s1',kind:'chat',status:'running',latestTurnId:'t1',agent_target_id:'pet',title:'Synthetic',
  participants:[]} as unknown as AgentSessionCard;

function waiting(fields: Partial<AgentPendingInteraction> = {}): AgentPendingInteraction {
  return {interactionId:'confirm-1',sessionId:'s1',turnId:'t1',targetId:'pet',parentSessionId:'',
    rootSessionId:'s1',type:'confirmation',status:'waiting',title:'允许执行PowerShell 命令？',
    message:SHELL_MESSAGE,risk:'high',
    action:{kind:'tool_call',name:'run_shell',label:'PowerShell 命令',
      arguments:{command:'Write-Output "a <b> & c"; Get-Date'}},createdAt:'',...fields};
}

function chat(interaction: AgentPendingInteraction | null) {
  return renderToStaticMarkup(createElement(ChatView, {
    card, items:[{type:'mine',id:'m1',text:'运行 Get-Date',time:''}], stage, assistantName:'aono',
    waitingInteraction: interaction, interactionBusy: null, onRespondInteraction: () => {},
    detailLoading:false,pinned:false,followLatest:true,onToggleFollow:()=>{},hasRunningElsewhere:false,
    onBackToLive:()=>{},onStop:()=>{},stopBusy:false,cancellable:true,onRetryAsTask:()=>{},onRetryTurn:()=>{},
    retryBusy:false,onOpenComposer:()=>{},bridgeReady:true,unreadCount:0,readThroughVersion:0,onMarkSeen:()=>{},
  }));
}

const decode = (html: string) => html.replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&gt;/g, '>')
  .replace(/&#x27;/g, "'").replace(/&amp;/g, '&');

describe('confirmation card in the chat', () => {
  it('shows the whole text the tool wrote, with allow and reject, inside the chat', () => {
    const html = chat(waiting());
    const text = decode(html);
    expect(html).toContain('interaction-card');
    for (const line of SHELL_MESSAGE.split('\n').filter(Boolean)) expect(text).toContain(line);
    expect(html).toContain('>允许<');
    expect(html).toContain('>拒绝<');
    expect(html).toContain('高风险');
    expect(text).toContain('PowerShell 命令');
  });

  it('offers only allow and reject, with no text box', () => {
    const html = chat(waiting());
    expect(html).not.toContain('<textarea');
    expect(html).not.toContain('要求修改');
  });

  it('escapes the command instead of rendering it as markup', () => {
    const html = chat(waiting());
    expect(html).not.toContain('<b>');
    expect(html).toContain('&lt;b&gt;');
  });

  it('comes after the conversation, at the bottom', () => {
    const html = chat(waiting());
    expect(html.indexOf('运行 Get-Date')).toBeLessThan(html.indexOf('interaction-card'));
  });

  it('is absent when nothing is waiting', () => {
    expect(chat(null)).not.toContain('interaction-card');
  });

  it('is built from the live event with the full message, notes included', () => {
    const runs = runtimeEventReducer(emptyLiveRuns, {
      type: 'agent.runtime.interaction',
      payload: {sessionId:'s1',turnId:'t1',interaction:{type:'confirmation',status:'waiting',interactionId:'confirm-1',
        title:'允许执行PowerShell 命令？',message:SHELL_MESSAGE,risk:'high',notes:['去向：这个操作返回的文本会加入对话。'],
        action:{kind:'tool_call',name:'run_shell',label:'PowerShell 命令',arguments:{command:'Get-Date'}}}},
    } as never);
    const run = runs.bySession.s1;
    expect(run.interactionText).toBe(SHELL_MESSAGE);
    expect(run.interaction?.notes).toEqual(['去向：这个操作返回的文本会加入对话。']);
    const settled = runtimeEventReducer(runs, {
      type: 'agent.runtime.interaction',
      payload: {sessionId:'s1',turnId:'t1',interaction:{type:'confirmation',status:'approved',interactionId:'confirm-1'}},
    } as never);
    expect(settled.bySession.s1.interaction).toBeNull();
  });
});

describe('details panel while a confirmation is waiting', () => {
  it('points to the chat and offers no second set of answer buttons', () => {
    const html = renderToStaticMarkup(createElement(MemberRail, {
      card, stage, coordinator:{id:'pet',name:'aono'}, members:[], helpers:[], agentTargets:[], resources:[],
      knowledge:[], openKnowledgeId:null, onToggleKnowledge:()=>{}, onRemoveKnowledge:()=>{}, knowledgeBusyId:null,
      latestErrorMessage:'', rawError:'', onDeleteSession:()=>{}, deleteBusy:false, controllerUnavailable:false,
      waitingInteraction: waiting(), onRetryAsTask:()=>{}, retryBusy:false, evaluation:null, evaluationHistory:[],
      deliverable:'', evaluationBusy:null, onBeginEvaluation:()=>{}, onSubmitEvaluation:()=>{}, onRework:()=>{},
      onAutoReview:()=>{}, canControl:true, controlBusy:null, onRetryAgent:()=>{}, onPickMember:()=>{},
      profileHelper:null, profileSessions:[], onCloseProfile:()=>{}, onPickSession:()=>{}, bridgeReady:true,
    }));
    expect(html).toContain('左侧对话');
    expect(html).not.toContain('>允许<');
    expect(html).not.toContain('>拒绝<');
  });
});

describe('clarification question', () => {
  it('shows an answer field and never offers approval controls', () => {
    const html = chat(waiting({ type: 'question', title: '桌宠有个问题', message: '要导出哪些字段？', maxLength: 2000 }));
    expect(html).toContain('要导出哪些字段？');
    expect(html).toContain('<textarea');
    expect(html).toContain('回答并继续');
    expect(html).not.toContain('>允许<');
    expect(html).not.toContain('>拒绝<');
  });

  it('keeps the live question kind and clears that card on timeout', () => {
    const interaction = { type: 'question', status: 'waiting', interactionId: 'question-1', message: '要导出哪些字段？' };
    const event = { type: 'agent.runtime.interaction', payload: { sessionId: 's1', turnId: 't1', interaction } };
    const runs = runtimeEventReducer(emptyLiveRuns, event as never);
    expect(runs.bySession.s1.status).toBe('waiting');
    expect(runs.bySession.s1.interaction?.type).toBe('question');
    const finished = runtimeEventReducer(runs, { ...event, payload: { ...event.payload,
      interaction: { ...interaction, status: 'timed_out' } } } as never);
    expect(finished.bySession.s1.interaction).toBeNull();
  });
});
