import { http } from '@/lib/http'

export interface RatePreset {
  id: number
  name: string
  rpm: number
  tpm: number
  concurrency: number
  max_images: number
  retry_base_delay: number
  daily_limit: number
  is_builtin: boolean
}

export interface RateSettings {
  rpm: number
  tpm: number
  concurrency: number
  max_images: number
  retry_base_delay: number
  daily_limit: number
  queue_timeout_seconds: number
  active_preset_id: number | null
  fallback_to_env?: boolean
  slim_ai_payload?: boolean
  task_queue_enabled?: boolean
  max_concurrent_tasks?: number
  task_cooldown_min_seconds?: number
  task_cooldown_max_seconds?: number
  cron_jitter_seconds?: number
  max_items_per_run?: number
  price_drop_reeval_enabled?: boolean
  price_drop_min_amount?: number
  price_drop_min_percent?: number
  auto_reanalyze_enabled?: boolean
  auto_reanalyze_interval_minutes?: number
  auto_reanalyze_max_retries?: number
  auto_reanalyze_batch_limit?: number
  snapshot_auto_cleanup_enabled?: boolean
  snapshot_retention_days?: number
  log_auto_trim_enabled?: boolean
  log_max_size_mb?: number
  auto_reanalyze_status?: {
    sweeping: boolean
    last_run_at: string | null
    last_selected: number
    last_succeeded: number
    last_still_failed: number
    last_notified: number
    last_summary: string
  }
  today_count?: number
}

export interface ExcludeKeywordsRule {
  filename: string
  task_name: string
  enabled: boolean
  keywords: string[]
  include_enabled: boolean
  include_keywords: string[]
  updated_at?: string | null
}

export interface IncludeWhitelistRecommendation {
  keywords: string[]
  blocked_unrecommended: number
  missed_recommended: number
  safe_default: boolean
  sample_blocked_titles: string[]
}

export interface ExcludeKeywordSuggestion {
  keyword: string
  reason: string
  category: string
  unrecommended_hits: number
  recommended_hits: number
  safe_default: boolean
  sample_titles: string[]
}

export interface ExcludeKeywordSuggestResponse {
  filename: string
  task_name: string
  model_used?: string
  analyzed_count: number
  unrecommended_count: number
  recommended_count: number
  remaining_unblocked_count?: number
  existing_keywords: string[]
  existing_include_keywords?: string[]
  suggestions: ExcludeKeywordSuggestion[]
  include_recommendation?: IncludeWhitelistRecommendation | null
  message?: string
}

export interface ReanalyzeStatus {
  filename: string
  running: boolean
  stop_requested: boolean
  status: 'idle' | 'running' | 'completed' | 'stopped' | 'failed'
  total: number
  done: number
  succeeded: number
  still_failed: number
  notified: number
  remaining_failed: number
  current_title?: string
  started_at?: string | null
  finished_at?: string | null
  message?: string
  already_running?: boolean
}

export interface AiModel {
  id: number
  name: string
  base_url: string
  model: string
  preset_id: number | null
  priority: number
  enabled: boolean
  cooldown_until: number
  api_key_set: boolean
  today_count?: number
}

const json = (method: string, body?: unknown) => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: body === undefined ? undefined : JSON.stringify(body),
})

export const getRateSettings = (): Promise<RateSettings> => http('/api/ai-rate/settings')
export const updateRateSettings = (data: Partial<RateSettings>) =>
  http('/api/ai-rate/settings', json('PUT', data))
export const listPresets = async (): Promise<RatePreset[]> =>
  (await http('/api/ai-rate/presets')).presets
export const createPreset = (data: Omit<RatePreset, 'id' | 'is_builtin'>) =>
  http('/api/ai-rate/presets', json('POST', data))
export const updatePreset = (id: number, data: Omit<RatePreset, 'id' | 'is_builtin'>) =>
  http(`/api/ai-rate/presets/${id}`, json('PUT', data))
