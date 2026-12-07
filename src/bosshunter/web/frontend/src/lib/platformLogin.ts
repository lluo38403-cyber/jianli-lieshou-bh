import type { PlatformLoginInfo } from '@/hooks/useDashboard'
import { PLATFORM_IDS, type PlatformId } from '@/lib/platforms'

/**
 * 各平台登录态的前端推导：与后端 preflight.derive_platform_login_states
 * 同一份判定口径（BOSS 先看 DOM 检查结果 boss_page：ready=已登录，
 * login_required=已掉线，blocked=无法判断；DOM 没给明确结论时回落到
 * 标签页地址是否停在登录页；其余三平台看页面检测结果；浏览器没连上
 * 时无法判断，返回 null、沿用旧值——与后台巡检“连不上不写库”的口径
 * 一致）。后端改了判定口径时这里要同步改，否则卡片和“检查能不能跑”
 * 会各说各话。
 *
 * BOSS 登录页是精确判定，与采集侧 boss.py 同一正则：
 * /\/web\/user\/(?:login|\?ka=header-login)/i —— 只有登录页才算掉线，
 * 个人中心页 https://www.zhipin.com/web/user/ 是已登录，绝不能再用
 * '/user/' 宽松子串判掉线。只靠 URL 还会把“没登录也能看的岗位页”
 * 算成已登录（v66：DOM 先看顶栏登录按钮/登录墙，见 diagnostics.py
 * 的 _BOSS_PAGE_STATE_SCRIPT）。
 */
export function isBossLoginUrl(url: string): boolean {
  return /\/web\/user\/(?:login|\?ka=header-login)/i.test(url || '')
}
export function derivePlatformLoginStates(
  diagnostics: unknown,
): Partial<Record<PlatformId, PlatformLoginInfo>> | null {
  if (!diagnostics || typeof diagnostics !== 'object') return null
  const envelope = diagnostics as Record<string, unknown>
  const isRecord = (value: unknown): value is Record<string, unknown> =>
    typeof value === 'object' && value !== null
  // v37②b：/api/browser/diagnostics 返回的是信封 {ok, diagnostics: 原始
  // 诊断, ...}，原始字段（chrome / boss_tab / zhilian_page …）在
  // diagnostics 里，不在顶层。以前两处调用都直接传了整个信封，
  // result.chrome 取不到 → 恒返回 null：挂载诊断静默不更新，点“刷新”
  // 恒报“浏览器没连上”，浏览器里明明已登录也认不出来。先拆信封，
  // 再按原始诊断推导；直接传原始诊断的调用（旧单元测试）继续兼容。
  const result = isRecord(envelope.diagnostics) ? envelope.diagnostics : envelope
  if (!result.chrome) return null
  const now = new Date().toISOString()
  const tabUrl = (tab: unknown): string =>
    isRecord(tab) ? String(tab.url || '') : ''
  const pageState = (page: unknown): Record<string, unknown> =>
    isRecord(page) ? page : {}

  const states: Partial<Record<PlatformId, PlatformLoginInfo>> = {}
  const bossUrl = tabUrl(result.boss_tab).toLowerCase()
  // v66：BOSS 先看 DOM 检查结果（boss_page），明确结论才定；DOM 没给
  // 明确结论（selector_changed/检查失败/没跑）时回落到 URL 口径。
  const bossPage = pageState(result.boss_page)
  const bossPageStatus = String(bossPage.status || '')
  const bossPageMessage = String(bossPage.message || '')
  if (bossPageStatus === 'ready') {
    states.boss = { status: 'logged_in', checked_at: now, detail: bossPageMessage || '已发现 BOSS 直聘页面，未见登录页' }
  } else if (bossPageStatus === 'login_required') {
    states.boss = { status: 'logged_out', checked_at: now, detail: bossPageMessage || 'BOSS 直聘页面要求登录' }
  } else if (bossPageStatus === 'blocked') {
    states.boss = { status: 'unknown', checked_at: now, detail: bossPageMessage || 'BOSS 直聘页面受到拦截，登录态无法判断' }
  } else if (!isRecord(result.boss_tab)) {
    // v58 图1：明说这是工作浏览器——用户在日常浏览器里登着 BOSS，
    // 程序看不到（工作浏览器是专用配置目录）；以前只写“未发现已打开
    // 的页面”，用户以为程序瞎了。
    states.boss = { status: 'unknown', checked_at: now, detail: '工作浏览器里没看到已打开的 BOSS 直聘页面，日常浏览器里登着程序看不到' }
  } else if (isBossLoginUrl(bossUrl)) {
    states.boss = { status: 'logged_out', checked_at: now, detail: 'BOSS 直聘页面停在登录页' }
  } else {
    states.boss = { status: 'logged_in', checked_at: now, detail: '已发现 BOSS 直聘页面，未见登录页' }
  }
  const displayNames: Record<'zhilian' | '51job' | 'liepin', string> = {
    zhilian: '智联',
    '51job': '前程无忧',
    liepin: '猎聘',
  }
  for (const [platform, tabKey, pageKey] of [
    ['zhilian', 'zhilian_tab', 'zhilian_page'],
    ['51job', 'job51_tab', 'job51_page'],
    ['liepin', 'liepin_tab', 'liepin_page'],
  ] as const) {
    const display = displayNames[platform]
    const page = pageState(result[pageKey])
    const pageStatus = String(page.status || 'unknown')
    const message = String(page.message || '')
    if (!isRecord(result[tabKey])) {
      states[platform] = { status: 'unknown', checked_at: now, detail: `工作浏览器里没看到已打开的${display}页面，日常浏览器里登着程序看不到` }
    } else if (pageStatus === 'ready') {
      states[platform] = { status: 'logged_in', checked_at: now, detail: message || `已发现${display}搜索页，未发现登录墙` }
    } else if (pageStatus === 'login_required') {
      states[platform] = { status: 'logged_out', checked_at: now, detail: message || `${display}页面要求登录` }
    } else {
      states[platform] = { status: 'unknown', checked_at: now, detail: message || `${display}页面状态无法判断` }
    }
  }
  return states
}

