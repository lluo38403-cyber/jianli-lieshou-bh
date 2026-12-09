import { useCallback, useState, useEffect, useRef } from 'react'
import { fetchWithRetry, isAbortError, isServiceNotReadyError, readJsonWithTimeout } from '@/lib/api'
import { derivePlatformLoginStates, evaluateLoginWatch, LOGIN_WATCH_MS, mergePlatformLoginStates, type LoginWatch } from '@/lib/platformLogin'
import type { PlatformId } from '@/lib/platforms'

interface FunnelData {
  [key: string]: number
}

interface ActivityData {
  day: string
  action: string
  cnt: number
}

interface Job {
  employment_type?: string
  employment_review?: string
  id: string
  source_platform?: 'boss' | 'zhilian' | string
  source_job_id?: string | null
  source_keyword?: string | null
  source_city_code?: string | null
  title: string
  company: string
  salary: string
  city: string
  experience: string
  education?: string
  recruitment_type?: 'campus' | 'experienced' | 'unknown' | string
  jd: string
  score: number
  score_reason: string
  greeting: string
  /** 当前生效文案（v38）：后端按开关+固定文案实时算好，展示与发送共用同一份判定。 */
  effective_greeting?: string
  greeting_original?: string | null
  greeting_optimized?: string | null
  greeting_style_issues?: string[]
  greeting_selection?: 'legacy' | 'generated' | 'pending' | 'auto_optimized' | 'original' | 'optimized' | 'edited' | string
  greeting_activity?: 'generating' | 'sending' | 'editing' | null
  greeting_reviewed_at?: string | null
  /** v62：招呼语文案的来源（ai | fixed | fixed_fallback | no_resume），
   * 后端写库；列表据此打 AI/固定/回落标记。 */
  greeting_source?: 'ai' | 'fixed' | 'fixed_fallback' | 'no_resume' | string | null
  /** v62：真实投出时间（后端 jobs.sent_at）；投递跟进页的时间筛按它算。 */
  sent_at?: string | null
  status: string
  hr_name: string
  hr_title: string
  hr_active: string
  company_size: string
  company_industry: string
  url: string
  created_at: string
  updated_at?: string
  /** 最近一次动态（投递/回复/跟进）的时间，后端从 history 里算；没有就退回 updated_at。 */
  last_activity_at?: string | null
  deleted_at?: string | null
  deleted_reason?: string | null
  resume_path?: string
  last_error?: string
  outsourcing_level?: 'clean' | 'suspected' | 'confirmed'
  outsourcing_confirmed?: boolean
  outsourcing_matches?: string[] | null
  outsourcing_updated_at?: string | null
}

interface TopCompany {
  company: string
  avg_score: number
  job_count: number
}

/** 打分进行中正在打的岗位：index 是提交顺序（第 X/N 份中的 X）。 */
export interface ScoringCurrentJob {
  index: number
  company: string
  title: string
  attempt?: number | null
  max_attempts?: number | null
  note?: string
}

export interface WorkbenchTask {
  id: string
  mode: 'full' | 'collect' | 'score' | 'rescore' | 'greet' | 'monitor' | 'deliver'
  label: string
  status: string
  logs: string[]
  error?: string
  created_at?: string
  updated_at?: string
  deadline_at?: string
  stop_reason?: string
  stop_requested: boolean
  /** v59 图2/图3：继续接口带回的设置比对结果（见 resumeTask）。 */
  settings_changed?: boolean
  settings_applied?: boolean
  requires_restart?: boolean
  changed_fields?: string[]
  metrics?: Record<string, number | string>
  progress?: CollectionProgress & { conflict_ids?: string[]; scoring_current?: ScoringCurrentJob[] }
}

export interface CollectionPlatformProgress {
  error_records?: { kind: 'parse' | 'save'; reason: string; title: string; company: string; city?: string; keyword?: string; page?: number }[]
  filter_records?: { title: string; company: string; source_job_id: string; reason: string }[]
  status: string
  new: number
  target: number | null
  percent?: number | null
  seen?: number
  duplicate?: number
  filtered?: number
  parse_failed?: number
  save_failed?: number
  keyword?: string
  city?: string
  page?: number
  max_pages?: number
  phase?: string
  reason_code?: string
  message?: string
  city_results?: Record<string, { status: string; new_total: number; reason_code?: string }>
}