export const deletePreset = (id: number) => http(`/api/ai-rate/presets/${id}`, json('DELETE'))
export const resetBuiltinPresets = async (): Promise<RatePreset[]> =>
  (await http('/api/ai-rate/presets/reset-builtins', json('POST'))).presets
export const applyPreset = (id: number) => http(`/api/ai-rate/apply/${id}`, json('POST'))

export const listAiModels = async (): Promise<AiModel[]> =>
  (await http('/api/ai-rate/models')).models
export const createAiModel = (data: Record<string, unknown>) =>
  http('/api/ai-rate/models', json('POST', data))
export const updateAiModel = (id: number, data: Record<string, unknown>) =>
  http(`/api/ai-rate/models/${id}`, json('PUT', data))
export const deleteAiModel = (id: number) => http(`/api/ai-rate/models/${id}`, json('DELETE'))
export const reorderAiModels = (orderedIds: number[]) =>
  http('/api/ai-rate/models/reorder', json('POST', { ordered_ids: orderedIds }))
export const fetchProviderModels = async (
  baseUrl: string,
  apiKey: string,
  options?: { modelId?: number; useEnvKey?: boolean },
): Promise<string[]> =>
  (
    await http(
      '/api/ai-rate/fetch-models',
      json('POST', {
        base_url: baseUrl,
        api_key: apiKey,
        model_id: options?.modelId,
        use_env_key: options?.useEnvKey ?? false,
      }),
    )
  ).models

export const testAiModel = (payload: {
  model_id?: number
  base_url?: string
  api_key?: string
  model?: string
}): Promise<{ success: boolean; message: string; response?: string }> =>
  http('/api/ai-rate/models/test', json('POST', payload))

export const getFailedCount = async (filename: string): Promise<number> =>
  (await http(`/api/results/${filename}/failed-count`)).failed_count
export const startReanalyzeBackground = (
  filename: string,
  limit = 200,
): Promise<ReanalyzeStatus> =>
  http(`/api/results/${filename}/reanalyze?limit=${limit}&background=true`, json('POST'))
export const getReanalyzeStatus = (filename: string): Promise<ReanalyzeStatus> =>
  http(`/api/results/${filename}/reanalyze/status`)
export const stopReanalyzeBackground = (filename: string): Promise<ReanalyzeStatus> =>
  http(`/api/results/${filename}/reanalyze/stop`, json('POST'))

export const getExcludeKeywords = (filename: string): Promise<ExcludeKeywordsRule> =>
  http(`/api/results/${filename}/exclude-keywords`)

export const saveExcludeKeywords = (
  filename: string,
  keywords: string[],
  enabled: boolean,
  options?: { includeKeywords?: string[]; includeEnabled?: boolean },
): Promise<ExcludeKeywordsRule> =>
  http(
    `/api/results/${filename}/exclude-keywords`,
    json('PUT', {
      keywords,
      enabled,
      ...(options?.includeKeywords !== undefined ? { include_keywords: options.includeKeywords } : {}),
      ...(options?.includeEnabled !== undefined ? { include_enabled: options.includeEnabled } : {}),
    }),
  )

export const suggestExcludeKeywords = (
  filename: string,
  maxItems = 500,
): Promise<ExcludeKeywordSuggestResponse> =>
  http(`/api/results/${filename}/exclude-keywords/suggest?max_items=${maxItems}`, json('POST'))

export interface CleanupPreviewItem {
  row_id: number
  item_id: string
  result_filename: string
  task_name: string
  title: string
  price_display: string
  crawl_time: string
  is_recommended: boolean
  reason_tag: string
}

export interface StorageMaintenanceStatus {
  running: boolean
  last_run_at: string | null
  last_snapshots_deleted: number
  last_compacted: boolean
  last_saved_mb: number
  last_logs_trimmed: number
  last_logs_reclaimed_mb: number
  last_summary: string
}

export interface DbStats {
  db_path: string
  file_size_mb: number
  wal_size_mb: number
  used_size_mb: number
  reclaimable_mb: number
  result_items_count: number
  recommended_count: number
  price_snapshots_count: number
  snapshots_size_mb?: number | null
  logs_total_mb?: number
  logs_file_count?: number
  maintenance_status?: StorageMaintenanceStatus
}

