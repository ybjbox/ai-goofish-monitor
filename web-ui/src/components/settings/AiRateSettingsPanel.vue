<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import type { AiSettings, SystemStatus } from '@/api/settings'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog'
import { toast } from '@/components/ui/toast'
import {
  applyPreset, createAiModel, createPreset, deleteAiModel, deletePreset,
  fetchProviderModels, getRateSettings, listAiModels, listPresets,
  reorderAiModels, resetBuiltinPresets, testAiModel, updateAiModel, updatePreset,
  updateRateSettings,
  type AiModel, type RatePreset, type RateSettings,
} from '@/api/aiRate'

const props = defineProps<{
  aiSettings: AiSettings
  systemStatus: SystemStatus | null
  isReady: boolean
  isSaving: boolean
}>()

const emit = defineEmits<{
  (e: 'test-ai'): void
  (e: 'save-ai'): void
}>()

const { t } = useI18n()

const settings = ref<RateSettings | null>(null)
const presets = ref<RatePreset[]>([])
const models = ref<AiModel[]>([])
const selectedPresetId = ref<string>('')
const isPresetManagerOpen = ref(false)
const editingPreset = ref<RatePreset | null>(null)
const editingModel = ref<Record<string, any> | null>(null)
const fetchedModels = ref<string[]>([])
const envFetchedModels = ref<string[]>([])
const busy = ref(false)
const testingModelId = ref<number | 'draft' | null>(null)
const isEnvExpanded = ref(false)
const envExpandTouched = ref(false)
const confirmDeleteModelId = ref<number | null>(null)
const confirmDeletePresetId = ref<number | null>(null)
let deleteConfirmTimer: ReturnType<typeof setTimeout> | null = null

function armDeleteConfirm(target: 'model' | 'preset', id: number) {
  if (deleteConfirmTimer) clearTimeout(deleteConfirmTimer)
  if (target === 'model') {
    confirmDeleteModelId.value = id
    confirmDeletePresetId.value = null
  } else {
    confirmDeletePresetId.value = id
    confirmDeleteModelId.value = null
  }
  deleteConfirmTimer = setTimeout(() => {
    confirmDeleteModelId.value = null
    confirmDeletePresetId.value = null
  }, 4000)
}

function clearDeleteConfirm() {
  if (deleteConfirmTimer) clearTimeout(deleteConfirmTimer)
  confirmDeleteModelId.value = null
  confirmDeletePresetId.value = null
}

async function handleToggleFallback(enabled: boolean) {
  await run(
    async () => {
      await updateRateSettings({ fallback_to_env: Boolean(enabled) })
    },
    enabled ? '已开启默认模型兜底' : '已关闭默认模型兜底',
  )
}

async function handleConfirmDeleteModel(id: number) {
  clearDeleteConfirm()
  await run(async () => {
    await deleteAiModel(id)
  }, '模型已删除')
}

async function handleConfirmDeletePreset(preset: RatePreset) {
  clearDeleteConfirm()
  await run(async () => {
    await deletePreset(preset.id)
  }, `已删除预设：${preset.name}`)
}

const rateFields = [
  { key: 'rpm', label: 'RPM（每分钟请求，0=不限）' },
  { key: 'tpm', label: 'TPM（每分钟输入 token，0=不限）' },
  { key: 'concurrency', label: '全局并发' },
  { key: 'max_images', label: '单次最多图片数' },
  { key: 'daily_limit', label: '每日请求上限（0=不限）' },
  { key: 'retry_base_delay', label: '重试退避基数（秒）' },
] as const

const enabledModels = computed(() => models.value.filter((m) => m.enabled))
const isMultiModelActive = computed(() => enabledModels.value.length > 0)
const totalTodayCalls = computed(() => {
  const multiCalls = models.value.reduce((sum, m) => sum + (m.today_count ?? 0), 0)
  return multiCalls + (settings.value?.today_count ?? 0)
})
const presetMap = computed(() => new Map(presets.value.map((p) => [p.id, p])))

function formatPresetBrief(p: RatePreset): string {
  const rpm = p.rpm ? `${p.rpm} RPM` : 'RPM不限'
  const daily = p.daily_limit ? `日${p.daily_limit}` : '日不限'
  return `${rpm} · 并发${p.concurrency} · 图${p.max_images} · ${daily}`
}

function modelPresetLabel(model: AiModel): string {
  if (model.preset_id && presetMap.value.has(model.preset_id)) {
    const p = presetMap.value.get(model.preset_id)!
    return `${p.name}（${p.rpm || '不限'} RPM / 并发${p.concurrency}）`
  }
  return '使用全局限速'
}

