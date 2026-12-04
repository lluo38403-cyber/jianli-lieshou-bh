import { Link } from 'react-router-dom'
import type { DeliveryJob, WorkbenchTask } from '@/hooks/useDashboard'
import { PLATFORM_LABELS, PLATFORM_SHORT_LABELS } from '@/lib/platforms'
import { formatStopReason, formatJobError } from '@/lib/taskReason'
import { deliveryTaskStatusText, visibleDeliveryTasks } from '@/lib/taskStatus'
import { ShowBrowserSwitch } from '@/components/dashboard/ShowBrowserSwitch'
import { WaitCountdown } from '@/components/dashboard/WaitCountdown'

/** 只展示会投递的任务：确认投递、运行全流程（包含投递阶段）、单独监测
 * （监测期间也会投新确认的岗位）。采集 / 打分 / 招呼语任务不在这儿，
 * 它们在首页的任务面板里看。
 * 中途停下的任务（已停下、失败了）不留在这儿：它们已经结束了，占着
 * 列表只会把新任务往下挤；正在投、暂停中、刚投完的才留着。 */

function formatCount(value: unknown): number | null {
  const num = typeof value === 'number' ? value : Number(value)
  return Number.isFinite(num) ? num : null
}

/** 每个岗位的投递结果：状态仍以 jobs.status 为准，这里只翻译成大白话，
 * 再把“走到哪一步”按确认 → 投出 / 失败的顺序写出来。
 * 只列还没投出去的岗位（已确认排队中、没投出去）：已经投出去的岗位
 * 由同一页下面的“已投出的岗位”分区展示，这里不再重复列一遍。
 * 失败原因行内只放中文；英文技术串不直显，折叠在“查看原始错误”里。 */
function jobResult(job: DeliveryJob, deliveryRunning: boolean): { label: string; detail: string; rawDetail: string | null; tone: 'ok' | 'bad' | 'wait' } {
  const errorDisplay = formatJobError(job.last_error || job.step_detail || '')
  switch (job.status) {
    case 'error':
      return { label: '没投出去', detail: errorDisplay.inline || '没写原因，等着再试一次', rawDetail: errorDisplay.raw, tone: 'bad' }
    case 'approved':
      return deliveryRunning
        ? { label: '正在排队，等着投', detail: '已经确认了，正在按顺序投', rawDetail: null, tone: 'wait' }
        : { label: '已确认，等下次投递', detail: '已经确认了，下次投递时发出', rawDetail: null, tone: 'wait' }
    default:
      return { label: '未知状态', detail: '', rawDetail: null, tone: 'wait' }
  }
}

function jobFlow(job: DeliveryJob): string {
  if (job.status === 'error') return '已确认 → 没投出去'
  return '已确认 → 等着投'
}

