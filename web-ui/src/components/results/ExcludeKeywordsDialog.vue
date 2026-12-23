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
  getExcludeKeywords,
  saveExcludeKeywords,
  suggestExcludeKeywords,
  type ExcludeKeywordSuggestion,
} from '@/api/aiRate'

const props = defineProps<{
  open: boolean
  filename: string | null
}>()

const emit = defineEmits<{
  (e: 'update:open', value: boolean): void
  (e: 'updated', count: number, enabled: boolean): void
}>()

const loading = ref(false)
const saving = ref(false)
const suggesting = ref(false)
const taskName = ref('')
const enabled = ref(true)
const keywordsText = ref('')
const suggestions = ref<ExcludeKeywordSuggestion[]>([])
const selectedSuggestions = ref<string[]>([])
const suggestSummary = ref('')

const parsedKeywords = computed(() =>
  Array.from(
    new Set(
      keywordsText.value
        .split(/[\n,，]+/)
        .map((s) => s.trim())
        .filter(Boolean),
    ),
  ),
)

async function loadRule() {
  if (!props.filename) return
  loading.value = true
  suggestions.value = []
  selectedSuggestions.value = []
  suggestSummary.value = ''
  try {
    const rule = await getExcludeKeywords(props.filename)
    taskName.value = rule.task_name
    enabled.value = rule.enabled
    keywordsText.value = (rule.keywords || []).join('\n')
    emit('updated', rule.keywords.length, rule.enabled)
  } catch (e: any) {
    toast({ title: '加载前置排除词失败', description: e.message, variant: 'destructive' })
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
  suggestSummary.value = ''
  try {
    const res = await suggestExcludeKeywords(props.filename, 150)
    suggestions.value = res.suggestions || []
    // 默认仅勾选「零误伤」的安全推荐词
    selectedSuggestions.value = suggestions.value
      .filter((s) => s.safe_default)
      .map((s) => s.keyword)
    if (res.message) {
      suggestSummary.value = res.message
    } else {
      suggestSummary.value =
        `已由 ${res.model_used || 'AI'} 复盘最近 ${res.analyzed_count} 条结果` +
        `（含 ${res.unrecommended_count} 条未推荐、${res.recommended_count} 条已推荐），` +
        `共筛选出 ${suggestions.value.length} 个有效排除词。`
    }
  } catch (e: any) {
    toast({ title: 'AI 分析推荐失败', description: e.message, variant: 'destructive' })
  } finally {
    suggesting.value = false
  }
}

async function handleApplySuggestions() {
  if (!props.filename || !selectedSuggestions.value.length) return
  const merged = Array.from(new Set([...parsedKeywords.value, ...selectedSuggestions.value]))
  keywordsText.value = merged.join('\n')
  await handleSave('已将所选排除词加入并保存')
  suggestions.value = suggestions.value.filter((s) => !selectedSuggestions.value.includes(s.keyword))
  selectedSuggestions.value = []
}

async function handleSave(okMsg = '前置排除词已保存') {
  if (!props.filename) return
  saving.value = true
  try {
    const saved = await saveExcludeKeywords(props.filename, parsedKeywords.value, enabled.value)
    keywordsText.value = saved.keywords.join('\n')
    enabled.value = saved.enabled
    emit('updated', saved.keywords.length, saved.enabled)
    toast({ title: okMsg })
  } catch (e: any) {
    toast({ title: '保存前置排除词失败', description: e.message, variant: 'destructive' })
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <Dialog :open="open" @update:open="(val: boolean) => emit('update:open', val)">
    <DialogContent class="sm:max-w-[700px] max-h-[88vh] overflow-y-auto">
      <DialogHeader>
        <DialogTitle>前置排除词管理{{ taskName ? `（${taskName}）` : '' }}</DialogTitle>
        <DialogDescription>
          爬虫抓取时命中排除词将直接跳过——不打开详情页、不下图片、不消耗 AI 次数。可先正常抓一批数据后，让 AI 自动复盘推荐。
        </DialogDescription>
      </DialogHeader>

      <div v-if="loading" class="py-6 text-center text-sm text-gray-500">加载中…</div>

      <div v-else class="space-y-4">
        <!-- 启用开关 -->
        <div class="flex items-center justify-between rounded-lg border bg-slate-50/70 px-3.5 py-2.5">
          <div>
            <Label class="text-sm font-medium">启用该任务前置排除词拦截</Label>
            <p class="text-xs text-gray-500">关闭后将保留词表，但抓取时不做前置跳过</p>
          </div>
          <Switch :model-value="enabled" @update:model-value="(v: boolean) => (enabled = Boolean(v))" />
        </div>

        <!-- 区块 A：AI 自动复盘推荐 -->
        <div class="space-y-3 rounded-lg border border-blue-100 bg-blue-50/40 p-3.5">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div class="text-sm font-medium text-blue-950">AI 自动分析历史结果并推荐排除词</div>
              <div class="text-xs text-blue-800/80">
                仅消耗 1 次纯文本模型调用，本地精确验算每个词能拦几条垃圾、会不会误伤已推荐好商品
              </div>
            </div>
            <Button size="sm" :disabled="suggesting || saving" @click="handleSuggest">
              {{ suggesting ? 'AI 分析中…' : '✨ AI 自动推荐' }}
            </Button>
          </div>

          <p v-if="suggestSummary" class="text-xs text-blue-900">{{ suggestSummary }}</p>

          <div v-if="suggestions.length" class="space-y-2">
            <div class="max-h-[260px] space-y-2 overflow-y-auto pr-1">
              <label
                v-for="item in suggestions"
                :key="item.keyword"
                class="flex cursor-pointer items-start gap-2.5 rounded-md border bg-white px-3 py-2 text-xs transition-colors hover:bg-slate-50"
                :class="item.recommended_hits > 0 ? 'border-amber-300 bg-amber-50/40' : ''"
              >
                <input
                  type="checkbox"
                  class="mt-0.5 h-4 w-4 rounded border-gray-300"
                  :checked="selectedSuggestions.includes(item.keyword)"
                  @change="toggleSuggestion(item.keyword)"
                />
                <div class="min-w-0 flex-1 space-y-1">
                  <div class="flex flex-wrap items-center gap-1.5">
                    <span class="font-semibold text-gray-900 text-sm">{{ item.keyword }}</span>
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
                  <div class="text-gray-600">{{ item.reason }}</div>
                  <div v-if="item.sample_titles.length" class="truncate text-gray-400">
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
                一键加入已勾选 ({{ selectedSuggestions.length }})
              </Button>
            </div>
          </div>
        </div>

        <!-- 区块 B：当前已配置排除词 -->
        <div class="space-y-2">
          <div class="flex items-center justify-between">
            <Label class="text-sm font-medium">当前生效排除词（共 {{ parsedKeywords.length }} 个）</Label>
            <span class="text-xs text-gray-500">每行一个或逗号分隔，支持 re:正则</span>
          </div>
          <Textarea
            v-model="keywordsText"
            rows="5"
            placeholder="例如：&#10;显卡&#10;鱼竿&#10;36码&#10;樱花粉"
          />
        </div>
      </div>

      <DialogFooter>
        <Button variant="outline" @click="emit('update:open', false)">关闭</Button>
        <Button :disabled="saving || loading" @click="handleSave()">
          {{ saving ? '保存中…' : '保存排除词' }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
