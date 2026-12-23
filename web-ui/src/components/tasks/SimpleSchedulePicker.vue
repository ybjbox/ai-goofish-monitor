<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  buildSimpleCron,
  describeCron,
  parseCronToSimple,
  pickRandomStaggerMinute,
  type SimpleScheduleKind,
} from '@/lib/cronHelper'

const props = defineProps<{
  modelValue?: string | null
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: string): void
}>()

const kind = ref<SimpleScheduleKind>('manual')
const everyHours = ref(2)
const atMinute = ref(7)
const everyMinutes = ref(30)
const dailyHours = ref<number[]>([9, 20])
const dailyMinute = ref(10)
const customCron = ref('')
const showAdvanced = ref(false)
let internalUpdate = false

const hourOptions = [1, 2, 3, 4, 6, 8, 12]
const minuteStepOptions = [10, 15, 20, 30, 45]
const allHours = Array.from({ length: 24 }, (_, i) => i)

const modeButtons: { value: SimpleScheduleKind; label: string }[] = [
  { value: 'manual', label: '仅手动' },
  { value: 'interval_hours', label: '每隔几小时' },
  { value: 'interval_minutes', label: '每隔几分钟' },
  { value: 'daily', label: '每天定时' },
]

function syncFromProp(val: string | null | undefined) {
  const raw = String(val || '').trim()
  customCron.value = raw
  const parsed = parseCronToSimple(raw)
  kind.value = parsed.kind
  everyHours.value = parsed.everyHours
  atMinute.value = parsed.atMinute
  everyMinutes.value = parsed.everyMinutes
  dailyHours.value = [...parsed.dailyHours]
  dailyMinute.value = parsed.dailyMinute
  if (parsed.kind === 'custom') {
    showAdvanced.value = true
  }
}

watch(
  () => props.modelValue,
  (val) => {
    if (internalUpdate) {
      internalUpdate = false
      return
    }
    syncFromProp(val)
  },
  { immediate: true },
)

function emitCron(next: string) {
  internalUpdate = true
  customCron.value = next
  emit('update:modelValue', next)
}

function applySimple() {
  if (kind.value === 'custom') return
  const next = buildSimpleCron({
    kind: kind.value,
    everyHours: everyHours.value,
    atMinute: atMinute.value,
    everyMinutes: everyMinutes.value,
    dailyHours: dailyHours.value,
    dailyMinute: dailyMinute.value,
  })
  emitCron(next)
}

function selectKind(nextKind: SimpleScheduleKind) {
  kind.value = nextKind
  if (nextKind === 'interval_hours' && atMinute.value === 0) {
    atMinute.value = pickRandomStaggerMinute()
  }
  applySimple()
}

function toggleDailyHour(h: number) {
  const idx = dailyHours.value.indexOf(h)
  if (idx >= 0) {
    if (dailyHours.value.length <= 1) return
    dailyHours.value.splice(idx, 1)
  } else {
    dailyHours.value.push(h)
    dailyHours.value.sort((a, b) => a - b)
  }
  applySimple()
}

function handleRandomStagger() {
  const m = pickRandomStaggerMinute()
  if (kind.value === 'daily') dailyMinute.value = m
  else atMinute.value = m
  applySimple()
}

function handleCustomInput(value: string | number) {
  const str = String(value ?? '')
  customCron.value = str
  kind.value = parseCronToSimple(str).kind
  internalUpdate = true
  emit('update:modelValue', str)
}

const previewText = computed(() => describeCron(props.modelValue))
</script>

