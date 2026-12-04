/** v62：招呼语文案的来源标记（后端 jobs.greeting_source）。
 * ai = AI 定制；fixed = 开关关着用的固定文案；fixed_fallback / no_resume
 * = AI 没生成出来回落的固定文案——发出去的招呼全是同一句固定文案时，
 * 列表上一眼就能看出来是回落，不是 AI 定制。 */
export function greetingSourceLabel(source?: string | null): string {
  if (source === 'ai') return 'AI 定制'
  if (source === 'fixed') return '固定文案'
  if (source === 'fixed_fallback' || source === 'no_resume') return '回落文案'
  return ''
}