export interface DbCompactResult {
  before_mb: number
  after_mb: number
  saved_mb: number
  stats: DbStats
}

export interface ExcludeCleanupPreviewResponse {
  filename: string
  task_name: string
  keywords_used: string[]
  total_matched: number
  recommended_matched: number
  items: CleanupPreviewItem[]
}

export interface AgeCleanupPreviewResponse {
  days: number
  cutoff: string
  include_recommended: boolean
  total_matched: number
  preview_count: number
  recommended_matched: number
  items: CleanupPreviewItem[]
}

export const getDbStats = (): Promise<DbStats> => http('/api/db/stats')

export const compactDatabase = (): Promise<DbCompactResult> =>
  http('/api/db/compact', json('POST'))

export const cleanupOldSnapshots = (
  days: number,
  compactAfter = true,
): Promise<{
  keep_days: number
  cutoff: string
  deleted_count: number
  compacted: boolean
  compact_info?: DbCompactResult | null
  stats: DbStats
}> =>
  http('/api/db/cleanup/snapshots', json('POST', { days, compact_after: compactAfter }))

export const trimTaskLogs = (
  maxMb = 5,
  keepMb = 2,
): Promise<{
  trimmed_files: { file: string; before_mb: number; after_mb: number }[]
  trimmed_count: number
  reclaimed_mb: number
  stats: DbStats
}> =>
  http('/api/db/cleanup/trim-logs', json('POST', { max_mb: maxMb, keep_mb: keepMb }))

export const previewCleanupByExclude = (
  filename: string,
  payload?: {
    keywords?: string[]
    exclude_enabled?: boolean
    include_keywords?: string[]
    include_enabled?: boolean
  },
): Promise<ExcludeCleanupPreviewResponse> =>
  http(
    `/api/results/${filename}/exclude-keywords/preview-cleanup`,
    json('POST', payload ?? {}),
  )

export const previewCleanupByAge = (payload: {
  days: number
  include_recommended?: boolean
  filename?: string | null
  limit?: number
}): Promise<AgeCleanupPreviewResponse> =>
  http('/api/db/cleanup/preview-by-age', json('POST', payload))

export const deleteResultItemsByIds = (
  rowIds: number[],
  compactAfter = false,
): Promise<{
  deleted_count: number
  compacted: boolean
  compact_info?: DbCompactResult | null
  stats: DbStats
}> =>
  http('/api/db/cleanup/delete-ids', json('POST', { row_ids: rowIds, compact_after: compactAfter }))

export const reanalyzeSingleItem = (
  filename: string,
  itemId: string,
): Promise<{
  filename: string
  item_id: string
  status: string
  is_recommended: boolean
  reason: string
  notified: boolean
}> => http(`/api/results/${filename}/items/${encodeURIComponent(itemId)}/reanalyze`, json('POST'))

export const deleteSingleResultItem = (
  filename: string,
  itemId: string,
): Promise<{ message: string; item_id: string }> =>
  http(`/api/results/${filename}/items/${encodeURIComponent(itemId)}`, json('DELETE'))

export const checkItemLiveStatus = (
  filename: string,
  itemId: string,
): Promise<{
  filename: string
  item_id: string
  detected: string
  status: string
  updated: boolean
  message: string
  checked_at?: string
}> => http(`/api/results/${filename}/items/${encodeURIComponent(itemId)}/check-status`, json('POST'))

export const updateSingleItemStatus = (
  filename: string,
  itemId: string,
  status: 'active' | 'sold' | 'expired' | 'hidden',
): Promise<{ filename: string; item_id: string; status: string; checked_at: string }> =>
  http(`/api/results/${filename}/items/${encodeURIComponent(itemId)}/status`, json('PATCH', { status }))

export const unpauseTaskGuard = (
  taskId: number,
): Promise<{ message: string }> => http(`/api/tasks/${taskId}/unpause`, json('POST'))
