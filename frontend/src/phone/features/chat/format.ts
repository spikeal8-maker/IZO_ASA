import type { PhoneChatTool } from './api.ts'


export function cleanAssistantText(value: string, tools: PhoneChatTool[]) {
  const text = String(value || '').trim()
  if (!tools.some((tool) => tool.name === 'generate_image')) return text
  if (/^\s*\{[\s\S]*(?:generate_image|action_input|aspect_ratio)[\s\S]*\}\s*$/i.test(text)) return ''
  return text
}

const chatPlanNames: Record<string, string> = Object.freeze({free: 'Бесплатный', mini: 'Mini', plus: 'Plus', pro: 'Pro', business: 'Business'})

export function chatUpgradePlanLabel(plans?: string[], labels?: Record<string, string>): string {
  const names = Array.isArray(plans) ? plans.filter((id) => Object.hasOwn(chatPlanNames, id)).map((id) => labels?.[id]?.trim() || chatPlanNames[id]) : []
  return names.length ? `Доступна на тарифе: ${names.join(', ')} · Выбрать тариф` : ''
}
