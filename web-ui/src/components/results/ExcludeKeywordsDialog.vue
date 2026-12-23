<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Button } from '@/components/ui/button'
import { Switch } from '@/components/ui/switch'
import { Textarea } from '@/components/ui/textarea'
import { Label } from '@/components/ui/label'
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog'
import { toast } from '@/components/ui/toast'
import {
  deleteResultItemsByIds,
  getExcludeKeywords,
  previewCleanupByExclude,
  saveExcludeKeywords,
  suggestExcludeKeywords,
  type CleanupPreviewItem,
  type ExcludeKeywordSuggestion,
  type IncludeWhitelistRecommendation,
} from '@/api/aiRate'
import CleanupPreviewList from '@/components/common/CleanupPreviewList.vue'

const props = defineProps<{
  open: boolean
  filename: string | null
}>()

const emit = defineEmits<{
  (e: 'update:open', value: boolean): void
  (e: 'updated', count: number, enabled: boolean): void
  (e: 'cleaned'): void
}>()

const loading = ref(false)
const saving = ref(false)
const suggesting = ref(false)
const scanningOld = ref(false)
const cleaningOld = ref(false)
const taskName = ref('')
const enabled = ref(true)
const keywordsText = ref('')
const includeEnabled = ref(false)
const includeKeywordsText = ref('')
const suggestions = ref<ExcludeKeywordSuggestion[]>([])
const selectedSuggestions = ref<string[]>([])
const includeRecommendation = ref<IncludeWhitelistRecommendation | null>(null)
const suggestSummary = ref('')
const cleanupPreviewItems = ref<CleanupPreviewItem[] | null>(null)
const cleanupTotalMatched = ref(0)

function splitKeywords(text: string): string[] {
  return Array.from(
    new Set(
      text
        .split(/[\n,，]+/)
        .map((s) => s.trim())
        .filter(Boolean),
    ),
  )
}

const parsedKeywords = computed(() => splitKeywords(keywordsText.value))
const parsedIncludeKeywords = computed(() => splitKeywords(includeKeywordsText.value))
const activeRuleCount = computed(() => parsedKeywords.value.length + parsedIncludeKeywords.value.length)
const anyFilterEnabled = computed(() => enabled.value || includeEnabled.value)

async function loadRule() {
  if (!props.filename) return
  loading.value = true
  suggestions.value = []
  selectedSuggestions.value = []
  includeRecommendation.value = null
  suggestSummary.value = ''
  cleanupPreviewItems.value = null
  cleanupTotalMatched.value = 0
  try {
    const rule = await getExcludeKeywords(props.filename)
    taskName.value = rule.task_name
    enabled.value = rule.enabled
    keywordsText.value = (rule.keywords || []).join('\n')
    includeEnabled.value = Boolean(rule.include_enabled)
    includeKeywordsText.value = (rule.include_keywords || []).join('\n')
    emit('updated', rule.keywords.length + (rule.include_keywords?.length ?? 0), rule.enabled || Boolean(rule.include_enabled))
  } catch (e: any) {
    toast({ title: '加载前置过滤规则失败', description: e.message, variant: 'destructive' })
  } finally {
    loading.value = false
  }
}

watch(
  () => [props.open, props.filename] as const,
  ([isOpen, fname]) => {
    if (isOpen && fname) loadRule()
  },
)

function toggleSuggestion(keyword: string) {
  const idx = selectedSuggestions.value.indexOf(keyword)
  if (idx >= 0) selectedSuggestions.value.splice(idx, 1)
  else selectedSuggestions.value.push(keyword)
}

async function handleSuggest() {
  if (!props.filename) return
  suggesting.value = true
  suggestions.value = []
  selectedSuggestions.value = []
  includeRecommendation.value = null
  suggestSummary.value = ''
  try {
    const res = await suggestExcludeKeywords(props.filename, 500)
    suggestions.value = res.suggestions || []
    includeRecommendation.value = res.include_recommendation || null
    selectedSuggestions.value = suggestions.value
      .filter((s) => s.safe_default)
      .map((s) => s.keyword)
    if (res.message) {
      suggestSummary.value = res.message
    } else {
      suggestSummary.value =
        `已由 ${res.model_used || 'AI'} 全库复盘 ${res.analyzed_count} 条结果` +
        `（含 ${res.unrecommended_count} 条未推荐、${res.recommended_count} 条已推荐），` +
        `提炼出 ${suggestions.value.length} 个通杀排除词` +
        (includeRecommendation.value?.keywords?.length ? ' + 1 组推荐必含词白名单。' : '。')
    }
  } catch (e: any) {
    toast({ title: 'AI 分析推荐失败', description: e.message, variant: 'destructive' })
  } finally {
    suggesting.value = false
  }
}

