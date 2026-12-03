import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { DeliveryTaskList } from './DeliveryTaskList'
import type { DeliveryJob, WorkbenchTask } from '@/hooks/useDashboard'

afterEach(cleanup)

function buildTask(overrides: Partial<WorkbenchTask>): WorkbenchTask {
  return {
    id: 'task-1',
    mode: 'deliver',
    label: '确认投递',
    status: 'running',
    logs: ['招呼语发送结果：成功 2，失败 1，待下次发送 0（共 3）'],
    stop_requested: false,
    created_at: '2026-11-21 15:00:00',
    ...overrides,
  }
}

function buildJob(overrides: Partial<DeliveryJob>): DeliveryJob {
  return {
    id: 'job-1',
    company: '测试公司',
    title: '测试岗位',
    source_platform: 'boss',
    status: 'sent',
    updated_at: '2026-11-21 15:00:00',
    ...overrides,
  }
}

function renderList(
  tasks: WorkbenchTask[],
  deliveryJobs: DeliveryJob[],
  handlers: {
    onPause?: (taskId: string) => void
    onResume?: (taskId: string) => void
    onStop?: (taskId: string) => void
    onForceStop?: () => void
    forceStopVisible?: boolean
    showBrowser?: boolean
    onShowBrowserChange?: (checked: boolean) => void
  } = {},
) {
  return render(
    <MemoryRouter>
      <DeliveryTaskList tasks={tasks} deliveryJobs={deliveryJobs} {...handlers} />
    </MemoryRouter>,
  )
}

