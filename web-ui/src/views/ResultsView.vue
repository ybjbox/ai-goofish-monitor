<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useResults } from '@/composables/useResults'
import ResultsFilterBar from '@/components/results/ResultsFilterBar.vue'
import ResultsGrid from '@/components/results/ResultsGrid.vue'
import ResultsInsightsPanel from '@/components/results/ResultsInsightsPanel.vue'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { toast } from '@/components/ui/toast'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  deleteSingleResultItem,
  getExcludeKeywords,
  getFailedCount,
  getReanalyzeStatus,
  reanalyzeSingleItem,
  startReanalyzeBackground,
  stopReanalyzeBackground,
  type ReanalyzeStatus,
} from '@/api/aiRate'
import ExcludeKeywordsDialog from '@/components/results/ExcludeKeywordsDialog.vue'
import ItemDetailDialog from '@/components/results/ItemDetailDialog.vue'
import type { ResultItem } from '@/types/result.d.ts'

const { t } = useI18n()

const {
  files,
  selectedFile,
  results,
  insights,
  filters,
  isLoading,
  error,
  refreshResults,
  exportSelectedResults,
  deleteSelectedFile,
  toggleItemBlock,
  blacklistKeywords,
  isSavingBlacklist,
  saveBlacklistRules,
  fileOptions,
  isFileOptionsReady,
} = useResults()

const failedCount = ref(0)
const excludeKeywordsCount = ref(0)
const excludeKeywordsEnabled = ref(true)
const isExcludeDialogOpen = ref(false)
const detailDialogItem = ref<ResultItem | null>(null)
const isDetailDialogOpen = ref(false)
const reanalyzingItemId = ref<string | null>(null)

function handleOpenItemDetail(item: ResultItem) {
  detailDialogItem.value = item
  isDetailDialogOpen.value = true
}
const isReanalyzing = ref(false)
const stopReanalyzeRequested = ref(false)
const reanalyzeProgress = ref({
  done: 0,
  total: 0,
  succeeded: 0,
  stillFailed: 0,
  notified: 0,
})
let reanalyzePollTimer: number | null = null
let lastPolledDone = -1

function clearReanalyzePollTimer() {
  if (reanalyzePollTimer !== null) {
    clearInterval(reanalyzePollTimer)
    reanalyzePollTimer = null
  }
}

function applyReanalyzeStatus(status: ReanalyzeStatus) {
  failedCount.value = status.remaining_failed
  isReanalyzing.value = status.running
  stopReanalyzeRequested.value = status.stop_requested
  reanalyzeProgress.value = {
    done: status.done,
    total: status.total,
    succeeded: status.succeeded,
    stillFailed: status.still_failed,
    notified: status.notified,
  }
}

function startPollingReanalyze(targetFile: string) {
  clearReanalyzePollTimer()
  reanalyzePollTimer = window.setInterval(async () => {
    if (selectedFile.value !== targetFile) {
      clearReanalyzePollTimer()
      return
    }
    try {
      const st = await getReanalyzeStatus(targetFile)
      const prevDone = lastPolledDone
      lastPolledDone = st.done
      applyReanalyzeStatus(st)
      if (st.done !== prevDone && st.done > 0) {
        await refreshResults()
      }
      if (!st.running) {
        clearReanalyzePollTimer()
        await refreshResults()
        const suffix = st.status === 'stopped' && st.message ? `（${st.message}）` : ''
        toast({
          title: `后台重新分析结束${suffix}：成功 ${st.succeeded}，仍失败 ${st.still_failed}，剩余失败 ${st.remaining_failed}`,
        })
      }
    } catch {
      // 忽略偶发轮询网络波动
    }
  }, 2000)
}

watch(selectedFile, async (file) => {
  clearReanalyzePollTimer()
  lastPolledDone = -1
  if (!file) {
    failedCount.value = 0
    isReanalyzing.value = false
    stopReanalyzeRequested.value = false
    excludeKeywordsCount.value = 0
    excludeKeywordsEnabled.value = true
    return
  }
  const [st, rule] = await Promise.all([
    getReanalyzeStatus(file).catch(() => null),
    getExcludeKeywords(file).catch(() => null),
  ])
  if (st) {
    applyReanalyzeStatus(st)
    lastPolledDone = st.done
    if (st.running) {
      startPollingReanalyze(file)
    }
  } else {
    failedCount.value = await getFailedCount(file).catch(() => 0)
    isReanalyzing.value = false
    stopReanalyzeRequested.value = false
  }
  excludeKeywordsCount.value = (rule?.keywords?.length ?? 0) + (rule?.include_keywords?.length ?? 0)
  excludeKeywordsEnabled.value = Boolean(rule?.enabled || rule?.include_enabled)
}, { immediate: true })

onUnmounted(() => {
  // 仅停止前端轮询，后端重分析任务不受页面切换/关闭影响，继续执行
  clearReanalyzePollTimer()
})

