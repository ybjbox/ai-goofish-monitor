<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import { toast } from '@/components/ui/toast'
import {
  cleanupOldSnapshots,
  compactDatabase,
  deleteResultItemsByIds,
  getDbStats,
  getRateSettings,
  previewCleanupByAge,
  trimTaskLogs,
  updateRateSettings,
  type CleanupPreviewItem,
  type DbStats,
} from '@/api/aiRate'
import CleanupPreviewList from '@/components/common/CleanupPreviewList.vue'

const stats = ref<DbStats | null>(null)
const loadingStats = ref(false)
const compacting = ref(false)
const scanningAge = ref(false)
const deleting = ref(false)
const cleaningSnapshots = ref(false)
const trimmingLogs = ref(false)
const savingGuard = ref(false)

const keepDays = ref(30)
const includeRecommended = ref(false)
const previewItems = ref<CleanupPreviewItem[] | null>(null)
const previewTotalMatched = ref(0)

// 自动空间守护设置
const snapshotAutoCleanupEnabled = ref(true)
const snapshotRetentionDays = ref(14)
const logAutoTrimEnabled = ref(true)
const logMaxSizeMb = ref(5)

async function loadStats() {
  loadingStats.value = true
  try {
    const [dbStats, rateCfg] = await Promise.all([
      getDbStats(),
      getRateSettings().catch(() => null),
    ])
    stats.value = dbStats
    if (rateCfg) {
      snapshotAutoCleanupEnabled.value = rateCfg.snapshot_auto_cleanup_enabled !== false
      snapshotRetentionDays.value = rateCfg.snapshot_retention_days ?? 14
      logAutoTrimEnabled.value = rateCfg.log_auto_trim_enabled !== false
      logMaxSizeMb.value = rateCfg.log_max_size_mb ?? 5
    }
  } catch (e: any) {
    toast({ title: '读取数据库空间信息失败', description: e.message, variant: 'destructive' })
  } finally {
    loadingStats.value = false
  }
}

onMounted(loadStats)

async function saveStorageGuardSettings(okMsg = '自动空间守护设置已保存') {
  savingGuard.value = true
  try {
    await updateRateSettings({
      snapshot_auto_cleanup_enabled: snapshotAutoCleanupEnabled.value,
      snapshot_retention_days: Math.max(1, Number(snapshotRetentionDays.value) || 14),
      log_auto_trim_enabled: logAutoTrimEnabled.value,
      log_max_size_mb: Math.max(1, Number(logMaxSizeMb.value) || 5),
    })
    toast({ title: okMsg })
  } catch (e: any) {
    toast({ title: '保存空间守护设置失败', description: e.message, variant: 'destructive' })
  } finally {
    savingGuard.value = false
  }
}

async function handleCleanupSnapshotsNow() {
  cleaningSnapshots.value = true
  try {
    const days = Math.max(1, Number(snapshotRetentionDays.value) || 14)
    const res = await cleanupOldSnapshots(days, true)
    stats.value = res.stats
    if (res.deleted_count === 0) {
      toast({ title: `没有早于 ${days} 天的旧价格快照需要清理` })
    } else {
      const compactText = res.compact_info
        ? `，数据库已压缩至 ${res.compact_info.after_mb} MB（回收 ${res.compact_info.saved_mb} MB）`
        : ''
      toast({ title: `已清理 ${res.deleted_count} 条旧价格快照${compactText}` })
    }
  } catch (e: any) {
    toast({ title: '清理旧价格快照失败', description: e.message, variant: 'destructive' })
  } finally {
    cleaningSnapshots.value = false
  }
}