async function load() {
  try {
    const [loadedSettings, loadedPresets, loadedModels] = await Promise.all([
      getRateSettings(),
      listPresets(),
      listAiModels(),
    ])
    settings.value = loadedSettings
    presets.value = loadedPresets
    models.value = loadedModels
    if (loadedSettings.active_preset_id && loadedPresets.some((p) => p.id === loadedSettings.active_preset_id)) {
      selectedPresetId.value = String(loadedSettings.active_preset_id)
    } else if (!loadedPresets.some((p) => String(p.id) === selectedPresetId.value)) {
      selectedPresetId.value = ''
    }
    if (!envExpandTouched.value) {
      isEnvExpanded.value = loadedModels.every((m) => !m.enabled)
    }
  } catch (e: any) {
    toast({ title: '加载 AI 设置失败', description: e.message, variant: 'destructive' })
  }
}
onMounted(load)

function toggleEnvExpanded() {
  envExpandTouched.value = true
  isEnvExpanded.value = !isEnvExpanded.value
}

async function run(action: () => Promise<void>, okMsg: string) {
  busy.value = true
  try {
    await action()
    toast({ title: okMsg })
    await load()
  } catch (e: any) {
    toast({ title: '操作失败', description: e.message, variant: 'destructive' })
  } finally {
    busy.value = false
  }
}

const saveSettings = () => run(async () => {
  if (settings.value) await updateRateSettings(settings.value)
}, '限速参数已保存')

const applySelectedPreset = () => run(async () => {
  if (selectedPresetId.value) await applyPreset(Number(selectedPresetId.value))
}, '预设已应用到全局参数')

function editPreset(preset: RatePreset) {
  editingPreset.value = { ...preset }
}

const savePreset = () => run(async () => {
  if (!editingPreset.value) return
  const { id, is_builtin, ...data } = editingPreset.value
  if (id > 0) await updatePreset(id, data)
  else await createPreset(data)
  editingPreset.value = null
}, '预设已保存')

function newPreset() {
  editingPreset.value = {
    id: -1, name: '', rpm: 0, tpm: 0, concurrency: 1,
    max_images: 10, retry_base_delay: 5, daily_limit: 0, is_builtin: false,
  }
}

function newModel() {
  editingModel.value = {
    id: -1, name: '', base_url: '', api_key: '', model: '',
    preset_id: null, enabled: true,
  }
  fetchedModels.value = []
}

function editModel(model: AiModel) {
  editingModel.value = { ...model, api_key: '' }
  fetchedModels.value = []
}

const saveModel = () => run(async () => {
  if (!editingModel.value) return
  const { id, ...data } = editingModel.value
  if (id > 0) await updateAiModel(id, data)
  else await createAiModel(data)
  editingModel.value = null
}, '模型已保存')

async function fetchModelsForDraft() {
  if (!editingModel.value?.base_url) {
    toast({ title: '请先填写 Base URL', variant: 'destructive' })
    return
  }
  busy.value = true
  try {
    fetchedModels.value = await fetchProviderModels(
      editingModel.value.base_url,
      editingModel.value.api_key || '',
      { modelId: editingModel.value.id > 0 ? editingModel.value.id : undefined },
    )
    toast({ title: `已获取 ${fetchedModels.value.length} 个模型` })
  } catch (e: any) {
    toast({ title: '获取模型列表失败', description: e.message, variant: 'destructive' })
  } finally {
    busy.value = false
  }
}

async function fetchModelsForEnv() {
  const baseUrl = props.aiSettings.OPENAI_BASE_URL || ''
  if (!baseUrl.trim()) {
    toast({ title: '请先填写 API Base URL', variant: 'destructive' })
    return
  }
  busy.value = true
  try {
    envFetchedModels.value = await fetchProviderModels(
      baseUrl,
      props.aiSettings.OPENAI_API_KEY || '',
      { useEnvKey: true },
    )
    toast({ title: `已获取 ${envFetchedModels.value.length} 个模型` })
  } catch (e: any) {
    toast({ title: '获取模型列表失败', description: e.message, variant: 'destructive' })
  } finally {
    busy.value = false
  }
}

async function handleTestSavedModel(model: AiModel) {
  testingModelId.value = model.id
  try {
    const res = await testAiModel({ model_id: model.id })
    toast({ title: `${model.name} 连接成功`, description: res.message })
  } catch (e: any) {
    toast({ title: `${model.name} 连接失败`, description: e.message, variant: 'destructive' })
  } finally {
    testingModelId.value = null
  }
}

