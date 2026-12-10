import { LitElement, html, nothing } from './lit.ts'
import type { TemplateResult } from './lit.ts'
import { exampleFileUrl } from './api.ts'
import type { Example, Export, Hint, Options, Output } from './api.ts'
import type { ApbFilePreview } from './file-preview.ts'
import { exportDocs } from './site.ts'
import { formatBytes } from './traces.ts'
import { levelList, moduleLabel, privacy, softwareLabel } from './wording.ts'

// A source link named by its repository (or host) and file: "MannLabs/alphadia › output-format.md".
export function sourceLabel (url: string): string {
  const { host, pathname } = new URL(url)
  const parts = pathname.split('/').filter(Boolean)
  const site = host === 'github.com' && parts.length >= 2 ? `${parts[0]}/${parts[1]}` : host.replace(/^www\./, '')
  const file = parts.length > (host === 'github.com' ? 2 : 0) ? parts[parts.length - 1] : ''
  // A file pinned to a commit says which, so two revisions of one README read apart.
  const ref = host === 'github.com' && parts[2] === 'blob' && parts[3] && !['main', 'master'].includes(parts[3]) ? ` (${parts[3]})` : ''
  return file ? `${site} › ${decodeURIComponent(file)}${ref}` : site
}

// What an example run includes: the result alone, with its parameters, or with both and the
// sample annotation; a result without a parameter file, such as pb_custom's, with annotation
// alone. "+ FASTA" adds the module's FASTA to any of them. The server links exactly these files.
export type ExampleFiles = 'data' | 'data,params' | 'data,params,annotation' | 'data,annotation'

interface Variant {
  files: ExampleFiles
  label: string
}

const VARIANTS: Array<Variant & { phrase: string }> = [
  { files: 'data', label: 'Result file only', phrase: 'result file only' },
  { files: 'data,params', label: '+ parameter file', phrase: 'result and parameter file' },
  { files: 'data,params,annotation', label: '+ parameters + annotation', phrase: 'result, parameters and sample annotation' },
  { files: 'data,annotation', label: '+ sample annotation', phrase: 'result file and sample annotation' }
]

// An example with a parameter file adds it before annotation; one without adds annotation alone.
const variantsOf = (example: Example): typeof VARIANTS =>
  VARIANTS.filter(({ files }) => files.includes('params') ? example.params.length > 0 : files === 'data' || example.params.length === 0)

// Why an example cannot give an output: it holds none of the levels the output reads. An
// example APB2 cannot read, or an output that takes any level, is never refused here.
export const lacking = (output: Output, levels: string[] | null): string | null => {
  if (levels === null || output.levels.length === 0 || output.levels.some(level => levels.includes(level))) return null
  return `${output.about.title} reads ${levelList(output.levels, 'or')}; this example holds ${levelList(levels, 'and')}.`
}

// Software first, then either an example or the user's own files. Emits `submit-job` with the
// multipart form the server's POST /api/jobs reads.
export class ApbUploadForm extends LitElement {
  static properties = {
    options: { attribute: false },
    examples: { attribute: false },
    busy: { type: Boolean },
    output: { state: true },
    software: { state: true },
    hasData: { state: true },
    hasParams: { state: true },
    example: { state: true },
    exampleFiles: { state: true },
    exampleFasta: { state: true },
    sizes: { state: true }
  }

  options: Options | null = null
  examples: Example[] = []
  busy = false
  output = ''
  software = ''
  hasData = false
  hasParams = false
  example: Example | null = null
  exampleFiles: ExampleFiles = 'data,params,annotation'
  exampleFasta = false
  // The bytes chosen in each file input, by field, so an upload over the server's limit is
  // refused before it is sent.
  sizes: Record<string, number> = {}
  // Where the page is served from, which says who keeps the uploads.
  hostname: string = typeof location === 'undefined' ? '' : location.hostname

  createRenderRoot (): this { return this }

  get description (): string { return this.summary(this.chosen()) }

  private chosen (): Output | undefined {
    return this.options?.outputs.find(({ id }) => id === (this.output || this.options?.outputs[0]?.id))
  }

  private hint (): Hint | undefined {
    return this.options?.hints.software[this.software]
  }

  private softwareExamples (): Example[] {
    return this.examples.filter(({ software }) => software === this.software)
  }

