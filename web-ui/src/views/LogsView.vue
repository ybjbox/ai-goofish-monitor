<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch, nextTick } from 'vue'
import { useI18n } from 'vue-i18n'
import { useLogs } from '@/composables/useLogs'
import { useTasks } from '@/composables/useTasks'
import { getLogSummary, type LogProgressSummary } from '@/api/logs'
import LogProgressBar from '@/components/common/LogProgressBar.vue'
import { Button } from '@/components/ui/button'
import { Switch } from '@/components/ui/switch'
import { Label } from '@/components/ui/label'
import { Card, CardContent } from '@/components/ui/card'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { toast } from '@/components/ui/toast'

const { t } = useI18n()
const { tasks } = useTasks()
const { logs, isAutoRefresh, clearLogs, toggleAutoRefresh, fetchLogs, setTaskId, loadLatest, loadPrevious, isFetchingHistory, hasMoreHistory } = useLogs()
const logContainer = ref<HTMLElement | null>(null)
const autoScroll = ref(true)
const conciseMode = ref(true)
const isClearDialogOpen = ref(false)
const selectedTaskId = ref('')
const isPrepending = ref(false)
const lastScrollTop = ref(0)
const lastScrollHeight = ref(0)
const summary = ref<LogProgressSummary | null>(null)

let summaryTimer: number | null = null

const NOISE_PATTERNS: RegExp[] = [
  /^\s*\[图片\]\s*(正在下载图片|图片\s*\d+\/\d+\s*已成功下载到)/,
  /^\s*\[延迟\]\s*等待\s*[\d.]+\s*秒/,
  /^\s*\[?\s*\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\]?\s*\[反爬\]/,
  /^\s*(-> 开始采集用户ID:|-> 用户\s*\d+\s*信息采集完成|\[API捕获\]|\[采集阶段\]|\[滚动超时\])/,
  /^\s*\[日志\]\s*AI分析请求已保存到:/,
  /已存在，跳过。$/,
  /^LOG:\s*未检测到广告弹窗。/,
  /^\s*\[AI分析\]\s*(开始分析商品|标题:)/,
]

interface DisplayLogLine {
  id: number
  text: string
  cls: string
}

