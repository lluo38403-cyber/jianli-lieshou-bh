import { describe, expect, it } from 'vitest'
import {
  deliveryTaskStatusText,
  formatCityResultStatus,
  formatPlatformCollectStatus,
  isTaskActive,
  isTaskActiveStatus,
  isTaskRunning,
  isTaskRunningStatus,
  isTaskTerminal,
  isTaskTerminalStatus,
  latestDeliveryTask,
  taskStatusClass,
  taskStatusText,
  visibleDeliveryTasks,
} from './taskStatus'
import type { WorkbenchTask } from '@/hooks/useDashboard'

function buildTask(overrides: Partial<WorkbenchTask>): WorkbenchTask {
  return {
    id: 'task-1',
    mode: 'deliver',
    label: '确认投递',
    status: 'running',
    logs: [],
    stop_requested: false,
    created_at: '2026-12-03 19:00:00',
    ...overrides,
  }
}

describe('visibleDeliveryTasks (v60)', () => {
  it('a newer task of any mode covers the previous completed delivery task', () => {
    // v60 图2：新任务是打分/采集/招呼语时，旧的已投完卡片也要藏——
    // v57 只认前面有投递类任务，这条就漏过去了。
    const tasks = [
      buildTask({ id: 'task-score', mode: 'score', label: '打分', status: 'running' }),
      buildTask({ id: 'task-old', label: '确认投递', status: 'completed' }),
    ]
    expect(visibleDeliveryTasks(tasks).map(t => t.id)).toEqual([])
  })

  it('a single completed task still shows until a newer task starts', () => {
    const tasks = [buildTask({ id: 'task-done', status: 'completed' })]
    expect(visibleDeliveryTasks(tasks).map(t => t.id)).toEqual(['task-done'])
  })

  it('two simultaneously running tasks both stay', () => {
    const tasks = [
      buildTask({ id: 'task-a', label: '确认投递 A', status: 'running' }),
      buildTask({ id: 'task-b', label: '确认投递 B', status: 'running' }),
    ]
    expect(visibleDeliveryTasks(tasks).map(t => t.id)).toEqual(['task-a', 'task-b'])
  })

  it('stopped and failed tasks never stay', () => {
    const tasks = [
      buildTask({ id: 'task-stopped', status: 'stopped' }),
      buildTask({ id: 'task-failed', status: 'failed' }),
    ]
    expect(visibleDeliveryTasks(tasks)).toEqual([])
  })

  it('excludes non-delivery modes and caps at five', () => {
    const tasks = [
      buildTask({ id: 'task-collect', mode: 'collect', label: '找工作', status: 'running' }),
      ...Array.from({ length: 6 }, (_, i) => buildTask({ id: `task-${i}`, label: `投递 ${i}`, status: 'running' })),
    ]
    const shown = visibleDeliveryTasks(tasks)
    expect(shown).toHaveLength(5)
    expect(shown.map(t => t.id)).not.toContain('task-collect')
  })
})

describe('latestDeliveryTask (v60)', () => {
  it('prefers the running delivery task over the last completed one', () => {
    const active = buildTask({ id: 'task-active', status: 'running' })
    const last = buildTask({ id: 'task-last', status: 'completed' })
    expect(latestDeliveryTask([active, last])?.id).toBe('task-active')
  })

  it('counts a full/monitor task that is delivering', () => {
    // v60 图3：full/monitor 任务投递中时，找工作页不能因为 mode 不是
    // deliver 就把“投递队列”卡片藏掉。
    const active = buildTask({ id: 'task-full', mode: 'full', status: 'running', progress: { phase: 'delivering' } })
    expect(latestDeliveryTask([active])?.id).toBe('task-full')
  })

  it('returns null when there is no delivery task', () => {
    const active = buildTask({ id: 'task-score', mode: 'score', status: 'running' })
    expect(latestDeliveryTask([active])).toBeNull()
  })
})

describe('taskStatusText / taskStatusClass (v60)', () => {
  it('paused is “先停下了”, never “正在跑”', () => {
    expect(taskStatusText('paused')).toBe('先停下了')
    expect(taskStatusClass('paused')).toBe('border-primary/20 bg-secondary')
  })

  it('unknown statuses fall back to Chinese, never the raw code', () => {
    expect(taskStatusText('weird_status')).toBe('不知道现在什么状态')
    expect(taskStatusClass('weird_status')).toBe('border-primary/20 bg-secondary')
  })
})

describe('deliveryTaskStatusText (v60)', () => {
  it('maps the delivery states to Chinese', () => {
    expect(deliveryTaskStatusText('running')).toBe('投递中')
    expect(deliveryTaskStatusText('completed')).toBe('已完成')
    expect(deliveryTaskStatusText('failed')).toBe('失败了')
    expect(deliveryTaskStatusText('completed_with_errors')).toBe('投完了，有几个没投好')
    expect(deliveryTaskStatusText('weird_status')).toBe('未知状态')
  })
})

describe('task status sets (v60)', () => {
  it('paused counts as active, not as running or terminal', () => {
    expect(isTaskActiveStatus('paused')).toBe(true)
    expect(isTaskRunningStatus('paused')).toBe(false)
    expect(isTaskTerminalStatus('paused')).toBe(false)
    expect(isTaskTerminalStatus('completed')).toBe(true)
    expect(isTaskTerminalStatus('completed_with_errors')).toBe(true)
    expect(isTaskRunningStatus('running')).toBe(true)
    expect(isTaskActive(buildTask({ status: 'paused' }))).toBe(true)
    expect(isTaskRunning(buildTask({ status: 'paused' }))).toBe(false)
    expect(isTaskTerminal(buildTask({ status: 'completed' }))).toBe(true)
  })
})

describe('formatPlatformCollectStatus (v60)', () => {
  it('maps collect states to Chinese and never leaks the raw code', () => {
    expect(formatPlatformCollectStatus('running')).toBe('采集中')
    expect(formatPlatformCollectStatus('completed')).toBe('找完了')
    expect(formatPlatformCollectStatus('weird_status')).toBe('未知状态')
    // 城市结果状态是另一份映射（“中断”属于城市，不属于平台）。
    expect(formatCityResultStatus('interrupted')).toBe('中断')
  })
})
