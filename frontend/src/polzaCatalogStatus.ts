export interface CatalogStatus {
  revision: number
  fetchedAt: string | null
  lastError: { at: string; code: string } | null
}

const catalogErrors: Record<string, string> = {
  POLZA_CATALOG_UNREACHABLE: 'Каталог Polza AI недоступен.',
  POLZA_CATALOG_OFFLINE: 'Каталог выключен: приватный маршрут не настроен.',
  POLZA_CATALOG_SOCK_INVALID: 'Приватный маршрут каталога настроен неверно.',
  POLZA_CATALOG_TRANSPORT_UNAVAILABLE: 'Приватный маршрут каталога недоступен на этом сервере.',
  POLZA_CATALOG_HTTP_ERROR: 'Polza AI ответила ошибкой на запрос каталога.',
  POLZA_CATALOG_INVALID: 'Polza AI вернула каталог в неожиданном формате.',
  POLZA_CATALOG_TOO_LARGE: 'Каталог слишком большой и не сохранён.',
  POLZA_RESPONSE_TOO_LARGE: 'Каталог слишком большой и не сохранён.',
  POLZA_CONTENT_ENCODING_UNSUPPORTED: 'Каталог пришёл в неожиданном формате.',
  POLZA_CATALOG_SETTINGS_UNAVAILABLE: 'Хранилище каталога повреждено — нужен администратор.',
}

export function catalogErrorText(code: string): string {
  return catalogErrors[code] || 'Не удалось обновить каталог.'
}

export function catalogStatusText(catalog: CatalogStatus | null): string {
  if (!catalog) return 'Каталог не загружен.'
  const when = catalog.fetchedAt ? new Date(catalog.fetchedAt).toLocaleString('ru-RU') : null
  if (catalog.lastError) {
    const problem = catalogErrorText(catalog.lastError.code)
    return when ? `${problem} Показан последний успешный снимок от ${when}.` : problem
  }
  return when ? `Каталог обновлён: ${when} (ревизия ${catalog.revision}).` : 'Каталог ещё не обновлялся.'
}