async function handleStopReanalyze() {
  if (!selectedFile.value || !isReanalyzing.value) return
  stopReanalyzeRequested.value = true
  try {
    const st = await stopReanalyzeBackground(selectedFile.value)
    applyReanalyzeStatus(st)
  } catch (e) {
    toast({ title: '停止请求失败', description: (e as Error).message, variant: 'destructive' })
  }
}

async function handleReanalyzeSingleItem(item: ResultItem) {
  if (!selectedFile.value || reanalyzingItemId.value) return
  const itemId = item.商品信息.商品ID
  reanalyzingItemId.value = itemId
  try {
    const res = await reanalyzeSingleItem(selectedFile.value, itemId)
    toast({
      title: res.status === 'success'
        ? (res.is_recommended ? '重新分析完成：推荐购买' : '重新分析完成：未推荐')
        : '重新分析失败',
      description: res.reason.slice(0, 120),
      variant: res.status === 'success' ? 'default' : 'destructive',
    })
    failedCount.value = await getFailedCount(selectedFile.value).catch(() => failedCount.value)
    await refreshResults()
  } catch (e) {
    toast({ title: '单条重新分析失败', description: (e as Error).message, variant: 'destructive' })
  } finally {
    reanalyzingItemId.value = null
  }
}

async function handleDeleteSingleItem(item: ResultItem) {
  if (!selectedFile.value) return
  const itemId = item.商品信息.商品ID
  try {
    await deleteSingleResultItem(selectedFile.value, itemId)
    toast({ title: '已删除该商品记录' })
    failedCount.value = await getFailedCount(selectedFile.value).catch(() => failedCount.value)
    await refreshResults()
  } catch (e) {
    toast({ title: '删除失败', description: (e as Error).message, variant: 'destructive' })
  }
}

async function handleReanalyze() {
  if (!selectedFile.value || isReanalyzing.value) return
  const targetFile = selectedFile.value
  if (failedCount.value <= 0) return

  try {
    const st = await startReanalyzeBackground(targetFile, 200)
    applyReanalyzeStatus(st)
    lastPolledDone = st.done
    if (st.running) {
      toast({
        title: `已在后台启动重新分析（共 ${st.total} 条）`,
        description: '可自由切换去「运行日志」看进度或关闭页面，后端会自动跑完。',
      })
      startPollingReanalyze(targetFile)
    } else {
      await refreshResults()
      toast({ title: st.message || '没有待重新分析的失败记录' })
    }
  } catch (e) {
    toast({ title: '启动后台重新分析失败', description: (e as Error).message, variant: 'destructive' })
  }
}

const isDeleteDialogOpen = ref(false)
const isBlacklistDialogOpen = ref(false)
const blacklistDraft = ref('')

const selectedTaskLabel = computed(() => {
  if (!selectedFile.value || fileOptions.value.length === 0) return null
  const match = fileOptions.value.find((option) => option.value === selectedFile.value)
  if (!match) return null
  return match.taskName || null
})

const deleteConfirmText = computed(() => {
  return selectedTaskLabel.value
    ? t('results.filters.deleteDialogWithTask', { task: selectedTaskLabel.value })
    : t('results.filters.deleteDialogFallback')
})

function openDeleteDialog() {
  if (!selectedFile.value) {
    toast({
      title: t('results.filters.noResultToDelete'),
      variant: 'destructive',
    })
    return
  }
  isDeleteDialogOpen.value = true
}

function openBlacklistDialog() {
  if (!selectedFile.value) {
    toast({
      title: t('results.filters.noResultSelected'),
      variant: 'destructive',
    })
    return
  }
  blacklistDraft.value = blacklistKeywords.value.join('\n')
  isBlacklistDialogOpen.value = true
}

function handleExportResults() {
  if (!selectedFile.value) {
    toast({
      title: t('results.filters.noResultToExport'),
      variant: 'destructive',
    })
    return
  }
  exportSelectedResults()
}

async function handleDeleteResults() {
  if (!selectedFile.value) return
  try {
    await deleteSelectedFile(selectedFile.value)
    toast({ title: t('results.filters.resultDeleted') })
  } catch (e) {
    toast({
      title: t('results.filters.deleteFailed'),
      description: (e as Error).message,
      variant: 'destructive',
    })
  } finally {
    isDeleteDialogOpen.value = false
  }
}

function parseBlacklistKeywords(input: string) {
  return input
    .split(/[\n,，]+/)
    .map((item) => item.trim())
    .filter(Boolean)
}

async function handleSaveBlacklistRules() {
  try {
    await saveBlacklistRules(parseBlacklistKeywords(blacklistDraft.value))
    toast({ title: t('results.filters.blacklistSaved') })
    isBlacklistDialogOpen.value = false
  } catch (e) {
    toast({
      title: t('results.filters.blacklistSaveFailed'),
      description: (e as Error).message,
      variant: 'destructive',
    })
  }
}
</script>