  private file (name: string): File | undefined {
    return this.querySelector<HTMLInputElement>(`input[name="${name}"]`)?.files?.[0]
  }

  private chooseSoftware (software: string): void {
    this.software = software
    this.example = null
    this.hasData = false
    this.hasParams = false
    this.sizes = {}
  }

  private track (event: Event): void {
    const input = event.currentTarget as HTMLInputElement
    const bytes = [...(input.files ?? [])].reduce((sum, file) => sum + file.size, 0)
    this.sizes = { ...this.sizes, [input.name]: bytes }
  }

  // What the chosen files send: the annotation and FASTA only where the output takes them.
  private uploadBytes (output: Output | undefined): number {
    const { data = 0, params = 0, annotation = 0, fasta = 0 } = this.sizes
    return data + params + (output?.annotation === false ? 0 : annotation) + (output?.fasta === false ? 0 : fasta)
  }

  private lacks (output: Output): string | null {
    return lacking(output, this.example?.levels ?? null)
  }

  private unavailable (example: Example, files: ExampleFiles): string | null {
    if (files === 'data' && this.hint()?.params_required && example.label === example.software) return `${example.software} needs its parameter file`
    if (files.includes('params') && example.params.length === 0) return 'this example has no parameter file'
    if (files.endsWith('annotation') && example.annotation === null) return 'this example has no sample annotation'
    return null
  }

  private submit (event: Event): void {
    event.preventDefault()
    const output = this.chosen()
    if (!output || !this.software) return
    const form = new FormData()
    form.append('output', output.id)
    if (this.example) {
      form.append('example', this.example.id)
      form.append('example_files', this.exampleFasta ? `${this.exampleFiles},fasta` : this.exampleFiles)
    } else {
      const data = [...(this.querySelector<HTMLInputElement>('input[name="data"]')?.files ?? [])]
      if (data.length === 0) return
      for (const file of data) form.append('data', file)
      form.append('software', this.software)
      for (const params of this.querySelector<HTMLInputElement>('input[name="params"]')?.files ?? []) form.append('params', params)
      const annotation = this.file('annotation')
      if (annotation && output.annotation) form.append('annotation', annotation)
      const fasta = this.file('fasta')
      if (fasta && output.fasta) form.append('fasta', fasta)
    }
    this.dispatchEvent(new CustomEvent('submit-job', { detail: form, bubbles: true }))
  }

  private renderFiles (names: string[]): TemplateResult {
    return html`${names.map((name, index) => html`${index > 0 ? ' + ' : ''}<code>${name}</code>`)}`
  }

  private renderHint (hint: Hint | undefined): TemplateResult {
    if (!hint || !this.options) return html`<p class="note">No file hint for ${this.software}.</p>`
    const required = hint.params_required === true ? 'required' : 'optional'
    return html`
      <div class="hint">
        <table>
          <thead><tr><th>Version</th><th>Result file</th><th>Parameter file · ${required}</th></tr></thead>
          <tbody>
            ${hint.exports.map(({ versions, result, params, note }) => html`
              <tr>
                <td>${versions}</td>
                <td>${this.renderFiles(result)}${note ? html`<div class="note">${note}</div>` : nothing}</td>
                <td>${params === null ? 'none' : html`<code>${params}</code>`}</td>
              </tr>
            `)}
          </tbody>
        </table>
        <p class="note">Sample annotation, optional: ${this.options.hints.annotation}</p>
        ${hint.sources?.length
          ? html`<p class="note">Names from: ${hint.sources.map((url, index) => html`${index > 0 ? ', ' : ''}<a href=${url} target="_blank" rel="noopener">${sourceLabel(url)}</a>`)}</p>`
          : nothing}
      </div>
    `
  }

