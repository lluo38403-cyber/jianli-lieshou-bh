import { Switch } from '@/components/ui/switch'

/**
 * v59 图3：恢复的“显示浏览器”开关（默认关）。
 * 开了能看到找工作、投递的浏览器窗口、看过程；关了就隐藏回后台
 * 静默运行。开关是活的：拨一下立刻按新值显/隐正在跑的窗口，不用
 * 等任务重开。登录用的浏览器不受它管（“去登录”一直是可见的）。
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
        <span className="text-muted/70">（{checked ? '正在显示，可以看过程' : '默认隐藏，后台静默运行'}）</span>
      </span>
    </label>
  )
}
