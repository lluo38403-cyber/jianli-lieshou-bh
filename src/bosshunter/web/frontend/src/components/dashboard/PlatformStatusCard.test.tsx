import { afterEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { PlatformStatusCard } from './PlatformStatusCard'

afterEach(() => { cleanup(); vi.restoreAllMocks() })

// 卡片按 checked_at 判断行是否过期：超过 10 分钟没更新的旧值不再当成
// 事实展示，所以用例里要断言“已掉线/已登录”的行必须用新鲜时间戳。
const freshAt = () => new Date().toISOString()
const staleAt = '2026-11-19T08:00:00'

const login = {
  boss: { status: 'logged_in' as const, checked_at: freshAt(), detail: '' },
  zhilian: { status: 'logged_out' as const, checked_at: freshAt(), detail: '登录过期了' },
  '51job': { status: 'unknown' as const },
  liepin: { status: 'logged_in' as const, checked_at: freshAt(), detail: '' },
}

it('shows all three states and highlights the logged-out platform with a relogin button', async () => {
  const openSpy = vi.spyOn(window, 'open').mockImplementation(() => null)
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({
    ok: true, target_id: 't-1', browser_started: false, reused_tab: false, message: '已在工作浏览器打开。',
  }), { status: 200, headers: { 'Content-Type': 'application/json' } })))
  render(<PlatformStatusCard platformLogin={login} />)
  expect(screen.getByRole('region', { name: '各平台登录状态' })).toBeTruthy()
  expect(screen.getAllByText('已登录')).toHaveLength(2)
  expect(screen.getByText('已掉线')).toBeTruthy()
  expect(screen.getByText('还没查过')).toBeTruthy()
  expect(screen.getByText('登录过期了')).toBeTruthy()
  expect(screen.getByText('1 个平台掉线了，先重新登录再跑')).toBeTruthy()
  const relogin = screen.getByRole('button', { name: '重新登录智联招聘' })
  expect(relogin.closest('div')?.className).toContain('bg-danger-soft')
  fireEvent.click(relogin)
  // v27：走后端 /api/browser/open 在工作浏览器里打开，成功后卡片上给反馈，
  // 不再回退到 window.open。
  await waitFor(() => expect(screen.getByText(/已在工作浏览器打开智联招聘登录页。/)).toBeTruthy())
  expect(openSpy).not.toHaveBeenCalled()
})

it('shows one shared detail once instead of repeating it on all four platforms', () => {
  const shared = '浏览器还没连上，先点任意一个平台的“去登录”。'
  render(<PlatformStatusCard platformLogin={{
    boss: { status: 'unknown' as const, checked_at: freshAt(), detail: shared },
    zhilian: { status: 'unknown' as const, checked_at: freshAt(), detail: shared },
    '51job': { status: 'unknown' as const, checked_at: freshAt(), detail: shared },
    liepin: { status: 'unknown' as const, checked_at: freshAt(), detail: shared },
  }} />)
  expect(screen.getAllByText(shared)).toHaveLength(1)
  expect(screen.getAllByText('还没查过')).toHaveLength(4)
})

it('shows “not checked yet” for every platform when the backend has no login data', () => {
  render(<PlatformStatusCard platformLogin={null} />)
  expect(screen.getAllByText('还没查过')).toHaveLength(4)
  expect(screen.queryByText('已掉线')).toBeNull()
  expect(screen.getByRole('button', { name: '去BOSS 直聘登录' })).toBeTruthy()
})

it('refresh button only refreshes login states and shows progress and time', async () => {
  const onRefresh = vi.fn()
  const { rerender } = render(<PlatformStatusCard platformLogin={login} onRefresh={onRefresh} />)
  const button = screen.getByRole('button', { name: '刷新登录状态' })
  expect(button).toBeTruthy()
  fireEvent.click(button)
  expect(onRefresh).toHaveBeenCalledTimes(1)
  rerender(<PlatformStatusCard platformLogin={login} onRefresh={onRefresh} refreshing />)
  expect(screen.getByRole('button', { name: '刷新登录状态' }).hasAttribute('disabled')).toBe(true)
  expect(screen.getByText('正在刷新登录状态…')).toBeTruthy()
  const refreshedAt = new Date('2026-11-20T12:34:56')
  rerender(<PlatformStatusCard platformLogin={login} onRefresh={onRefresh} refreshedAt={refreshedAt} />)
  expect(screen.getByText(`已刷新 ${refreshedAt.toLocaleTimeString('zh-CN', { hour12: false })}`)).toBeTruthy()
  rerender(<PlatformStatusCard platformLogin={login} onRefresh={onRefresh} refreshError="没刷出来，稍后再点刷新试试。" />)
  expect(screen.getByText('没刷出来，稍后再点刷新试试。')).toBeTruthy()
})