  private renderExamples (examples: Example[]): TemplateResult | typeof nothing {
    if (examples.length === 0) return html`<p class="note try">No example for ${this.software} yet; upload your own files.</p>`
    return html`
      <div class="try">
        <p class="note">Try an example; each runs as-is on this server, no upload:</p>
        <table>
          ${examples.map(example => {
            const refused = variantsOf(example).flatMap(({ files, label }) => {
              const reason = this.unavailable(example, files)
              return reason === null ? [] : [`${label}: ${reason}`]
            })
            return html`
            <tr>
              <td>${softwareLabel(example.label)}${example.version ? ` ${example.version}` : ''}<br><span class="note">${moduleLabel(example.module)} · ${example.folder ? `${example.data[0]}/` : example.data.join(' + ')} · ${formatBytes(example.bytes)}</span></td>
              <td><div class="variants">
                ${variantsOf(example).map(({ files, label }) => {
                  const reason = this.unavailable(example, files)
                  const active = this.example === example && this.exampleFiles === files
                  return html`
                    <button type="button" class="secondary ${active ? 'active' : ''}" ?disabled=${reason !== null}
                      aria-pressed=${active ? 'true' : 'false'}
                      title=${reason ?? ''} @click=${() => { this.choose(example, files) }}>
                      ${label}
                    </button>
                  `
                })}
                ${example.fasta === null
                  ? nothing
                  : html`
                    <button type="button" class="secondary ${this.example === example && this.exampleFasta ? 'active' : ''}"
                      aria-pressed=${this.example === example && this.exampleFasta ? 'true' : 'false'}
                      title=${`Add ${example.fasta}; the result alone is enough`} @click=${() => { this.toggleFasta(example) }}>
                      + FASTA
                    </button>`}
              </div>
              ${refused.map(text => html`<p class="note reason">${text}</p>`)}</td>
            </tr>
          `
          })}
        </table>
      </div>
    `
  }

  // Back from an example to the file inputs, which start empty again.
  private uploadOwn (): void {
    this.example = null
    this.hasData = false
    this.hasParams = false
    this.sizes = {}
  }

  private choose (example: Example, files: ExampleFiles): void {
    if (this.example !== example) this.exampleFasta = false
    this.example = example
    this.exampleFiles = files
  }

  // "+ FASTA" adds the module FASTA to the chosen files; on a row not chosen yet it picks the
  // result file alone, since the FASTA check needs neither parameters nor sample annotation.
  private toggleFasta (example: Example): void {
    if (this.example !== example) {
      this.example = example
      this.exampleFiles = 'data'
      this.exampleFasta = true
      return
    }
    this.exampleFasta = !this.exampleFasta
  }

  private preview (event: Event, exampleId: string, name: string): void {
    event.preventDefault()
    void this.querySelector<ApbFilePreview>('apb-file-preview')?.show(exampleId, name)
  }

  private renderExample (example: Example): TemplateResult {
    const included = new Set(this.exampleFiles.split(','))
    const storedNote = (names: string[], stored: string[]): TemplateResult | typeof nothing =>
      stored.join() !== names.join()
        ? html` <span class="note">(ProteoBench renamed ${stored.length > 1 ? 'them' : 'it'} ${stored.join(' + ')} on upload)</span>`
        : nothing
    const fileLink = (name: string): TemplateResult =>
      html`<a href=${exampleFileUrl(example.id, name)} title="Show the first lines" @click=${(event: Event) => { this.preview(event, example.id, name) }}>${name}</a>`
    const links = (field: string, names: string[], stored: string[]): TemplateResult | string => {
      if (names.length === 0) return '–'
      const listed = html`${names.map((name, index) => html`${index > 0 ? ' + ' : ''}${fileLink(name)}`)}`
      if (!included.has(field)) return html`<span class="note">not sent:</span> ${listed}`
      return html`${listed}${storedNote(names, stored)}`
    }
    const optional = (value: string | null): string[] => (value === null ? [] : [value])
    const exported: Export | null = example.export
    return html`
      <div class="example">
        <dl>
          <dt>Example</dt><dd>${softwareLabel(example.label)}${example.version ? ` ${example.version}` : ''} · ${moduleLabel(example.module)}</dd>
          ${exported
            ? html`<dt>${example.software} writes</dt><dd>${this.renderFiles(exported.result)}${exported.params ? html` and <code>${exported.params}</code>` : nothing}</dd>`
            : nothing}
          <dt>Result ${example.data.length > 1 ? 'files' : 'file'}</dt>
          <dd>
            ${example.folder ? html`<code>${example.data[0]}/</code> (folder, sent whole): ${example.folder_files.map((name, index) => html`${index > 0 ? ' · ' : ''}${fileLink(name)}`)}` : links('data', example.data, example.stored_data)}
          </dd>
          <dt>Parameter ${example.params.length > 1 ? 'files' : 'file'}</dt><dd>${links('params', example.params, example.stored_params)}</dd>
          <dt>Sample annotation</dt><dd>${links('annotation', optional(example.annotation), optional(example.annotation))}</dd>
          <dt>FASTA</dt><dd>${example.fasta === null ? '–' : this.exampleFasta ? fileLink(example.fasta) : html`<span class="note">not sent:</span> ${fileLink(example.fasta)}`}</dd>
        </dl>
        <p class="note">Click a file name to see its first lines.</p>
        <button type="button" class="secondary" @click=${() => { this.uploadOwn() }}>Upload my own files instead</button>
      </div>
    `
  }

