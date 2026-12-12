import type { ChangeEvent } from 'react'

type Runtime = { imageEnabled: boolean; videoEnabled: boolean; videoProfile: string }

export type LocalVideoStatus = {
    ready?: boolean; enabled?: boolean; base_url?: string; gpu?: string; error?: string
    active_jobs?: Array<{ id?: string; status?: string; progress?: number; created_at?: string }>
    profiles?: Array<{ id: string; label: string }>; aspect_ratios?: string[]; resolution?: string
    workflow?: { ok?: boolean; code?: string; missing_nodes?: string[]; missing_models?: string[]; unverified_models?: string[] }
    server_enabled?: boolean; settings_enabled?: boolean; profile?: string
    all_ready?: boolean
  }

export default function AdminLocalVideoStatus({
  video, configRuntime, saveConfigRuntime, statusColor, opsBusy,
}: {
  video?: LocalVideoStatus
  configRuntime: Runtime
  saveConfigRuntime: (runtime: Runtime) => Promise<void>
  statusColor: (ok?: boolean) => string
  opsBusy: boolean
}) {
  const changeEnabled = (e: ChangeEvent<HTMLInputElement>) =>
    void saveConfigRuntime({ ...configRuntime, videoEnabled: e.target.checked })
  return (
<section className="server-layout">
      <article className="card">
        <div className="card-head">
          <div><h2 className="card-title">Локальная видеогенерация</h2><p className="card-note">Настройки и проверка источника локального видео</p></div>
          <label className="resolution-plan">
            <input type="checkbox" checked={configRuntime.videoEnabled} onChange={changeEnabled} />
            <span>{configRuntime.videoEnabled ? 'включена' : 'отключена'}</span>
          </label>
        </div>
        <div className="server-overview">
          <div className="server-metric"><span>Видеосервис</span><strong style={{ color: statusColor(video?.all_ready) }}>{!video ? 'Не проверен' : video.server_enabled === false ? 'Выключен на сервере' : video.settings_enabled === false ? 'Выключен в настройках' : video.all_ready ? 'Зависимости проверены' : 'Не готов'}</strong><small>{video?.base_url || 'Источник не подтверждён'}</small></div>
          <div className="server-metric"><span>Видеокарта</span><strong>{video?.gpu || 'Не подтверждена'}</strong><small>По данным источника видео</small></div>
          <div className="server-metric"><span>Видеомодель</span><strong style={{ color: statusColor(video?.workflow?.ok) }}>{video?.workflow?.ok ? 'Зависимости на месте' : video?.workflow?.code === 'dependencies' ? 'Не все зависимости доступны' : video?.workflow?.code === 'invalid_workflow' ? 'Ошибка схемы видео' : 'Не удалось проверить зависимости'}</strong><small>Проверка без генерации</small></div>
          <div className="server-metric"><span>Форматы</span><strong>{(video?.aspect_ratios || ['16:9', '9:16', '1:1']).join(' · ')}</strong><small>{video?.resolution || '480p'}</small></div>
          <div className="server-metric"><span>Активные видео</span><strong>{video?.active_jobs?.length ?? 0}</strong><small>одна последовательная очередь</small></div>
        </div>
        {video?.workflow?.code === 'dependencies' && (
          <div className="dependency-note">
            {Boolean(video.workflow.missing_nodes?.length) && <div><strong>Нет узлов</strong><span>{video.workflow.missing_nodes?.join(', ')}</span></div>}
            {Boolean(video.workflow.missing_models?.length) && <div><strong>Нет файлов моделей</strong><span>{video.workflow.missing_models?.join(', ')}</span></div>}
            {Boolean(video.workflow.unverified_models?.length) && <div><strong>Не удалось проверить файлы</strong><span>{video.workflow.unverified_models?.join(', ')}</span></div>}
          </div>
        )}
        <div className="profile-switch" aria-label="Технический профиль локальной видеомодели">
          {(video?.profiles || [
            { id: 'local/ltx-2.3-fast-q3', label: 'Q3 — быстрее' },
            { id: 'local/ltx-2.3-standard-q4', label: 'Q4 — качественнее' },
          ]).map((profile) => <button
            key={profile.id}
            disabled={opsBusy || Boolean(video?.active_jobs?.length)}
            className={configRuntime.videoProfile === profile.id ? 'active' : ''}
            onClick={() => void saveConfigRuntime({ ...configRuntime, videoProfile: profile.id })}
          >{profile.label}</button>)}
        </div>
        {(video?.active_jobs || []).map((job) => <div className="job-row" key={job.id}><strong>{job.id}</strong><span>{job.status}</span><span>{job.progress ?? 0}%</span><small>{job.created_at}</small></div>)}
        <div className="dependency-note">
          <div><strong>ИЗО База</strong><span>Пользователь видит одну базовую модель. Здесь администратор выбирает её технический профиль Q3 или Q4 для следующих заданий.</span></div>
        </div>
      </article>
    </section>
  )
}
