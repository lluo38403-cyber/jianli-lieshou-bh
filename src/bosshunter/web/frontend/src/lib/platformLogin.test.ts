import { describe, expect, it } from 'vitest'
import type { PlatformLoginInfo } from '@/hooks/useDashboard'
import {
  derivePlatformLoginStates,
  evaluateLoginWatch,
  findTargetById,
  getEffectiveLoginStatus,
  isPlatformLoginStale,
  mergePlatformLoginStates,
  PLATFORM_LOGIN_STALE_MS,
  type LoginWatch,
} from './platformLogin'

// 与后端 tests/test_platform_login_state.py 同一套判定向量：前端推导
// 必须和后端 derive_platform_login_states 说一样的话。
function diagnosticsResult(overrides: Record<string, unknown> = {}) {
  return {
    chrome: true,
    boss_tab: { targetId: '1', url: 'https://www.zhipin.com/web/geek/job' },
    zhilian_tab: { targetId: '2', url: 'https://www.zhaopin.com/' },
    zhilian_page: { status: 'ready', message: '已发现智联搜索框，未发现登录墙' },
    job51_tab: { targetId: '3', url: 'https://we.51job.com/pc/search' },
    job51_page: { status: 'ready', message: '已发现前程无忧搜索框，未发现登录墙' },
    liepin_tab: { targetId: '4', url: 'https://www.liepin.com/zhaopin/' },
    liepin_page: { status: 'ready', message: '已发现猎聘搜索框，未发现登录墙' },
    ...overrides,
  }
}

