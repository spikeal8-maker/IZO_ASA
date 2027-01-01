import { recoverProviderCatalogue } from '../../profileSupport.ts'
import { phoneFetch } from './http.ts'

export type PhoneImageModel = {
  id: string
  label: string
  provider: 'comfyui' | 'openrouter'
  modelProfile: string
  tokenHint: number
  supportedResolutionIds: string[]
  available?: boolean
  requiredPlans?: string[]
  requiredPlanLabels?: Record<string, string>
}

export type PhoneImageCatalogue = { plan: string; providerCataloguePending?: boolean; modes: Record<string, { models: PhoneImageModel[]; publishedModels?: PhoneImageModel[]; presets: { fast?: string } }> }

export async function loadImageModels(signal?: AbortSignal, onRecovery?: (value: PhoneImageCatalogue) => void): Promise<PhoneImageCatalogue> {
  const read = () => phoneFetch<PhoneImageCatalogue>('/api/model-access', { signal })
  const catalogue = await read()
  if (onRecovery) void recoverProviderCatalogue(catalogue, read, onRecovery, signal)
  return catalogue
}

export function textImageChoices(catalogue: PhoneImageCatalogue) {
  const mode = catalogue.modes?.text_to_image
  const models = (mode?.models || []).filter(model => model.available !== false &&
    model.id?.trim() && model.provider && model.modelProfile?.trim())
  return { models, published: mode?.publishedModels || [], fast: mode?.presets?.fast }
}

export function selectTextImageModel(catalogue: PhoneImageCatalogue, preferred?: string | null) {
  const { models, fast } = textImageChoices(catalogue)
  const id = preferred?.trim()
  const selected = id
    ? models.find(model => model.id === id)
    : models.find(model => model.id === fast) || models[0]
  if (!selected) {
    throw new Error(id
      ? 'Выбранная модель недоступна. Выберите другую модель изображения.'
      : 'Нет доступных моделей для создания изображения. Обновите список.')
  }
  return selected
}