async function handleApplyIncludeRecommendation() {
  if (!includeRecommendation.value?.keywords?.length) return
  const merged = Array.from(new Set([...parsedIncludeKeywords.value, ...includeRecommendation.value.keywords]))
  includeKeywordsText.value = merged.join('\n')
  includeEnabled.value = true
  await handleSave('已启用并保存推荐的必含词白名单')
}

async function handleApplySuggestions() {
  if (!props.filename || !selectedSuggestions.value.length) return
  const merged = Array.from(new Set([...parsedKeywords.value, ...selectedSuggestions.value]))
  keywordsText.value = merged.join('\n')
  await handleSave('已将所选排除词加入并保存')
  suggestions.value = suggestions.value.filter((s) => !selectedSuggestions.value.includes(s.keyword))
  selectedSuggestions.value = []
}

async function handleSave(okMsg = '前置过滤规则已保存') {
  if (!props.filename) return
  saving.value = true
  try {
    const saved = await saveExcludeKeywords(
      props.filename,
      parsedKeywords.value,
      enabled.value,
      {
        includeKeywords: parsedIncludeKeywords.value,
        includeEnabled: includeEnabled.value,
      },
    )
    keywordsText.value = saved.keywords.join('\n')
    enabled.value = saved.enabled
    includeKeywordsText.value = (saved.include_keywords || []).join('\n')
    includeEnabled.value = Boolean(saved.include_enabled)
    emit('updated', activeRuleCount.value, anyFilterEnabled.value)
    toast({ title: okMsg })
  } catch (e: any) {
    toast({ title: '保存前置过滤规则失败', description: e.message, variant: 'destructive' })
  } finally {
    saving.value = false
  }
}

async function handleScanOldMatches() {
  if (!props.filename) return
  const hasExclude = enabled.value && parsedKeywords.value.length > 0
  const hasInclude = includeEnabled.value && parsedIncludeKeywords.value.length > 0
  if (!hasExclude && !hasInclude) {
    toast({ title: '请先启用并填写至少一个排除词或必含词再扫描', variant: 'destructive' })
    return
  }
  scanningOld.value = true
  try {
    const res = await previewCleanupByExclude(props.filename, {
      keywords: parsedKeywords.value,
      exclude_enabled: enabled.value,
      include_keywords: parsedIncludeKeywords.value,
      include_enabled: includeEnabled.value,
    })
    cleanupPreviewItems.value = res.items
    cleanupTotalMatched.value = res.total_matched
    if (!res.items.length) {
      toast({ title: '库中没有命中的可清理历史商品' })
    }
  } catch (e: any) {
    toast({ title: '扫描历史记录失败', description: e.message, variant: 'destructive' })
  } finally {
    scanningOld.value = false
  }
}

async function handleConfirmCleanup(rowIds: number[], compactAfter: boolean) {
  if (!rowIds.length) return
  cleaningOld.value = true
  try {
    const res = await deleteResultItemsByIds(rowIds, compactAfter)
    const compactText = res.compact_info
      ? `，数据库已压缩至 ${res.compact_info.after_mb} MB（回收 ${res.compact_info.saved_mb} MB）`
      : ''
    toast({ title: `已删除 ${res.deleted_count} 条老垃圾记录${compactText}` })
    cleanupPreviewItems.value = null
    cleanupTotalMatched.value = 0
    emit('cleaned')
  } catch (e: any) {
    toast({ title: '清理记录失败', description: e.message, variant: 'destructive' })
  } finally {
    cleaningOld.value = false
  }
}
</script>