/** 后台巡检每 4 分钟写一次登录态；超过 10 分钟没更新的行视为过期——
 * 很可能是上次启动留下的旧值（登录态表重启后仍在库里），不再当成
 * 事实展示，先显示“还没查过/正在确认”，等一次新鲜检查再定。 */
export const PLATFORM_LOGIN_STALE_MS = 10 * 60 * 1000

export function isPlatformLoginStale(
  info: PlatformLoginInfo | undefined | null,
  nowMs = Date.now(),
): boolean {
  if (!info?.checked_at) return true
  const checkedMs = Date.parse(info.checked_at)
  if (Number.isNaN(checkedMs)) return true
  return nowMs - checkedMs > PLATFORM_LOGIN_STALE_MS
}

export type EffectiveLoginStatus = 'logged_in' | 'logged_out' | 'unknown' | 'checking'

/** 卡片上实际展示的状态：没查完（checking）时只遮住过期/没查过的行，
 * 新鲜的结论不动，避免刷新时已确认的徽标来回闪；过期行不论原来是
 * 已登录还是已掉线，一律先按“不知道”处理。
 * v54 图1：任务进行中不把已登录的行降成“不知道”——巡检在任务期是
 * 停的，行过期只是“没来得及重查”，不是掉线；任务本身就在用这个
 * 登录态，降级只会误报。掉线的行照样过期（任务也可能正因为掉线
 * 才卡住，不能替它遮过去）。 */
export function getEffectiveLoginStatus(
  info: PlatformLoginInfo | undefined | null,
  nowMs = Date.now(),
  checking = false,
  taskActive = false,
): EffectiveLoginStatus {
  const stale = !info || isPlatformLoginStale(info, nowMs)
  if (checking && stale) return 'checking'
  if (stale) {
    if (taskActive && info?.status === 'logged_in') return 'logged_in'
    return 'unknown'
  }
  if (info.status === 'logged_in' || info.status === 'logged_out') return info.status
  return 'unknown'
}

