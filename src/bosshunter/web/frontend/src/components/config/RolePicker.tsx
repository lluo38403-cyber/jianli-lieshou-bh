import { useMemo, useRef, useState } from 'react'
import { X } from 'lucide-react'
import { roleCategory, searchRolePicks, type JobRolePick } from '@/lib/jobTaxonomy'

/**
 * v55 图2/图3：想找的岗位——联想多选 + 手填关键词，合在同一个输入框里。
 *
 * v54 的“想找的岗位方向”是单独一项，下拉是文档流里的 <ul>，一展开
 * 就把下面的设置顶下去；这次把它并进原有的【想找的岗位】，单独那
 * 一项删掉（配置键 search.role_picks 不变，后端标题门/打分照旧）。
 * 一个框里两种筹码：
 * - 方向（彩色圆角筹码，全局）：输关键词后下拉联想职责明确的细分
 *   岗位，点一下加一个，可多选；选了方向后只找这些方向里的岗位。
 * - 关键词（灰色方角筹码，仅本平台）：直接输词、按回车或点“添加”，
 *   多个用逗号隔开；没选方向时按它搜，选了方向后它只做搜索种子。
 * 下拉是悬浮层（absolute + z-50），叠在下面的设置上面，不顶开文档流。
 * 下拉是内置的常用岗位表——招聘平台没有公开的类目接口，拉不到最新列表。
 */