<template>
  <div>
    <h1 class="text-2xl font-bold text-gray-800 mb-6">
      {{ t('results.title') }}
    </h1>

    <div v-if="error" class="app-alert-error mb-4" role="alert">
      <strong class="font-bold">{{ t('common.error') }}</strong>
      <span class="block sm:inline">{{ error.message }}</span>
    </div>

    <ResultsFilterBar
      :files="files"
      :file-options="fileOptions"
      :is-ready="isFileOptionsReady"
      v-model:selectedFile="selectedFile"
      v-model:aiRecommendedOnly="filters.ai_recommended_only"
      v-model:keywordRecommendedOnly="filters.keyword_recommended_only"
      v-model:includeHidden="filters.include_hidden"
      v-model:sortBy="filters.sort_by"
      v-model:sortOrder="filters.sort_order"
      :is-loading="isLoading"
      @refresh="refreshResults"
      @manage-blacklist="openBlacklistDialog"
      @export="handleExportResults"
      @delete="openDeleteDialog"
    />

    <div v-if="selectedFile" class="mb-4 flex flex-wrap items-center gap-3">
      <Button variant="outline" size="sm" @click="isExcludeDialogOpen = true">
        ✨ 前置排除词 ({{ excludeKeywordsCount }}{{ excludeKeywordsCount > 0 && !excludeKeywordsEnabled ? ' · 已停用' : '' }})
      </Button>
      <template v-if="failedCount > 0 || isReanalyzing">
        <span class="text-sm text-amber-700">
          <template v-if="isReanalyzing">
            后台重分析中：{{ reanalyzeProgress.done }}/{{ reanalyzeProgress.total }}（成功 {{ reanalyzeProgress.succeeded }}，仍失败 {{ reanalyzeProgress.stillFailed }}，切页不中断）
          </template>
          <template v-else>
            有 {{ failedCount }} 条商品 AI 分析失败
          </template>
        </span>
        <Button variant="outline" size="sm" :disabled="isReanalyzing" @click="handleReanalyze">
          {{ isReanalyzing ? '后台重分析中…' : `重新分析失败项 (${failedCount})` }}
        </Button>
        <Button
          v-if="isReanalyzing"
          variant="ghost"
          size="sm"
          :disabled="stopReanalyzeRequested"
          @click="handleStopReanalyze"
        >
          {{ stopReanalyzeRequested ? '将在当前条结束后停止…' : '停止' }}
        </Button>
      </template>
    </div>

    <ExcludeKeywordsDialog
      v-model:open="isExcludeDialogOpen"
      :filename="selectedFile"
      @updated="(cnt, en) => { excludeKeywordsCount = cnt; excludeKeywordsEnabled = en }"
      @cleaned="async () => { if (selectedFile) { failedCount = await getFailedCount(selectedFile).catch(() => 0); await refreshResults() } }"
    />

    <ResultsInsightsPanel :insights="insights" :selected-task-label="selectedTaskLabel" />

    <ResultsGrid
      :results="results"
      :is-loading="isLoading"
      :reanalyzing-item-id="reanalyzingItemId"
      @toggle-block="toggleItemBlock"
      @reanalyze-item="handleReanalyzeSingleItem"
      @delete-item="handleDeleteSingleItem"
      @open-detail="handleOpenItemDetail"
    />

    <ItemDetailDialog
      v-model:open="isDetailDialogOpen"
      :item="detailDialogItem"
      :filename="selectedFile"
      @status-changed="refreshResults"
      @reanalyze="handleReanalyzeSingleItem"
    />

    <Dialog v-model:open="isDeleteDialogOpen">
      <DialogContent class="sm:max-w-[420px]">
        <DialogHeader>
          <DialogTitle>{{ t('results.filters.deleteDialogTitle') }}</DialogTitle>
          <DialogDescription>
            {{ deleteConfirmText }}
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" @click="isDeleteDialogOpen = false">{{ t('common.cancel') }}</Button>
          <Button variant="destructive" :disabled="isLoading" @click="handleDeleteResults">
            {{ t('results.filters.confirmDelete') }}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>

    <Dialog v-model:open="isBlacklistDialogOpen">
      <DialogContent class="sm:max-w-[520px]">
        <DialogHeader>
          <DialogTitle>{{ t('results.filters.blacklistDialogTitle') }}</DialogTitle>
          <DialogDescription>
            {{ t('results.filters.blacklistDialogDescription') }}
          </DialogDescription>
        </DialogHeader>
        <div class="space-y-2">
          <label class="text-sm font-medium text-slate-700">
            {{ t('results.filters.blacklistRulesLabel') }}
          </label>
          <Textarea
            v-model="blacklistDraft"
            class="min-h-[180px]"
            :placeholder="t('results.filters.blacklistRulesPlaceholder')"
          />
          <p class="text-xs leading-5 text-slate-500">
            {{ t('results.filters.blacklistRulesHint') }}
          </p>
        </div>
        <DialogFooter>
          <Button variant="outline" @click="isBlacklistDialogOpen = false">{{ t('common.cancel') }}</Button>
          <Button :disabled="isSavingBlacklist" @click="handleSaveBlacklistRules">
            {{ t('results.filters.confirmBlacklistSave') }}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </div>
</template>