it('treats a stale logged-out row as not checked instead of dropped', () => {
  render(<PlatformStatusCard platformLogin={{
    boss: { status: 'logged_out' as const, checked_at: staleAt, detail: '登录过期了' },
    zhilian: { status: 'logged_in' as const, checked_at: freshAt(), detail: '' },
    '51job': { status: 'unknown' as const },
    liepin: { status: 'logged_in' as const, checked_at: freshAt(), detail: '' },
  }} />)
  // 上次启动留下的旧“掉线”不再当成事实：不显示掉线徽标、不显示旧文案。
  expect(screen.queryByText('已掉线')).toBeNull()
  expect(screen.queryByText('个平台掉线了，先重新登录再跑')).toBeNull()
  expect(screen.queryByText('登录过期了')).toBeNull()
  expect(screen.getAllByText('还没查过')).toHaveLength(2)
})

it('shows “checking” for stale rows while a check is running, fresh verdicts stay', () => {
  render(<PlatformStatusCard platformLogin={{
    boss: { status: 'logged_out' as const, checked_at: staleAt, detail: '登录过期了' },
    zhilian: { status: 'logged_out' as const, checked_at: freshAt(), detail: '登录过期了' },
    '51job': { status: 'unknown' as const },
    liepin: { status: 'logged_in' as const, checked_at: freshAt(), detail: '' },
  }} checking />)
  expect(screen.getAllByText('正在确认')).toHaveLength(2)
  // 新鲜的掉线结论在检查进行中也不闪回“正在确认”。
  expect(screen.getByText('已掉线')).toBeTruthy()
  expect(screen.getByText('1 个平台掉线了，先重新登录再跑')).toBeTruthy()
})

it('shows the failure reason in the card when the login open fails', async () => {
  // v27：后端没接通不再回退到 window.open——失败原因直接显示在卡片上。
  const openSpy = vi.spyOn(window, 'open').mockImplementation(() => null)
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('network down')))
  render(<PlatformStatusCard platformLogin={login} />)
  fireEvent.click(screen.getByRole('button', { name: '重新登录智联招聘' }))
  await waitFor(() => expect(screen.getByText('没连上程序的浏览器，请确认简历猎手还在运行，再点一次。')).toBeTruthy())
  expect(openSpy).not.toHaveBeenCalled()
})

it('打开登录页的反馈 8 秒后自动消失，不一直留在错误提示旁边（v36）', async () => {
  vi.useFakeTimers()
  try {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ ok: true, target_id: 't', browser_started: true, reused_tab: false, message: '已在工作浏览器打开。' })),
    ))
    render(<PlatformStatusCard platformLogin={login} />)
    fireEvent.click(screen.getByRole('button', { name: '重新登录智联招聘' }))
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getByText(/工作浏览器已启动，正在打开智联招聘登录页。/)).toBeTruthy()
    await act(async () => { await vi.advanceTimersByTimeAsync(8000) })
    expect(screen.queryByText(/工作浏览器已启动，正在打开智联招聘登录页。/)).toBeNull()
  } finally {
    vi.useRealTimers()
  }
})

it('该平台有了更新的检测结果，打开登录页的反馈就被取代（v36）', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(
    new Response(JSON.stringify({ ok: true, target_id: 't', browser_started: true, reused_tab: false, message: '已在工作浏览器打开。' })),
  ))
  const { rerender } = render(<PlatformStatusCard platformLogin={login} />)
  fireEvent.click(screen.getByRole('button', { name: '重新登录智联招聘' }))
  await waitFor(() => expect(screen.getByText(/工作浏览器已启动，正在打开智联招聘登录页。/)).toBeTruthy())
  // 巡检发现智联已登录（检查时间比点开时更新），反馈立刻消失，不用等 8 秒。
  rerender(<PlatformStatusCard platformLogin={{
    ...login,
    zhilian: { status: 'logged_in' as const, checked_at: new Date(Date.now() + 5000).toISOString(), detail: '已发现智联搜索框，未发现登录墙' },
  }} />)
  await waitFor(() => expect(screen.queryByText(/工作浏览器已启动，正在打开智联招聘登录页。/)).toBeNull())
})