export interface CollectionProgress {
  /** v54 图8：当前阶段——主进度条按它切换（找岗位/打分/投递/等回复）。 */
  phase?: 'collecting' | 'scoring' | 'delivering' | 'monitoring'
  /** v54 图8：投递实时进度（每投完一个岗位更新一次）。 */
  deliver?: { sent?: number; failed?: number; total?: number }
  /** v54 图10：当前等待的倒计时（风控等待/岗位间随机等待/安全冷却）。
   * 后端等完/跳过/停止时清掉，前端就不再画倒计时。 */
  wait?: { kind: string; label?: string; ends_at: number; total_seconds: number }
  session_id?: string
  session?: { id?: string; phase: string; round: number; deadline_at: string; next_wake_at?: string | null; reason_code?: string; manual_pending_reason?: string; new?: number }
  run_id?: string
  outcome?: string
  current_platform?: string
  platform_index?: number
  platform_total?: number
  platforms?: Record<string, CollectionPlatformProgress>
  collected_job_ids?: string[]
}

export interface VerificationHold {
  id: number
  platform: string
  url: string
  evidence: string
  created_at: string
}

/** 最近走过投递流程的岗位（GET /api/workbench 的 delivery_jobs 字段）。
 * 状态仍以 jobs.status 为准；step_* 是最近一次投递动作（确认 / 投出 /
 * 手动标记已投 / 失败），只用来补“走到哪一步、什么时候”，不另起状态。 */
export interface DeliveryJob {
  id: string
  company: string
  title: string
  source_platform?: 'boss' | 'zhilian' | '51job' | 'liepin' | string
  status: string
  last_error?: string | null
  last_error_code?: string | null
  updated_at?: string
  url?: string
  step_action?: 'approved' | 'sent' | 'manual_sent' | 'error' | string | null
  step_detail?: string | null
  step_created_at?: string | null
}

export interface VerificationState {
  open_hold: VerificationHold | null
  suspended_platforms: string[]
}

export interface PlatformLoginInfo {
  status: 'logged_in' | 'logged_out' | 'unknown'
  checked_at?: string | null
  detail?: string | null
}

export interface LastPreflight {
  checks: Array<{
    id: string
    title: string
    status: 'pass' | 'warning' | 'error'
    message: string
    detail: string
    action?: 'config' | 'browser' | ''
  }>
  ran_at?: string | null
}

interface WorkbenchData {
  funnel: FunnelData
  funnel_today: FunnelData
  pending_confirmation: Job[]
  pending_greetings: Job[]
  send_errors: Job[]
  needs_resume: Job[]
  send_quota: {
    daily_limit: number
    sent: number
    remaining: number
    exhausted: boolean
    per_platform?: Record<string, { limit: number; sent: number; remaining: number }>
    suspended_platforms?: string[]
  }
  open_hold?: VerificationHold | null
  task: WorkbenchTask | null
  last_task: WorkbenchTask | null
  /** 后端 GET /api/workbench 新增：最近的任务快照（新的在前），投递跟进页的任务列表读它。 */
  tasks?: WorkbenchTask[]
  /** 后端 GET /api/workbench 新增：最近走过投递流程的岗位 + 最近一次投递动作。 */
  delivery_jobs?: DeliveryJob[]
  /** 后端 GET /api/workbench 新增：四平台登录状态（后端未提供时为空）。 */
  platform_login?: Partial<Record<string, PlatformLoginInfo>> | null
  /** 后端 GET /api/workbench 新增：最近一次 preflight 结果（后端未提供时为空）。 */
  last_preflight?: LastPreflight | null
  /** v68：工作浏览器当前模式（silent=后台静默无窗口，visible=可见窗口），后端未提供时为空。 */
  browser_mode?: string | null
}

interface HistoryDetailPayload {
  schema: string
  hr_question?: string
  ai_reply?: string
  pending_hr_question?: string
  pending_history_id?: number
  manual_reply?: string
  system_reason?: string
  conversation_tail?: Array<{
    sender: string
    text: string
    time?: string
    kind?: string
  }>
}

interface HistoryItem {
  id: number
  job_id: string
  action: string
  detail: string
  detail_payload?: HistoryDetailPayload
  created_at: string
  company: string
  title: string
  url?: string
  source_platform?: string
  resume_path?: string
  resolved?: boolean
}

const emptyWorkbench: WorkbenchData = {
  funnel: {},
  funnel_today: {},
  pending_confirmation: [],
  pending_greetings: [],
  send_errors: [],
  needs_resume: [],
  send_quota: { daily_limit: 30, sent: 0, remaining: 30, exhausted: false },
  open_hold: null,
  task: null,
  last_task: null,
  tasks: [],
  delivery_jobs: [],
}

