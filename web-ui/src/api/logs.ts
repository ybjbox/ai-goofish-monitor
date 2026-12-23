import { http } from '@/lib/http'

export async function getLogs(fromPos: number = 0, taskId?: number | null): Promise<{ new_content: string; new_pos: number }> {
  const params: Record<string, number> = { from_pos: fromPos }
  if (taskId !== null && taskId !== undefined) {
    params.task_id = taskId
  }
  return await http('/api/logs', { params })
}

export async function clearLogs(taskId?: number | null): Promise<void> {
  const params: Record<string, number> = {}
  if (taskId !== null && taskId !== undefined) {
    params.task_id = taskId
  }
  await http('/api/logs', { method: 'DELETE', params })
}

export interface LogProgressSummary {
  task_id: number
  task_name: string
  has_log: boolean
  stage: 'queued' | 'starting' | 'scraping' | 'analyzing' | 'completed' | 'risk_blocked' | 'stopped' | 'idle'
  stage_label: string
  is_running: boolean
  is_queued: boolean
  queue_position: number | null
  started_at: string | null
  ended_at: string | null
  elapsed_seconds: number
  current_page: number
  max_pages: number
  scanned: number
  skipped_existing: number
  skipped_prefilter: number
  price_drops: number
  new_items: number
  item_limit: number
  hit_item_limit: boolean
  has_structured_ai: boolean
  has_battle_report: boolean
  ai_submitted: number
  ai_completed: number
  ai_recommended: number
  ai_rejected: number
  ai_failed: number
  ai_pending: number
  risk_blocked: boolean
}

export async function getLogSummary(taskId: number): Promise<LogProgressSummary> {
  return await http('/api/logs/summary', { params: { task_id: taskId } })
}

export async function getLogTail(
  taskId: number,
  offsetLines: number = 0,
  limitLines: number = 50
): Promise<{ content: string; has_more: boolean; next_offset: number; new_pos: number }> {
  return await http('/api/logs/tail', {
    params: {
      task_id: taskId,
      offset_lines: offsetLines,
      limit_lines: limitLines,
    },
  })
}
