<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import { toast } from '@/components/ui/toast'
import {
  compactDatabase,
  deleteResultItemsByIds,
  getDbStats,
  previewCleanupByAge,
  type CleanupPreviewItem,
  type DbStats,
} from '@/api/aiRate'
import CleanupPreviewList from '@/components/common/CleanupPreviewList.vue'

const stats = ref<DbStats | null>(null)
const loadingStats = ref(false)
const compacting = ref(false)
const scanningAge = ref(false)
const deleting = ref(false)

const keepDays = ref(30)
const includeRecommended = ref(false)
const previewItems = ref<CleanupPreviewItem[] | null>(null)
const previewTotalMatched = ref(0)

async function loadStats() {
  loadingStats.value = true
  try {
    stats.value = await getDbStats()
  } catch (e: any) {
    toast({ title: '读取数据库空间信息失败', description: e.message, variant: 'destructive' })
  } finally {
    loadingStats.value = false
  }
}

onMounted(loadStats)

async function handleCompact() {
  compacting.value = true
  try {
    const res = await compactDatabase()
    stats.value = res.stats
    toast({
      title: '数据库压缩完成',
      description: `文件从 ${res.before_mb} MB 压缩至 ${res.after_mb} MB，共回收 ${res.saved_mb} MB 空白空间。`,
    })
  } catch (e: any) {
    toast({ title: '压缩数据库失败', description: e.message, variant: 'destructive' })
  } finally {
    compacting.value = false
  }
}

async function handlePreviewByAge() {
  scanningAge.value = true
  try {
    const res = await previewCleanupByAge({
      days: keepDays.value,
      include_recommended: includeRecommended.value,
      limit: 500,
    })
    previewItems.value = res.items
    previewTotalMatched.value = res.total_matched
    if (!res.items.length) {
      toast({ title: `没有找到超过 ${keepDays.value} 天的可清理历史商品` })
    }
  } catch (e: any) {
    toast({ title: '扫描过期记录失败', description: e.message, variant: 'destructive' })
  } finally {
    scanningAge.value = false
  }
}

async function handleConfirmDelete(rowIds: number[], compactAfter: boolean) {
  if (!rowIds.length) return
  deleting.value = true
  try {
    const res = await deleteResultItemsByIds(rowIds, compactAfter)
    stats.value = res.stats
    const compactText = res.compact_info
      ? `，并压缩至 ${res.compact_info.after_mb} MB（回收 ${res.compact_info.saved_mb} MB）`
      : ''
    toast({ title: `已清理 ${res.deleted_count} 条历史记录${compactText}` })
    previewItems.value = null
    previewTotalMatched.value = 0
  } catch (e: any) {
    toast({ title: '清理历史记录失败', description: e.message, variant: 'destructive' })
  } finally {
    deleting.value = false
  }
}
</script>

<template>
  <Card class="mt-4">
    <CardHeader class="flex flex-wrap flex-row items-start justify-between gap-3 space-y-0 pb-4">
      <div class="space-y-1">
        <CardTitle>数据库空间与瘦身管理</CardTitle>
        <CardDescription>
          查看数据库占用与可回收空白空洞；压缩操作只挤掉以前删记录留下的空洞，不会删除任何有效数据。
        </CardDescription>
      </div>
      <div class="flex flex-wrap gap-2">
        <Button variant="outline" size="sm" :disabled="loadingStats" @click="loadStats">
          刷新空间
        </Button>
        <Button size="sm" :disabled="compacting || loadingStats" @click="handleCompact">
          {{ compacting ? '正在压缩…' : '一键压缩数据库（回收空洞）' }}
        </Button>
      </div>
    </CardHeader>

    <CardContent class="space-y-5">
      <div v-if="stats" class="grid grid-cols-2 gap-3 md:grid-cols-4">
        <div class="rounded-lg border bg-slate-50/70 p-3">
          <div class="text-xs text-gray-500">数据库文件大小</div>
          <div class="mt-1 text-lg font-bold text-gray-900">{{ stats.file_size_mb }} MB</div>
        </div>
        <div class="rounded-lg border bg-slate-50/70 p-3">
          <div class="text-xs text-gray-500">实际有效数据</div>
          <div class="mt-1 text-lg font-bold text-blue-700">{{ stats.used_size_mb }} MB</div>
        </div>
        <div
          class="rounded-lg border p-3"
          :class="stats.reclaimable_mb >= 20 ? 'border-amber-200 bg-amber-50/60' : 'bg-slate-50/70'"
        >
          <div class="text-xs text-gray-500">可回收空白空洞</div>
          <div
            class="mt-1 text-lg font-bold"
            :class="stats.reclaimable_mb >= 20 ? 'text-amber-700' : 'text-emerald-700'"
          >
            {{ stats.reclaimable_mb }} MB
          </div>
        </div>
        <div class="rounded-lg border bg-slate-50/70 p-3">
          <div class="text-xs text-gray-500">历史商品 / 已推荐</div>
          <div class="mt-1 text-lg font-bold text-gray-900">
            {{ stats.result_items_count }}
            <span class="text-xs font-normal text-emerald-700">（推荐 {{ stats.recommended_count }}）</span>
          </div>
        </div>
      </div>
      <div v-else class="py-4 text-sm text-gray-500">正在读取数据库空间信息…</div>

      <!-- 按天数预览清理旧商品 -->
      <div class="space-y-3 rounded-lg border bg-slate-50/50 p-3.5">
        <div class="flex flex-wrap items-end justify-between gap-3">
          <div class="flex flex-wrap items-end gap-3">
            <div class="grid gap-1">
              <Label class="text-xs text-gray-600">清理早于多少天的历史商品</Label>
              <div class="flex items-center gap-1.5">
                <Input v-model.number="keepDays" type="number" min="1" max="3650" class="h-8 w-24 bg-white text-sm" />
                <span class="text-xs text-gray-600">天前</span>
              </div>
            </div>
            <div class="flex items-center gap-2 pb-1 text-xs text-gray-700">
              <Switch
                :model-value="includeRecommended"
                @update:model-value="(v: boolean) => (includeRecommended = Boolean(v))"
              />
              <span>包含已推荐商品（默认关闭以保护好商品）</span>
            </div>
          </div>

          <Button
            variant="outline"
            size="sm"
            :disabled="scanningAge || deleting"
            @click="handlePreviewByAge"
          >
            {{ scanningAge ? '扫描中…' : '🔍 预览待清理商品清单' }}
          </Button>
        </div>

        <CleanupPreviewList
          v-if="previewItems !== null"
          :items="previewItems"
          :total-matched="previewTotalMatched"
          :busy="deleting"
          @confirm-delete="handleConfirmDelete"
          @cancel="previewItems = null"
        />
      </div>
    </CardContent>
  </Card>
</template>