<template>
  <Dialog :open="open" @update:open="(val: boolean) => emit('update:open', val)">
    <DialogContent class="flex flex-col w-[calc(100vw-2rem)] sm:max-w-[740px] max-h-[88vh] overflow-y-auto overflow-x-hidden">
      <DialogHeader class="min-w-0 pr-6">
        <DialogTitle class="break-words">前置过滤管理（必含词 + 排除词）{{ taskName ? ` · ${taskName}` : '' }}</DialogTitle>
        <DialogDescription class="break-words">
          爬虫抓取前先用规则把跨品类杂物秒掉——不打开详情页、不下图片、不花 AI 次数。支持「白名单必含词（一网打尽杂物）」+「黑名单排除词」。
        </DialogDescription>
      </DialogHeader>

      <div v-if="loading" class="py-6 text-center text-sm text-gray-500">加载中…</div>

      <div v-else class="min-w-0 space-y-4">
        <!-- 区块 A：AI 全库复盘推荐（同时推荐必含词白名单 + 通杀排除词根） -->
        <div class="min-w-0 space-y-3 rounded-lg border border-blue-100 bg-blue-50/40 p-3.5">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="min-w-0 flex-1">
              <div class="text-sm font-medium text-blue-950">✨ AI 一键全库分析（最多 500 条）</div>
              <div class="text-xs text-blue-800/80 break-words">
                1 次纯文本调用同时推荐「必含词白名单」和「最短通杀排除词根」，并本地验算是否误伤已推荐好商品
              </div>
            </div>
            <Button size="sm" class="shrink-0" :disabled="suggesting || saving" @click="handleSuggest">
              {{ suggesting ? 'AI 分析中…' : '✨ AI 自动推荐' }}
            </Button>
          </div>

          <p v-if="suggestSummary" class="text-xs text-blue-900 break-words">{{ suggestSummary }}</p>

          <!-- AI 推荐的必含词白名单 -->
          <div
            v-if="includeRecommendation?.keywords?.length"
            class="min-w-0 space-y-2 rounded-md border border-emerald-200 bg-emerald-50/60 p-3 text-xs"
          >
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="font-semibold text-emerald-900">
                🎯 推荐必含词白名单（一次拦掉 {{ includeRecommendation.blocked_unrecommended }} 条跨品类杂物）
              </div>
              <Button size="sm" class="h-7 px-2.5 text-xs" :disabled="saving" @click="handleApplyIncludeRecommendation">
                一键启用此白名单
              </Button>
            </div>
            <div class="flex flex-wrap gap-1.5">
              <span
                v-for="kw in includeRecommendation.keywords"
                :key="kw"
                class="rounded bg-white px-2 py-0.5 font-medium text-emerald-800 border border-emerald-200"
              >
                {{ kw }}
              </span>
            </div>
            <div v-if="includeRecommendation.missed_recommended > 0" class="font-medium text-red-700">
              ⚠ 注意：该白名单会过滤掉 {{ includeRecommendation.missed_recommended }} 条已推荐商品，启用前请检查补充词根。
            </div>
            <div v-if="includeRecommendation.sample_blocked_titles.length" class="line-clamp-2 break-all text-emerald-800/80">
              可拦截示例：{{ includeRecommendation.sample_blocked_titles.join(' ｜ ') }}
            </div>
          </div>

          <!-- AI 推荐的通杀排除词清单 -->
          <div v-if="suggestions.length" class="min-w-0 space-y-2">
            <div class="max-h-[240px] space-y-2 overflow-y-auto overflow-x-hidden pr-1">
              <label
                v-for="item in suggestions"
                :key="item.keyword"
                class="flex min-w-0 cursor-pointer items-start gap-2.5 rounded-md border bg-white px-3 py-2 text-xs transition-colors hover:bg-slate-50"
                :class="item.recommended_hits > 0 ? 'border-amber-300 bg-amber-50/40' : ''"
              >
                <input
                  type="checkbox"
                  class="mt-0.5 h-4 w-4 shrink-0 rounded border-gray-300"
                  :checked="selectedSuggestions.includes(item.keyword)"
                  @change="toggleSuggestion(item.keyword)"
                />
                <div class="min-w-0 flex-1 space-y-1">
                  <div class="flex flex-wrap items-center gap-1.5">
                    <span class="font-semibold text-gray-900 text-sm break-all">{{ item.keyword }}</span>
                    <span class="rounded bg-slate-100 px-1.5 py-0.5 text-[11px] text-slate-600">
                      {{ item.category }}
                    </span>
                    <span class="rounded bg-emerald-100 px-1.5 py-0.5 text-[11px] text-emerald-800">
                      可拦 {{ item.unrecommended_hits }} 条垃圾
                    </span>
                    <span
                      v-if="item.recommended_hits > 0"
                      class="rounded bg-red-100 px-1.5 py-0.5 text-[11px] font-medium text-red-700"
                    >
                      ⚠ 可能误伤 {{ item.recommended_hits }} 条已推荐商品
                    </span>
                  </div>
                  <div class="text-gray-600 break-words">{{ item.reason }}</div>
                  <div v-if="item.sample_titles.length" class="line-clamp-2 break-all text-gray-400">
                    示例：{{ item.sample_titles.join(' ｜ ') }}
                  </div>
                </div>
              </label>
            </div>

            <div class="flex items-center justify-between pt-1">
              <span class="text-xs text-gray-600">已勾选 {{ selectedSuggestions.length }} / {{ suggestions.length }} 个</span>
              <Button
                size="sm"
                :disabled="!selectedSuggestions.length || saving"
                @click="handleApplySuggestions"
              >
                一键加入已勾选排除词 ({{ selectedSuggestions.length }})
              </Button>
            </div>
          </div>
        </div>

        <!-- 区块 B：白名单必含词（一招治本） + 黑名单排除词 -->
        <div class="grid min-w-0 gap-4 md:grid-cols-2">
          <!-- 白名单必含词 -->
          <div class="min-w-0 space-y-2 rounded-lg border p-3">
            <div class="flex items-center justify-between gap-2">
              <div class="min-w-0">
                <Label class="text-sm font-semibold text-emerald-900">必含词白名单（{{ parsedIncludeKeywords.length }}）</Label>
                <p class="text-[11px] text-gray-500">开启后必须命中至少 1 个词才保留，彻底拦死跨品类杂物</p>
              </div>
              <Switch
                class="shrink-0"
                :model-value="includeEnabled"
                @update:model-value="(v: boolean) => (includeEnabled = Boolean(v))"
              />
            </div>
            <Textarea
              v-model="includeKeywordsText"
              rows="5"
              placeholder="每行一个或逗号分隔，如：&#10;萨洛蒙&#10;salomon&#10;鞋&#10;码"
            />
          </div>

          <!-- 黑名单排除词 -->
          <div class="min-w-0 space-y-2 rounded-lg border p-3">
            <div class="flex items-center justify-between gap-2">
              <div class="min-w-0">
                <Label class="text-sm font-semibold text-rose-900">排除词黑名单（{{ parsedKeywords.length }}）</Label>
                <p class="text-[11px] text-gray-500">开启后命中任意 1 个词直接跳过（支持 re:正则）</p>
              </div>
              <Switch
                class="shrink-0"
                :model-value="enabled"
                @update:model-value="(v: boolean) => (enabled = Boolean(v))"
              />
            </div>
            <Textarea
              v-model="keywordsText"
              rows="5"
              placeholder="每行一个或逗号分隔，如：&#10;显卡&#10;车顶&#10;手机壳&#10;莆田"
            />
          </div>
        </div>

        <!-- 区块 C：按当前规则扫描清理已入库老垃圾（支持单个剔除保留） -->
        <div class="min-w-0 space-y-2.5 rounded-lg border bg-slate-50/70 p-3.5">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="min-w-0 flex-1">
              <div class="text-sm font-medium text-gray-900">清理已入库的老垃圾商品</div>
              <div class="text-xs text-gray-500 break-words">
                按上方已启用的必含词/排除词扫描历史记录，列出明细供你逐条点「保留」剔除后再删除
              </div>
            </div>
            <Button
              variant="outline"
              size="sm"
              class="shrink-0"
              :disabled="scanningOld || cleaningOld || (!parsedKeywords.length && !parsedIncludeKeywords.length)"
              @click="handleScanOldMatches"
            >
              {{ scanningOld ? '扫描中…' : '🔍 扫描命中老记录' }}
            </Button>
          </div>

          <CleanupPreviewList
            v-if="cleanupPreviewItems !== null"
            :items="cleanupPreviewItems"
            :total-matched="cleanupTotalMatched"
            :busy="cleaningOld"
            @confirm-delete="handleConfirmCleanup"
            @cancel="cleanupPreviewItems = null"
          />
        </div>
      </div>

      <DialogFooter>
        <Button variant="outline" @click="emit('update:open', false)">关闭</Button>
        <Button :disabled="saving || loading" @click="handleSave()">
          {{ saving ? '保存中…' : '保存过滤规则' }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