  private renderUploads (): TemplateResult {
    const output = this.chosen()
    const required = this.hint()?.params_required === true
    return html`
      <label>
        Result file <span class="optional">several when the tool writes several, e.g. AlphaDIA 1.12</span>
        <input type="file" name="data" required multiple
          @change=${(event: Event) => { this.hasData = Boolean((event.currentTarget as HTMLInputElement).files?.length); this.track(event) }}>
      </label>
      <label>
        Parameter file <span class="optional">${required ? 'required' : 'optional'}; several when the tool writes several, e.g. quantms</span>
        <input type="file" name="params" multiple
          @change=${(event: Event) => { this.hasParams = Boolean((event.currentTarget as HTMLInputElement).files?.length); this.track(event) }}>
      </label>
      <label>
        Sample annotation <span class="optional">optional</span>
        <input type="file" name="annotation" ?disabled=${output !== undefined && !output.annotation} @change=${(event: Event) => { this.track(event) }}>
      </label>
      <label>
        FASTA <span class="optional">optional; checks the peptides; msmu also flags its contaminants</span>
        <input type="file" name="fasta" accept=".fasta,.fa,.faa,.fas,.txt" ?disabled=${output !== undefined && !output.fasta} @change=${(event: Event) => { this.track(event) }}>
      </label>
      <p class="note">Up to ${formatBytes(this.options?.max_upload_bytes ?? 0)} in total.</p>
    `
  }

  private renderTile (output: Output, chosen: Output | undefined): TemplateResult {
    const { id, about } = output
    const selected = id === chosen?.id
    const reason = this.lacks(output)
    return html`
      <label class="tile ${selected ? 'chosen' : ''} ${reason ? 'unavailable' : ''}" title=${reason ?? about.what}>
        <input type="radio" name="output" class="visually-hidden" .checked=${selected} ?disabled=${reason !== null}
          @change=${() => { this.output = id }}>
        <span class="tile-title">${about.title}${about.version ? html`<span class="version">${about.version}</span>` : nothing}</span>
        <code class="tile-file">${about.file}</code>
        <span class="tile-what">${about.what}</span>
        ${reason ? html`<span class="tile-reason">${reason}</span>` : nothing}
      </label>
    `
  }

  private renderOutputs (chosen: Output | undefined): TemplateResult {
    const outputs = this.options?.outputs ?? []
    const groups: Array<[string, string]> = [
      ['tool', 'For a downstream tool'],
      ['apb2', 'APB result: every level, all layers']
    ]
    return html`
      ${groups.map(([group, title]) => html`
        <h3>${title}</h3>
        <div class="tiles tiles-${group}" role="radiogroup" aria-label=${title}>
          ${outputs.filter(({ about }) => about.group === group).map(output => this.renderTile(output, chosen))}
        </div>
      `)}
    `
  }

  // The chosen output's tool, links and limits, below the tiles' scroll area so they are
  // always in view.
  private renderDetail (chosen: Output | undefined): TemplateResult | typeof nothing {
    if (chosen === undefined) return nothing
    const version = this.options?.versions['apb-export']
    return html`
      <dl class="output-detail">
        <dt>Open it with</dt><dd><code>${chosen.about.open}</code></dd>
        <dt>More</dt>
        <dd>${chosen.about.links.map((link, index) => html`${index > 0 ? ' · ' : ''}<a href=${link.url} target="_blank" rel="noopener">${link.label}</a>`)}</dd>
        ${chosen.command === 'apb-export'
          ? html`<dt>Made by</dt><dd>apb-export${version === undefined ? '' : ` ${version}`} · <a href=${exportDocs(version)} target="_blank" rel="noopener">its targets and layouts</a></dd>`
          : nothing}
        ${chosen.annotation ? nothing : html`<dt>Annotation</dt><dd>${chosen.about.title} takes none; CV is computed across all samples.</dd>`}
        ${chosen.fasta ? nothing : html`<dt>FASTA</dt><dd>${chosen.about.title} takes none.</dd>`}
      </dl>
    `
  }

