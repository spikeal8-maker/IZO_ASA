type Policy = {
  enabled: boolean
  maxResults: number
  allowedDomains: string[]
  blockedDomains: string[]
}

export type WebSearchPolicy = Policy

export type SearchDraft = { enabled: boolean; maxResults: number; allowed: string; blocked: string }

export default function AdminIzoSearchSettings({
  value, onChange, relay,
}: {
  value: SearchDraft
  onChange: (value: SearchDraft) => void
  relay?: 'connected' | 'unavailable'
}) {
  return <section className="aicz-card" aria-label="Бесплатный веб-поиск">
    <h2>Бесплатный веб-поиск</h2>
    <p className="aicz-hint">
      Для локальной Qwen, когда пользователь выбирает «Найти в интернете».
      Поисковым системам передаётся только текст этого сообщения, без истории и вложений.
    </p>
    <div className={`aicz-note ${relay === 'connected' ? 'ok' : 'warn'}`} role="status">
      {relay === 'connected'
        ? 'Связь с поисковым реле есть. Ответ поисковых систем не проверялся.'
        : relay === 'unavailable' ? 'Нет связи с поисковым реле.' : 'Состояние поискового реле неизвестно.'}
    </div>
    <label>
      <input type="checkbox" checked={value.enabled} onChange={(e) => onChange({ ...value, enabled: e.target.checked })} />
      {' '}Разрешить поиск в ИЗОЧате
    </label>
    <label className="aicz-field">
      <span>Сколько источников показать</span>
      <select value={value.maxResults} onChange={(e) => onChange({ ...value, maxResults: Number(e.target.value) })}>
        {[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{n}</option>)}
      </select>
    </label>
    <label className="aicz-field">
      <span>Показывать источники только с этих доменов</span>
      <textarea rows={2} maxLength={4200} placeholder="rfc-editor.org" value={value.allowed} onChange={(e) => onChange({ ...value, allowed: e.target.value })} />
    </label>
    <label className="aicz-field">
      <span>Не показывать источники с этих доменов</span>
      <textarea rows={2} maxLength={4200} value={value.blocked} onChange={(e) => onChange({ ...value, blocked: e.target.value })} />
    </label>
    <p className="aicz-hint">
      До 16 доменов в каждом списке, без протокола и звёздочек. Поддомены учитываются.
      Запрет важнее разрешения. Пустой список разрешений не ограничивает источники.
      Списки фильтруют ссылки в ответе, а не сайты, которые посещает поисковик.
    </p>
  </section>
}
