import { css, html, LitElement, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators';

import { t } from './util/translate';

export interface OverflowMenuItem {
  label: string;
  action: () => void;
}

/** The menu at the right of a page header, shared by the Data and Settings page. */
@customElement('v2g-liberty-overflow-menu')
export class OverflowMenu extends LitElement {
  @property({ attribute: false }) public items: OverflowMenuItem[] = [];

  @state() private _open = false;

  static styles = css`
    :host {
      position: relative;
      margin-right: 8px;
    }

    ul {
      position: absolute;
      right: 0;
      top: 100%;
      z-index: 100;
      min-width: 180px;
      background: var(--card-background-color, #fff);
      border-radius: 8px;
      box-shadow: 0 2px 8px rgba(0, 0, 0, 0.2);
      list-style: none;
      margin: 0;
      padding: 4px 0;
    }

    li button {
      display: block;
      width: 100%;
      padding: 8px 16px;
      border: none;
      background: none;
      text-align: left;
      white-space: nowrap;
      cursor: pointer;
      font-size: 14px;
      font-family: inherit;
      color: var(--primary-text-color);
    }

    li button:hover {
      background: var(--secondary-background-color);
    }
  `;

  public connectedCallback() {
    super.connectedCallback();
    document.addEventListener('click', this._onDocumentClick);
    this.addEventListener('keydown', this._onKeydown);
  }

  public disconnectedCallback() {
    document.removeEventListener('click', this._onDocumentClick);
    this.removeEventListener('keydown', this._onKeydown);
    super.disconnectedCallback();
  }

  private _onDocumentClick = (event: MouseEvent) => {
    if (!event.composedPath().includes(this)) this._open = false;
  };

  private _onKeydown = (event: KeyboardEvent) => {
    if (event.key !== 'Escape' || !this._open) return;
    this._open = false;
    // The focused item is about to disappear; do not lose the focus with it.
    this.renderRoot.querySelector<HTMLElement>('ha-icon-button')?.focus();
  };

  private _select(item: OverflowMenuItem) {
    this._open = false;
    item.action();
  }

  render() {
    return html`
      <ha-icon-button
        .label=${t('menu')}
        .path=${'M3 18h18v-2H3v2zm0-5h18v-2H3v2zm0-7v2h18V6H3z'}
        @click=${() => (this._open = !this._open)}
      ></ha-icon-button>
      ${this._open
        ? html`
            <ul>
              ${this.items.map(
                item => html`
                  <li>
                    <button @click=${() => this._select(item)}>
                      ${item.label}
                    </button>
                  </li>
                `
              )}
            </ul>
          `
        : nothing}
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'v2g-liberty-overflow-menu': OverflowMenu;
  }
}
