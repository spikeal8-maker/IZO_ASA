// ARCH-FE-STUDIO-001A: URL interpretation and SEO metadata for the studio
// shell. Keeping navigation policy together prevents it from leaking into
// rendering and general-purpose data helpers.
import { currentSeoLocale, type SeoMeta } from '../seo'
import { captureStudioDraftOwner } from './studioDraft'
import type { N2Tab, N2View } from './studioTypes'

export function rememberImageMode(tab: N2Tab) {
  if (!['text', 'i2i', 'edit', 'paint'].includes(tab)) return
  const owner = captureStudioDraftOwner()?.owner
  if (owner) try { sessionStorage.setItem('izo.image.mode.' + encodeURIComponent(owner), JSON.stringify({owner, tab})) } catch { /* optional */ }
}

export function restoreImageMode(): N2Tab {
  try {
    const owner = captureStudioDraftOwner()?.owner
    if (!owner) return 'text'
    const saved = JSON.parse(sessionStorage.getItem('izo.image.mode.' + encodeURIComponent(owner)) || 'null')
    if (saved?.owner === owner &&
      ['text','i2i','edit','paint'].includes(saved.tab)) return saved.tab
  } catch { /* optional */ }
  return 'text'
}

// Начальное состояние из URL. Статические /feed и /gallery отдаются backend,
// а hash-ссылки из этих страниц возвращают пользователя в нужный режим UI 2.0.
export function initialViewFromPath(): { view: N2View; tab: N2Tab } {
  const p = typeof window !== 'undefined' ? window.location.pathname : '/feed'
  const h = typeof window !== 'undefined' ? window.location.hash : ''
  if (p === '/gallery' || p.startsWith('/gallery') || p.startsWith('/new/gallery')) return { view: 'tabs', tab: 'text' }
  if (p === '/profile' || p.startsWith('/profile') || p.startsWith('/new/profile')) return { view: 'profile', tab: 'feed' }
  if (h === '#resume-image') return { view: 'tabs', tab: restoreImageMode() }
  if (h === '#image-to-image') return { view: 'tabs', tab: 'i2i' }
  if (h === '#editor') return { view: 'tabs', tab: 'edit' }
  if (h === '#face' || h === '#face-to-image') return { view: 'tabs', tab: 'edit' }
  if (h === '#draw' || h === '#drawing' || h === '#paint') return { view: 'tabs', tab: 'paint' }
  if (h === '#video') return { view: 'tabs', tab: 'video' }
  if (h === '#text-to-image') return { view: 'tabs', tab: 'text' }
  if (p === '/paint' || p.startsWith('/paint/') || p === '/new/paint' || p.startsWith('/new/paint/')) return { view: 'tabs', tab: 'paint' }
  if (p === '/video' || p.startsWith('/video/') || p === '/new/video' || p.startsWith('/new/video/')) return { view: 'tabs', tab: 'video' }
  if (p === '/audio' || p.startsWith('/audio/')) return { view: 'tabs', tab: 'audio' }
  if (p === '/3d' || p.startsWith('/3d/')) return { view: 'tabs', tab: '3d' }
  if (p === '/chat' || p.startsWith('/chat/')) return { view: 'tabs', tab: 'chat' }
  // /feed is owned by backend/static/feed/index.html. If the SPA is ever served
  // for that path by a stale build or broken proxy, do not revive the old React feed.
  return { view: 'tabs', tab: 'text' }
}

export function initialProfileTabFromPath(): 'profile' | 'tariffs' | 'earn' | 'models' {
  const path = typeof window !== 'undefined' ? window.location.pathname.replace(/\/+$/, '') : '/profile'
  const segment = path.split('/').filter(Boolean).at(-1)
  if (segment === 'tariffs' || segment === 'earn' || segment === 'models') return segment
  return 'profile'
}