/** v60：三页（首页 / 找工作 / 投递跟进）各建一个 useDashboard 实例、
 * 各自轮询，同一时刻看到的快照天然差 0–5 秒。改成模块级共享：
 * 1.5 秒内的快照直接复用，在途的请求只发一次——三页读到的是同一份
 * 数据、同一个时刻。共享请求不挂任何实例的 AbortController，实例
 * 卸载只影响自己是否采用结果，不会掐断别的实例在等的那次请求。 */
let sharedWorkbench: { data: WorkbenchData; at: number } | null = null
let sharedWorkbenchInflight: Promise<WorkbenchData> | null = null

async function fetchSharedWorkbench(onRetry: () => void, force = false): Promise<WorkbenchData> {
  const now = Date.now()
  // force（手动刷新、改动后的刷新）跳过 1.5 秒复用、必定重新拉；但在途
  // 的请求仍只发一次——正在飞的那次本来就是新鲜的，没必要再发一遍。
  if (!force && sharedWorkbench && now - sharedWorkbench.at < 1500) return sharedWorkbench.data
  if (!sharedWorkbenchInflight) {
    const controller = new AbortController()
    const timeout = window.setTimeout(() => controller.abort(), 15000)
    const pending = (async () => {
      try {
        const res = await fetchWithRetry('/api/workbench', { cache: 'no-store' as const }, { signal: controller.signal, timeoutMs: 8000, retries: 3, onRetry })
        if (!res.ok) {
          if (res.status >= 500) throw new Error('SERVICE_NOT_READY')
          throw new Error('没读到数据')
        }
        const data = (await readJsonWithTimeout(res)) as WorkbenchData
        sharedWorkbench = { data, at: Date.now() }
        return data
      } finally {
        window.clearTimeout(timeout)
      }
    })()
    sharedWorkbenchInflight = pending.finally(() => {
      sharedWorkbenchInflight = null
    })
  }
  return sharedWorkbenchInflight
}

/** 仅供测试：清掉模块级共享快照（vitest 同文件内各用例共用模块实例，
 * 不清会在用例之间漏进上一个用例的快照）。生产代码不要调。 */
export function __resetSharedWorkbenchForTests(): void {
  sharedWorkbench = null
  sharedWorkbenchInflight = null
}

/** v60：启动/停下/暂停/继续后的乐观更新，以前只写 task 和 last_task，
 * tasks[] 要等下一轮 poll 才变——启动瞬间首页已切新任务，跟进页列表
 * 还拿着旧 tasks[]，三页必然不一致。同步改写 tasks[] 里同 id 的条目
 *（新任务则插到最前面），下一轮 poll 再用实测值覆盖。 */
function upsertTaskSnapshot(tasks: WorkbenchTask[] | undefined, task: WorkbenchTask): WorkbenchTask[] {
  const list = tasks ?? []
  const index = list.findIndex(item => item.id === task.id)
  if (index >= 0) {
    const next = list.slice()
    next[index] = task
    return next
  }
  return [task, ...list]
}

type DashboardDataScope = 'workbench' | 'jobs' | 'monitor' | 'all'

