/** v60：任务状态的唯一派生口径。
 *
 * 根因：以前首页、投递跟进页、找工作页、更新守卫各自发明“在跑 /
 * 已结束 / 进度条”的定义（有的认 running，有的连 paused 也算，
 * 有的只看 mode==='deliver'），同一时刻三页看到的状态各说各话。
 * 从 v60 起，所有展示任务状态、进度、停止原因的地方都经这里派生：
 * 后端只给一份 GET /api/workbench 快照（task / last_task / tasks），
 * 前端只在这里决定“算不算在跑、算不算结束、最新投递任务是谁”。
 *
 * 注意：这里只做派生，不拉数据、不改状态；数据仍由 useDashboard
 * 的单份 /api/workbench 轮询提供（见 useDashboard.ts 的共享快照）。
 */
import type { WorkbenchTask } from '@/hooks/useDashboard'

/** 会投递的任务模式：确认投递、全流程（含投递阶段）、单独监测。
 * 采集 / 打分 / 招呼语任务不在这儿，它们在首页的任务面板里看。 */
export const DELIVERY_MODES: ReadonlySet<WorkbenchTask['mode']> = new Set([
  'deliver',
  'full',
  'monitor',
])

/** 后端 tasks.py 的 ACTIVE_STATUSES：还在跑（含暂停中、正在停下）。 */
export const ACTIVE_TASK_STATUSES: ReadonlySet<string> = new Set([
  'running',
  'stopping',
  'paused',
])

/** 终态：跑完了、停下了、失败了（含“做完了但有几个没做好”）。 */
export const TERMINAL_TASK_STATUSES: ReadonlySet<string> = new Set([
  'completed',
  'failed',
  'stopped',
  'completed_with_errors',
])

export function isTaskActiveStatus(status: string | undefined | null): boolean {
  return typeof status === 'string' && ACTIVE_TASK_STATUSES.has(status)
}

export function isTaskRunningStatus(status: string | undefined | null): boolean {
  return status === 'running'
}

export function isTaskTerminalStatus(status: string | undefined | null): boolean {
  return typeof status === 'string' && TERMINAL_TASK_STATUSES.has(status)
}

export function isTaskActive(task: WorkbenchTask | null | undefined): boolean {
  return !!task && isTaskActiveStatus(task.status)
}

export function isTaskRunning(task: WorkbenchTask | null | undefined): boolean {
  return !!task && task.status === 'running'
}

export function isTaskTerminal(task: WorkbenchTask | null | undefined): boolean {
  return !!task && isTaskTerminalStatus(task.status)
}

/** 首页任务卡片的状态文案：paused 不再掉进“正在跑”。 */
export function taskStatusText(status: string): string {
  if (status === 'failed') return '这次没跑成'
  if (status === 'completed') return '已经结束了'
  if (status === 'completed_with_errors') return '做完了，有几个没做好'
  if (status === 'stopped') return '已经停了'
  if (status === 'stopping') return '正在停下'
  if (status === 'paused') return '先停下了'
  if (status === 'running') return '正在跑'
  return '不知道现在什么状态'
}

export function taskStatusClass(status: string): string {
  if (status === 'failed') return 'border-danger-border bg-danger-soft'
  if (status === 'completed' || status === 'completed_with_errors' || status === 'stopped') {
    return 'border-card-border bg-card'
  }
  return 'border-primary/20 bg-secondary'
}

/** 投递任务徽章文案：跟进页与找工作页共用同一份，英文码不上屏。 */
export function deliveryTaskStatusText(status: string): string {
  if (status === 'running') return '投递中'
  if (status === 'paused') return '已暂停'
  if (status === 'stopping') return '正在停下'
  if (status === 'completed') return '已完成'
  if (status === 'completed_with_errors') return '投完了，有几个没投好'
  if (status === 'failed') return '失败了'
  if (status === 'stopped') return '已停下'
  return '未知状态'
}

/** 采集弹窗里各平台的找岗位状态：英文码不上屏。 */
export function formatPlatformCollectStatus(status: string): string {
  if (status === 'running') return '采集中'
  if (status === 'queued') return '等前面的平台找完'
  if (status === 'completed') return '找完了'
  if (status === 'failed') return '这次没找成'
  if (status === 'stopped') return '已停下'
  if (status === 'paused') return '先停下了'
  return '未知状态'
}

/** 采集详情里各城市的找岗位结果：英文码不上屏。 */
export function formatCityResultStatus(status: string): string {
  if (status === 'running') return '采集中'
  if (status === 'completed_scope') return '这轮找完了'
  if (status === 'partial') return '找了一部分'
  if (status === 'interrupted') return '中断'
  return '未知状态'
}

/** tasks 是后端按开始时间倒序来的（新的在前）。取最新一个投递类
 * 任务：full 任务进入投递阶段也算，不再只认 mode==='deliver'（v60
 * 图3：full 任务在投时找工作页的“投递队列”卡片凭空消失就是这个
 * 原因）。重复 id 只留第一次出现的。 */
export function latestDeliveryTask(
  tasks: Array<WorkbenchTask | null | undefined>,
): WorkbenchTask | null {
  const seen = new Set<string>()
  for (const task of tasks) {
    if (!task || seen.has(task.id)) continue
    seen.add(task.id)
    if (DELIVERY_MODES.has(task.mode)) return task
  }
  return null
}

const HIDDEN_DELIVERY_TASK_STATUSES: ReadonlySet<string> = new Set(['stopped', 'failed'])

/** 投递跟进页的任务列表（纯函数，可单测）：
 * - 只留投递类任务；中途停下 / 失败的本来就藏；
 * - 已完成的只留最新那一个：只要它前面（tasks 里更新的任务，不限
 *   模式）还有别的任务，就说明它已经被更新的任务盖过去了，藏起来。
 *   v57 只认“前面有投递类任务”，新任务是采集/打分/招呼语时旧卡片
 *   照样留着——v60 改为不限模式（文案本就写着“开始新任务后，之前
 *   已结束的任务就不再显示”）；
 * - 正在跑的（两个同时跑的）都留；最多 5 条。
 * tasks 必须是后端按开始时间倒序来的（新的在前）。 */
export function visibleDeliveryTasks(tasks: WorkbenchTask[]): WorkbenchTask[] {
  return tasks
    .filter(task => DELIVERY_MODES.has(task.mode) && !HIDDEN_DELIVERY_TASK_STATUSES.has(task.status))
    .filter(task => task.status !== 'completed' || tasks.findIndex(other => other.id === task.id) === 0)
    .slice(0, 5)
}