/** 合并两份登录态：每平台取 checked_at 更新的那份。
 * 手动刷新/挂载诊断刚算出的新值，在后台巡检把同样结果写库之前，
 * 不能被 5 秒一轮的 workbench 轮询用旧库值盖回去。 */
export function mergePlatformLoginStates(
  fromWorkbench: Partial<Record<string, PlatformLoginInfo>> | null | undefined,
  fromCheck: Partial<Record<string, PlatformLoginInfo>> | null | undefined,
): Partial<Record<string, PlatformLoginInfo>> {
  const merged: Partial<Record<string, PlatformLoginInfo>> = {}
  for (const platform of PLATFORM_IDS) {
    const a = fromWorkbench?.[platform]
    const b = fromCheck?.[platform]
    if (!a) {
      if (b) merged[platform] = b
      continue
    }
    if (!b) {
      merged[platform] = a
      continue
    }
    const aMs = a.checked_at ? Date.parse(a.checked_at) : NaN
    const bMs = b.checked_at ? Date.parse(b.checked_at) : NaN
    merged[platform] = (Number.isNaN(bMs) ? -1 : bMs) >= (Number.isNaN(aMs) ? -1 : aMs) ? b : a
  }
  return merged
}

/** 登录守望（v55 图1）：点了“去登录”之后自动复查的状态。
 * waiting = 还在等用户在浏览器里登录；tab_gone = 打开的登录页已
 * 不在工作浏览器里（关掉了、或落在了别的浏览器）；expired = 等满
 * 上限还没登上。终态的两态要一直显示到用户下次点登录/登上，
 * 不能像以前那样 90 秒一到就悄悄停下——扫码登录很容易超过 90 秒，
 * 停下后卡片就永远停在“还没查过”。 */
export type LoginWatchPhase = 'waiting' | 'tab_gone' | 'expired'

export interface LoginWatch {
  platform: PlatformId
  /** 打开的登录页标签页 id（后端复核过的那个）；没有时只按平台状态守。 */
  targetId: string | null
  startedAt: number
  until: number
  phase: LoginWatchPhase
}

/** 守望上限 10 分钟：扫码登录（尤其单手操作）很容易超过以前的 90 秒。 */
export const LOGIN_WATCH_MS = 10 * 60 * 1000

/** 在诊断的 targets 列表里按 id 找标签页；列表拿不到时返回 undefined（不知道）。 */
export function findTargetById(targets: unknown, targetId: string): Record<string, unknown> | null | undefined {
  if (!Array.isArray(targets)) return undefined
  for (const target of targets) {
    if (typeof target === 'object' && target !== null && String((target as Record<string, unknown>).targetId || '') === targetId) {
      return target as Record<string, unknown>
    }
  }
  return null
}

export type LoginWatchStep = 'stop' | 'waiting' | 'tab_gone' | 'expired'

/** 守望每轮的纯判定（无定时器、无请求，可单测）：
 * - 平台已是新鲜的已登录 → stop；
 * - 过了 until 还没登上 → expired；
 * - 诊断拿到了 targets 列表、打开的登录页 id 不在里面 → tab_gone；
 * - 其余（列表暂时拿不到、页还在）→ waiting。 */
export function evaluateLoginWatch(
  watch: LoginWatch,
  nowMs: number,
  loginInfo: PlatformLoginInfo | undefined | null,
  targets: unknown,
): LoginWatchStep {
  if (loginInfo?.status === 'logged_in' && !isPlatformLoginStale(loginInfo, nowMs)) return 'stop'
  if (nowMs > watch.until) return 'expired'
  if (watch.targetId) {
    const found = findTargetById(targets, watch.targetId)
    if (found === null) return 'tab_gone'
  }
  return 'waiting'
}
