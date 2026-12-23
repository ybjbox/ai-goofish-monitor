<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { ResultItem } from '@/types/result.d.ts'
import { Button } from '@/components/ui/button'
import {
  Dialog, DialogContent, DialogHeader, DialogTitle,
} from '@/components/ui/dialog'
import { ExternalLink, ChevronLeft, ChevronRight, RefreshCw } from 'lucide-vue-next'
import { toast } from '@/components/ui/toast'
import { checkItemLiveStatus, updateSingleItemStatus } from '@/api/aiRate'

const props = defineProps<{
  open: boolean
  item: ResultItem | null
  filename: string | null
}>()

const emit = defineEmits<{
  (e: 'update:open', value: boolean): void
  (e: 'status-changed'): void
  (e: 'reanalyze', item: ResultItem): void
}>()

const activeImageIdx = ref(0)
const checkingStatus = ref(false)
const updatingStatus = ref(false)
const localStatus = ref<string>('active')
const lastCheckMessage = ref('')

const images = computed<string[]>(() => {
  const info = props.item?.商品信息
  if (!info) return []
  const list = info.商品图片列表?.filter(Boolean) || []
  if (list.length) return list
  return info.商品主图链接 ? [info.商品主图链接] : []
})

watch(
  () => [props.open, props.item] as const,
  ([isOpen, it]) => {
    if (isOpen && it) {
      activeImageIdx.value = 0
      localStatus.value = it._status || 'active'
      lastCheckMessage.value = it.live_status_check?.note || ''
    }
  },
)

function prevImage() {
  if (!images.value.length) return
  activeImageIdx.value = (activeImageIdx.value - 1 + images.value.length) % images.value.length
}

function nextImage() {
  if (!images.value.length) return
  activeImageIdx.value = (activeImageIdx.value + 1) % images.value.length
}

async function handleCheckLiveStatus() {
  if (!props.filename || !props.item) return
  checkingStatus.value = true
  try {
    const res = await checkItemLiveStatus(props.filename, props.item.商品信息.商品ID)
    localStatus.value = res.status
    lastCheckMessage.value = res.message
    toast({
      title: res.updated ? '状态检测完成' : '未能直接判定状态',
      description: res.message,
    })
    if (res.updated) emit('status-changed')
  } catch (e: any) {
    toast({ title: '检查在售状态失败', description: e.message, variant: 'destructive' })
  } finally {
    checkingStatus.value = false
  }
}

async function handleToggleSold() {
  if (!props.filename || !props.item) return
  const nextStatus = localStatus.value === 'sold' ? 'active' : 'sold'
  updatingStatus.value = true
  try {
    await updateSingleItemStatus(props.filename, props.item.商品信息.商品ID, nextStatus)
    localStatus.value = nextStatus
    lastCheckMessage.value = nextStatus === 'sold' ? '手动标记：已售出' : '手动标记：在售中'
    toast({ title: nextStatus === 'sold' ? '已标为已售出（将自动沉底）' : '已恢复为在售中' })
    emit('status-changed')
  } catch (e: any) {
    toast({ title: '更新状态失败', description: e.message, variant: 'destructive' })
  } finally {
    updatingStatus.value = false
  }
}
</script>