export function DeliveryTaskList({
  tasks,
  deliveryJobs,
  onPause,
  onResume,
  onStop,
  onSkipWait,
  skipWaitBusyId,
  onForceStop,
  forceStopVisible,
  showBrowser,
  onShowBrowserChange,
}: {
  tasks: WorkbenchTask[]
  deliveryJobs: DeliveryJob[]
  onPause?: (taskId: string) => void
  onResume?: (taskId: string) => void
  onStop?: (taskId: string) => void
  /** v54 图10：跳过当前等待（只跳这一轮，不停任务）。 */
  onSkipWait?: (taskId: string) => void
  skipWaitBusyId?: string | null
  onForceStop?: () => void
  forceStopVisible?: boolean
  /** v59 图3：“显示浏览器”开关（默认关）。没传 onShowBrowserChange
   * 时不渲染开关，只留一句后台运行的说明（旧调用点、测试用）。 */
  showBrowser?: boolean
  onShowBrowserChange?: (checked: boolean) => void
}) {
  // v60：列表过滤收进 lib/taskStatus.visibleDeliveryTasks（单测覆盖）——
  // 新任务开始后，之前已结束的任务不再留在这儿。v57 只认“前面有投递
  // 类任务”，新任务是采集/打分/招呼语时旧卡片照样留着；v60 改为前面
  // 有任何新任务（不限模式）就藏。正在跑的（两个同时跑的）都留。
  const deliveryTasks = visibleDeliveryTasks(tasks)
  const runningCount = deliveryTasks.filter(task => task.status === 'running').length
  const deliveryRunning = deliveryTasks.some(task => task.status === 'running')
  // 还没投出去的岗位：已确认排队中、没投出去。已经投出去的（已投出 / HR 回了 /
  // 要简历 / 已问过一次）由同一页下面的“已投出的岗位”分区展示，这里不重复列。
  const pendingJobs = deliveryJobs.filter(job => job.status === 'approved' || job.status === 'error')
  const hasSentJobs = deliveryJobs.some(job => job.status !== 'approved' && job.status !== 'error')

  return (
    <section aria-label="投递任务" className="mb-4 rounded-2xl border border-card-border bg-surface p-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-base font-black">投递任务</h3>
          <p className="mt-1 text-xs text-muted">正在投、刚投完的任务都在这儿；开始新任务后，之前已结束的任务就不再显示；中途停下的任务已经结束，不会留在这儿。已经投出去的岗位在下面“已投出的岗位”里。</p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          {onShowBrowserChange ? (
            <ShowBrowserSwitch checked={showBrowser ?? false} onChange={onShowBrowserChange} />
          ) : (
            <span className="text-xs text-muted">全程后台静默运行，不会弹出浏览器窗口。</span>
          )}
          {runningCount > 0 && (
            <span className="rounded-full bg-secondary px-3 py-1 text-xs font-black text-primary">正在投 {runningCount} 个任务</span>
          )}
        </div>
      </div>

      {deliveryTasks.length === 0 ? (
        <p className="rounded-xl bg-card px-3 py-2 text-sm text-muted">
          最近没有投递任务。去<Link to="/jobs" className="font-bold text-primary underline">找工作</Link>选几个岗位点“把选中的都投了”，回来这里就能看到进度。
        </p>
      ) : (
        <ul className="space-y-2">
          {deliveryTasks.map(task => {
            const metrics = task.metrics ?? {}
            const requested = formatCount(metrics.send_requested)
            const success = formatCount(metrics.send_success)
            const failed = formatCount(metrics.send_failed)
            const deferred = formatCount(metrics.send_deferred)
            // v62：卡片不再只展示最后一条日志——发送结果的三行分解
            // （额度截掉/未轮到/其他原因）都在日志里，取最后三条一起展示；
            // 额度数也按全局/单平台分别列出来，不再只留一个残差数。
            const recentLogs = (task.logs ?? []).slice(-3)
            const quotaGlobal = formatCount(metrics.send_quota_deferred_global)
            const quotaPlatform = formatCount(metrics.send_quota_deferred_platform)
            const notAttempted = formatCount(metrics.send_not_attempted)
            const otherDeferred = formatCount(metrics.send_other_deferred)
            const quotaTotal = (quotaGlobal ?? 0) + (quotaPlatform ?? 0)
            const quotaPlatformId = typeof metrics.send_quota_platform === 'string' ? metrics.send_quota_platform : ''
            const platformLimit = formatCount(metrics.send_platform_limit)
            // v59 supp3：停下来的原因只显示中文，内部英文码不上界面；
            // “达到上限”这类预期停止用普通提示样式，不用红色报错样式。
            const stopNoteRaw = task.stop_reason || (task.status === 'failed' ? task.error : '')
            const stopNote = stopNoteRaw
              ? formatStopReason(stopNoteRaw, Number(task.metrics?.send_daily_limit) || null, {
                  platformLabel: quotaPlatformId ? PLATFORM_LABELS[quotaPlatformId] || quotaPlatformId : null,
                  platformLimit: platformLimit,
                })
              : null
            return (
              <li key={task.id} className="rounded-xl border border-card-border bg-card px-3 py-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-sm font-black">{task.label}</span>
                  <span className="rounded-full bg-secondary px-2 py-1 text-[11px] font-black text-primary">{deliveryTaskStatusText(task.status)}</span>
                </div>
                {(task.status === 'running' || task.status === 'paused' || task.status === 'stopping') && (
                  <div className="mt-2 flex flex-wrap gap-2">
                    {task.status === 'running' && (
                      <button
                        type="button"
                        className="rounded-full border border-card-border px-3 py-1 text-xs font-bold text-primary hover:border-primary/60"
                        onClick={() => onPause?.(task.id)}
                      >
                        暂停
                      </button>
                    )}
                    {task.status === 'paused' && (
                      <button
                        type="button"
                        className="rounded-full bg-primary px-3 py-1 text-xs font-bold text-primary-foreground"
                        onClick={() => onResume?.(task.id)}
                      >
                        继续
                      </button>
                    )}
                    {task.status === 'stopping' ? (
                      <>
                        <button
                          type="button"
                          disabled
                          className="rounded-full border border-card-border px-3 py-1 text-xs font-bold text-muted"
                        >
                          正在停下…
                        </button>
                        {forceStopVisible && (
                          <button
                            type="button"
                            className="rounded-full border border-card-border px-3 py-1 text-xs font-bold text-primary hover:border-primary/60"
                            onClick={() => onForceStop?.()}
                          >
                            强制停止
                          </button>
                        )}
                      </>
                    ) : (
                      <button
                        type="button"
                        className="rounded-full border border-card-border px-3 py-1 text-xs font-bold text-primary hover:border-primary/60"
                        onClick={() => {
                          if (!window.confirm(`要停下现在的${task.label}任务吗？已经投出去的都留着，没投的下次再投。`)) return
                          onStop?.(task.id)
                        }}
                      >
                        停下
                      </button>
                    )}
                  </div>
                )}
                {requested !== null && (
                  <p className="mt-1 text-xs text-muted">
                    共 {requested} 个 · 已投出 {success ?? 0} 个 · 没投出去 {failed ?? 0} 个 · 等下次 {deferred ?? 0} 个
                    {quotaTotal > 0 && `（额度截掉 ${quotaTotal} 个：全局 ${quotaGlobal ?? 0} 个，单平台 ${quotaPlatform ?? 0} 个）`}
                    {(notAttempted ?? 0) > 0 && ` · 还没轮到 ${notAttempted} 个`}
                    {(otherDeferred ?? 0) > 0 && ` · 其他原因 ${otherDeferred} 个`}
                  </p>
                )}
                {/* v54 图10：正在等待时在这里显示 MM:SS 倒计时 + 跳过等待。 */}
                {task.status === 'running' && task.progress?.wait && (
                  <div className="mt-2">
                    <WaitCountdown
                      wait={task.progress.wait}
                      onSkip={() => onSkipWait?.(task.id)}
                      skipping={skipWaitBusyId === task.id}
                    />
                  </div>
                )}
                {recentLogs.length > 0 && (
                  <div className="mt-1 space-y-0.5">
                    {recentLogs.map((log, index) => (
                      <p key={`${task.id}-log-${index}`} className="text-sm leading-6">{log}</p>
                    ))}
                  </div>
                )}
                {stopNote && <p className={`mt-1 text-xs ${stopNote.tone === 'expected' ? 'text-muted' : 'text-danger'}`}>停下来的原因：{stopNote.text}</p>}
                <p className="mt-1 text-xs text-muted">{task.created_at}</p>
              </li>
            )
          })}
        </ul>
      )}

      <h4 className="mb-2 mt-4 text-sm font-black">还没投出去的岗位</h4>
      {pendingJobs.length === 0 ? (
        <p className="rounded-xl bg-card px-3 py-2 text-sm text-muted">
          没有正在排队、也没投失败的岗位。{hasSentJobs ? '已经投出去的在下面“已投出的岗位”里。' : '投完之后，没投出去的会在这儿写原因。'}
        </p>
      ) : (
        <ul className="space-y-2">
          {pendingJobs.map(job => {
            const result = jobResult(job, deliveryRunning)
            const platform = PLATFORM_SHORT_LABELS[job.source_platform ?? ''] ?? job.source_platform ?? ''
            const when = job.step_created_at || job.updated_at
            return (
              <li key={job.id} className="rounded-xl border border-card-border bg-card px-3 py-2">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <span className="text-sm font-black">{job.company}｜{job.title}</span>
                    {platform && <span className="ml-2 text-xs text-muted">{platform}</span>}
                  </div>
                  <span className={`rounded-full px-2 py-1 text-[11px] font-black ${result.tone === 'ok' ? 'bg-success-soft text-success' : result.tone === 'bad' ? 'bg-danger-soft text-danger' : 'bg-secondary text-primary'}`}>
                    {result.label}
                  </span>
                </div>
                <p className="mt-1 text-xs text-muted">{jobFlow(job)}{when ? ` · ${when}` : ''}</p>
                {result.detail && <p className="mt-1 text-sm leading-6 text-muted">{result.detail}</p>}
                {result.rawDetail && (
                  <details className="mt-1 text-xs text-muted">
                    <summary className="cursor-pointer font-bold">查看原始错误</summary>
                    <pre className="mt-1 whitespace-pre-wrap break-words rounded-lg bg-card p-2">{result.rawDetail}</pre>
                  </details>
                )}
                {job.status === 'error' && (
                  <p className="mt-1 text-xs text-primary">
                    去<Link to="/" className="font-bold underline">首页“这几个没投出去”</Link>那里再发一次，或者不要了。
                  </p>
                )}
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}
