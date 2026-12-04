import { useCallback, useEffect, useState } from 'react'
import type { Job } from '@/hooks/useDashboard'
import { hasInvalidSalaryRange, useDebouncedValue, type JobFilters } from '@/lib/jobFilters'

interface JobSearchResponse {
  items: Job[]
  total: number
  all_total: number
  /** v62：今日已投出（后端 count_sent_today，本地自然日、去重）。 */
  sent_today?: number
  city_options?: string[]
  limit: number
  offset: number
}

export type JobSortKey = 'salary' | 'education' | 'score' | 'status' | 'hr_active' | 'created_at' | 'updated_at'
export type JobSortOrder = 'asc' | 'desc'

export interface JobSearchOptions {
  /** 只查已投出岗位（后端 applied_only=1）：投递跟进页用；不传就是找工作页，查不到已投出岗位。 */
  appliedOnly?: boolean
  /** 轮询间隔毫秒，默认 5000；跟进页用 2000，让刚投出的岗位更快出现。 */
  pollIntervalMs?: number
}

/** 列表与“选中全部岗位”共用同一套筛选参数拼法：ID 接口不带 limit/offset。 */
export function buildJobSearchParams(
  filters: JobFilters,
  sortBy: JobSortKey = 'created_at',
  sortOrder: JobSortOrder = 'desc',
  options: JobSearchOptions & { query?: string; limit?: number; offset?: number } = {},
): URLSearchParams {
  const params = new URLSearchParams()
  if (options.limit !== undefined) params.set('limit', String(options.limit))
  if (options.offset !== undefined) params.set('offset', String(options.offset))
  const query = (options.query ?? filters.query ?? '').trim()
  if (query) params.set('q', query)
  if (filters.minScore) params.set('min_score', filters.minScore)
  if (filters.salaryMin) params.set('salary_min', filters.salaryMin)
  if (filters.salaryMax) params.set('salary_max', filters.salaryMax)
  filters.status.forEach(value => params.append('status', value))
  if (filters.createdWithin) params.set('created_within', filters.createdWithin)
  filters.sourcePlatform.forEach(value => params.append('source_platform', value))
  filters.city.forEach(value => params.append('city', value))
  filters.education.forEach(value => params.append('education', value))
  filters.recruitmentType.forEach(value => params.append('recruitment_type', value))
  params.set('sort_by', sortBy)
  params.set('sort_order', sortOrder)
  if (options.appliedOnly) params.set('applied_only', '1')
  return params
}

export function useJobSearch(
  filters: JobFilters,
  page: number,
  pageSize: number,
  sortBy: JobSortKey = 'created_at',
  sortOrder: JobSortOrder = 'desc',
  options: JobSearchOptions = {},
) {
  const { appliedOnly = false, pollIntervalMs = 5000 } = options
  const debouncedQuery = useDebouncedValue(filters.query, 250)
  const [items, setItems] = useState<Job[]>([])
  const [total, setTotal] = useState(0)
  const [allTotal, setAllTotal] = useState(0)
  const [sentToday, setSentToday] = useState(0)
  const [cityOptions, setCityOptions] = useState<string[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [lastRefreshedAt, setLastRefreshedAt] = useState<Date | null>(null)
  const [revision, setRevision] = useState(0)
  const refresh = useCallback(() => setRevision(value => value + 1), [])

  useEffect(() => {
    if (hasInvalidSalaryRange(filters)) {
      setItems([])
      setTotal(0)
      setLoading(false)
      setError('')
      return
    }

    const params = buildJobSearchParams(filters, sortBy, sortOrder, {
      query: debouncedQuery,
      limit: pageSize,
      offset: page * pageSize,
      appliedOnly,
    })

    let disposed = false
    let activeController: AbortController | null = null
    const load = async (background = false) => {
      if (activeController) return
      const controller = new AbortController()
      activeController = controller
      const timeout = window.setTimeout(() => controller.abort(), 15000)
      if (!background) setLoading(true)
      try {
        const response = await fetch(`/api/jobs/search?${params.toString()}`, { cache: 'no-store', signal: controller.signal })
        const data: JobSearchResponse & { error?: string } = await response.json()
        if (!response.ok) throw new Error(data.error || '岗位筛选失败')
        if (disposed || controller.signal.aborted) return
        setItems(data.items)
        setTotal(data.total)
        setAllTotal(data.all_total)
        setSentToday(typeof data.sent_today === 'number' ? data.sent_today : 0)
        setCityOptions(data.city_options || [])
        setLastRefreshedAt(new Date())
        setError('')
      } catch (cause) {
        if (!disposed) setError(controller.signal.aborted ? '岗位刷新超时，将自动重试。' : cause instanceof Error ? cause.message : '岗位筛选失败')
      } finally {
        window.clearTimeout(timeout)
        activeController = null
        if (!disposed) setLoading(false)
      }
    }

    void load()
    // Refresh in place: background updates must keep the table, selection and page visible.
    const timer = window.setInterval(() => void load(true), pollIntervalMs)
    const refreshOnFocus = () => { void load(true) }
    const refreshWhenVisible = () => {
      if (document.visibilityState === 'visible') void load(true)
    }
    window.addEventListener('focus', refreshOnFocus)
    document.addEventListener('visibilitychange', refreshWhenVisible)
    return () => {
      disposed = true
      window.clearInterval(timer)
      activeController?.abort()
      window.removeEventListener('focus', refreshOnFocus)
      document.removeEventListener('visibilitychange', refreshWhenVisible)
    }
  }, [debouncedQuery, filters.minScore, filters.salaryMin, filters.salaryMax, filters.status, filters.createdWithin, filters.sourcePlatform, filters.city, filters.education, filters.recruitmentType, page, pageSize, sortBy, sortOrder, revision, appliedOnly, pollIntervalMs])

  return { items, total, allTotal, sentToday, cityOptions, loading, error, lastRefreshedAt, refresh }
}