<template>
  <Dialog :open="open" @update:open="(val: boolean) => emit('update:open', val)">
    <DialogContent v-if="item" class="flex flex-col w-[calc(100vw-2rem)] sm:max-w-[920px] max-h-[90vh] overflow-y-auto overflow-x-hidden">
      <DialogHeader class="min-w-0 pr-6">
        <DialogTitle class="text-base leading-snug break-words">
          {{ item.商品信息.商品标题 }}
        </DialogTitle>
      </DialogHeader>

      <div class="grid min-w-0 gap-5 md:grid-cols-2">
        <!-- 左侧：多图相册（纯读本地存档 URL，不额外请求闲鱼） -->
        <div class="min-w-0 space-y-2.5">
          <div class="relative aspect-square overflow-hidden rounded-xl border bg-slate-100">
            <img
              v-if="images[activeImageIdx]"
              :src="images[activeImageIdx]"
              :alt="item.商品信息.商品标题"
              class="h-full w-full object-contain"
            />
            <div v-else class="flex h-full items-center justify-center text-sm text-gray-400">
              暂无图片
            </div>
            <template v-if="images.length > 1">
              <button
                type="button"
                class="absolute left-2 top-1/2 -translate-y-1/2 rounded-full bg-black/50 p-1.5 text-white hover:bg-black/70"
                @click="prevImage"
              >
                <ChevronLeft class="h-4 w-4" />
              </button>
              <button
                type="button"
                class="absolute right-2 top-1/2 -translate-y-1/2 rounded-full bg-black/50 p-1.5 text-white hover:bg-black/70"
                @click="nextImage"
              >
                <ChevronRight class="h-4 w-4" />
              </button>
              <span class="absolute bottom-2 right-2 rounded bg-black/60 px-2 py-0.5 text-xs text-white">
                {{ activeImageIdx + 1 }} / {{ images.length }}
              </span>
            </template>
          </div>

          <div v-if="images.length > 1" class="flex gap-1.5 overflow-x-auto pb-1">
            <button
              v-for="(url, idx) in images"
              :key="url + idx"
              type="button"
              class="h-14 w-14 shrink-0 overflow-hidden rounded-md border-2 transition-all"
              :class="idx === activeImageIdx ? 'border-blue-600' : 'border-transparent opacity-70 hover:opacity-100'"
              @click="activeImageIdx = idx"
            >
              <img :src="url" class="h-full w-full object-cover" loading="lazy" />
            </button>
          </div>
        </div>

        <!-- 右侧：价格、状态检测、完整正文与 AI 评估 -->
        <div class="min-w-0 flex flex-col space-y-3.5 text-sm">
          <!-- 价格与状态 -->
          <div class="flex flex-wrap items-center gap-2">
            <span class="text-2xl font-bold text-rose-600">{{ item.商品信息.当前售价 }}</span>
            <span v-if="item.商品信息.商品原价" class="text-xs text-gray-400 line-through">
              {{ item.商品信息.商品原价 }}
            </span>
            <span
              v-if="item.price_drop"
              class="rounded bg-emerald-100 px-2 py-0.5 text-xs font-medium text-emerald-800"
            >
              📉 直降 ¥{{ item.price_drop.drop_amount }}（-{{ item.price_drop.drop_percent }}%）
            </span>
            <span
              class="rounded px-2 py-0.5 text-xs font-medium"
              :class="
                localStatus === 'sold'
                  ? 'bg-gray-200 text-gray-700'
                  : localStatus === 'expired'
                    ? 'bg-amber-100 text-amber-800'
                    : 'bg-blue-100 text-blue-800'
              "
            >
              {{ localStatus === 'sold' ? '已售出' : localStatus === 'expired' ? '已下架' : '在售中' }}
            </span>
          </div>

          <!-- 按需实时检测在售状态 -->
          <div class="flex flex-wrap items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              :disabled="checkingStatus || updatingStatus"
              @click="handleCheckLiveStatus"
            >
              {{ checkingStatus ? '检测中…' : '🔍 查是否已售' }}
            </Button>
            <Button
              variant="outline"
              size="sm"
              :disabled="updatingStatus || checkingStatus"
              @click="handleToggleSold"
            >
              {{ localStatus === 'sold' ? '恢复在售' : '手动标为已售' }}
            </Button>
            <Button
              variant="outline"
              size="sm"
              @click="emit('reanalyze', item)"
            >
              <RefreshCw class="mr-1 h-3.5 w-3.5" />
              重分析
            </Button>
            <a
              :href="item.商品信息.商品链接"
              target="_blank"
              rel="noopener noreferrer"
              class="inline-flex h-8 items-center gap-1 rounded-md bg-blue-600 px-3 text-xs font-medium text-white hover:bg-blue-700"
            >
              去闲鱼查看 <ExternalLink class="h-3.5 w-3.5" />
            </a>
          </div>
          <p v-if="lastCheckMessage" class="text-xs text-gray-500">{{ lastCheckMessage }}</p>

          <!-- 完整正文描述 -->
          <div class="rounded-lg border bg-slate-50/70 p-3">
            <div class="mb-1 text-xs font-semibold text-gray-600">商品正文描述</div>
            <p class="whitespace-pre-wrap text-xs leading-relaxed text-gray-800">
              {{ item.商品信息.商品描述 || item.商品信息.商品标题 }}
            </p>
          </div>

          <!-- AI 完整评估 -->
          <div
            class="rounded-lg border p-3"
            :class="item.ai_analysis?.is_recommended ? 'border-emerald-200 bg-emerald-50/60' : 'border-slate-200 bg-slate-50/60'"
          >
            <div class="mb-1 flex items-center justify-between text-xs font-semibold">
              <span :class="item.ai_analysis?.is_recommended ? 'text-emerald-700' : 'text-slate-700'">
                AI 评估：{{ item.ai_analysis?.is_recommended ? '推荐购买' : '未推荐' }}
              </span>
              <span v-if="item.ai_analysis?.value_score" class="text-slate-500">
                评分 {{ item.ai_analysis.value_score }}
              </span>
            </div>
            <p class="whitespace-pre-wrap text-xs leading-relaxed text-gray-700">
              {{ item.ai_analysis?.reason || '暂无评估说明' }}
            </p>
          </div>

          <!-- 卖家信息与元信息 -->
          <div class="grid grid-cols-2 gap-2 rounded-lg border bg-white p-3 text-xs text-gray-600">
            <div>卖家：{{ item.卖家信息?.卖家昵称 || item.商品信息.卖家昵称 || '未知' }}</div>
            <div>地区：{{ item.商品信息.发货地区 || '未知' }}</div>
            <div>芝麻信用：{{ item.卖家信息?.卖家芝麻信用 || '未知' }}</div>
            <div>卖家好评率：{{ item.卖家信息?.作为卖家的好评率 || '未知' }}</div>
            <div>注册时长：{{ item.卖家信息?.卖家注册时长 || '未知' }}</div>
            <div>抓取时间：{{ (item.爬取时间 || '').replace('T', ' ').slice(0, 16) }}</div>
          </div>
        </div>
      </div>
    </DialogContent>
  </Dialog>
</template>