export function RolePicker({
  keywords,
  onKeywordsChange,
  value,
  onChange,
}: {
  /** 本平台手填的关键词（per-platform search.keywords）。 */
  keywords: string[]
  onKeywordsChange: (next: string[]) => void
  /** 已选的岗位方向（全局 search.role_picks）。 */
  value: JobRolePick[]
  onChange: (next: JobRolePick[]) => void
}) {
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)
  const picked = useMemo(() => new Set(value.map(pick => pick.label)), [value])
  const suggestions = useMemo(
    () => searchRolePicks(query).filter(pick => !picked.has(pick.label)).slice(0, 8),
    [query, picked],
  )

  const addPick = (pick: JobRolePick) => {
    onChange([...value, pick])
    setQuery('')
    setOpen(false)
    inputRef.current?.focus()
  }

  const removePick = (label: string) => {
    onChange(value.filter(pick => pick.label !== label))
  }

  const commitKeywords = () => {
    // 中英文逗号、顿号、分号都能切分（与 TagsInput 同一套切分）。
    const tags = query.split(/[,，、;；]/).map(tag => tag.trim()).filter(Boolean)
    if (!tags.length) return
    onKeywordsChange([...new Set([...keywords, ...tags])])
    setQuery('')
    setOpen(false)
  }

  const removeKeyword = (index: number) => {
    onKeywordsChange(keywords.filter((_, i) => i !== index))
  }

  return (
    <div>
      <div className="flex items-start gap-2">
        <div className="relative min-w-0 flex-1">
          <div className="flex min-w-0 flex-wrap items-center gap-1.5 rounded-xl border border-card-border bg-surface px-3 py-2 focus-within:border-primary focus-within:ring-2 focus-within:ring-primary/30">
            {value.map(pick => (
              <span
                key={pick.label}
                title="岗位方向（全局）：选了之后只找这个方向里的岗位"
                className="flex items-center gap-1 rounded-full bg-primary/10 px-2.5 py-1 text-xs font-bold text-primary"
              >
                {pick.label}
                <button
                  type="button"
                  aria-label={`去掉方向${pick.label}`}
                  className="flex h-4 w-4 items-center justify-center rounded-full hover:bg-primary/20"
                  onClick={() => removePick(pick.label)}
                >
                  <X className="h-3 w-3" />
                </button>
              </span>
            ))}
            {keywords.map((keyword, index) => (
              <span
                key={`${keyword}-${index}`}
                title="关键词（仅本平台）"
                className="inline-flex items-center gap-1 rounded-md bg-secondary px-2 py-1 text-xs font-bold text-primary"
              >
                {keyword}
                <button
                  type="button"
                  aria-label={`去掉关键词${keyword}`}
                  className="text-primary/70 hover:text-primary"
                  onClick={() => removeKeyword(index)}
                >
                  <X className="h-3 w-3" />
                </button>
              </span>
            ))}
            <input
              ref={inputRef}
              value={query}
              onChange={event => {
                setQuery(event.target.value)
                setOpen(true)
              }}
              onFocus={() => setOpen(true)}
              onBlur={() => {
                // 失焦后留一点时间，让下拉里的点击先跑完再合上；没点
                // 下拉时，输的词按 TagsInput 的规矩提交成关键词。
                window.setTimeout(() => {
                  setOpen(false)
                  commitKeywords()
                }, 150)
              }}
              onKeyDown={event => {
                if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return
                if (event.key === 'Enter') {
                  event.preventDefault()
                  if (suggestions.length > 0) {
                    addPick(suggestions[0])
                  } else {
                    commitKeywords()
                  }
                } else if (event.key === 'Backspace' && !query && (keywords.length > 0 || value.length > 0)) {
                  if (keywords.length > 0) {
                    removeKeyword(keywords.length - 1)
                  } else {
                    removePick(value[value.length - 1].label)
                  }
                } else if (event.key === 'Escape') {
                  setOpen(false)
                }
              }}
              placeholder={value.length === 0 && keywords.length === 0 ? '比如：电商，会下拉出国内电商运营、跨境电商运营、电商客服…' : '继续输关键词加方向…'}
              className="min-w-[80px] flex-1 bg-transparent text-sm outline-none placeholder:text-muted"
              aria-label="想找的岗位输入"
            />
          </div>
          {open && suggestions.length > 0 && (
            <ul
              className="absolute left-0 right-0 top-full z-50 mt-1 max-h-64 overflow-auto rounded-xl border border-card-border bg-surface py-1 shadow-lg"
              role="listbox"
              aria-label="岗位方向建议"
            >
              {suggestions.map(pick => (
                <li key={pick.label}>
                  <button
                    type="button"
                    role="option"
                    aria-selected={false}
                    className="flex w-full flex-col items-start gap-0.5 px-3 py-2 text-left hover:bg-primary/5"
                    onMouseDown={event => {
                      // 用 mousedown 而不是 click：input 失焦合上之前先把选择收了。
                      event.preventDefault()
                      addPick(pick)
                    }}
                  >
                    <span className="text-sm font-bold text-foreground">
                      {pick.label}
                      <span className="ml-2 text-xs font-normal text-muted">{roleCategory(pick.label)}</span>
                    </span>
                    <span className="text-xs text-muted">{pick.keywords.join('、')}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
          {open && query.trim() && suggestions.length === 0 && (
            <p className="absolute left-0 right-0 top-full z-50 mt-1 rounded-xl border border-card-border bg-surface px-3 py-2 text-xs text-muted shadow-lg">
              没找到“{query.trim()}”对应的方向，换个词试试，或者按回车直接加成关键词。
            </p>
          )}
        </div>
        <button
          type="button"
          onClick={commitKeywords}
          disabled={!query.trim()}
          className="mt-1 h-9 shrink-0 rounded-md border border-card-border bg-surface px-3 text-xs font-bold text-primary hover:border-primary/40 disabled:cursor-not-allowed disabled:opacity-45"
        >
          添加
        </button>
      </div>
      <p className="mt-1 text-xs text-muted">
        {value.length === 0
          ? '没选方向时按关键词搜，搜得宽；下拉里选了方向后只找这些方向里的岗位，比如“电商财务”就不会再混进来了。'
          : `已选 ${value.length} 个方向（全局）${keywords.length > 0 ? `、${keywords.length} 个关键词（仅本平台）` : ''}：搜岗和打分只认这些方向里的岗位。`}
      </p>
    </div>
  )
}
