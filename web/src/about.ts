import { LitElement, html, nothing } from './lit.ts'
import type { TemplateResult } from './lit.ts'
import { UI_DOCS, exportDocs } from './site.ts'
import type { SiteLink } from './site.ts'
import { privacy } from './wording.ts'

const ORGANIZATION = 'https://github.com/anndata-omics-bridge'
const APB2_DOCS = 'https://anndata-omics-bridge.github.io/apb2/'
const APB2_SOURCE = 'https://github.com/anndata-omics-bridge/apb2'
const PROTEOBENCH = 'https://github.com/Proteobench/ProteoBench'

// The header's links and the About dialog: the site's own links from site.json, the
// documentation of this app and of the installed apb-export, then what the page is, where its
// parts live, where the examples come from, who keeps the files, and the installed versions.
export class ApbAbout extends LitElement {
  static properties = {
    versions: { attribute: false },
    links: { attribute: false },
    ttlHours: { attribute: false }
  }

  versions: Record<string, string> = {}
  links: SiteLink[] = []
  ttlHours = 24
  hostname: string = typeof location === 'undefined' ? '' : location.hostname

  createRenderRoot (): this { return this }

  private open (): void {
    this.querySelector('dialog')?.showModal()
  }

  private close (): void {
    this.querySelector('dialog')?.close()
  }

  private link (url: string, label: string): TemplateResult {
    return html`<a href=${url} target="_blank" rel="noopener">${label}</a>`
  }

  private exportLabel (): string {
    const version = this.versions['apb-export']
    return version === undefined ? 'apb-export' : `apb-export ${version}`
  }

  render (): TemplateResult {
    const versions = Object.entries(this.versions)
    return html`
      <nav class="site-links" aria-label="Site and documentation">
        ${this.links.map(({ label, href }) => html`<a href=${href}>${label}</a>`)}
        <span>Documentation: ${this.link(UI_DOCS, 'this app')} · ${this.link(exportDocs(this.versions['apb-export']), this.exportLabel())}</span>
        <button type="button" class="secondary" @click=${() => { this.open() }}>About</button>
      </nav>
      <dialog class="preview" @click=${(event: Event) => { if (event.target === event.currentTarget) this.close() }}>
        <div class="about-body">
          <h3>About apb-export</h3>
          <p>
            Converts one vendor result into an APB result or into the input a downstream tool reads,
            and shows quality control before the download. Conversion is apb2, the AnnData Proteomics
            Bridge: a rule document per tool and version declares how its tables become AnnData
            levels; apb-export then writes each downstream tool's file.
          </p>
          <ul>
            <li>${this.link(ORGANIZATION, 'anndata-omics-bridge')} on GitHub</li>
            <li>This app: ${this.link(UI_DOCS, 'documentation')}</li>
            <li>${this.exportLabel()}: ${this.link(exportDocs(this.versions['apb-export']), 'targets and layouts')}</li>
            <li>apb2: ${this.link(APB2_DOCS, 'documentation')} and ${this.link(APB2_SOURCE, 'source')}</li>
          </ul>
          <h4>ProteoBench</h4>
          <p>
            Most examples are public ${this.link(PROTEOBENCH, 'ProteoBench')} submissions, shown under the
            names the tools write rather than the names ProteoBench gives them, and annotated with the
            SDRF sample tables of ProteoBench's modules; the pb_custom example, in ProteoBench's custom
            table format, and the MetaMorpheus example are apb2's test samples. apb2's vendor parsing
            started from ProteoBench's.
          </p>
          <h4>Your files</h4>
          <p>${privacy(this.hostname, this.ttlHours)}</p>
          ${versions.length > 0
            ? html`<p class="note">${versions.map(([name, version], index) => html`${index > 0 ? ' · ' : ''}${name} ${version}`)}</p>`
            : nothing}
          <div class="preview-actions">
            <button type="button" class="secondary" @click=${() => { this.close() }}>Close</button>
          </div>
        </div>
      </dialog>
    `
  }
}
