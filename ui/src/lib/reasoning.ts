export type ReasoningEffort = 'default' | 'off' | 'enabled' | 'minimal' | 'low' | 'medium' | 'high' | 'xhigh' | 'max';
export type ReasoningOption = { value: ReasoningEffort; label: string };
export type ReasoningPreference = {
  sessionId: string; revision: number; effort: ReasoningEffort; effectiveEffort: ReasoningEffort;
  model: string; options: ReasoningOption[]; editable: boolean; notice: string;
};
export type ReasoningReply = { ok: boolean; preference?: ReasoningPreference; error?: string };