export function useDashboard(scope: DashboardDataScope = 'all') {
  const [workbench, setWorkbench] = useState<WorkbenchData>(emptyWorkbench)
  const [history, setHistory] = useState<HistoryItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  /** 本地服务没起来、正在等它：首次打开时骨架屏没有文字，用这条状态
   * 告诉页面“正在等本地服务启动”，而不是一直干等或卡死在报错上。 */
  const [waitingForService, setWaitingForService] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [lastRefreshedAt, setLastRefreshedAt] = useState<Date | null>(null)
  const refreshingRef = useRef<AbortController | null>(null)
  /** v60：见 fetchAll——轮询 tick 在请求在飞时不再丢弃，而是记一笔，等本轮回来后马上补一轮。
   * null=没记，false=记了一轮普通 tick，true=记了一轮强制刷新（手动/改动后），补的那轮跟着强制。 */
  const pendingRefreshRef = useRef<boolean | null>(null)
  /** 手动刷登录态（只刷这一格，不走整页 refresh）：正在跑的请求、以及
   * 最近一次刷出的新值——轮询回来的旧库值不能把它盖回去，要等巡检
   * 把同样结果写库（checked_at 更新）后才由库值接管。 */
  const [platformLoginRefreshing, setPlatformLoginRefreshing] = useState(false)
  const [platformLoginRefreshedAt, setPlatformLoginRefreshedAt] = useState<Date | null>(null)
  const [platformLoginRefreshError, setPlatformLoginRefreshError] = useState('')
  const loginRefreshRef = useRef<AbortController | null>(null)
  const platformLoginOverrideRef = useRef<Partial<Record<string, PlatformLoginInfo>> | null>(null)
  /** 登录守望（v55 图1）：点了任意一个“去登录”之后自动复查的状态。
   * 以前只在状态卡片里、只守 90 秒，引导区那个按钮点了等于没守；
   * 现在放到 hook 里共享，两个按钮都走它，上限 10 分钟。 */
  const [loginWatch, setLoginWatch] = useState<LoginWatch | null>(null)
  const refreshPlatformLoginRef = useRef<(() => Promise<unknown>) | null>(null)
  /** 切回面板时正在守登录用的：读最新的守望（不进 effect 依赖，避免
   * 每轮 workbench 轮询都把 5 秒定时器拆了重建）。 */
  const loginWatchRef = useRef<LoginWatch | null>(null)
  loginWatchRef.current = loginWatch
  /** 切回面板补查登录态的节流：10 秒内只补一次，频繁切回来不刷屏。 */
  const lastWatchRefreshRef = useRef(0)
  const greetingRevisionRef = useRef(0)
  const firstLoadRef = useRef(true)
  /** 最近一次“没连上”报错是几点置上的（v36）：只有比它更新的检测
   * 才有资格清掉它——旧库行、旧的手动刷新结果都不算。 */
  const loginRefreshErrorAtRef = useRef<number | null>(null)

  /** 新鲜检测到了，清掉“没连上”的旧错误（v36）。以前错误一旦置上就
   * 再也不清：之后检测成功、卡片变绿了，红字还留在上面，互相打架。
   * 只有比报错更新的检测才清；浏览器没连上时推导不出东西（states
   * 为 null 或全是旧时间戳），旧值不动、错误也不动。 */
  const clearLoginRefreshErrorOnFreshStates = useCallback((states: Partial<Record<string, PlatformLoginInfo>> | null | undefined) => {
    const errorAt = loginRefreshErrorAtRef.current
    if (errorAt === null || !states) return
    const hasNewer = Object.values(states).some(info => {
      if (!info?.checked_at) return false
      const checkedMs = Date.parse(info.checked_at)
      // >= 而不是 >：失败和紧接着的成功可能落在同一毫秒，那次检测
      // 仍然是失败之后新跑出来的，不是旧库行。
      return !Number.isNaN(checkedMs) && checkedMs >= errorAt
    })
    if (hasNewer) {
      loginRefreshErrorAtRef.current = null
      setPlatformLoginRefreshError('')
    }
  }, [])

  /** 还在重试等本地服务：首次打开就把骨架屏撤掉，换成等服务的提示，
   * 页面其余部分照常渲染，服务起来数据一到就自动补上。 */
  const markWaiting = useCallback(() => {
    setWaitingForService(true)
    if (firstLoadRef.current) {
      setLoading(false)
      setError('正在等本地服务启动，好了会自动刷新……')
    }
  }, [])

  const updateGreetingJob = useCallback((updated: Job) => {
    greetingRevisionRef.current += 1
    setWorkbench(previous => ({
      ...previous,
      pending_confirmation: previous.pending_confirmation.map(job => job.id === updated.id ? updated : job),
      pending_greetings: previous.pending_greetings.map(job => job.id === updated.id ? updated : job),
      send_errors: previous.send_errors.map(job => job.id === updated.id ? updated : job),
    }))
  }, [])

  /** force=true：手动刷新（“刷新一下”按钮、确认投递后）或改动后的刷新
   * （启动/停下/暂停/继续/改状态后）——跳过共享快照的 1.5 秒复用，必定
   * 重新拉；轮询 tick（force=false）才复用快照、三页读同一份数据。 */
  const fetchAll = useCallback(async (force = false) => {
    // v60：上一轮请求还在飞时，本轮 tick 不再直接丢弃（以前启动任务
    // 后的那次刷新经常这样被静默丢掉，三页要等下一轮 poll 才一致），
    // 而是记一笔、等本轮回来后马上补一轮（见 finally）。强制刷新也
    // 记下来，补的那轮跟着强制——不然补的那轮会拿刚飞完那次的旧快照。
    if (refreshingRef.current) {
      pendingRefreshRef.current = pendingRefreshRef.current === true || force
      return
    }
    const controller = new AbortController()
    refreshingRef.current = controller
    const timeout = window.setTimeout(() => controller.abort(), 15000)
    const greetingRevision = greetingRevisionRef.current
    setRefreshing(true)
    try {
      // 投递跟进页也要看任务和投递结果，所以 monitor 也读 workbench；
      // 轮询间隔仍是 monitor 的 2 秒（下面 pollIntervalMs 不变）。
      const needsWorkbench = scope === 'all' || scope === 'workbench' || scope === 'monitor'
      const needsHistory = scope === 'all' || scope === 'monitor'
      // 读请求走统一重试：本地服务没起来（联不上/5xx）时指数退避再试，
      // 每次尝试单独 8 秒超时；整个 fetchAll 仍有 15 秒的外层上限兜底。
      const retryOptions = { signal: controller.signal, timeoutMs: 8000, retries: 3, onRetry: markWaiting }
      // v60：workbench 走模块级共享快照（fetchSharedWorkbench）——
      // 首页 / 找工作 / 投递跟进三个实例读到的是同一份数据、同一个时刻。
      // history 仍是各实例自己拉（scope 不同，参数不同）。
      const [workbenchData, historyRes] = await Promise.all([
        needsWorkbench ? fetchSharedWorkbench(markWaiting, force) : Promise.resolve(undefined),
        needsHistory ? fetchWithRetry('/api/history?limit=50&include_unresolved=1&include_monitor_conversations=1', { cache: 'no-store' as const }, retryOptions) : Promise.resolve(null),
      ])
      if (historyRes && !historyRes.ok) {
        // 5xx 是本地服务那边的问题（重试已耗尽），按没起来处理；
        // 4xx 是业务错误，不当成服务没起来。
        if (historyRes.status >= 500) throw new Error('SERVICE_NOT_READY')
        throw new Error('没读到数据')
      }
      const historyData = historyRes ? await readJsonWithTimeout(historyRes) : undefined

      if (controller.signal.aborted || refreshingRef.current !== controller) return

      // An older poll must not replace the greeting returned by a successful save.
      if (workbenchData !== undefined && greetingRevision === greetingRevisionRef.current) {
        const incoming = workbenchData as WorkbenchData
        // 登录态那一格单独按 checked_at 取新：刚手动刷出 / 挂载诊断算出
        // 的新值，在巡检写库之前不被轮询的旧库值盖回去。
        const platformLogin = platformLoginOverrideRef.current
          ? mergePlatformLoginStates(incoming.platform_login, platformLoginOverrideRef.current)
          : incoming.platform_login
        // v36：巡检/预检写库的新检测经轮询回来时，比报错更新的同样清掉旧错误。
        clearLoginRefreshErrorOnFreshStates(incoming.platform_login)
        setWorkbench({ ...incoming, platform_login: platformLogin })
      }
      if (historyData !== undefined) setHistory(historyData)
      setLastRefreshedAt(new Date())
      setWaitingForService(false)
      setError('')
    } catch (err) {
      if (refreshingRef.current !== controller) return
      console.error('Failed to fetch dashboard data:', err)
      // 重试耗尽后才定稿报错：服务没起来就继续等（5 秒一轮还会再试），
      // 只是文案上不再说“自动再试”，改成手动也能刷。
      const notReady = err instanceof Error && (err.message === 'SERVICE_NOT_READY' || isServiceNotReadyError(err))
      setWaitingForService(notReady)
      setError(
        controller.signal.aborted
          ? '刷新超时了，会自动再试。'
          : notReady
            ? '本地服务还没起来，正在等它启动，好了会自动刷新，点“刷新一下”也能马上再试。'
            : '数据没读出来，会自动再试。',
      )
    } finally {
      window.clearTimeout(timeout)
      if (refreshingRef.current === controller) {
        refreshingRef.current = null
        setRefreshing(false)
        setLoading(false)
        firstLoadRef.current = false
        // v60：fetchAll 开头记下的那笔刷新，在这里补上（只补一轮；
        // 补的那轮里又有 tick 到来时再记一笔，不会无限循环）。
        if (pendingRefreshRef.current !== null) {
          const forceNext = pendingRefreshRef.current
          pendingRefreshRef.current = null
          void fetchAll(forceNext)
        }
      }
    }
  }, [scope, markWaiting, clearLoginRefreshErrorOnFreshStates])

  /** 把一次新鲜诊断算出的登录态写进 workbench（只动 platform_login
   * 这一格），并记住它，供上面轮询合并时按 checked_at 取新。 */
  const applyPlatformLoginStates = useCallback((states: Partial<Record<string, PlatformLoginInfo>> | null) => {
    if (!states) return
    clearLoginRefreshErrorOnFreshStates(states)
    platformLoginOverrideRef.current = mergePlatformLoginStates(platformLoginOverrideRef.current, states)
    setWorkbench(previous => ({
      ...previous,
      platform_login: mergePlatformLoginStates(previous.platform_login, states),
    }))
  }, [clearLoginRefreshErrorOnFreshStates])

  /** 只刷新各平台登录状态：调现成的 POST /api/browser/diagnostics
   * （只做检测，不拉起浏览器、不跑任务、不碰预检），按后端的同一份
   * 口径在前端推导四平台状态，只更新 platform_login。
   * 注意：这个端点本身不写库——写库是预检接口和后台巡检的事；这里
   * 刷出的新值先存在前端，巡检（4 分钟一轮）会把同样结果写库，之
   * 前轮询按 checked_at 取新，不会盖回旧值。返回诊断原样（供首页
   * 同步浏览器诊断面板），请求失败返回 null；浏览器没连上时返回
   * 诊断原样但不更新登录态（沿用旧值，不把“连不上”误标成掉线）。 */
  const refreshPlatformLogin = useCallback(async (): Promise<unknown> => {
    if (loginRefreshRef.current) return null
    const controller = new AbortController()
    loginRefreshRef.current = controller
    // v58 图2：后端诊断并行化后单轮最坏约 8 秒，20 秒兜底够用了；
    // 以前 15 秒，后端没连上时内部还要重跑一轮、两轮约 16 秒，
    // 每次都掐断报“刷新超时”，登录态永远刷不出来。
    const timer = window.setTimeout(() => controller.abort(), 20000)
    setPlatformLoginRefreshing(true)
    setPlatformLoginRefreshError('')
    loginRefreshErrorAtRef.current = null
    try {
      const res = await fetch('/api/browser/diagnostics', {
        method: 'POST',
        cache: 'no-store' as const,
        signal: controller.signal,
      })
      if (!res.ok) throw new Error(`HTTP_${res.status}`)
      const data: unknown = await res.json().catch(() => null)
      if (controller.signal.aborted) return null
      const states = derivePlatformLoginStates(data)
      if (!states) {
        setPlatformLoginRefreshError('浏览器没连上，登录态查不出来。先点任意一个平台的“去登录”，再点刷新试试。')
        loginRefreshErrorAtRef.current = Date.now()
        return data
      }
      applyPlatformLoginStates(states)
      setPlatformLoginRefreshedAt(new Date())
      return data
    } catch (err) {
      if (controller.signal.aborted) {
        setPlatformLoginRefreshError('刷新超时了，稍后再点刷新试试。')
      } else {
        console.error('Failed to refresh platform login states:', err)
        setPlatformLoginRefreshError('没刷出来，稍后再点刷新试试。')
      }
      loginRefreshErrorAtRef.current = Date.now()
      return null
    } finally {
      window.clearTimeout(timer)
      if (loginRefreshRef.current === controller) {
        loginRefreshRef.current = null
        setPlatformLoginRefreshing(false)
      }
    }
  }, [applyPlatformLoginStates])

  /** 点了“去登录”且后端复核到标签页后启动守望：10 分钟内每 6 秒
   * 再查一次，直到该平台显示已登录。targetId 是后端复核过的那个
   * 标签页——复查时拿它在诊断的 targets 里对一下，页不在了就明说
   * “登录页不在工作浏览器里”，而不是悄悄停下。 */
  const startLoginWatch = useCallback((platform: PlatformId, targetId?: string | null) => {
    setLoginWatch({
      platform,
      targetId: targetId ?? null,
      startedAt: Date.now(),
      until: Date.now() + LOGIN_WATCH_MS,
      phase: 'waiting',
    })
  }, [])

  // 守望轮询：refreshPlatformLogin 放在 ref 里，父级每次渲染传的新
  // 箭头函数不会让定时器每轮都被重置、永远等不到 6 秒（v54 同款坑）。
  refreshPlatformLoginRef.current = refreshPlatformLogin
  // 守望的同步判定：workbench 登录态一变就看一眼，登上立刻停、过期
  // 立刻标 expired。这个 effect 只做判定、不建定时器。
  useEffect(() => {
    if (!loginWatch) return
    const info = workbench.platform_login?.[loginWatch.platform]
    const step = evaluateLoginWatch(loginWatch, Date.now(), info, null)
    if (step === 'stop') {
      setLoginWatch(null)
    } else if (step === 'expired') {
      // 已是 expired 就返回同一个对象：每次都造新对象会让本 effect
      // （依赖 loginWatch 本身）无限重跑、面板卡死——v66 测试实测抓到。
      setLoginWatch(previous => (previous && previous.phase !== 'expired' ? { ...previous, phase: 'expired' } : previous))
    }
  }, [loginWatch, workbench.platform_login])

  // 守望的 6 秒轮询（v66）：定时器只认守望本身（平台/截止时间/标签页
  // id/阶段，都是稳定值），绝不依赖 workbench——以前依赖
  // workbench.platform_login，5 秒一轮的 workbench 轮询每次都把定时器
  // 拆了重建，6 秒永远等不到，守望名义上在跑、实际一次都没查过，首登
  // 后登好了还显示掉线就是这么来的。每轮用刚刷回来的诊断直接推导，
  // 不读闭包里的旧 workbench——旧值会把“已登上”算成“还在等”。
  const loginWatchKey = loginWatch
    ? `${loginWatch.platform}:${loginWatch.until}:${loginWatch.targetId ?? ''}:${loginWatch.phase}`
    : null
  useEffect(() => {
    if (!loginWatch || loginWatch.phase !== 'waiting') return
    const timer = window.setInterval(() => {
      void (async () => {
        if (Date.now() > loginWatch.until) {
          // 已是 expired 就返回同一个对象（见同步判定那路的注释）。
          setLoginWatch(previous => (previous && previous.phase !== 'expired' ? { ...previous, phase: 'expired' } : previous))
          return
        }
        const data = await refreshPlatformLoginRef.current?.()
        const diagnostics = (data as { diagnostics?: { targets?: unknown } } | null)?.diagnostics
        const freshStates = derivePlatformLoginStates(data)
        const current = freshStates?.[loginWatch.platform]
        const next = evaluateLoginWatch(loginWatch, Date.now(), current, diagnostics?.targets)
        if (next === 'stop') {
          setLoginWatch(null)
        } else if (next === 'tab_gone') {
          // 同上：已是该阶段就返回同一个对象，不造新对象重跑 effect。
          setLoginWatch(previous => (previous && previous.phase !== 'tab_gone' ? { ...previous, phase: 'tab_gone' } : previous))
        } else if (next === 'expired') {
          setLoginWatch(previous => (previous && previous.phase !== 'expired' ? { ...previous, phase: 'expired' } : previous))
        }
      })()
    }, 6000)
    return () => window.clearInterval(timer)
    // 故意只依赖守望本身的稳定键：workbench 每 5 秒变一次，挂进来就
    // 回到 v66 之前“定时器永远等不到 6 秒”的老坑。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loginWatchKey])

  const updateJobStatus = useCallback(async (jobId: string, status: string) => {
    const res = await fetch('/api/jobs/status', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ job_ids: [jobId], status }),
    })
    if (!res.ok) {
      const data = await res.json().catch(() => ({}))
      throw new Error(data.error || '状态没改成')
    }
    await fetchAll(true)
  }, [fetchAll])

  const startTask = async (mode: 'full' | 'collect' | 'score' | 'rescore' | 'greet' | 'monitor' | 'deliver', options?: Record<string, unknown>) => {
    // v36：以前是裸 fetch，没有任何超时——启动接口一旦卡住（比如别的
    // 请求正占着任务锁做浏览器操作），点“重新采集”就永远转圈。现在
    // 单次 30 秒超时（接口本身是立即返回、任务在后台线程跑，30 秒绰绰有余），
    // 超时抛可读错误，弹窗恢复可点并显示原因。
    let res: Response
    try {
      res = await fetchWithRetry('/api/workbench/task', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode, ...(options ? { options } : {}) }),
      }, { timeoutMs: 30_000, retries: 0 })
    } catch (err) {
      if (isAbortError(err)) throw new Error('启动任务超时了，稍后再点一次。')
      throw err
    }
    if (!res.ok) {
      const data = await readJsonWithTimeout(res).catch(() => ({})) as { error?: string; messages?: unknown }
      const details = Array.isArray(data.messages) ? (data.messages as unknown[]).map(String).filter(Boolean).join('；') : ''
      throw new Error([data.error || '没启动', details].filter(Boolean).join('：'))
    }
    const task = await readJsonWithTimeout(res) as WorkbenchTask
    setWorkbench(prev => ({ ...prev, task, last_task: task, tasks: upsertTaskSnapshot(prev.tasks, task) }))
    void fetchAll(true)
    return task
  }

  const stopTask = async (taskId: string) => {
    const res = await fetch(`/api/workbench/task/${taskId}/stop`, { method: 'POST' })
    if (!res.ok) {
      const data = await res.json().catch(() => ({}))
      throw new Error(data.error || '没停下来')
    }
    const task = await res.json() as WorkbenchTask
    setWorkbench(prev => ({ ...prev, task, last_task: task, tasks: upsertTaskSnapshot(prev.tasks, task) }))
    void fetchAll(true)
    return task
  }

  const pauseTask = async (taskId: string) => {
    const res = await fetch(`/api/workbench/task/${taskId}/pause`, { method: 'POST' })
    if (!res.ok) {
      const data = await res.json().catch(() => ({}))
      throw new Error(data.error || '没暂停')
    }
    const task = await res.json() as WorkbenchTask
    setWorkbench(prev => ({ ...prev, task, last_task: task, tasks: upsertTaskSnapshot(prev.tasks, task) }))
    void fetchAll(true)
    return task
  }

  const resumeTask = async (taskId: string, opts?: { force?: boolean }) => {
    const res = await fetch(`/api/workbench/task/${taskId}/resume`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ force: opts?.force ?? false }),
    })
    if (!res.ok) {
      const data = await res.json().catch(() => ({}))
      throw new Error(data.error || '没继续')
    }
    const task = await res.json() as WorkbenchTask
    setWorkbench(prev => ({ ...prev, task, last_task: task, tasks: upsertTaskSnapshot(prev.tasks, task) }))
    void fetchAll(true)
    return task
  }

  const resolveVerification = useCallback(async (holdId: number) => {
    const res = await fetch(`/api/delivery/verification/${holdId}/resolve`, { method: 'POST' })
    if (!res.ok) {
      const data = await res.json().catch(() => ({}))
      throw new Error(data.error || '没能继续投递')
    }
    await fetchAll(true)
  }, [fetchAll])

  useEffect(() => {
    void fetchAll()
    // 骨架屏兜底：首屏数据 20 秒还没回来（请求挂起、定时器被节流等），
    // 不再一直晾着骨架，改成可重试的提示；数据到了会自动补上。
    const watchdog = window.setTimeout(() => {
      if (firstLoadRef.current) {
        setLoading(false)
        setError('数据一直没回来，点“刷新一下”再试。')
      }
    }, 20000)
    const pollIntervalMs = scope === 'monitor' ? 2000 : 5000
    const refreshWhenVisible = () => {
      if (document.visibilityState !== 'visible') return
      void fetchAll()
      // v66：切回面板时正在守登录，立刻重查一次登录态——只拉 workbench
      // 的话只能看到巡检 4 分钟前写库的旧值，登好了也还是掉线；10 秒
      // 内只补一次，频繁切回来不刷屏。
      const watch = loginWatchRef.current
      if (watch?.phase === 'waiting' && Date.now() - lastWatchRefreshRef.current > 10000) {
        lastWatchRefreshRef.current = Date.now()
        void refreshPlatformLoginRef.current?.()
      }
    }
    // Embedded browsers can report a hidden document even while its panel is open.
    // Keep polling; browsers may throttle background timers, and focus also refreshes immediately.
    const interval = window.setInterval(() => void fetchAll(), pollIntervalMs)
    window.addEventListener('focus', refreshWhenVisible)
    document.addEventListener('visibilitychange', refreshWhenVisible)
    return () => {
      window.clearTimeout(watchdog)
      window.clearInterval(interval)
      refreshingRef.current?.abort()
      refreshingRef.current = null
      window.removeEventListener('focus', refreshWhenVisible)
      document.removeEventListener('visibilitychange', refreshWhenVisible)
    }
  }, [fetchAll, scope])

  // Verification state rides on the workbench poll: an open hold means a
  // captcha paused delivery; suspended platforms come from the quota payload.
  const verification: VerificationState = {
    open_hold: workbench.open_hold ?? null,
    suspended_platforms: workbench.send_quota?.suspended_platforms ?? [],
  }

  /** 手动刷新：跳过共享快照的 1.5 秒复用，必定重新拉（见 fetchAll 的 force）。 */
  const refresh = useCallback(() => fetchAll(true), [fetchAll])

  return {
    workbench,
    verification,
    resolveVerification,
    history,
    loading,
    error,
    waitingForService,
    refreshing,
    lastRefreshedAt,
    refresh,

    applyPlatformLoginStates,
    refreshPlatformLogin,
    platformLoginRefreshing,
    platformLoginRefreshedAt,
    platformLoginRefreshError,
    loginWatch,
    startLoginWatch,
    updateGreetingJob,
    updateJobStatus,
    startTask,
    stopTask,
    pauseTask,
    resumeTask,
  }
}

export type { FunnelData, ActivityData, Job, TopCompany, WorkbenchData, HistoryDetailPayload, HistoryItem }