async function handleTrimLogsNow() {
  trimmingLogs.value = true
  try {
    const maxMb = Math.max(1, Number(logMaxSizeMb.value) || 5)
    const keepMb = Math.max(1, Math.round(maxMb * 0.4 * 10) / 10)
    const res = await trimTaskLogs(maxMb, keepMb)
    stats.value = res.stats
    if (res.trimmed_count === 0) {
      toast({ title: `所有任务日志均未超过 ${maxMb} MB，无需瘦身` })
    } else {
      toast({ title: `已瘦身 ${res.trimmed_count} 个大日志文件，回收 ${res.reclaimed_mb} MB` })
    }
  } catch (e: any) {
    toast({ title: '日志瘦身失败', description: e.message, variant: 'destructive' })
  } finally {
    trimmingLogs.value = false
  }
}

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
          查看数据库占用、价格快照、任务日志与可回收空洞；压缩操作只挤掉空白空洞，不会删除任何有效数据。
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
      <div v-if="stats" class="grid grid-cols-2 gap-3 lg:grid-cols-5">
        <div class="rounded-lg border bg-slate-50/70 p-3">
          <div class="text-xs text-gray-500">数据库文件大小</div>
          <div class="mt-1 text-lg font-bold text-gray-900">{{ stats.file_size_mb }} MB</div>
          <div class="text-[11px] text-gray-500">有效数据 {{ stats.used_size_mb }} MB</div>
        </div>
        <div
          class="rounded-lg border p-3"
          :class="(stats.snapshots_size_mb ?? 0) >= 80 ? 'border-amber-200 bg-amber-50/60' : 'bg-slate-50/70'"
        >
          <div class="text-xs text-gray-500">价格快照占用</div>
          <div
            class="mt-1 text-lg font-bold"
            :class="(stats.snapshots_size_mb ?? 0) >= 80 ? 'text-amber-700' : 'text-blue-700'"
          >
            {{ stats.snapshots_size_mb != null ? `${stats.snapshots_size_mb} MB` : `${stats.price_snapshots_count} 条` }}
          </div>
          <div class="text-[11px] text-gray-500">共 {{ stats.price_snapshots_count }} 条快照</div>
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
        <div class="rounded-lg border bg-slate-50/70 p-3">
          <div class="text-xs text-gray-500">任务日志占用</div>
          <div class="mt-1 text-lg font-bold text-gray-900">{{ stats.logs_total_mb ?? 0 }} MB</div>
          <div class="text-[11px] text-gray-500">{{ stats.logs_file_count ?? 0 }} 个日志文件</div>
        </div>
      </div>
      <div v-else class="py-4 text-sm text-gray-500">正在读取数据库空间信息…</div>

      <!-- 自动空间守护：旧价格快照自动清理 + 大日志自动瘦身 -->
      <div class="space-y-3 rounded-lg border border-blue-100 bg-blue-50/30 p-3.5">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div class="text-sm font-medium text-gray-900">🛡️ 自动空间守护（旧价格快照清理 + 日志自动瘦身）</div>
            <div class="text-xs text-gray-500">
              每天后台自动清理超期价格走势快照并按需压缩数据库，同时截断超大任务日志，防止长期运行撑爆磁盘（不会删除任何商品记录）。
            </div>
          </div>
          <Button size="sm" :disabled="savingGuard" @click="saveStorageGuardSettings()">
            {{ savingGuard ? '保存中…' : '保存自动清理设置' }}
          </Button>
        </div>

        <div class="grid gap-3 md:grid-cols-2">
          <!-- 旧价格快照清理 -->
          <div class="space-y-2.5 rounded-md border bg-white p-3">
            <div class="flex items-center justify-between gap-2">
              <span class="text-xs font-medium text-gray-800">每日自动清理旧价格快照</span>
              <Switch
                :model-value="snapshotAutoCleanupEnabled"
                :disabled="savingGuard"
                @update:model-value="(v: boolean) => { snapshotAutoCleanupEnabled = Boolean(v); saveStorageGuardSettings(v ? '已开启旧快照自动清理' : '已关闭旧快照自动清理') }"
              />
            </div>
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex items-center gap-1.5 text-xs text-gray-600">
                <span>保留最近</span>
                <Input v-model.number="snapshotRetentionDays" type="number" min="1" max="365" class="h-8 w-20 text-sm" />
                <span>天快照</span>
              </div>
              <Button
                variant="outline"
                size="sm"
                :disabled="cleaningSnapshots || compacting"
                @click="handleCleanupSnapshotsNow"
              >
                {{ cleaningSnapshots ? '清理压缩中…' : '立即清理旧快照并压缩' }}
              </Button>
            </div>
          </div>

          <!-- 大日志自动瘦身 -->
          <div class="space-y-2.5 rounded-md border bg-white p-3">
            <div class="flex items-center justify-between gap-2">
              <span class="text-xs font-medium text-gray-800">任务日志超限自动瘦身</span>
              <Switch
                :model-value="logAutoTrimEnabled"
                :disabled="savingGuard"
                @update:model-value="(v: boolean) => { logAutoTrimEnabled = Boolean(v); saveStorageGuardSettings(v ? '已开启日志自动瘦身' : '已关闭日志自动瘦身') }"
              />
            </div>
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex items-center gap-1.5 text-xs text-gray-600">
                <span>单日志超过</span>
                <Input v-model.number="logMaxSizeMb" type="number" min="1" max="50" class="h-8 w-20 text-sm" />
                <span>MB 自动截断</span>
              </div>
              <Button
                variant="outline"
                size="sm"
                :disabled="trimmingLogs"
                @click="handleTrimLogsNow"
              >
                {{ trimmingLogs ? '瘦身中…' : '立即瘦身大日志' }}
              </Button>
            </div>
          </div>
        </div>

        <div v-if="stats?.maintenance_status" class="text-xs text-gray-600">
          <span v-if="stats.maintenance_status.running" class="font-medium text-blue-700">正在执行自动空间巡检…</span>
          <span v-else>{{ stats.maintenance_status.last_summary }}</span>
        </div>
      </div>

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