describe('derivePlatformLoginStates', () => {
  it('marks every platform logged in when the pages are ready', () => {
    const states = derivePlatformLoginStates(diagnosticsResult())
    expect(states && Object.fromEntries(Object.entries(states).map(([k, v]) => [k, v.status]))).toEqual({
      boss: 'logged_in',
      zhilian: 'logged_in',
      '51job': 'logged_in',
      liepin: 'logged_in',
    })
    expect(states?.boss?.detail).toBe('已发现 BOSS 直聘页面，未见登录页')
  })

  it('marks BOSS logged out when its tab sits on the login page', () => {
    const states = derivePlatformLoginStates(diagnosticsResult({
      boss_tab: { targetId: '1', url: 'https://www.zhipin.com/web/user/login' },
    }))
    expect(states?.boss?.status).toBe('logged_out')
    expect(states?.boss?.detail).toBe('BOSS 直聘页面停在登录页')
  })

  it('marks login_required pages logged out', () => {
    const states = derivePlatformLoginStates(diagnosticsResult({
      zhilian_page: { status: 'login_required', message: '智联页面要求登录' },
      job51_page: { status: 'login_required', message: '前程无忧页面要求登录' },
      liepin_page: { status: 'login_required', message: '猎聘页面要求登录' },
    }))
    expect(states?.zhilian?.status).toBe('logged_out')
    expect(states?.['51job']?.status).toBe('logged_out')
    expect(states?.liepin?.status).toBe('logged_out')
  })

  it('marks blocked or missing pages unknown', () => {
    const states = derivePlatformLoginStates(diagnosticsResult({
      boss_tab: null,
      zhilian_page: { status: 'blocked', message: '智联页面受到拦截' },
      job51_tab: null,
      job51_page: null,
      liepin_page: { status: 'selector_changed', message: '未识别到猎聘搜索页结构' },
    }))
    expect(states?.boss?.status).toBe('unknown')
    expect(states?.zhilian?.status).toBe('unknown')
    expect(states?.['51job']?.status).toBe('unknown')
    expect(states?.liepin?.status).toBe('unknown')
    expect(states?.zhilian?.detail).toBe('智联页面受到拦截')
    // v58 图1：没看到标签页时明说这是工作浏览器——日常浏览器里登着
    // 程序看不到，用户才知道该去哪儿登录。
    expect(states?.boss?.detail).toBe('工作浏览器里没看到已打开的 BOSS 直聘页面，日常浏览器里登着程序看不到')
    expect(states?.['51job']?.detail).toBe('工作浏览器里没看到已打开的前程无忧页面，日常浏览器里登着程序看不到')
  })

  it('returns null when the browser is not connected, so the old values stay', () => {
    expect(derivePlatformLoginStates({ chrome: false })).toBeNull()
    expect(derivePlatformLoginStates({})).toBeNull()
    expect(derivePlatformLoginStates(null)).toBeNull()
  })

  it('marks BOSS logged in on the personal-center page, not logged out', () => {
    // 与后端 preflight.is_boss_login_url 同一精确口径：个人中心页
    // https://www.zhipin.com/web/user/ 是已登录，旧的 '/user/' 宽松
    // 子串会误判掉线。
    const states = derivePlatformLoginStates(diagnosticsResult({
      boss_tab: { targetId: '1', url: 'https://www.zhipin.com/web/user/' },
    }))
    expect(states?.boss?.status).toBe('logged_in')
  })

  it('accepts the real /api/browser/diagnostics envelope', () => {
    // v37②b：后端返回的是 {ok, diagnostics: 原始诊断, ...} 信封，
    // 原始字段在 diagnostics 里。以前两处调用直接传整个信封，
    // chrome 取不到就恒返回 null，刷新恒报“浏览器没连上”。
    const states = derivePlatformLoginStates({ ok: true, diagnostics: diagnosticsResult() })
    expect(states && Object.fromEntries(Object.entries(states).map(([k, v]) => [k, v.status]))).toEqual({
      boss: 'logged_in',
      zhilian: 'logged_in',
      '51job': 'logged_in',
      liepin: 'logged_in',
    })
  })

  it('returns null for a nested envelope whose browser is not connected', () => {
    expect(derivePlatformLoginStates({ ok: false, diagnostics: { chrome: false } })).toBeNull()
    expect(derivePlatformLoginStates({ ok: false, diagnostics: null })).toBeNull()
  })

  it('marks BOSS logged out only on the precise login URLs', () => {
    // 只认 /web/user/login 和 ?ka=header-login（与采集侧 boss.py 的
    // 精确正则同一口径），其余 /web/user/ 下的页面不算掉线。
    const states = derivePlatformLoginStates(diagnosticsResult({
      boss_tab: { targetId: '1', url: 'https://www.zhipin.com/web/user/?ka=header-login' },
    }))
    expect(states?.boss?.status).toBe('logged_out')
    const verify = derivePlatformLoginStates(diagnosticsResult({
      boss_tab: { targetId: '1', url: 'https://www.zhipin.com/web/user/verify' },
    }))
    expect(verify?.boss?.status).toBe('logged_in')
  })

  it('v66：BOSS 的 DOM 检查结论优先于 URL——没登录的岗位页不再算已登录', () => {
    // 岗位页匿名可看：URL 不是登录页，但 DOM 看到顶栏登录按钮，就是掉线。
    const states = derivePlatformLoginStates(diagnosticsResult({
      boss_page: { status: 'login_required', message: 'BOSS 直聘页面要求登录' },
    }))
    expect(states?.boss?.status).toBe('logged_out')
    expect(states?.boss?.detail).toBe('BOSS 直聘页面要求登录')
  })

  it('v66：BOSS 的 DOM 说已登录时，登录页 URL 的旧快照不再说了算', () => {
    // 跳转窗口期：URL 还停在登录页，但 DOM 已看到搜索框、无登录墙。
    const states = derivePlatformLoginStates(diagnosticsResult({
      boss_tab: { targetId: '1', url: 'https://www.zhipin.com/web/user/login' },
      boss_page: { status: 'ready', message: '已发现 BOSS 直聘搜索框，未发现登录墙' },
    }))
    expect(states?.boss?.status).toBe('logged_in')
  })

  it('v66：BOSS 的 DOM 没给明确结论时回落到 URL 口径，拦截算无法判断', () => {
    const loginPage = derivePlatformLoginStates(diagnosticsResult({
      boss_tab: { targetId: '1', url: 'https://www.zhipin.com/web/user/login' },
      boss_page: { status: 'selector_changed', message: '未识别到 BOSS 直聘页面结构' },
    }))
    expect(loginPage?.boss?.status).toBe('logged_out')
    const blocked = derivePlatformLoginStates(diagnosticsResult({
      boss_page: { status: 'blocked', message: 'BOSS 直聘页面受到验证码、频率限制或账号异常拦截' },
    }))
    expect(blocked?.boss?.status).toBe('unknown')
    expect(blocked?.boss?.detail).toBe('BOSS 直聘页面受到验证码、频率限制或账号异常拦截')
  })
})