async function handleTestDraftModel() {
  if (!editingModel.value) return
  testingModelId.value = 'draft'
  try {
    const res = await testAiModel({
      model_id: editingModel.value.id > 0 ? editingModel.value.id : undefined,
      base_url: editingModel.value.base_url || '',
      api_key: editingModel.value.api_key || '',
      model: editingModel.value.model || '',
    })
    toast({ title: '连接测试成功', description: res.message })
  } catch (e: any) {
    toast({ title: '连接测试失败', description: e.message, variant: 'destructive' })
  } finally {
    testingModelId.value = null
  }
}

async function moveModel(index: number, delta: number) {
  const next = index + delta
  if (next < 0 || next >= models.value.length) return
  const ids = models.value.map((m) => m.id)
  const current = ids[index]!
  ids[index] = ids[next]!
  ids[next] = current
  await run(async () => { await reorderAiModels(ids) }, '优先级已更新')
}
</script>

<template>
  <div class="space-y-4">
    <!-- 顶部一句话状态条 -->
    <div
      class="flex flex-wrap items-center justify-between gap-2 rounded-lg border px-4 py-2.5 text-sm"
      :class="isMultiModelActive ? 'border-emerald-200 bg-emerald-50/70 text-emerald-900' : 'border-blue-200 bg-blue-50/70 text-blue-900'"
    >
      <div class="flex flex-wrap items-center gap-2">
        <span
          class="inline-block h-2 w-2 rounded-full"
          :class="isMultiModelActive ? 'bg-emerald-500' : 'bg-blue-500'"
        />
        <span v-if="isMultiModelActive" class="font-medium">
          当前生效：多模型模式（{{ enabledModels.length }} 个启用，按优先级调用）
        </span>
        <span v-else class="font-medium">
          当前生效：默认单模型（{{ aiSettings.OPENAI_MODEL_NAME || '未配置' }}）
        </span>
        <span
          v-if="isMultiModelActive && settings?.fallback_to_env"
          class="rounded bg-emerald-100 px-2 py-0.5 text-xs text-emerald-800"
        >
          已开启默认模型兜底
        </span>
      </div>
      <span class="text-xs opacity-80">今日累计调用 {{ totalTodayCalls }} 次</span>
    </div>

    <!-- 卡片 1：AI 模型配置（主角置顶 + 底部折叠默认模型/代理） -->
    <Card>
      <CardHeader class="flex flex-row items-start justify-between gap-4 space-y-0 pb-4">
        <div class="space-y-1">
          <CardTitle>AI 模型配置</CardTitle>
          <CardDescription>
            按优先级从上到下调用，遇到 429 / 503 / 日上限自动冷却并切换下一个；无启用模型时使用下方默认模型。
          </CardDescription>
        </div>
        <Button size="sm" :disabled="busy" @click="newModel">+ 新增模型</Button>
      </CardHeader>

      <CardContent class="space-y-4">
        <!-- 多模型优先级列表 -->
        <div v-if="!models.length" class="rounded-lg border border-dashed px-4 py-5 text-center text-sm text-gray-500">
          暂未添加多模型，当前使用下方默认模型。点击右上角「+ 新增模型」可配置多模型自动切换。
        </div>

        <div v-else class="space-y-2">
          <div
            v-for="(model, index) in models"
            :key="model.id"
            class="flex flex-wrap items-center justify-between gap-3 rounded-lg border px-3.5 py-2.5 text-sm transition-colors"
            :class="model.enabled ? 'bg-white' : 'bg-slate-50/80 opacity-75'"
          >
            <div class="flex min-w-0 flex-wrap items-center gap-2">
              <span
                class="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-xs font-semibold"
                :class="model.enabled ? 'bg-blue-100 text-blue-700' : 'bg-gray-200 text-gray-600'"
              >
                {{ index + 1 }}
              </span>
              <span class="font-medium text-gray-900">{{ model.name }}</span>
              <code class="rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-700">{{ model.model }}</code>
              <span class="rounded bg-blue-50 px-2 py-0.5 text-xs text-blue-700">
                {{ modelPresetLabel(model) }}
              </span>
              <span class="text-xs text-gray-500">今日 {{ model.today_count ?? 0 }} 次</span>
              <span
                v-if="model.cooldown_until * 1000 > Date.now()"
                class="rounded bg-amber-100 px-1.5 py-0.5 text-xs text-amber-800"
              >
                冷却中
              </span>
            </div>

            <div class="flex items-center gap-3 text-xs">
              <div class="flex items-center gap-1.5">
                <Switch
                  :model-value="Boolean(model.enabled)"
                  :title="model.enabled ? '已启用（点击停用）' : '已停用（点击启用）'"
                  @update:model-value="(v: boolean) => run(async () => { await updateAiModel(model.id, { enabled: Boolean(v) }) }, v ? '已启用模型' : '已停用模型')"
                />
                <span :class="model.enabled ? 'text-emerald-700' : 'text-gray-400'">
                  {{ model.enabled ? '启用' : '停用' }}
                </span>
              </div>
              <template v-if="models.length > 1">
                <button
                  class="text-gray-600 hover:text-gray-900 disabled:opacity-30"
                  :disabled="busy || index === 0"
                  title="上移优先级"
                  @click="moveModel(index, -1)"
                >
                  ↑
                </button>
                <button
                  class="text-gray-600 hover:text-gray-900 disabled:opacity-30"
                  :disabled="busy || index === models.length - 1"
                  title="下移优先级"
                  @click="moveModel(index, 1)"
                >
                  ↓
                </button>
              </template>
              <button
                class="text-emerald-600 hover:underline disabled:opacity-40"
                :disabled="testingModelId !== null"
                @click="handleTestSavedModel(model)"
              >
                {{ testingModelId === model.id ? '测试中…' : '测试' }}
              </button>
              <button class="text-blue-600 hover:underline" @click="editModel(model)">编辑</button>
              <template v-if="confirmDeleteModelId === model.id">
                <button
                  class="rounded bg-red-600 px-2 py-0.5 font-medium text-white hover:bg-red-700"
                  :disabled="busy"
                  @click="handleConfirmDeleteModel(model.id)"
                >
                  确认删除?
                </button>
                <button class="text-gray-500 hover:underline" @click="clearDeleteConfirm">
                  取消
                </button>
              </template>
              <button
                v-else
                class="text-red-600 hover:underline"
                :disabled="busy"
                @click="armDeleteConfirm('model', model.id)"
              >
                删除
              </button>
            </div>
          </div>
        </div>

        <!-- 一体化折叠区：默认模型与全局代理（.env） -->
        <div class="rounded-lg border bg-slate-50/60">
          <div
            role="button"
            tabindex="0"
            class="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5 text-sm hover:bg-slate-100/70 cursor-pointer"
            @click="toggleEnvExpanded"
            @keydown.enter.prevent="toggleEnvExpanded"
          >
            <div class="flex flex-wrap items-center gap-2">
              <span class="font-medium text-gray-800">默认模型与代理设置（.env）</span>
              <span class="text-xs text-gray-500">
                {{ aiSettings.OPENAI_MODEL_NAME || '未配置模型' }}
                · 代理：{{ aiSettings.PROXY_URL || '未配置' }}
              </span>
              <span
                v-if="isMultiModelActive"
                class="rounded px-1.5 py-0.5 text-xs"
                :class="settings?.fallback_to_env ? 'bg-emerald-100 text-emerald-700' : 'bg-gray-200 text-gray-600'"
              >
                {{ settings?.fallback_to_env ? '兜底生效' : '未启用（多模型优先）' }}
              </span>
            </div>
            <div class="flex items-center gap-3">
              <div
                v-if="isMultiModelActive && settings"
                class="flex items-center gap-1.5 text-xs text-gray-600"
                title="开启后，当上方多模型全部限流或冷却时，自动回退调用默认模型"
                @click.stop
              >
                <span>兜底回退</span>
                <Switch
                  :model-value="Boolean(settings.fallback_to_env)"
                  :disabled="busy"
                  @update:model-value="(v: boolean) => handleToggleFallback(Boolean(v))"
                />
              </div>
              <span class="shrink-0 text-xs text-blue-600">{{ isEnvExpanded ? '收起' : '展开编辑' }}</span>
            </div>
          </div>

          <div v-if="isEnvExpanded" class="border-t bg-white px-4 py-4">
            <div v-if="isReady" class="space-y-4">
              <div class="grid gap-3 md:grid-cols-2">
                <div class="grid gap-1.5">
                  <Label>API Base URL</Label>
                  <Input v-model="aiSettings.OPENAI_BASE_URL" placeholder="https://api.openai.com/v1" />
                </div>
                <div class="grid gap-1.5">
                  <Label>API Key</Label>
                  <Input
                    v-model="aiSettings.OPENAI_API_KEY"
                    type="password"
                    :placeholder="t('settings.ai.keyPlaceholder')"
                  />
                  <p class="text-xs text-gray-500">
                    {{ systemStatus?.env_file.openai_api_key_set ? t('settings.ai.keyConfigured') : t('settings.ai.keyMissing') }}
                  </p>
                </div>
                <div class="grid gap-1.5">
                  <Label>{{ t('settings.ai.modelName') }}</Label>
                  <div class="flex gap-2">
                    <Input
                      v-model="aiSettings.OPENAI_MODEL_NAME"
                      placeholder="glm-4.6v-flash"
                      list="env-fetched-models"
                    />
                    <Button variant="outline" size="sm" :disabled="busy" @click="fetchModelsForEnv">
                      获取模型
                    </Button>
                  </div>
                  <datalist id="env-fetched-models">
                    <option v-for="m in envFetchedModels" :key="m" :value="m" />
                  </datalist>
                  <select
                    v-if="envFetchedModels.length"
                    v-model="aiSettings.OPENAI_MODEL_NAME"
                    class="h-9 rounded-md border px-2 text-sm"
                  >
                    <option v-for="m in envFetchedModels" :key="m" :value="m">{{ m }}</option>
                  </select>
                </div>
                <div class="grid gap-1.5">
                  <Label>{{ t('settings.ai.proxy') }}（公网多模型也会自动继承）</Label>
                  <Input v-model="aiSettings.PROXY_URL" placeholder="http://127.0.0.1:7890" />
                </div>
              </div>
              <div class="flex gap-2">
                <Button variant="outline" size="sm" :disabled="isSaving" @click="emit('test-ai')">
                  {{ t('settings.ai.testConnection') }}
                </Button>
                <Button size="sm" :disabled="isSaving" @click="emit('save-ai')">
                  {{ t('settings.ai.save') }}
                </Button>
              </div>
            </div>
            <p v-else class="py-4 text-sm text-gray-500">{{ t('settings.ai.loading') }}</p>
          </div>
        </div>
      </CardContent>
    </Card>

    <!-- 卡片 2：全局限速与平台预设（紧凑单行预设工具栏） -->
    <Card>
      <CardHeader class="flex flex-wrap flex-row items-center justify-between gap-3 space-y-0 pb-4">
        <div class="space-y-1">
          <CardTitle>全局限速参数</CardTitle>
          <CardDescription>
            所有监控任务共享限额；已单独绑定预设的模型按各自预设限速，全局并发始终对所有模型共同生效。
          </CardDescription>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <select
            v-model="selectedPresetId"
            class="h-8 max-w-[260px] rounded-md border border-input bg-background px-2.5 text-xs shadow-xs focus:outline-none focus:ring-1 focus:ring-ring"
          >
            <option value="">快速套用平台预设…</option>
            <option v-for="p in presets" :key="p.id" :value="String(p.id)">
              {{ p.name }}（{{ p.rpm || '不限' }} RPM / 并发{{ p.concurrency }}）
            </option>
          </select>
          <Button variant="outline" size="sm" :disabled="busy || !selectedPresetId" @click="applySelectedPreset">
            应用
          </Button>
          <Button variant="outline" size="sm" :disabled="busy" @click="isPresetManagerOpen = true">
            管理预设 ({{ presets.length }})
          </Button>
        </div>
      </CardHeader>

      <CardContent v-if="settings" class="space-y-4">
        <div class="grid gap-3 md:grid-cols-3">
          <div v-for="f in rateFields" :key="f.key" class="grid gap-1">
            <Label class="text-xs text-gray-600">{{ f.label }}</Label>
            <Input v-model.number="(settings as any)[f.key]" type="number" />
          </div>
          <div class="grid gap-1">
            <Label class="text-xs text-gray-600">排队超时（秒）</Label>
            <Input v-model.number="settings.queue_timeout_seconds" type="number" />
          </div>
          <div class="flex items-center justify-between rounded-md border px-3 py-2 md:col-span-2">
            <div>
              <Label class="block text-sm">AI 请求数据瘦身（省 30%~60% 流量）</Label>
              <span class="text-xs text-gray-500">
                自动去掉卖家头像/图片链接等冗余字段并压缩 JSON，100% 保留商品和评价文字
              </span>
            </div>
            <Switch
              :model-value="settings.slim_ai_payload !== false"
              :disabled="busy"
              @update:model-value="(v: boolean) => run(async () => { await updateRateSettings({ slim_ai_payload: Boolean(v) }) }, v ? '已开启 AI 数据瘦身' : '已关闭 AI 数据瘦身')"
            />
          </div>
        </div>
        <Button size="sm" :disabled="busy" @click="saveSettings">保存限速参数</Button>

        <!-- AI 失败自动重试配置 -->
        <div class="border-t pt-4">
          <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
            <div>
              <div class="text-sm font-medium text-gray-900">🔄 AI 分析失败自动重试（0 闲鱼风控风险）</div>
              <div class="text-xs text-gray-500">
                后台定期用已存档图片自动补跑网络抖动导致的失败记录（失败冷静 10 分钟后再试，连续 5 条失败自动熔断），补跑命中推荐自动补发通知
              </div>
            </div>
            <div class="flex items-center gap-2 text-xs">
              <Switch
                :model-value="settings.auto_reanalyze_enabled !== false"
                :disabled="busy"
                @update:model-value="(v: boolean) => run(async () => { await updateRateSettings({ auto_reanalyze_enabled: Boolean(v) }) }, v ? '已开启 AI 失败自动重试' : '已关闭 AI 失败自动重试')"
              />
              <span :class="settings.auto_reanalyze_enabled !== false ? 'text-emerald-700 font-medium' : 'text-gray-400'">
                {{ settings.auto_reanalyze_enabled !== false ? '已开启' : '已关闭' }}
              </span>
            </div>
          </div>
          <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div class="grid gap-1">
              <Label class="text-xs text-gray-600">巡检间隔（分钟）</Label>
              <Input v-model.number="settings.auto_reanalyze_interval_minutes" type="number" min="5" max="1440" />
            </div>
            <div class="grid gap-1">
              <Label class="text-xs text-gray-600">单条最多自动重试（次）</Label>
              <Input v-model.number="settings.auto_reanalyze_max_retries" type="number" min="1" max="20" />
            </div>
            <div class="grid gap-1">
              <Label class="text-xs text-gray-600">单次最多自动补跑（条）</Label>
              <Input v-model.number="settings.auto_reanalyze_batch_limit" type="number" min="1" max="200" />
            </div>
            <div class="flex items-end justify-end">
              <Button size="sm" :disabled="busy" @click="saveSettings">保存自动重试设置</Button>
            </div>
          </div>
          <div v-if="settings.auto_reanalyze_status" class="mt-2 text-xs text-gray-500">
            <span v-if="settings.auto_reanalyze_status.sweeping" class="text-blue-600 font-medium">
              正在后台巡检补跑中…
            </span>
            <span v-else>{{ settings.auto_reanalyze_status.last_summary }}</span>
          </div>
        </div>
      </CardContent>
      <CardContent v-else class="py-6 text-sm text-gray-500">加载中…</CardContent>
    </Card>

    <!-- 卡片 3：防风控与多任务排队 -->
    <Card>
      <CardHeader class="flex flex-wrap flex-row items-center justify-between gap-3 space-y-0 pb-4">
        <div class="space-y-1">
          <CardTitle>防风控与多任务排队</CardTitle>
          <CardDescription>
            防止多个监控任务同一秒同时启动撞同一个账号/IP 触发闲鱼滑块验证；同一账号触发风控时自动避让 15 分钟。
          </CardDescription>
        </div>
        <div v-if="settings" class="flex items-center gap-2 text-xs">
          <Switch
            :model-value="settings.task_queue_enabled !== false"
            :disabled="busy"
            @update:model-value="(v: boolean) => run(async () => { await updateRateSettings({ task_queue_enabled: Boolean(v) }) }, v ? '已开启多任务自动排队' : '已关闭多任务自动排队')"
          />
          <span :class="settings.task_queue_enabled !== false ? 'text-emerald-700 font-medium' : 'text-gray-400'">
            {{ settings.task_queue_enabled !== false ? '排队已开启' : '排队已关闭' }}
          </span>
        </div>
      </CardHeader>

      <CardContent v-if="settings">
        <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          <div class="grid gap-1">
            <Label class="text-xs text-gray-600">同时运行爬虫上限</Label>
            <Input v-model.number="settings.max_concurrent_tasks" type="number" min="1" />
          </div>
          <div class="grid gap-1">
            <Label class="text-xs text-gray-600">任务间最短冷却（秒）</Label>
            <Input v-model.number="settings.task_cooldown_min_seconds" type="number" min="0" />
          </div>
          <div class="grid gap-1">
            <Label class="text-xs text-gray-600">任务间最长冷却（秒）</Label>
            <Input v-model.number="settings.task_cooldown_max_seconds" type="number" min="0" />
          </div>
          <div class="grid gap-1">
            <Label class="text-xs text-gray-600">定时随机偏移（秒，0=关）</Label>
            <Input v-model.number="settings.cron_jitter_seconds" type="number" min="0" />
          </div>
          <div class="grid gap-1">
            <Label class="text-xs text-gray-600">单次最多抓新详情（条，0=不限）</Label>
            <Input v-model.number="settings.max_items_per_run" type="number" min="0" />
          </div>
        </div>
        <div class="mt-3 flex flex-wrap items-center justify-between gap-2">
          <span class="text-xs text-gray-500">
            推荐保持「同时运行上限 = 1」「单次最多抓新详情 = 20」：换新关键词也不会一口气连点几百个详情页撞风控，遇到风控验证会立即终止本轮。
          </span>
          <Button size="sm" :disabled="busy" @click="saveSettings">保存防风控设置</Button>
        </div>

        <!-- 老商品降价自动重评配置 -->
        <div class="mt-4 border-t pt-4">
          <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
            <div>
              <div class="text-sm font-medium text-gray-900">📉 老商品降价自动重评与推送（0 额外闲鱼请求）</div>
              <div class="text-xs text-gray-500">
                搜索页再次扫到已入库的在售商品时，若同时达到以下降价金额与比例门槛，自动重评并推送降价提醒
              </div>
            </div>
            <div class="flex items-center gap-2 text-xs">
              <Switch
                :model-value="settings.price_drop_reeval_enabled !== false"
                :disabled="busy"
                @update:model-value="(v: boolean) => run(async () => { await updateRateSettings({ price_drop_reeval_enabled: Boolean(v) }) }, v ? '已开启老商品降价自动重评' : '已关闭老商品降价自动重评')"
              />
              <span :class="settings.price_drop_reeval_enabled !== false ? 'text-emerald-700 font-medium' : 'text-gray-400'">
                {{ settings.price_drop_reeval_enabled !== false ? '已开启' : '已关闭' }}
              </span>
            </div>
          </div>
          <div class="grid gap-3 md:grid-cols-3">
            <div class="grid gap-1">
              <Label class="text-xs text-gray-600">最小降价金额（元）</Label>
              <Input v-model.number="settings.price_drop_min_amount" type="number" min="0" />
            </div>
            <div class="grid gap-1">
              <Label class="text-xs text-gray-600">最小降价比例（%）</Label>
              <Input v-model.number="settings.price_drop_min_percent" type="number" min="0" />
            </div>
            <div class="flex items-end justify-end">
              <Button size="sm" :disabled="busy" @click="saveSettings">保存降价门槛</Button>
            </div>
          </div>
        </div>
      </CardContent>
      <CardContent v-else class="py-6 text-sm text-gray-500">加载中…</CardContent>
    </Card>

    <!-- 弹窗 1：新增 / 编辑模型 -->
    <Dialog
      :open="Boolean(editingModel)"
      @update:open="(open: boolean) => { if (!open) editingModel = null }"
    >
      <DialogContent v-if="editingModel" class="sm:max-w-[580px] max-h-[85vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{{ editingModel.id > 0 ? '编辑模型' : '新增模型' }}</DialogTitle>
          <DialogDescription>
            配置 OpenAI 兼容接口地址、密钥和模型 ID，可绑定独立限速预设。
          </DialogDescription>
        </DialogHeader>

        <div class="grid gap-3 md:grid-cols-2">
          <div class="grid gap-1">
            <Label>显示名称</Label>
            <Input v-model="editingModel.name" placeholder="例如：Agnes AI" />
          </div>
          <div class="grid gap-1">
            <Label>绑定限速预设</Label>
            <select v-model="editingModel.preset_id" class="h-9 rounded-md border bg-white px-2 text-sm">
              <option :value="null">使用全局限速参数</option>
              <option v-for="p in presets" :key="p.id" :value="p.id">
                {{ p.name }}（{{ p.rpm || '不限' }} RPM / 并发{{ p.concurrency }}）
              </option>
            </select>
          </div>
          <div class="grid gap-1 md:col-span-2">
            <Label>Base URL</Label>
            <Input v-model="editingModel.base_url" placeholder="https://open.bigmodel.cn/api/paas/v4" />
          </div>
          <div class="grid gap-1 md:col-span-2">
            <Label>API Key{{ editingModel.id > 0 ? '（留空表示不修改）' : '' }}</Label>
            <Input v-model="editingModel.api_key" type="password" />
          </div>
          <div class="grid gap-1 md:col-span-2">
            <Label>模型 ID</Label>
            <div class="flex gap-2">
              <Input v-model="editingModel.model" placeholder="agnes-3.0-flash" list="fetched-models" />
              <Button variant="outline" :disabled="busy" @click="fetchModelsForDraft">获取模型</Button>
            </div>
            <datalist id="fetched-models">
              <option v-for="m in fetchedModels" :key="m" :value="m" />
            </datalist>
            <select
              v-if="fetchedModels.length"
              v-model="editingModel.model"
              class="h-9 rounded-md border bg-white px-2 text-sm"
            >
              <option v-for="m in fetchedModels" :key="m" :value="m">{{ m }}</option>
            </select>
          </div>
        </div>

        <DialogFooter class="flex flex-wrap justify-between gap-2 sm:justify-between">
          <Button
            variant="outline"
            :disabled="testingModelId !== null"
            @click="handleTestDraftModel"
          >
            {{ testingModelId === 'draft' ? '测试中…' : '测试连接' }}
          </Button>
          <div class="flex gap-2">
            <Button variant="outline" @click="editingModel = null">取消</Button>
            <Button :disabled="busy" @click="saveModel">保存模型</Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>

    <!-- 弹窗 2：管理平台预设（支持删除内置预设 & 一键恢复） -->
    <Dialog v-model:open="isPresetManagerOpen">
      <DialogContent class="sm:max-w-[660px] max-h-[85vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>管理平台限速预设</DialogTitle>
          <DialogDescription>
            可编辑或删除任意预设（包含内置预设）；若需找回已删除或修改的内置预设，点击「恢复内置默认」即可。
          </DialogDescription>
        </DialogHeader>

        <div class="flex flex-wrap gap-2">
          <Button size="sm" :disabled="busy" @click="newPreset">+ 新增预设</Button>
          <Button
            variant="outline"
            size="sm"
            :disabled="busy"
            @click="run(async () => { await resetBuiltinPresets() }, '已恢复全部内置预设')"
          >
            恢复内置默认
          </Button>
        </div>

        <div v-if="!presets.length" class="rounded border border-dashed py-6 text-center text-sm text-gray-500">
          暂无预设，可点击「新增预设」或「恢复内置默认」。
        </div>
        <div v-else class="space-y-2">
          <div
            v-for="p in presets"
            :key="p.id"
            class="flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2 text-sm"
          >
            <div class="min-w-0">
              <span class="font-medium text-gray-900">{{ p.name }}</span>
              <span v-if="p.is_builtin" class="ml-1.5 rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-600">
                内置
              </span>
              <div class="text-xs text-gray-500">{{ formatPresetBrief(p) }}</div>
            </div>
            <div class="flex items-center gap-3 text-xs">
              <button
                class="text-blue-600 hover:underline"
                :disabled="busy"
                @click="run(async () => { await applyPreset(p.id) }, `已应用预设：${p.name}`)"
              >
                应用
              </button>
              <button class="text-blue-600 hover:underline" @click="editPreset(p)">编辑</button>
              <template v-if="confirmDeletePresetId === p.id">
                <button
                  class="rounded bg-red-600 px-2 py-0.5 font-medium text-white hover:bg-red-700"
                  :disabled="busy"
                  @click="handleConfirmDeletePreset(p)"
                >
                  确认删除?
                </button>
                <button class="text-gray-500 hover:underline" @click="clearDeleteConfirm">
                  取消
                </button>
              </template>
              <button
                v-else
                class="text-red-600 hover:underline"
                :disabled="busy"
                @click="armDeleteConfirm('preset', p.id)"
              >
                删除
              </button>
            </div>
          </div>
        </div>

        <DialogFooter>
          <Button variant="outline" @click="isPresetManagerOpen = false">关闭</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>

    <!-- 弹窗 3：新增 / 编辑单个预设 -->
    <Dialog
      :open="Boolean(editingPreset)"
      @update:open="(open: boolean) => { if (!open) editingPreset = null }"
    >
      <DialogContent v-if="editingPreset" class="sm:max-w-[560px] max-h-[85vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{{ editingPreset.id > 0 ? '编辑预设' : '新增预设' }}</DialogTitle>
        </DialogHeader>
        <div class="grid gap-3 md:grid-cols-2">
          <div class="grid gap-1 md:col-span-2">
            <Label>预设名称</Label>
            <Input v-model="editingPreset.name" placeholder="例如：Agnes AI" />
          </div>
          <div v-for="f in rateFields" :key="f.key" class="grid gap-1">
            <Label>{{ f.label }}</Label>
            <Input v-model.number="(editingPreset as any)[f.key]" type="number" />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" @click="editingPreset = null">取消</Button>
          <Button :disabled="busy" @click="savePreset">保存预设</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </div>
</template>
