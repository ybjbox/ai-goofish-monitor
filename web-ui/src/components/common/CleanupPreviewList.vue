<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import type { CleanupPreviewItem } from '@/api/aiRate'

const props = defineProps<{
  items: CleanupPreviewItem[]
  busy?: boolean
  totalMatched?: number
}>()

const emit = defineEmits<{
  (e: 'confirm-delete', rowIds: number[], compactAfter: boolean): void
  (e: 'cancel'): void
}>()

const visibleItems = ref<CleanupPreviewItem[]>([])
const selectedIds = ref<number[]>([])
const filterText = ref('')
const compactAfter = ref(true)
const keptCount = ref(0)

watch(
  () => props.items,
  (list) => {
    visibleItems.value = [...(list || [])]
    // 默认仅勾选「未推荐」商品，保护已推荐好商品
    selectedIds.value = visibleItems.value
      .filter((item) => !item.is_recommended)
      .map((item) => item.row_id)
    keptCount.value = 0
    filterText.value = ''
  },
  { immediate: true },
)

const filteredItems = computed(() => {
  const q = filterText.value.trim().toLowerCase()
  if (!q) return visibleItems.value
  return visibleItems.value.filter(
    (item) =>
      item.title.toLowerCase().includes(q) ||
      item.reason_tag.toLowerCase().includes(q) ||
      item.task_name.toLowerCase().includes(q),
  )
})

const selectedSet = computed(() => new Set(selectedIds.value))

function toggleId(rowId: number) {
  const idx = selectedIds.value.indexOf(rowId)
  if (idx >= 0) selectedIds.value.splice(idx, 1)
  else selectedIds.value.push(rowId)
}

function keepItem(rowId: number) {
  visibleItems.value = visibleItems.value.filter((item) => item.row_id !== rowId)
  selectedIds.value = selectedIds.value.filter((id) => id !== rowId)
  keptCount.value += 1
}

function selectUnrecommended() {
  selectedIds.value = visibleItems.value
    .filter((item) => !item.is_recommended)
    .map((item) => item.row_id)
}

function selectAll() {
  selectedIds.value = visibleItems.value.map((item) => item.row_id)
}

function clearSelection() {
  selectedIds.value = []
}

function formatTime(raw: string): string {
  if (!raw) return ''
  return raw.replace('T', ' ').slice(0, 16)
}
</script>

<template>
  <div class="min-w-0 overflow-hidden space-y-3 rounded-lg border border-amber-200 bg-amber-50/40 p-3.5">
    <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
      <div class="font-medium text-amber-950">
        待清理预览清单：共 {{ visibleItems.length }} 条
        <span v-if="totalMatched && totalMatched > items.length" class="text-amber-700">
          （当前展示前 {{ items.length }} / 共 {{ totalMatched }} 条）
        </span>
        · 已勾选 <span class="font-bold text-red-700">{{ selectedIds.length }}</span> 条
        <span v-if="keptCount > 0" class="text-emerald-700">· 已剔除保留 {{ keptCount }} 条</span>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <button type="button" class="text-blue-600 hover:underline" @click="selectUnrecommended">
          仅选未推荐
        </button>
        <button type="button" class="text-blue-600 hover:underline" @click="selectAll">全选</button>
        <button type="button" class="text-gray-600 hover:underline" @click="clearSelection">取消全选</button>
      </div>
    </div>

    <Input
      v-if="visibleItems.length > 5"
      v-model="filterText"
      placeholder="输入关键词快速筛选清单，核对要保留的商品…"
      class="h-8 bg-white text-xs"
    />

    <div v-if="!filteredItems.length" class="rounded border border-dashed bg-white py-5 text-center text-xs text-gray-500">
      当前清单为空，没有待删除的商品。
    </div>

    <div v-else class="max-h-[280px] space-y-1.5 overflow-y-auto pr-1">
      <div
        v-for="item in filteredItems"
        :key="item.row_id"
        class="flex items-start justify-between gap-2 rounded-md border bg-white px-2.5 py-2 text-xs"
        :class="item.is_recommended ? 'border-red-200 bg-red-50/40' : 'border-slate-200'"
      >
        <label class="flex min-w-0 flex-1 cursor-pointer items-start gap-2">
          <input
            type="checkbox"
            class="mt-0.5 h-4 w-4 shrink-0 rounded border-gray-300"
            :checked="selectedSet.has(item.row_id)"
            @change="toggleId(item.row_id)"
          />
          <div class="min-w-0 flex-1 space-y-0.5">
            <div class="flex flex-wrap items-center gap-1.5">
              <span class="font-medium text-gray-900 break-all">{{ item.title }}</span>
              <span v-if="item.price_display" class="font-semibold text-rose-600">{{ item.price_display }}</span>
              <span class="rounded bg-slate-100 px-1.5 py-0.5 text-[11px] text-slate-600">
                {{ item.reason_tag }}
              </span>
              <span
                v-if="item.is_recommended"
                class="rounded bg-red-100 px-1.5 py-0.5 text-[11px] font-medium text-red-700"
              >
                ⚠ 已推荐商品
              </span>
            </div>
            <div class="text-[11px] text-gray-400">
              {{ item.task_name }} · {{ formatTime(item.crawl_time) }}
            </div>
          </div>
        </label>

        <button
          type="button"
          class="shrink-0 rounded border border-emerald-200 bg-emerald-50 px-2 py-1 text-[11px] font-medium text-emerald-700 hover:bg-emerald-100"
          title="不想删这条，直接从待清理清单剔除"
          @click="keepItem(item.row_id)"
        >
          保留
        </button>
      </div>
    </div>

    <div class="flex flex-wrap items-center justify-between gap-2 pt-1">
      <label class="flex cursor-pointer items-center gap-1.5 text-xs text-gray-700">
        <input v-model="compactAfter" type="checkbox" class="h-3.5 w-3.5 rounded border-gray-300" />
        <span>删除后自动压缩数据库（回收空白空洞空间）</span>
      </label>

      <div class="flex items-center gap-2">
        <Button variant="outline" size="sm" :disabled="busy" @click="emit('cancel')">收起预览</Button>
        <Button
          size="sm"
          class="bg-red-600 text-white hover:bg-red-700"
          :disabled="busy || !selectedIds.length"
          @click="emit('confirm-delete', [...selectedIds], compactAfter)"
        >
          {{ busy ? '清理中…' : `确认删除已选 (${selectedIds.length} 条)` }}
        </Button>
      </div>
    </div>
  </div>
</template>