<template>
  <div class="space-y-2.5 rounded-lg border bg-slate-50/50 p-3">
    <!-- 模式切换 -->
    <div class="flex flex-wrap gap-1.5">
      <button
        v-for="btn in modeButtons"
        :key="btn.value"
        type="button"
        class="rounded-md border px-2.5 py-1 text-xs font-medium transition-colors"
        :class="
          kind === btn.value
            ? 'border-blue-600 bg-blue-600 text-white'
            : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-100'
        "
        @click="selectKind(btn.value)"
      >
        {{ btn.label }}
      </button>
      <button
        type="button"
        class="ml-auto text-xs text-slate-500 hover:text-blue-600 hover:underline"
        @click="showAdvanced = !showAdvanced"
      >
        {{ showAdvanced ? '收起高级 Cron' : '高级 Cron' }}
      </button>
    </div>

    <!-- 每隔几小时 -->
    <div v-if="kind === 'interval_hours'" class="flex flex-wrap items-center gap-2 text-xs text-slate-700">
      <span>每隔</span>
      <select
        v-model.number="everyHours"
        class="h-8 rounded-md border bg-white px-2 text-xs"
        @change="applySimple"
      >
        <option v-for="h in hourOptions" :key="h" :value="h">{{ h }} 小时</option>
      </select>
      <span>在每小时第</span>
      <Input
        v-model.number="atMinute"
        type="number"
        min="0"
        max="59"
        class="h-8 w-16 bg-white text-center text-xs"
        @change="applySimple"
      />
      <span>分执行</span>
      <Button type="button" variant="outline" size="sm" class="h-8 px-2 text-xs" @click="handleRandomStagger">
        🎲 随机错峰
      </Button>
    </div>

    <!-- 每隔几分钟 -->
    <div v-else-if="kind === 'interval_minutes'" class="flex flex-wrap items-center gap-2 text-xs text-slate-700">
      <span>每隔</span>
      <select
        v-model.number="everyMinutes"
        class="h-8 rounded-md border bg-white px-2 text-xs"
        @change="applySimple"
      >
        <option v-for="m in minuteStepOptions" :key="m" :value="m">{{ m }} 分钟</option>
      </select>
      <span>执行一次（注意：间隔太短容易触发闲鱼风控）</span>
    </div>

    <!-- 每天固定时间 -->
    <div v-else-if="kind === 'daily'" class="space-y-2 text-xs text-slate-700">
      <div class="flex flex-wrap items-center gap-2">
        <span>点击选择每天执行的小时（可多选），在第</span>
        <Input
          v-model.number="dailyMinute"
          type="number"
          min="0"
          max="59"
          class="h-8 w-16 bg-white text-center text-xs"
          @change="applySimple"
        />
        <span>分运行</span>
        <Button type="button" variant="outline" size="sm" class="h-8 px-2 text-xs" @click="handleRandomStagger">
          🎲 随机错峰
        </Button>
      </div>
      <div class="grid grid-cols-8 gap-1 sm:grid-cols-12">
        <button
          v-for="h in allHours"
          :key="h"
          type="button"
          class="rounded border py-1 text-[11px] font-medium transition-colors"
          :class="
            dailyHours.includes(h)
              ? 'border-blue-600 bg-blue-600 text-white'
              : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-100'
          "
          @click="toggleDailyHour(h)"
        >
          {{ String(h).padStart(2, '0') }}点
        </button>
      </div>
    </div>

    <!-- 大白话预览 -->
    <div class="flex flex-wrap items-center justify-between gap-2 rounded bg-white px-2.5 py-1.5 text-xs border">
      <span class="font-medium text-slate-700">当前定时：{{ previewText }}</span>
      <code v-if="modelValue" class="text-[11px] text-slate-400">{{ modelValue }}</code>
    </div>

    <!-- 高级手动 Cron -->
    <div v-if="showAdvanced" class="space-y-1 pt-1">
      <Input
        :model-value="customCron"
        placeholder="标准 5 段 Cron，如 7 */2 * * *"
        class="h-8 bg-white text-xs font-mono"
        @update:model-value="handleCustomInput"
      />
      <p class="text-[11px] text-slate-500">
        格式：分 时 日 月 周（开启多任务自动排队后，即便多个任务同一时间触发也会自动错峰串行）
      </p>
    </div>
  </div>
</template>
