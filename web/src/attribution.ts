import { LitElement, css, html } from './lit.ts'
import type { TemplateResult } from './lit.ts'
import eth from './institutions/eth-zurich.svg'
import fgcz from './institutions/fgcz.png'
import sib from './institutions/sib.png'
import uzh from './institutions/university-of-zurich.svg'

/** Page footer naming who runs the site: FGCZ Bioinformatics Services, with ETH Zurich, UZH and SIB. */
export class ApbAttribution extends LitElement {
  static styles = css`
    :host {
      display: block;
      margin-top: 2rem;
      border-top: 1px solid #d8dde3;
      background: #ffffff;
      color: #16191d;
      font: 13px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif;
    }
    footer, .logos {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 1rem;
    }
    footer {
      justify-content: space-between;
      padding: 0.75rem 1rem;
    }
    a { color: inherit; text-decoration: none; }
    .brand {
      display: flex;
      align-items: center;
      gap: 0.6rem;
    }
    .brand img {
      display: block;
      width: 6rem;
      height: auto;
    }
    .logos a {
      display: grid;
      place-items: center;
      padding: 0.3rem;
    }
    .logos img {
      display: block;
      width: 7rem;
      height: 2.6rem;
      object-fit: contain;
    }
  `

  render (): TemplateResult {
    return html`
      <footer aria-label="Institutional attribution">
        <a class="brand" href="https://fgcz.ch/service_and_support/bioinformatics_services.html">
          <img src=${fgcz} alt="Functional Genomics Center Zurich">
          <span>Bioinformatics Services</span>
        </a>
        <div class="logos">
          <a href="https://ethz.ch/en.html"><img src=${eth} alt="ETH Zurich"></a>
          <a href="https://www.uzh.ch/en.html"><img src=${uzh} alt="University of Zurich"></a>
          <a href="https://www.sib.swiss/"><img src=${sib} alt="SIB Swiss Institute of Bioinformatics"></a>
        </div>
      </footer>
    `
  }
}
