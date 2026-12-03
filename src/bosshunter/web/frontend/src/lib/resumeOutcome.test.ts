import { describe, expect, it, vi } from 'vitest'
import { applyResumeOutcome } from './resumeOutcome'

function actions() {
  return {
    stopTask: vi.fn(async () => undefined),
    resumeTask: vi.fn(async () => undefined),
    setNotice: vi.fn(),
  }
}

describe('applyResumeOutcome (v59 图2/图3)', () => {
  it('resumes silently with a plain notice when nothing changed', async () => {
    const a = actions()
    await applyResumeOutcome({ settings_changed: false }, 'task-1', a)
    expect(a.setNotice).toHaveBeenCalledWith('已经继续投了。')
    expect(a.stopTask).not.toHaveBeenCalled()
    expect(a.resumeTask).not.toHaveBeenCalled()
  })

  it('tells the user the new settings apply when only hot changes happened', async () => {
    const a = actions()
    await applyResumeOutcome(
      { settings_changed: true, settings_applied: true, changed_fields: ['智能定制打招呼'] },
      'task-1',
      a,
    )
    expect(a.setNotice).toHaveBeenCalledWith('设置已更新，继续后按新设置执行。')
    expect(a.stopTask).not.toHaveBeenCalled()
    expect(a.resumeTask).not.toHaveBeenCalled()
  })

  it('asks on restart-required and stops the task when the user confirms', async () => {
    const a = actions()
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    await applyResumeOutcome(
      { settings_changed: true, requires_restart: true, changed_fields: ['想找的岗位关键词'] },
      'task-1',
      a,
    )
    expect(a.stopTask).toHaveBeenCalledWith('task-1')
    expect(a.resumeTask).not.toHaveBeenCalled()
    expect(a.setNotice).toHaveBeenCalledWith('已经停下了，重新开启任务就会按新设置跑。')
  })

  it('asks on restart-required and force-resumes when the user cancels', async () => {
    const a = actions()
    vi.spyOn(window, 'confirm').mockReturnValue(false)
    await applyResumeOutcome(
      { settings_changed: true, requires_restart: true, changed_fields: ['想找的岗位关键词'] },
      'task-1',
      a,
    )
    expect(a.stopTask).not.toHaveBeenCalled()
    expect(a.resumeTask).toHaveBeenCalledWith('task-1', { force: true })
    expect(a.setNotice).toHaveBeenCalledWith('已经继续投了（按旧设置跑完本批）。')
  })
})