function classifyLine(line: string): string {
  if (/CRITICAL|FAIL_SYS|baxia-dialog|⚠ 分析失败|错误:|异常|\[风控避让\]|失败:/i.test(line)) {
    return 'text-red-400 font-medium'
  }
  if (/✅ 推荐|\[本轮战报\]|正常结束|所有任务执行完毕/.test(line)) {
    return 'text-emerald-400 font-medium'
  }
  if (/\[抓取进度\]|\[AI进度|开始处理第\s*\d+|等待后台.*分析|--- 开始执行监控任务 ---/.test(line)) {
    return 'text-sky-300'
  }
  if (/\[前置过滤|\[降价重评\]|\[防风控\]|\[任务队列\]/.test(line)) {
    return 'text-amber-300'
  }
  if (/^\s*$/.test(line)) {
    return 'h-2'
  }
  return 'text-gray-200'
}

const parsedView = computed(() => {
  const rawLines = logs.value ? logs.value.split('\n') : []
  let hiddenCount = 0
  const visible: DisplayLogLine[] = []
  for (let idx = 0; idx < rawLines.length; idx++) {
    const line = rawLines[idx] ?? ''
    if (conciseMode.value) {
      if (!line.trim() || NOISE_PATTERNS.some((re) => re.test(line))) {
        hiddenCount += 1
        continue
      }
    }
    visible.push({ id: idx, text: line, cls: classifyLine(line) })
  }
  return { visible, hiddenCount }
})

async function fetchSummary() {
  if (!selectedTaskId.value) {
    summary.value = null
    return
  }
  const tid = Number(selectedTaskId.value)
  if (Number.isNaN(tid)) return
  try {
    summary.value = await getLogSummary(tid)
  } catch {
    // 忽略瞬时网络波动
  }
}

async function handleManualRefresh() {
  await Promise.all([fetchLogs(), fetchSummary()])
}

// Auto-scroll logic
watch([logs, conciseMode], async () => {
  if (isPrepending.value) {
    await nextTick()
    if (logContainer.value) {
      const delta = logContainer.value.scrollHeight - lastScrollHeight.value
      logContainer.value.scrollTop = lastScrollTop.value + delta
    }
    isPrepending.value = false
    return
  }
  if (autoScroll.value) {
    await nextTick()
    scrollToBottom()
  }
})

watch(tasks, (list) => {
  if (!list.length) {
    selectedTaskId.value = ''
    setTaskId(null)
    summary.value = null
    return
  }
  if (selectedTaskId.value && list.some((task) => String(task.id) === selectedTaskId.value)) {
    return
  }
  const running = list.find((task) => task.is_running)
  const fallback = list[0]
  if (!fallback) {
    selectedTaskId.value = ''
    setTaskId(null)
    summary.value = null
    return
  }
  selectedTaskId.value = String(running ? running.id : fallback.id)
}, { immediate: true })

watch(selectedTaskId, (taskId) => {
  const resolvedTaskId = taskId !== '' ? Number(taskId) : null
  setTaskId(resolvedTaskId)
  if (resolvedTaskId !== null && !Number.isNaN(resolvedTaskId)) {
    loadLatest(200)
    fetchSummary()
  } else {
    summary.value = null
  }
})

onMounted(() => {
  summaryTimer = window.setInterval(() => {
    if (isAutoRefresh.value && selectedTaskId.value !== '') {
      fetchSummary()
    }
  }, 2000)
})

onUnmounted(() => {
  if (summaryTimer !== null) {
    clearInterval(summaryTimer)
    summaryTimer = null
  }
})

function scrollToBottom() {
  if (logContainer.value) {
    logContainer.value.scrollTop = logContainer.value.scrollHeight
  }
}

async function handleScroll() {
  if (!logContainer.value) return
  if (!hasMoreHistory.value || isFetchingHistory.value) return
  if (logContainer.value.scrollTop > 120) return
  lastScrollTop.value = logContainer.value.scrollTop
  lastScrollHeight.value = logContainer.value.scrollHeight
  isPrepending.value = true
  await loadPrevious(150)
}

function openClearDialog() {
  isClearDialogOpen.value = true
}

async function handleClearLogs() {
  try {
    await clearLogs()
    await fetchSummary()
    toast({ title: t('logs.logsCleared') })
  } catch (e) {
    toast({
      title: t('logs.clearFailed'),
      description: (e as Error).message,
      variant: 'destructive',
    })
  } finally {
    isClearDialogOpen.value = false
  }
}
</script>

<template>
  <div class="flex min-h-[calc(100vh-100px)] lg:h-[calc(100vh-100px)] flex-col gap-3">
    <div class="app-surface p-3 sm:p-4">
      <div class="flex flex-col gap-3 xl:flex-row xl:items-center xl:justify-between">
        <div class="flex flex-col gap-2.5 lg:flex-row lg:items-center lg:gap-4">
          <h1 class="text-xl sm:text-2xl font-bold text-gray-800">{{ t('logs.title') }}</h1>
          <div class="flex items-center gap-2">
            <Label class="shrink-0 text-sm text-gray-600">{{ t('logs.task') }}</Label>
            <Select v-model="selectedTaskId">
              <SelectTrigger class="flex-1 sm:w-[240px]">
                <SelectValue :placeholder="t('logs.selectTask')" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem v-for="task in tasks" :key="task.id" :value="String(task.id)">
                  {{ task.task_name }}{{ task.is_running ? t('logs.taskRunningSuffix') : '' }}
                </SelectItem>
              </SelectContent>
            </Select>
          </div>
        </div>

        <div class="flex flex-wrap items-center justify-between gap-2.5 xl:justify-end">
          <div class="flex flex-wrap items-center gap-x-4 gap-y-2">
            <div class="flex items-center space-x-1.5" title="隐藏图片下载、等待延迟和已存在跳过等刷屏细节，只看关键进度与结果">
              <Switch
                id="concise-mode"
                :model-value="conciseMode"
                @update:model-value="(v: boolean) => (conciseMode = Boolean(v))"
              />
              <Label for="concise-mode" class="cursor-pointer text-xs sm:text-sm">精简视图</Label>
              <span v-if="conciseMode && parsedView.hiddenCount > 0" class="text-[11px] text-gray-500">
                (-{{ parsedView.hiddenCount }}行)
              </span>
            </div>

            <div class="flex items-center space-x-1.5">
              <Switch id="auto-refresh" :model-value="isAutoRefresh" @update:model-value="toggleAutoRefresh" />
              <Label for="auto-refresh" class="text-xs sm:text-sm">{{ t('logs.autoRefresh') }}</Label>
            </div>

            <div class="flex items-center space-x-1.5">
              <Switch
                id="auto-scroll"
                :model-value="autoScroll"
                @update:model-value="(v: boolean) => (autoScroll = Boolean(v))"
              />
              <Label for="auto-scroll" class="text-xs sm:text-sm">{{ t('logs.autoScroll') }}</Label>
            </div>
          </div>

          <div class="flex items-center gap-2">
            <Button variant="outline" size="sm" :disabled="!selectedTaskId" @click="handleManualRefresh">
              {{ t('common.refresh') }}
            </Button>
            <Button variant="destructive" size="sm" :disabled="!selectedTaskId" @click="openClearDialog">
              {{ t('logs.clearLogs') }}
            </Button>
          </div>
        </div>
      </div>
    </div>

    <!-- 顶部本轮实时进度看板 -->
    <LogProgressBar :summary="summary" />

    <Card class="app-surface flex flex-1 min-h-[420px] lg:min-h-[260px] flex-col overflow-hidden border-none">
      <CardContent class="flex-1 min-h-[420px] lg:min-h-0 p-0 relative">
        <div
          ref="logContainer"
          @scroll="handleScroll"
          class="absolute inset-0 p-3 sm:p-4 bg-gray-950 font-mono text-xs sm:text-[13px] leading-relaxed overflow-auto"
        >
          <div v-if="!parsedView.visible.length" class="text-gray-500">
            {{ logs ? '当前加载片段均为已折叠的冗余日志，可向上滚动加载更多或关闭「精简视图」查看原始日志。' : '暂无日志内容。' }}
          </div>
          <div
            v-for="item in parsedView.visible"
            :key="item.id"
            class="whitespace-pre-wrap break-all"
            :class="item.cls"
          >{{ item.text }}</div>
        </div>
      </CardContent>
    </Card>

    <Dialog v-model:open="isClearDialogOpen">
      <DialogContent class="sm:max-w-[420px]">
        <DialogHeader>
          <DialogTitle>{{ t('logs.dialogTitle') }}</DialogTitle>
          <DialogDescription>
            {{ t('logs.dialogDescription') }}
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" @click="isClearDialogOpen = false">{{ t('common.cancel') }}</Button>
          <Button variant="destructive" @click="handleClearLogs">{{ t('logs.confirmClear') }}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </div>
</template>