  // What still stops a conversion, in the order the steps ask for it; null when nothing does.
  private missing (): string | null {
    if (!this.software) return 'Choose the software that wrote the result.'
    if (!this.example && !this.hasData) return 'Try an example or add your result file.'
    if (!this.example && this.hint()?.params_required && !this.hasParams) return `${this.software} needs its parameter file.`
    const output = this.chosen()
    const limit = this.options?.max_upload_bytes ?? Infinity
    if (!this.example && this.uploadBytes(output) > limit) {
      return `Your files total ${formatBytes(this.uploadBytes(output))}; this server takes up to ${formatBytes(limit)}.`
    }
    if (this.example && this.exampleFasta && output !== undefined && !output.fasta) return `${output.about.title} takes no FASTA; switch "+ FASTA" off.`
    const lacking = output === undefined ? null : this.lacks(output)
    if (lacking !== null) return `${lacking} Choose another output.`
    return null
  }

  private summary (output: Output | undefined): string {
    const target = output ? `${output.about.title} (${output.about.file})` : 'the chosen output'
    if (!this.example) return `Converts your ${this.software} files to ${target}.`
    const variant = VARIANTS.find(({ files }) => files === this.exampleFiles)?.phrase ?? ''
    const version = this.example.version ? ` ${this.example.version}` : ''
    const fasta = this.exampleFasta ? ' + FASTA' : ''
    return `Converts the ${this.example.label}${version} example (${variant}${fasta}) to ${target}.`
  }

  private ready (): boolean {
    return !this.busy && this.missing() === null
  }

  render (): TemplateResult {
    if (!this.options) return html`<p class="note">Loading options…</p>`
    const output = this.chosen()
    const missing = this.missing()
    return html`
      <form class="wizard" @submit=${(event: Event) => { this.submit(event) }}>
        <div class="input-panel">
          <section class="card step step-software upload">
            <h2><span class="num">1</span>Software</h2>
            <label>
              <span class="visually-hidden">Software</span>
              <select @change=${(event: Event) => { this.chooseSoftware((event.currentTarget as HTMLSelectElement).value) }}>
                <option value="" ?selected=${this.software === ''} disabled>Choose the software that wrote the result…</option>
                ${this.options.software.map(name => html`<option value=${name} ?selected=${name === this.software}>${softwareLabel(name)}</option>`)}
              </select>
            </label>
          </section>
          <section class="card step step-files ${this.software ? '' : 'waiting'}">
            <h2><span class="num">2</span>Files</h2>
            <div class="step-body upload" role="region" aria-label="Files and examples" tabindex="0">
              ${this.software
                ? html`
                  <details class="file-guide">
                    <summary>Expected files and format reference</summary>
                    ${this.renderHint(this.hint())}
                  </details>
                  ${this.renderExamples(this.softwareExamples())}
                  ${this.example ? this.renderExample(this.example) : this.renderUploads()}
                `
                : html`<p class="note">Once you choose the software, this step shows which files it writes and examples you can run without uploading.</p>`}
            </div>
            <p class="note privacy">${privacy(this.hostname, this.options.ttl_hours)}</p>
          </section>
        </div>
        <section class="card step step-output">
          <h2><span class="num">3</span>Output</h2>
          <div class="step-body" role="region" aria-label="Output formats" tabindex="0">
            ${this.renderOutputs(output)}
          </div>
          ${this.renderDetail(output)}
        </section>
        <div class="convert-bar">
          <button type="submit" ?disabled=${!this.ready()}>${this.busy ? 'Working…' : 'Convert'}</button>
          <span class=${missing ? 'missing' : 'summary'}>${missing ?? this.summary(output)}</span>
        </div>
      </form>
      <apb-file-preview></apb-file-preview>
    `
  }
}