describe('DeliveryTaskList', () => {
  it('shows a running delivery task with success/failure/deferred counts and the last log', () => {
    renderList(
      [buildTask({ metrics: { send_requested: 3, send_success: 2, send_failed: 1, send_deferred: 0 } })],
      [],
    )
    expect(screen.getByText('确认投递')).toBeTruthy()
    expect(screen.getByText('投递中')).toBeTruthy()
    expect(screen.getByText('共 3 个 · 已投出 2 个 · 没投出去 1 个 · 等下次 0 个')).toBeTruthy()
    expect(screen.getByText(/招呼语发送结果：成功 2/)).toBeTruthy()
  })

  it('only shows delivery modes, not scoring or collection tasks', () => {
    renderList(
      [buildTask({ id: 'task-score', mode: 'score', label: '单独 AI 评分', status: 'running', logs: [] })],
      [],
    )
    expect(screen.queryByText('单独 AI 评分')).toBeNull()
    expect(screen.getByText(/最近没有投递任务/)).toBeTruthy()
  })

  it('hides stopped and failed tasks: a terminated task does not stay in the list', () => {
    // v53：卡密过期停下的旧任务、失败的任务不再占着列表，新开的任务
    // 才能一眼看到；刚投完的（completed）还留着。
    renderList(
      [
        buildTask({ id: 'task-stopped', label: '已停下的投递', status: 'stopped', stop_reason: '授权已过期', logs: [] }),
        buildTask({ id: 'task-failed', label: '失败的投递', status: 'failed', stop_reason: '发送已安全暂停', logs: [] }),
        buildTask({ id: 'task-running', label: '新开的投递', status: 'running', logs: [] }),
      ],
      [],
    )
    expect(screen.queryByText('已停下的投递')).toBeNull()
    expect(screen.queryByText('失败的投递')).toBeNull()
    expect(screen.queryByText('授权已过期')).toBeNull()
    expect(screen.getByText('新开的投递')).toBeTruthy()
  })

  it('a new running task covers the previous completed task (v57 图7)', () => {
    renderList(
      [
        buildTask({ id: 'task-new', label: '确认投递', status: 'running', logs: [] }),
        buildTask({ id: 'task-old', label: '运行全流程', status: 'completed', logs: [] }),
      ],
      [],
    )
    expect(screen.getByText('确认投递')).toBeTruthy()
    expect(screen.queryByText('运行全流程')).toBeNull()
  })

  it('a newer non-delivery task also covers the previous completed delivery task (v60)', () => {
    // v60 图2：新任务是打分/采集时，旧的已投完卡片也要藏——v57 只认
    // 前面有投递类任务，这条就漏过去了。
    renderList(
      [
        buildTask({ id: 'task-score', mode: 'score', label: '打分', status: 'running', logs: [] }),
        buildTask({ id: 'task-old', label: '运行全流程', status: 'completed', logs: [] }),
      ],
      [],
    )
    expect(screen.queryByText('运行全流程')).toBeNull()
  })

  it('shows an English job error only as a Chinese inline note with the raw text folded away (v60)', () => {
    renderList(
      [buildTask({ status: 'completed', metrics: { send_requested: 1, send_success: 0, send_failed: 1, send_deferred: 0 } })],
      [
        buildJob({ id: 'job-error', company: '失败公司', status: 'error', last_error: 'ConnectionError: timeout after 30s', step_action: 'error', step_created_at: '2026-12-03 19:02:00' }),
      ],
    )
    expect(screen.getByText('原因见任务日志')).toBeTruthy()
    expect(screen.getByText('查看原始错误')).toBeTruthy()
    // 行内那句只写中文兜底，原串只在“查看原始错误”折叠里。
    expect(screen.getByText('原因见任务日志').textContent).toBe('原因见任务日志')
    expect(screen.getByText('查看原始错误').closest('details')?.textContent).toContain('ConnectionError: timeout after 30s')
  })

  it('a single completed task still shows until a newer task starts (v57 图7)', () => {
    renderList(
      [buildTask({ id: 'task-done', label: '运行全流程', status: 'completed', logs: [] })],
      [],
    )
    expect(screen.getByText('运行全流程')).toBeTruthy()
  })

  it('two simultaneously running tasks both stay (v57 图7 例外)', () => {
    renderList(
      [
        buildTask({ id: 'task-a', label: '确认投递 A', status: 'running', logs: [] }),
        buildTask({ id: 'task-b', label: '确认投递 B', status: 'running', logs: [] }),
      ],
      [],
    )
    expect(screen.getByText('确认投递 A')).toBeTruthy()
    expect(screen.getByText('确认投递 B')).toBeTruthy()
  })

  it('only the newest completed task shows when several completed tasks stack up (v57 图7)', () => {
    renderList(
      [
        buildTask({ id: 'task-new-done', label: '刚投完的投递', status: 'completed', logs: [] }),
        buildTask({ id: 'task-old-done', label: '更早投完的投递', status: 'completed', logs: [] }),
      ],
      [],
    )
    expect(screen.getByText('刚投完的投递')).toBeTruthy()
    expect(screen.queryByText('更早投完的投递')).toBeNull()
  })

  it('shows queued and failed jobs with flow steps and the persisted failure reason, and skips already-sent jobs', () => {
    renderList(
      [buildTask({ status: 'completed', metrics: { send_requested: 3, send_success: 1, send_failed: 1, send_deferred: 1 } })],
      [
        buildJob({ id: 'job-sent', company: '已投公司', status: 'sent', step_action: 'sent', step_created_at: '2026-11-21 15:01:00' }),
        buildJob({ id: 'job-error', company: '失败公司', status: 'error', last_error: '对方暂时不接受新消息', step_action: 'error', step_created_at: '2026-11-21 15:02:00' }),
        buildJob({ id: 'job-queued', company: '排队公司', status: 'approved', step_action: 'approved', step_created_at: '2026-11-21 15:03:00' }),
      ],
    )
    // 已投出的不在这个分区重复列，由下面“已投出的岗位”展示。
    expect(screen.queryByText('已投公司')).toBeNull()
    expect(screen.getByText(/已确认 → 没投出去/)).toBeTruthy()
    expect(screen.getByText('对方暂时不接受新消息')).toBeTruthy()
    expect(screen.getByText(/那里再发一次/)).toBeTruthy()
    expect(screen.getByRole('link', { name: '首页“这几个没投出去”' }).getAttribute('href')).toBe('/')
    expect(screen.getByText(/已确认 → 等着投/)).toBeTruthy()
    expect(screen.getByText(/已经投出去的岗位在下面“已投出的岗位”里/)).toBeTruthy()
  })

  it('labels an approved job as queued while a delivery is running, and as waiting when none is', () => {
    const { rerender } = renderList(
      [buildTask({ status: 'running' })],
      [buildJob({ id: 'job-queued', company: '排队公司', status: 'approved', step_action: 'approved' })],
    )
    expect(screen.getByText('正在排队，等着投')).toBeTruthy()
    rerender(
      <MemoryRouter>
        <DeliveryTaskList tasks={[buildTask({ status: 'completed' })]} deliveryJobs={[buildJob({ id: 'job-queued', company: '排队公司', status: 'approved', step_action: 'approved' })]} />
      </MemoryRouter>,
    )
    expect(screen.getByText('已确认，等下次投递')).toBeTruthy()
  })

  it('shows empty states that point to the real entries', () => {
    renderList([], [])
    expect(screen.getByText(/最近没有投递任务/)).toBeTruthy()
    expect(screen.getByRole('link', { name: '找工作' }).getAttribute('href')).toBe('/jobs')
    expect(screen.getByText(/没有正在排队、也没投失败的岗位/)).toBeTruthy()
  })

  it('shows pause and stop buttons on a running task, and pause calls back with the task id', () => {
    const onPause = vi.fn()
    const onStop = vi.fn()
    renderList([buildTask({ status: 'running' })], [], { onPause, onStop })
    fireEvent.click(screen.getByRole('button', { name: '暂停' }))
    expect(onPause).toHaveBeenCalledWith('task-1')
    expect(screen.getByRole('button', { name: '停下' })).toBeTruthy()
    expect(onStop).not.toHaveBeenCalled()
  })

  it('shows resume and stop buttons on a paused task, and resume calls back with the task id', () => {
    const onResume = vi.fn()
    renderList([buildTask({ status: 'paused' })], [], { onResume })
    expect(screen.getByText('已暂停')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '继续' }))
    expect(onResume).toHaveBeenCalledWith('task-1')
    expect(screen.getByRole('button', { name: '停下' })).toBeTruthy()
  })

  it('asks for confirmation before stopping, and only stops when confirmed', () => {
    const onStop = vi.fn()
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    try {
      renderList([buildTask({ status: 'running' })], [], { onStop })
      fireEvent.click(screen.getByRole('button', { name: '停下' }))
      expect(onStop).not.toHaveBeenCalled()
      confirm.mockReturnValue(true)
      fireEvent.click(screen.getByRole('button', { name: '停下' }))
      expect(onStop).toHaveBeenCalledWith('task-1')
    } finally {
      confirm.mockRestore()
    }
  })

  it('shows force stop on a stopping task only after ten seconds', () => {
    const onForceStop = vi.fn()
    const { rerender } = renderList(
      [buildTask({ status: 'stopping' })],
      [],
      { onForceStop, forceStopVisible: false },
    )
    expect(screen.getByRole('button', { name: '正在停下…' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: '强制停止' })).toBeNull()
    rerender(
      <MemoryRouter>
        <DeliveryTaskList
          tasks={[buildTask({ status: 'stopping' })]}
          deliveryJobs={[]}
          onForceStop={onForceStop}
          forceStopVisible
        />
      </MemoryRouter>,
    )
    fireEvent.click(screen.getByRole('button', { name: '强制停止' }))
    expect(onForceStop).toHaveBeenCalled()
  })

  it('shows no action buttons on a finished task', () => {
    renderList([buildTask({ status: 'completed' })], [])
    expect(screen.queryByRole('button', { name: '暂停' })).toBeNull()
    expect(screen.queryByRole('button', { name: '继续' })).toBeNull()
    expect(screen.queryByRole('button', { name: '停下' })).toBeNull()
  })

  it('shows the background note when no switch handler is passed (v59 图3)', () => {
    renderList([buildTask({})], [])
    expect(screen.getByText('全程后台静默运行，不会弹出浏览器窗口。')).toBeTruthy()
    expect(screen.queryByRole('switch', { name: '显示浏览器' })).toBeNull()
  })

  it('shows the browser switch and reports toggles (v59 图3)', () => {
    const onShowBrowserChange = vi.fn()
    const { rerender } = renderList([buildTask({})], [], { showBrowser: false, onShowBrowserChange })
    const toggle = screen.getByRole('switch', { name: '显示浏览器' })
    expect(toggle.getAttribute('aria-checked')).toBe('false')
    expect(screen.getByText('（默认隐藏，后台静默运行）')).toBeTruthy()
    fireEvent.click(toggle)
    expect(onShowBrowserChange).toHaveBeenCalledWith(true)
    rerender(
      <MemoryRouter>
        <DeliveryTaskList tasks={[buildTask({})]} deliveryJobs={[]} showBrowser onShowBrowserChange={onShowBrowserChange} />
      </MemoryRouter>,
    )
    expect(screen.getByRole('switch', { name: '显示浏览器' }).getAttribute('aria-checked')).toBe('true')
    expect(screen.getByText('（正在显示，可以看过程）')).toBeTruthy()
  })
})