it('任务进行中，过期的已登录行不降成“还没查过”，过期的掉线行照样过期（v54 图1）', () => {
  render(<PlatformStatusCard platformLogin={{
    boss: { status: 'logged_in' as const, checked_at: staleAt, detail: '采集完成，本轮已确认登录' },
    zhilian: { status: 'logged_out' as const, checked_at: staleAt, detail: '登录过期了' },
    '51job': { status: 'unknown' as const },
    liepin: { status: 'logged_in' as const, checked_at: freshAt(), detail: '' },
  }} taskActive />)
  expect(screen.getAllByText('已登录')).toHaveLength(2)
  expect(screen.getByText('采集完成，本轮已确认登录')).toBeTruthy()
  expect(screen.queryByText('已掉线')).toBeNull()
  expect(screen.getAllByText('还没查过')).toHaveLength(2)
})

it('点了“去登录”成功后启动登录守望，带上后端复核过的标签页 id（v55 图1）', async () => {
  const onLoginOpened = vi.fn()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(
    new Response(JSON.stringify({ ok: true, target_id: 't-9', browser_started: true, reused_tab: false, message: '已在工作浏览器打开。' })),
  ))
  render(<PlatformStatusCard platformLogin={login} onLoginOpened={onLoginOpened} />)
  fireEvent.click(screen.getByRole('button', { name: '重新登录智联招聘' }))
  await waitFor(() => expect(onLoginOpened).toHaveBeenCalledWith('zhilian', 't-9'))
})

it('守望中等登录、丢页、等满时各显示一句话，不悄悄停下（v55 图1）', () => {
  const base = { platform: 'boss' as const, targetId: 't-9', startedAt: Date.now(), until: Date.now() + 600_000 }
  const { rerender } = render(<PlatformStatusCard platformLogin={login} loginWatch={{ ...base, phase: 'waiting' }} />)
  expect(screen.getByText(/正在等你在工作浏览器里登录BOSS 直聘/)).toBeTruthy()
  rerender(<PlatformStatusCard platformLogin={login} loginWatch={{ ...base, phase: 'tab_gone' }} />)
  expect(screen.getByText(/登录页不在工作浏览器里了/)).toBeTruthy()
  expect(screen.getByText('登录页不在工作浏览器里，点下面“去登录”重新打开。')).toBeTruthy()
  rerender(<PlatformStatusCard platformLogin={login} loginWatch={{ ...base, phase: 'expired' }} />)
  expect(screen.getByText(/等了 10 分钟还没登上/)).toBeTruthy()
})

it('v66：守望等登录时，已掉线的行不显示“已掉线”，只显示“正在确认”', () => {
  // 截图里的矛盾：守望明明在等用户登录，卡片却在登录过程中宣判掉线。
  // 等登上或等满之前，这行只显示正在确认，不带旧的掉线文案和时间。
  const base = { platform: 'boss' as const, targetId: 't-9', startedAt: Date.now(), until: Date.now() + 600_000 }
  const loginOut = {
    boss: { status: 'logged_out' as const, checked_at: freshAt(), detail: 'BOSS 直聘页面停在登录页' },
    zhilian: { status: 'unknown' as const },
    '51job': { status: 'unknown' as const },
    liepin: { status: 'unknown' as const },
  }
  render(<PlatformStatusCard platformLogin={loginOut} loginWatch={{ ...base, phase: 'waiting' }} />)
  expect(screen.getByText('正在确认')).toBeTruthy()
  expect(screen.getByText('正在等你登录，登好自动变已登录。')).toBeTruthy()
  expect(screen.queryByText('已掉线')).toBeNull()
  expect(screen.queryByText('BOSS 直聘页面停在登录页')).toBeNull()
  expect(screen.queryByText(/掉线了，先重新登录再跑/)).toBeNull()
})
