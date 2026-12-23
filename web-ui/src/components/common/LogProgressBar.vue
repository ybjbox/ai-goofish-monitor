<script setup lang="ts">
import { computed } from 'vue'
import type { LogProgressSummary } from '@/api/logs'

const props = defineProps<{
  summary: LogProgressSummary | null
}>()

const elapsedText = computed(() => {
  const total = props.summary?.elapsed_seconds ?? 0
  if (total <= 0) return '00:00'
  const hrs = Math.floor(total / 3600)
  const mins = Math.floor((total % 3600) / 60)
  const secs = total % 60
  const mm = String(mins).padStart(2, '0')
  const ss = String(secs).padStart(2, '0')
  return hrs > 0 ? `${hrs}:${mm}:${ss}` : `${mm}:${ss}`
})

const stageBadgeClass = computed(() => {
  switch (props.summary?.stage) {
    case 'scraping':
    case 'analyzing':
    case 'starting':
      return 'bg-blue-100 text-blue-700 border-blue-200'
    case 'completed':
      return 'bg-emerald-100 text-emerald-700 border-emerald-200'
    case 'risk_blocked':
      return 'bg-red-100 text-red-700 border-red-200'
    case 'queued':
      return 'bg-amber-100 text-amber-800 border-amber-200'
    default:
      return 'bg-slate-100 text-slate-600 border-slate-200'
  }
})

const scrapePercent = computed(() => {
  const s = props.summary
  if (!s) return 0
  if (s.stage === 'completed' || s.hit_item_limit) return 100
  if (s.item_limit > 0 && s.new_items > 0) {
    return Math.min(100, Math.round((s.new_items / s.item_limit) * 100))
  }
  if (s.max_pages > 0 && s.current_page > 0) {
    return Math.min(100, Math.round((s.current_page / s.max_pages) * 100))
  }
  return 0
})

const aiPercent = computed(() => {
  const s = props.summary
  if (!s) return 0
  if (s.ai_submitted <= 0) return s.stage === 'completed' ? 100 : 0
  return Math.min(100, Math.round((s.ai_completed / s.ai_submitted) * 100))
})
</script>

<template>
  <div v-if="summary && (summary.has_log || summary.is_running || summary.is_queued)" class="app-surface p-3.5 space-y-3">
    <!-- 顶行：当前阶段、开始时间、耗时 -->
    <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
      <div class="flex flex-wrap items-center gap-2">
        <span
          class="inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 font-medium"
          :class="stageBadgeClass"
        >
          <span
            v-if="summary.is_running"
            class="h-1.5 w-1.5 rounded-full bg-blue-600 animate-pulse"
          />
          {{ summary.stage_label }}
        </span>
        <span
          v-if="summary.hit_item_limit"
          class="rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-amber-800"
        >
          已达单次防风控上限收手
        </span>
        <span v-if="summary.started_at" class="text-gray-500">
          本轮启动：{{ summary.started_at }}
        </span>
      </div>
      <div class="flex items-center gap-3 text-gray-500">
        <span>本轮耗时：<strong class="text-gray-800">{{ elapsedText }}</strong></span>
      </div>
    </div>

    <!-- 双进度卡片：左抓取 / 右 AI 分析 -->
    <div class="grid gap-3 md:grid-cols-2">
      <!-- 抓取进度 -->
      <div class="rounded-lg border bg-slate-50/70 p-2.5 space-y-1.5">
        <div class="flex items-center justify-between text-xs">
          <span class="font-medium text-gray-800">
            抓取进度
            <span class="font-normal text-gray-500">
              （第 {{ summary.current_page }}/{{ summary.max_pages || '?' }} 页）
            </span>
          </span>
          <span class="font-semibold text-blue-700">
            新抓详情 {{ summary.new_items }}<template v-if="summary.item_limit > 0">/{{ summary.item_limit }}</template> 条
          </span>
        </div>
        <div class="h-1.5 w-full overflow-hidden rounded-full bg-slate-200">
          <div
            class="h-full rounded-full transition-all duration-300"
            :class="summary.risk_blocked ? 'bg-red-500' : 'bg-blue-500'"
            :style="{ width: `${scrapePercent}%` }"
          />
        </div>
        <div class="flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-gray-600">
          <span>扫描 <strong>{{ summary.scanned }}</strong> 条</span>
          <span>已存在跳过 <strong>{{ summary.skipped_existing }}</strong></span>
          <span>前置过滤拦掉 <strong class="text-amber-700">{{ summary.skipped_prefilter }}</strong></span>
          <span v-if="summary.price_drops > 0" class="text-blue-700">
            降价重评 <strong>{{ summary.price_drops }}</strong>
          </span>
        </div>
      </div>

      <!-- AI 分析进度 -->
      <div class="rounded-lg border bg-slate-50/70 p-2.5 space-y-1.5">
        <div class="flex items-center justify-between text-xs">
          <span class="font-medium text-gray-800">AI 分析进度</span>
          <span class="font-semibold text-emerald-700">
            已完成 {{ summary.ai_completed }}/{{ summary.ai_submitted }} 条（{{ aiPercent }}%）
          </span>
        </div>
        <div class="h-1.5 w-full overflow-hidden rounded-full bg-slate-200">
          <div
            class="h-full rounded-full bg-emerald-500 transition-all duration-300"
            :style="{ width: `${aiPercent}%` }"
          />
        </div>
        <div class="flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-gray-600">
          <template v-if="summary.has_structured_ai">
            <span class="text-emerald-700">推荐 <strong>{{ summary.ai_recommended }}</strong></span>
            <span>不推荐 <strong>{{ summary.ai_rejected }}</strong></span>
          </template>
          <span v-else class="text-gray-500">旧日志模式（下轮起显示推荐明细）</span>
          <span :class="summary.ai_failed > 0 ? 'text-red-600 font-medium' : ''">
            失败 <strong>{{ summary.ai_failed }}</strong>
          </span>
          <span v-if="summary.ai_pending > 0" class="text-blue-700 font-medium">
            分析中 <strong>{{ summary.ai_pending }}</strong>
          </span>
        </div>
      </div>
    </div>
  </div>
</template>
