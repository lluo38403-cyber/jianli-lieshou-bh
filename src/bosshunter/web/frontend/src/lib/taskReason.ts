/** v59 supp3：停下来的原因只显示中文，内部英文码只写日志、不上界面。
 *
 * 后端任务快照里 stop_reason 存的仍是原因码（daily_limit、blocked…），
 * 首页的 daily_limit 特判也认这个码；展示时统一经这里翻译成中文。
 * “达到上限”这类预期停止用普通提示样式（tone expected），真正的
 * 风控/失败才用红色（tone error）。
 */

export type StopReasonTone = 'expected' | 'error'

export interface FormattedStopReason {
  text: string
  tone: StopReasonTone
}

const KNOWN_REASONS: Record<string, { text: string; tone: StopReasonTone }> = {
  daily_limit: { text: '已达到设置的投递上限，明天继续', tone: 'expected' },
  // v62：单平台上限（默认 80/天）满了不是全局上限满了——两个码分开，
  // 不然“BOSS 投满 80”会被说成“已达到设置的投递上限（150 个/天）”。
  daily_platform_limit: { text: '已达到单平台投递上限，明天继续', tone: 'expected' },
  no_ready_jobs: { text: '没有能投的岗位了', tone: 'expected' },
  stopped: { text: '已按你的要求停下', tone: 'expected' },
  user_stopped: { text: '已按你的要求停下', tone: 'expected' },
  no_new_jobs: { text: '没有找到新岗位', tone: 'expected' },
  timing_gap: { text: '还没到采集时间', tone: 'expected' },
  daily_platform_page_limit: { text: '已达到单日平台页面访问上限', tone: 'expected' },
  captcha: { text: '触发平台安全验证，已安全暂停，请在浏览器里完成验证后继续', tone: 'error' },
  rate_limit: { text: '触发平台频率限制，已安全暂停', tone: 'error' },
  blocked: { text: '账号或请求被拦截，已安全暂停', tone: 'error' },
  consecutive_errors: { text: '连续错误过多，已安全暂停', tone: 'error' },
  consecutive_page_failures: { text: '连续页面失败，已安全暂停', tone: 'error' },
  persistent_risk_lock: { text: '平台安全锁冷却中，已停止本次平台访问', tone: 'error' },
  verification_timeout: { text: '等待手动验证超时，已暂停', tone: 'error' },
  login_required: { text: '需要先登录招聘平台账号', tone: 'error' },
  no_valid_city: { text: '城市没识别出来，请检查城市设置', tone: 'error' },
  search_page_not_advanced: { text: '搜索页没有翻页成功', tone: 'error' },
  browser_closed: { text: '工作浏览器已被关闭，任务已停下；重新开始任务会再打开浏览器', tone: 'expected' },
  chat_navigation_timeout: { text: '聊天页一直打不开，已停下这次投递；可能是网络不稳定或 VPN/代理干扰，请检查网络后重试', tone: 'error' },
}

/** 预期停止的中文文案（已是中文的停因照原文显示，样式按这份归类）。 */
const EXPECTED_CHINESE_MARKERS = [
  '已按你的要求停下',
  '用户已',
  '已达到',
  '没有能投',
  '明天继续',
  '时间窗口已截止',
  '没有找到新岗位',
  '还没到采集时间',
]

const HAS_CJK = /[\u4e00-\u9fff]/

export interface StopReasonOptions {
  /** 撞上单平台上限的那家平台中文名（如“BOSS 直聘”），有才显示。 */
  platformLabel?: string | null
  /** 那家平台的单日上限（如 80）。 */
  platformLimit?: number | null
}

export function formatStopReason(
  reason: string | undefined | null,
  dailyLimit?: number | null,
  options?: StopReasonOptions,
): FormattedStopReason {
  const raw = (reason ?? '').trim()
  if (!raw) return { text: '', tone: 'expected' }
  const known = KNOWN_REASONS[raw]
  if (known) {
    if (raw === 'daily_limit' && typeof dailyLimit === 'number' && dailyLimit > 0) {
      return { text: `已达到设置的投递上限（${dailyLimit} 个/天），明天继续`, tone: 'expected' }
    }
    if (raw === 'daily_platform_limit') {
      // v62：说清是哪一家满了、那家上限是多少；没给平台信息时才用笼统说法。
      const label = (options?.platformLabel || '').trim()
      const limit = options?.platformLimit
      if (label && typeof limit === 'number' && limit > 0) {
        return { text: `已达到单平台投递上限（${label} ${limit} 个/天），明天继续`, tone: 'expected' }
      }
      if (label) return { text: `已达到单平台投递上限（${label}），明天继续`, tone: 'expected' }
      return { ...known }
    }
    return { ...known }
  }
  if (HAS_CJK.test(raw)) {
    // 已经是中文的停因照原文显示；只有预期停止才不用红色。
    const tone: StopReasonTone = EXPECTED_CHINESE_MARKERS.some(marker => raw.includes(marker))
      ? 'expected'
      : 'error'
    return { text: raw, tone }
  }
  // 不认识的英文码/英文异常不上界面：只给一句中文，原始码留给日志和“查看原始错误”。
  return { text: '任务已停止，请查看任务日志。', tone: 'error' }
}

/** v60：只翻译原因码，不兜底成句。行内拼原因码的地方用这个：
 * 认得的码给中文，认不得的给 ''（调用点直接不显示这一段），
 * 英文码不上界面。已是中文的原文照放。 */
export function formatReasonCode(code: string | undefined | null): string {
  const raw = (code ?? '').trim()
  if (!raw) return ''
  const known = KNOWN_REASONS[raw]
  if (known) return known.text
  if (HAS_CJK.test(raw)) return raw
  return ''
}

export interface FormattedJobError {
  /** 行内显示的文案：已是中文的照放；英文技术串给一句中文兜底。 */
  inline: string
  /** 原始英文串（有才给，调用点放进“查看原始错误”折叠里）。 */
  raw: string | null
}

/** v60：岗位“没发出去的原因”行内只放中文。英文技术串不上界面，
 * 只留给“查看原始错误”。 */
export function formatJobError(error: string | undefined | null): FormattedJobError {
  const raw = (error ?? '').trim()
  if (!raw) return { inline: '', raw: null }
  // v61：认得的原因码先给中文（和 formatStopReason 同一份映射），
  // 岗位“没发出去的原因”行内也只放中文。
  const known = KNOWN_REASONS[raw]
  if (known) return { inline: known.text, raw: null }
  if (HAS_CJK.test(raw)) return { inline: raw, raw: null }
  return { inline: '原因见任务日志', raw }
}
