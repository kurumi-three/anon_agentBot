import type { ModelProtocol } from './api';

export type ProviderPreset = {
  id: string;
  label: string;
  name: string;
  baseUrl: string;
  model: string;
  protocol: ModelProtocol;
  contextWindow: number;
  supportsTools: boolean;
  supportsImages: boolean;
  keyOptional?: boolean;
  hint: string;
  keyUrl?: string;
};

export const PROVIDER_PRESETS: ProviderPreset[] = [
  {
    id: 'deepseek',
    label: 'DeepSeek',
    name: 'DeepSeek',
    baseUrl: 'https://api.deepseek.com/v1',
    model: 'deepseek-chat',
    protocol: 'openai',
    contextWindow: 128_000,
    supportsTools: true,
    supportsImages: false,
    hint: '性价比高、工具调用稳定（也可切换 deepseek-reasoner）',
    keyUrl: 'https://platform.deepseek.com/api_keys',
  },
  {
    id: 'siliconflow',
    label: '硅基流动',
    name: '硅基流动',
    baseUrl: 'https://api.siliconflow.cn/v1',
    model: 'deepseek-ai/DeepSeek-V3',
    protocol: 'openai',
    contextWindow: 128_000,
    supportsTools: true,
    supportsImages: false,
    hint: '国内聚合多种开源模型，支持读取完整模型目录',
    keyUrl: 'https://cloud.siliconflow.cn/account/ak',
  },
  {
    id: 'moonshot',
    label: 'Kimi',
    name: 'Kimi (Moonshot)',
    baseUrl: 'https://api.moonshot.cn/v1',
    model: 'kimi-k2-0905-preview',
    protocol: 'openai',
    contextWindow: 128_000,
    supportsTools: true,
    supportsImages: false,
    hint: '长文本中文表现优秀，兼容 OpenAI 接口',
    keyUrl: 'https://platform.moonshot.cn/console/api-keys',
  },
  {
    id: 'dashscope',
    label: '通义千问',
    name: '阿里云百炼',
    baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    model: 'qwen-plus',
    protocol: 'openai',
    contextWindow: 128_000,
    supportsTools: true,
    supportsImages: false,
    hint: '阿里云 DashScope OpenAI 兼容入口',
    keyUrl: 'https://bailian.console.aliyun.com/',
  },
  {
    id: 'zhipu',
    label: '智谱 GLM',
    name: '智谱 BigModel',
    baseUrl: 'https://open.bigmodel.cn/api/paas/v4',
    model: 'glm-4.5',
    protocol: 'openai',
    contextWindow: 128_000,
    supportsTools: true,
    supportsImages: false,
    hint: '智谱开放平台，支持 GLM-4.5 / GLM-4.5-Air 等',
    keyUrl: 'https://open.bigmodel.cn/usercenter/apikeys',
  },
  {
    id: 'openrouter',
    label: 'OpenRouter',
    name: 'OpenRouter',
    baseUrl: 'https://openrouter.ai/api/v1',
    model: 'anthropic/claude-sonnet-4',
    protocol: 'openai',
    contextWindow: 200_000,
    supportsTools: true,
    supportsImages: true,
    hint: '一站式聚合 Claude / GPT / Gemini / 开源模型',
    keyUrl: 'https://openrouter.ai/keys',
  },
  {
    id: 'openai',
    label: 'OpenAI',
    name: 'OpenAI',
    baseUrl: 'https://api.openai.com/v1',
    model: 'gpt-4.1',
    protocol: 'openai',
    contextWindow: 1_000_000,
    supportsTools: true,
    supportsImages: true,
    hint: '官方 OpenAI 接口，支持视觉与工具调用',
    keyUrl: 'https://platform.openai.com/api-keys',
  },
  {
    id: 'anthropic',
    label: 'Claude',
    name: 'Anthropic Claude',
    baseUrl: 'https://api.anthropic.com',
    model: 'claude-sonnet-4-20250514',
    protocol: 'anthropic',
    contextWindow: 200_000,
    supportsTools: true,
    supportsImages: true,
    hint: '原生 Anthropic Messages 协议，自动切换协议档位',
    keyUrl: 'https://console.anthropic.com/settings/keys',
  },
  {
    id: 'ollama',
    label: '本地 Ollama',
    name: 'Ollama 本地模型',
    baseUrl: 'http://127.0.0.1:11434/v1',
    model: 'qwen2.5:7b',
    protocol: 'openai',
    contextWindow: 32_000,
    supportsTools: true,
    supportsImages: false,
    keyOptional: true,
    hint: '本机免 API Key 运行，填完可直接点「读取模型列表」',
  },
];