export function studioSeoMeta(tab: N2Tab, view: N2View): SeoMeta {
  const locale = currentSeoLocale()
  const path = view === 'profile' ? '/profile' : tab === 'paint' ? '/paint' : tab === 'video' ? '/video' : tab === 'audio' ? '/audio' : tab === '3d' ? '/3d' : tab === 'chat' ? '/chat' : '/'
  const canonical = `https://izo.alikinas.ru${path}`

  if (view === 'profile') {
    return locale === 'en'
      ? {
        title: 'Profile and settings — IZO ASA',
        description: 'Manage your IZO ASA profile, avatar, accounts, tariffs, bonuses and generation history settings.',
        canonical,
        robots: 'noindex, nofollow',
      }
      : {
        title: 'Профиль и настройки — ИЗО АСА',
        description: 'Управляйте профилем ИЗО АСА: аватаром, аккаунтами, тарифами, бонусами и настройками истории генераций.',
        canonical,
        robots: 'noindex, nofollow',
      }
  }

  const ru: Record<N2Tab, SeoMeta> = {
    feed: {
      title: 'ИЗО АСА — лента AI-изображений',
      description: 'Смотрите публичную ленту изображений, промптов и идей пользователей ИЗО АСА.',
      canonical: 'https://izo.alikinas.ru/feed',
    },
    text: {
      title: 'По тексту — ИЗО АСА',
      description: 'Создавайте изображения нейросетью по текстовому описанию: выбирайте стиль, формат, качество и публикуйте результат в ленту.',
      canonical,
    },
    i2i: {
      title: 'По фото — ИЗО АСА',
      description: 'Преобразуйте исходное изображение по промпту и стилю, управляйте влиянием описания и сохраняйте результат в галерею.',
      canonical,
    },
    edit: {
      title: 'Сборка изображения — ИЗО АСА',
      description: 'Объединяйте несколько изображений, переносите одежду, фон, стиль и детали с референсов через AI-редактор ИЗО АСА.',
      canonical,
    },
    paint: {
      title: 'Редактор изображения — ИЗО АСА',
      description: 'Редактируйте изображения: рисуйте эскиз, работайте с маской, расширением холста и AI-дорисовкой.',
      canonical,
    },
    video: {
      title: 'Видео — ИЗО АСА',
      description: 'Создавайте видео по тексту, изображению, начальному и конечному кадру или набору референсов.',
      canonical,
    },
    audio: {
      title: 'Звук — ИЗО АСА',
      description: 'Раздел создания и обработки звука в ИЗО АСА.',
      canonical,
    },
    '3d': {
      title: '3D — ИЗО АСА',
      description: 'Раздел создания 3D-моделей в ИЗО АСА.',
      canonical,
    },
    chat: {
      title: 'Чат — ИЗО АСА',
      description: 'Чат с инструментами ИЗО АСА.',
      canonical,
    },
  }
  const en: Record<N2Tab, SeoMeta> = {
    feed: {
      title: 'AI image feed — IZO ASA',
      description: 'Explore public AI images, prompts, ideas and remixes from IZO ASA users.',
      canonical: 'https://izo.alikinas.ru/feed',
    },
    text: {
      title: 'By text — IZO ASA',
      description: 'Create AI images from text prompts, choose styles, aspect ratios and quality, then publish results to the feed.',
      canonical,
    },
    i2i: {
      title: 'By photo — IZO ASA',
      description: 'Transform a source image with a prompt and style, control prompt influence and save results to your gallery.',
      canonical,
    },
    edit: {
      title: 'Image assembly — IZO ASA',
      description: 'Combine multiple images, transfer clothes, background, style and details from references with the IZO ASA editor.',
      canonical,
    },
    paint: {
      title: 'Image editor — IZO ASA',
      description: 'Edit images with sketches, masks, outpainting and AI-assisted canvas tools.',
      canonical,
    },
    video: {
      title: 'Video — IZO ASA',
      description: 'Create videos from text, images, first and last frames, or visual references.',
      canonical,
    },
    audio: {
      title: 'Audio — IZO ASA',
      description: 'Create and process audio with IZO ASA.',
      canonical,
    },
    '3d': {
      title: '3D — IZO ASA',
      description: 'Create 3D models with IZO ASA.',
      canonical,
    },
    chat: {
      title: 'Chat — IZO ASA',
      description: 'Chat with IZO ASA tools.',
      canonical,
    },
  }
  return locale === 'en' ? en[tab] : ru[tab]
}
