import { css, html, LitElement } from 'lit';
import { customElement, state } from 'lit/decorators';
import { HomeAssistant, LovelaceCardConfig } from 'custom-card-helpers';

import './overflow-menu';
import { pageHeaderStyles } from './page-header.styles';
import { showFactoryResetDialog, showStopAppDialog } from './show-dialogs';
import { partial, setLanguage } from './util/translate';

const tp = partial('settings.header');

@customElement('v2g-liberty-settings-header-card')
export class SettingsHeaderCard extends LitElement {
  @state() private _hass: HomeAssistant;

  // No margin of its own: the view already puts its padding above this card and
  // its section gap below it. That adds up to the spacing of the Data page.
  static styles = [
    pageHeaderStyles,
    css`
      .page-header {
        margin: 0;
      }
    `,
  ];

  setConfig(config: LovelaceCardConfig) {}

  set hass(hass: HomeAssistant) {
    this._hass = hass;
    setLanguage(hass.locale?.language ?? (hass as any).language);
  }

  render() {
    return html`
      <div class="page-header">
        <h1 class="page-title">${tp('title')}</h1>
        <v2g-liberty-overflow-menu
          .items=${[
            { label: tp('stop'), action: () => showStopAppDialog(this) },
            {
              label: tp('factory-reset'),
              action: () => showFactoryResetDialog(this),
            },
          ]}
        ></v2g-liberty-overflow-menu>
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'v2g-liberty-settings-header-card': SettingsHeaderCard;
  }
}
