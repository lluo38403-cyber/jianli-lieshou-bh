import { describe, expect, it } from 'vitest'
import { formatJobError, formatReasonCode, formatStopReason } from './taskReason'

describe('formatStopReason (v59 supp3)', () => {
  it('translates daily_limit to Chinese with the daily number', () => {
    expect(formatStopReason('daily_limit', 100)).toEqual({
      text: '已达到设置的投递上限（100 个/天），明天继续',
      tone: 'expected',
    })
  })

  it('translates daily_limit without a number', () => {
    expect(formatStopReason('daily_limit')).toEqual({
      text: '已达到设置的投递上限，明天继续',
      tone: 'expected',
    })
  })

  it('marks expected stops as expected tone, real failures as error tone', () => {
    expect(formatStopReason('no_ready_jobs').tone).toBe('expected')
    expect(formatStopReason('stopped').tone).toBe('expected')
    expect(formatStopReason('no_new_jobs').tone).toBe('expected')
    expect(formatStopReason('blocked').tone).toBe('error')
    expect(formatStopReason('captcha').tone).toBe('error')
    expect(formatStopReason('consecutive_errors').tone).toBe('error')
    expect(formatStopReason('login_required').tone).toBe('error')
  })

  it('never shows the raw English code', () => {
    for (const code of ['daily_limit', 'blocked', 'captcha', 'rate_limit', 'no_ready_jobs', 'some_future_code']) {
      const { text } = formatStopReason(code)
      expect(text).not.toContain(code)
      expect(text.length).toBeGreaterThan(0)
    }
  })

  it('passes already-Chinese reasons through', () => {
    expect(formatStopReason('已按你的要求停下')).toEqual({
      text: '已按你的要求停下',
      tone: 'expected',
    })
  })

  it('returns empty text for an empty reason', () => {
    expect(formatStopReason('')).toEqual({ text: '', tone: 'expected' })
    expect(formatStopReason(null)).toEqual({ text: '', tone: 'expected' })
    expect(formatStopReason(undefined)).toEqual({ text: '', tone: 'expected' })
  })
})

describe('formatReasonCode (v60)', () => {
  it('translates a known code to Chinese', () => {
    expect(formatReasonCode('daily_limit')).toBe('已达到设置的投递上限，明天继续')
    expect(formatReasonCode('captcha')).toBe('触发平台安全验证，已安全暂停，请在浏览器里完成验证后继续')
  })

  it('passes Chinese text through and hides unknown codes', () => {
    expect(formatReasonCode('已按你的要求停下')).toBe('已按你的要求停下')
    // 不认的英文码不直显：调用方不渲染它，不会再出现“原因: daily_limit”这类裸码。
    expect(formatReasonCode('some_future_code')).toBe('')
    expect(formatReasonCode('')).toBe('')
    expect(formatReasonCode(undefined)).toBe('')
  })
})

describe('formatJobError (v60)', () => {
  it('keeps Chinese errors inline and hides the raw string', () => {
    expect(formatJobError('对方暂时不接受新消息')).toEqual({ inline: '对方暂时不接受新消息', raw: null })
  })

  it('replaces English technical errors inline and keeps the raw text only for logs (v68: no fold in the UI)', () => {
    expect(formatJobError('ConnectionError: timeout after 30s')).toEqual({
      inline: '原因见任务日志',
      raw: 'ConnectionError: timeout after 30s',
    })
  })

  it('returns empty for missing errors', () => {
    expect(formatJobError('')).toEqual({ inline: '', raw: null })
    expect(formatJobError(undefined)).toEqual({ inline: '', raw: null })
  })
})

describe('v61: browser closed / chat page timeout', () => {
  it('formatStopReason explains browser_closed as an expected stop', () => {
    const got = formatStopReason('browser_closed')
    expect(got.text).toBe('工作浏览器已被关闭，任务已停下；重新开始任务会再打开浏览器')
    expect(got.tone).toBe('expected')
  })

  it('formatStopReason explains chat_navigation_timeout and points at network or proxy', () => {
    const got = formatStopReason('chat_navigation_timeout')
    expect(got.text).toContain('聊天页一直打不开')
    expect(got.text).toContain('网络')
    expect(got.text).toContain('代理')
    expect(got.text).not.toContain('VPN')
    expect(got.tone).toBe('error')
  })

  it('formatReasonCode maps both v61 codes to Chinese', () => {
    expect(formatReasonCode('browser_closed')).toContain('已被关闭')
    expect(formatReasonCode('chat_navigation_timeout')).toContain('一直打不开')
  })

  it('formatJobError shows the v61 codes inline instead of “原因见任务日志”', () => {
    expect(formatJobError('browser_closed').inline).toContain('已被关闭')
    expect(formatJobError('browser_closed').raw).toBeNull()
    expect(formatJobError('chat_navigation_timeout').inline).toContain('一直打不开')
    expect(formatJobError('chat_navigation_timeout').raw).toBeNull()
  })
})
