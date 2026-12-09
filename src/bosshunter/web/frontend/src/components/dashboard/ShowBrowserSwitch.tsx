import { Switch } from '@/components/ui/switch'

/**
 * v68：“显示浏览器”开关 = 切换浏览器运行模式（默认关）。
 * 开 = 可见浏览器窗口，能实时看找工作、投递的过程；关 = 后台静默
 * 无窗口运行。无任务时拨一下立刻重拉生效；任务跑着时拨了记下来，
 * 等这轮任务结束再切换。登录用的浏览器不受它管（“去登录”一直是
 * 可见的）。
 */
export function ShowBrowserSwitch({
  checked,
  onChange,
  disabled,
}: {
  checked: boolean
  onChange: (checked: boolean) => void
  disabled?: boolean
}) {
  return (
    <label className="flex cursor-pointer items-center gap-2 text-xs text-muted">
      <Switch checked={checked} onChange={onChange} disabled={disabled} aria-label="显示浏览器" />
      <span>
        显示浏览器
        <span className="text-muted/70">（{checked ? '可见模式，可以看过程' : '静默模式，后台无窗口运行'}）</span>
      </span>
    </label>
  )
}
