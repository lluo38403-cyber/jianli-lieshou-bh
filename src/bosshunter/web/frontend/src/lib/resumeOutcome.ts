/**
 * v59 图2/图3：点【继续】后按后端比对结果处理——设置没改直接继续；
 * 改了且能热生效就继续并提示一声；改了但热生效不了（比如采集阶段
 * 改关键词），不直接继续：弹确认，让用户选停下重开或仍按旧设置继续。
 */
export async function applyResumeOutcome(
  result: { requires_restart?: boolean; settings_changed?: boolean; settings_applied?: boolean; changed_fields?: string[] } | null,
  taskId: string,
  actions: {
    stopTask: (taskId: string) => Promise<unknown>
    resumeTask: (taskId: string, opts?: { force?: boolean }) => Promise<unknown>
    setNotice: (text: string) => void
  },
): Promise<void> {
  if (!result) {
    actions.setNotice('已经继续投了。')
    return
  }
  if (result.requires_restart) {
    const names = (result.changed_fields ?? []).join('、') || '设置'
    const stopFirst = window.confirm(
      `暂停期间改了设置（${names}），继续会按旧设置跑完本批。要应用新设置，请先停下再重新开启任务。\n\n点“确定”停下任务，点“取消”仍按旧设置继续。`,
    )
    if (stopFirst) {
      await actions.stopTask(taskId)
      actions.setNotice('已经停下了，重新开启任务就会按新设置跑。')
    } else {
      await actions.resumeTask(taskId, { force: true })
      actions.setNotice('已经继续投了（按旧设置跑完本批）。')
    }
    return
  }
  if (result.settings_changed) {
    actions.setNotice('设置已更新，继续后按新设置执行。')
    return
  }
  actions.setNotice('已经继续投了。')
}
