import { publicModel, studioUpgradePlanLabel } from '../profileSupport'
import './lockedStudioModels.css'

export type LockedStudioModel = {
  kind: string
  name: string
  requiredPlans: string[]
  requiredPlanLabels: Record<string, string>
  videoModes: ('text'|'frame')[]
}

export function lockedStudioModels(raw: unknown): LockedStudioModel[] {
  return !Array.isArray(raw) ? [] : raw.flatMap(row => {
    if (!row || row.availability !== 'plan_locked' || typeof row.name !== 'string'
      || !row.name.trim() || typeof row.kind !== 'string' || !Array.isArray(row.requiredPlans)) return []
    const requiredPlans: string[] = row.requiredPlans.filter((id: unknown): id is string => typeof id === 'string')
    const requiredPlanLabels: Record<string, string> = Object.create(null)
    for (const id of requiredPlans) {
      const label = row.requiredPlanLabels?.[id]
      if (typeof label === 'string' && label.trim()) requiredPlanLabels[id] = label.trim()
    }
    const videoModes: LockedStudioModel['videoModes'] = Array.isArray(row.videoModes)
      ? row.videoModes.filter((mode: unknown) => mode === 'text' || mode === 'frame') : []
    if (!studioUpgradePlanLabel(requiredPlans, requiredPlanLabels)) return []
    return [{ name: publicModel(row.name), kind: row.kind, requiredPlans, requiredPlanLabels, videoModes }]
  })
}

export default function LockedStudioModels({ rows }: { rows: LockedStudioModel[] }) {
  if (!rows.length) return null
  return <ul className="studio-locked-models" aria-label="Модели на других тарифах">
    {rows.map((row, i) => <li key={row.kind + ':' + row.name + ':' + i}>
      <span aria-disabled="true">{row.name}</span>
      <a href="/profile/tariffs">{studioUpgradePlanLabel(row.requiredPlans, row.requiredPlanLabels)}</a>
    </li>)}
  </ul>
}
