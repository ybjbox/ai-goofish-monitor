/**
 * 定时任务 Cron 与大白话中文配置互转工具（fork 新增模块）。
 * 底层仍保存标准 5 段 Cron 表达式，100% 兼容后端调度器。
 */

export type SimpleScheduleKind = 'manual' | 'interval_hours' | 'interval_minutes' | 'daily' | 'custom'

export interface SimpleScheduleState {
  kind: SimpleScheduleKind
  everyHours: number
  atMinute: number
  everyMinutes: number
  dailyHours: number[]
  dailyMinute: number
}

const pad2 = (n: number) => String(Math.max(0, Math.min(59, Math.floor(n)))).padStart(2, '0')

export function pickRandomStaggerMinute(): number {
  const pool: number[] = []
  for (let m = 3; m <= 57; m += 1) {
    if (m % 15 === 0) continue
    pool.push(m)
  }
  return pool[Math.floor(Math.random() * pool.length)] ?? 7
}

export function parseCronToSimple(cron: string | null | undefined): SimpleScheduleState {
  const raw = String(cron || '').trim()
  const base: SimpleScheduleState = {
    kind: 'manual',
    everyHours: 2,
    atMinute: 7,
    everyMinutes: 30,
    dailyHours: [9, 20],
    dailyMinute: 10,
  }
  if (!raw) return base

  const parts = raw.split(/\s+/)
  if (parts.length !== 5) {
    return { ...base, kind: 'custom' }
  }
  const [minPart = '', hourPart = '', dom = '', mon = '', dow = ''] = parts
  if (dom !== '*' || mon !== '*' || dow !== '*') {
    return { ...base, kind: 'custom' }
  }

  // */N * * * *  每隔 N 分钟
  const everyMinMatch = minPart.match(/^\*\/(\d+)$/)
  if (everyMinMatch && hourPart === '*') {
    const step = Number(everyMinMatch[1])
    if (step >= 1 && step <= 59) {
      return { ...base, kind: 'interval_minutes', everyMinutes: step }
    }
  }

  // M * * * *  每小时第 M 分
  if (/^\d+$/.test(minPart) && hourPart === '*') {
    const m = Number(minPart)
    if (m >= 0 && m <= 59) {
      return { ...base, kind: 'interval_hours', everyHours: 1, atMinute: m }
    }
  }

  // M */H * * *  每 H 小时第 M 分
  const everyHourMatch = hourPart.match(/^\*\/(\d+)$/)
  if (/^\d+$/.test(minPart) && everyHourMatch) {
    const m = Number(minPart)
    const h = Number(everyHourMatch[1])
    if (m >= 0 && m <= 59 && h >= 1 && h <= 23) {
      return { ...base, kind: 'interval_hours', everyHours: h, atMinute: m }
    }
  }

  // M H1,H2 * * *  每天固定小时
  if (/^\d+$/.test(minPart) && /^\d+(,\d+)*$/.test(hourPart)) {
    const m = Number(minPart)
    const hours = Array.from(new Set(hourPart.split(',').map(Number)))
      .filter((h) => h >= 0 && h <= 23)
      .sort((a, b) => a - b)
    if (m >= 0 && m <= 59 && hours.length > 0) {
      return { ...base, kind: 'daily', dailyHours: hours, dailyMinute: m }
    }
  }

  return { ...base, kind: 'custom' }
}

export function buildSimpleCron(state: SimpleScheduleState): string {
  if (state.kind === 'manual') return ''
  if (state.kind === 'interval_minutes') {
    const step = Math.max(5, Math.min(59, Math.floor(state.everyMinutes || 30)))
    return `*/${step} * * * *`
  }
  if (state.kind === 'interval_hours') {
    const h = Math.max(1, Math.min(23, Math.floor(state.everyHours || 2)))
    const m = Math.max(0, Math.min(59, Math.floor(state.atMinute || 0)))
    return h === 1 ? `${m} * * * *` : `${m} */${h} * * *`
  }
  if (state.kind === 'daily') {
    const m = Math.max(0, Math.min(59, Math.floor(state.dailyMinute || 0)))
    const hours = Array.from(new Set(state.dailyHours.map((h) => Math.max(0, Math.min(23, Math.floor(h))))))
      .sort((a, b) => a - b)
    const safeHours = hours.length ? hours : [9]
    return `${m} ${safeHours.join(',')} * * *`
  }
  return ''
}

export function describeCron(cron: string | null | undefined): string {
  const raw = String(cron || '').trim()
  if (!raw) return '仅手动运行'

  const parts = raw.split(/\s+/)
  if (parts.length !== 5) return raw
  const [minPart = '', hourPart = '', dom = '', mon = '', dow = ''] = parts

  // 工作日 / 周末常见写法
  if (dom === '*' && mon === '*' && /^\d+$/.test(minPart) && /^\d+$/.test(hourPart)) {
    const hhmm = `${pad2(Number(hourPart))}:${pad2(Number(minPart))}`
    if (dow === '1-5') return `工作日 ${hhmm}`
    if (dow === '6,0' || dow === '0,6') return `周末 ${hhmm}`
  }

  const parsed = parseCronToSimple(raw)
  if (parsed.kind === 'interval_minutes') {
    return `每 ${parsed.everyMinutes} 分钟`
  }
  if (parsed.kind === 'interval_hours') {
    const suffix = parsed.atMinute === 0 ? '整点' : `${pad2(parsed.atMinute)}分`
    return parsed.everyHours === 1 ? `每小时 (${suffix})` : `每 ${parsed.everyHours} 小时 (${suffix})`
  }
  if (parsed.kind === 'daily') {
    const times = parsed.dailyHours.map((h) => `${pad2(h)}:${pad2(parsed.dailyMinute)}`)
    if (times.length <= 3) return `每天 ${times.join('、')}`
    return `每天 ${times.slice(0, 2).join('、')} 等 ${times.length} 次`
  }
  return raw
}
