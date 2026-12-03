import { describe, expect, it } from 'vitest'
import { formatStopReason } from './taskReason'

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
