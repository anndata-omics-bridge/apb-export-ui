// Links a published site puts beside the page, such as back to its landing page, in an
// optional `site.json`: {"links": [{"label": "...", "href": "..."}]}. The app served on its
// own has none; the site, not the app, knows its layout. The same contract as APB Studio's
// viewers.

export interface SiteLink { label: string, href: string }

function record (value: unknown, label: string): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new TypeError(`${label}: expected an object`)
  }
  return value as Record<string, unknown>
}

export function parseSite (value: unknown): SiteLink[] {
  if (value === null) return []
  const links = record(value, 'site.json').links
  if (!Array.isArray(links)) throw new TypeError('site.json links: expected an array')
  return links.map((value: unknown) => {
    const { label, href } = record(value, 'link')
    if (typeof label !== 'string' || typeof href !== 'string' || !label || !href) {
      throw new TypeError('link: label and href are required')
    }
    if (!['http:', 'https:'].includes(new URL(href, 'https://site.invalid/').protocol)) {
      throw new TypeError(`link ${href}: expected a relative or http(s) URL`)
    }
    return { label, href }
  })
}

/** The site's links for the page at `base`; none when the site publishes no `site.json`. */
export async function loadSiteLinks (base: string = document.baseURI): Promise<SiteLink[]> {
  const response = await fetch(new URL('site.json', base), { cache: 'no-cache' })
  if (response.status === 404) return []
  if (!response.ok) throw new Error(`site.json: HTTP ${response.status}`)
  return parseSite(await response.json())
}

export const UI_DOCS = 'https://anndata-omics-bridge.github.io/apb-export-ui/'

// The target reference of the installed apb-export release, from its tag: the published site
// follows apb-export's main branch, which may describe targets this release lacks.
export function exportDocs (version: string | undefined): string {
  return version === undefined
    ? 'https://anndata-omics-bridge.github.io/apb-export/targets/'
    : `https://github.com/anndata-omics-bridge/apb-export/blob/v${version}/docs/targets.md`
}
