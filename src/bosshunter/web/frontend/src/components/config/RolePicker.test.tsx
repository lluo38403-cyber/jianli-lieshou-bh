import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { RolePicker } from './RolePicker'

afterEach(cleanup)

// v55：方向选择器并进【想找的岗位】——同一个框里既能下拉选方向，
// 也能直接输关键词；下拉是悬浮层，不顶开下面的设置。
const renderPicker = (overrides: Record<string, unknown> = {}) => {
  const props = {
    keywords: [] as string[],
    onKeywordsChange: vi.fn(),
    value: [] as { label: string; keywords: string[] }[],
    onChange: vi.fn(),
    ...overrides,
  }
  render(<RolePicker {...props} />)
  return props
}

describe('RolePicker', () => {
  it('suggests duty-distinct roles when typing a broad keyword', () => {
    renderPicker()
    const input = screen.getByLabelText('想找的岗位输入')
    fireEvent.change(input, { target: { value: '电商' } })
    expect(screen.getByText('国内电商运营')).toBeTruthy()
    expect(screen.getByText('跨境电商运营')).toBeTruthy()
    expect(screen.getByText('电商客服')).toBeTruthy()
    expect(screen.getByText('电商美工')).toBeTruthy()
  })

  it('renders the suggestion dropdown as a floating layer, not in-flow', () => {
    renderPicker()
    const input = screen.getByLabelText('想找的岗位输入')
    fireEvent.change(input, { target: { value: '电商' } })
    const listbox = screen.getByRole('listbox')
    // 悬浮层：absolute + z-50，叠在下面的设置上面，不占文档流。
    expect(listbox.className).toContain('absolute')
    expect(listbox.className).toContain('z-50')
  })

  it('adds a picked role as a chip and removes it with the × button', () => {
    const { onChange } = renderPicker()
    const input = screen.getByLabelText('想找的岗位输入')
    fireEvent.change(input, { target: { value: '电商' } })
    fireEvent.mouseDown(screen.getByText('国内电商运营'))
    expect(onChange).toHaveBeenCalledTimes(1)
    const added = onChange.mock.calls[0][0]
    expect(added).toHaveLength(1)
    expect(added[0].label).toBe('国内电商运营')
    expect(added[0].keywords).toContain('淘宝运营')

    const onRemove = vi.fn()
    renderPicker({ value: added, onChange: onRemove })
    fireEvent.click(screen.getByLabelText('去掉方向国内电商运营'))
    expect(onRemove).toHaveBeenCalledWith([])
  })

  it('does not suggest a role that is already picked', () => {
    renderPicker({ value: [{ label: '国内电商运营', keywords: ['淘宝运营'] }] })
    const input = screen.getByLabelText('想找的岗位输入')
    fireEvent.change(input, { target: { value: '电商' } })
    const listbox = screen.getByRole('listbox')
    expect(within(listbox).queryByText('国内电商运营')).toBeNull()
    expect(within(listbox).getByText('跨境电商运营')).toBeTruthy()
  })

  it('shows a hint when nothing matches', () => {
    renderPicker()
    const input = screen.getByLabelText('想找的岗位输入')
    fireEvent.change(input, { target: { value: '不存在的岗位xyz' } })
    expect(screen.getByText(/没找到/)).toBeTruthy()
    // v56 图1：提示里不再举“电商财务”的例子。
    expect(screen.getByText(/只找这些方向里的岗位/)).toBeTruthy()
    expect(screen.queryByText(/电商财务/)).toBeNull()
  })

  it('adds typed text as a keyword on Enter when there is no suggestion', () => {
    const { onKeywordsChange } = renderPicker()
    const input = screen.getByLabelText('想找的岗位输入')
    fireEvent.change(input, { target: { value: '不存在的岗位xyz' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(onKeywordsChange).toHaveBeenCalledWith(['不存在的岗位xyz'])
  })

  it('adds typed text as a keyword with the 添加 button', () => {
    const { onKeywordsChange } = renderPicker()
    const input = screen.getByLabelText('想找的岗位输入')
    fireEvent.change(input, { target: { value: '人力' } })
    fireEvent.click(screen.getByRole('button', { name: '添加' }))
    expect(onKeywordsChange).toHaveBeenCalledWith(['人力'])
  })

  it('removes a keyword chip with its × button', () => {
    const { onKeywordsChange } = renderPicker({ keywords: ['人力', '运营'] })
    fireEvent.click(screen.getByLabelText('去掉关键词人力'))
    expect(onKeywordsChange).toHaveBeenCalledWith(['运营'])
  })

  it('renders a duplicated direction only once (v59 图1)', () => {
    renderPicker({
      value: [
        { label: '国内电商运营', keywords: ['淘宝运营'] },
        { label: '国内电商运营', keywords: ['天猫运营'] },
        { label: '仓库管理员', keywords: ['仓库文员'] },
      ],
    })
    expect(screen.getAllByText('国内电商运营')).toHaveLength(1)
    expect(screen.getAllByText('仓库管理员')).toHaveLength(1)
  })

  it('does not render a keyword that duplicates a direction label (v59 图1)', () => {
    renderPicker({
      value: [{ label: '国内电商运营', keywords: ['淘宝运营'] }],
      keywords: ['国内电商运营', '仓库文员', '仓库文员'],
    })
    expect(screen.getAllByText('国内电商运营')).toHaveLength(1)
    expect(screen.getAllByText('仓库文员')).toHaveLength(1)
  })

  it('counts only the deduplicated chips (v59 图1)', () => {
    renderPicker({
      value: [
        { label: '国内电商运营', keywords: ['淘宝运营'] },
        { label: '国内电商运营', keywords: ['天猫运营'] },
        { label: '跨境电商运营', keywords: ['亚马逊运营'] },
        { label: '仓库管理员', keywords: ['仓库文员'] },
        { label: '物流专员', keywords: ['物流跟单'] },
      ],
      keywords: ['国内电商运营', '跨境电商运营', '仓库管理员', '物流专员', '仓库文员'],
    })
    expect(screen.getByText('已选 4 个方向（全局）、1 个关键词（仅本平台）：搜岗和打分只认这些方向里的岗位。')).toBeTruthy()
  })

  it('does not add a direction that is already picked (v59 图1)', () => {
    const { onChange } = renderPicker({
      value: [{ label: '国内电商运营', keywords: ['淘宝运营'] }],
    })
    const input = screen.getByLabelText('想找的岗位输入')
    fireEvent.change(input, { target: { value: '国内电商运营' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(onChange).not.toHaveBeenCalled()
  })
})