describe('isPlatformLoginStale / getEffectiveLoginStatus', () => {
  const now = Date.now()
  const fresh = (status: PlatformLoginInfo['status']): PlatformLoginInfo => ({
    status,
    checked_at: new Date(now - 60_000).toISOString(),
    detail: '',
  })
  const stale = (status: PlatformLoginInfo['status']): PlatformLoginInfo => ({
    status,
    checked_at: new Date(now - PLATFORM_LOGIN_STALE_MS - 60_000).toISOString(),
    detail: '',
  })

  it('treats missing or unparsable checked_at as stale', () => {
    expect(isPlatformLoginStale(undefined, now)).toBe(true)
    expect(isPlatformLoginStale({ status: 'logged_in' }, now)).toBe(true)
    expect(isPlatformLoginStale({ status: 'logged_in', checked_at: 'not-a-date' }, now)).toBe(true)
    expect(isPlatformLoginStale(fresh('logged_in'), now)).toBe(false)
    expect(isPlatformLoginStale(stale('logged_in'), now)).toBe(true)
  })

  it('shows a stale logged-out row as unknown, never as dropped', () => {
    expect(getEffectiveLoginStatus(stale('logged_out'), now)).toBe('unknown')
    expect(getEffectiveLoginStatus(stale('logged_in'), now)).toBe('unknown')
    expect(getEffectiveLoginStatus(fresh('logged_out'), now)).toBe('logged_out')
    expect(getEffectiveLoginStatus(fresh('logged_in'), now)).toBe('logged_in')
    expect(getEffectiveLoginStatus(undefined, now)).toBe('unknown')
  })

  it('shows checking only for stale or missing rows while a check is running', () => {
    expect(getEffectiveLoginStatus(stale('logged_out'), now, true)).toBe('checking')
    expect(getEffectiveLoginStatus(undefined, now, true)).toBe('checking')
    // 新鲜结论在刷新进行中也不闪回“正在确认”。
    expect(getEffectiveLoginStatus(fresh('logged_out'), now, true)).toBe('logged_out')
    expect(getEffectiveLoginStatus(fresh('logged_in'), now, true)).toBe('logged_in')
  })

  it('keeps a stale logged-in row while a task is running, but not a stale logged-out row', () => {
    // v54 图1：巡检在任务期是停的，行过期只是“没来得及重查”，不是掉线；
    // 任务本身就在用这个登录态，降级只会误报。掉线的行照样过期。
    expect(getEffectiveLoginStatus(stale('logged_in'), now, false, true)).toBe('logged_in')
    expect(getEffectiveLoginStatus(stale('logged_out'), now, false, true)).toBe('unknown')
    expect(getEffectiveLoginStatus(stale('logged_in'), now, false, false)).toBe('unknown')
    // 正在检查时，过期的已登录行仍先显示“正在确认”。
    expect(getEffectiveLoginStatus(stale('logged_in'), now, true, true)).toBe('checking')
  })
})

describe('mergePlatformLoginStates', () => {
  it('keeps the newer checked_at per platform', () => {
    const oldRow: PlatformLoginInfo = { status: 'logged_out', checked_at: '2026-11-19T08:00:00', detail: '旧' }
    const newRow: PlatformLoginInfo = { status: 'logged_in', checked_at: new Date().toISOString(), detail: '新' }
    expect(mergePlatformLoginStates({ boss: oldRow }, { boss: newRow }).boss).toBe(newRow)
    expect(mergePlatformLoginStates({ boss: newRow }, { boss: oldRow }).boss).toBe(newRow)
    expect(mergePlatformLoginStates({ boss: oldRow }, {}).boss).toBe(oldRow)
    expect(mergePlatformLoginStates({}, { boss: newRow }).boss).toBe(newRow)
    expect(mergePlatformLoginStates(null, null)).toEqual({})
  })
})

describe('evaluateLoginWatch', () => {
  const now = Date.now()
  const watch = (overrides: Partial<LoginWatch> = {}): LoginWatch => ({
    platform: 'boss',
    targetId: 't-9',
    startedAt: now - 60_000,
    until: now + 9 * 60_000,
    phase: 'waiting',
    ...overrides,
  })
  const freshLoggedIn: PlatformLoginInfo = { status: 'logged_in', checked_at: new Date(now).toISOString(), detail: '' }
  const freshUnknown: PlatformLoginInfo = { status: 'unknown', checked_at: new Date(now).toISOString(), detail: '未发现已打开的 BOSS 直聘页面' }
  const targets = [
    { targetId: 't-1', url: 'https://www.zhipin.com/' },
    { targetId: 't-9', url: 'https://www.zhipin.com/web/user/login' },
  ]

  it('stops as soon as the platform is freshly logged in', () => {
    expect(evaluateLoginWatch(watch(), now, freshLoggedIn, targets)).toBe('stop')
  })

  it('keeps waiting while the login tab is still open on the login page', () => {
    expect(evaluateLoginWatch(watch(), now, freshUnknown, targets)).toBe('waiting')
  })

  it('reports tab_gone when the opened login tab is no longer in the targets list', () => {
    expect(evaluateLoginWatch(watch(), now, freshUnknown, [{ targetId: 't-1', url: 'https://www.zhipin.com/' }])).toBe('tab_gone')
  })

  it('keeps waiting when the targets list is temporarily unavailable', () => {
    expect(evaluateLoginWatch(watch(), now, freshUnknown, null)).toBe('waiting')
    expect(evaluateLoginWatch(watch(), now, freshUnknown, undefined)).toBe('waiting')
  })

  it('expires after the watch deadline even when the login tab is still open', () => {
    expect(evaluateLoginWatch(watch(), now + 10 * 60_000, freshUnknown, targets)).toBe('expired')
  })

  it('does not stop on a stale logged-in row from a previous session', () => {
    const staleLoggedIn: PlatformLoginInfo = { status: 'logged_in', checked_at: '2026-11-19T08:00:00', detail: '' }
    expect(evaluateLoginWatch(watch(), now, staleLoggedIn, targets)).toBe('waiting')
  })

  it('findTargetById finds a tab by id and tells missing apart from unknown', () => {
    expect(findTargetById(targets, 't-9')).toEqual(targets[1])
    expect(findTargetById(targets, 't-nope')).toBeNull()
    expect(findTargetById(null, 't-9')).toBeUndefined()
  })
})
