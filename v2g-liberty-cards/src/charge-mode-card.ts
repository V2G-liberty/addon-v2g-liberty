import { css, html, LitElement, nothing } from 'lit';
import { customElement, state } from 'lit/decorators';
import {
  HomeAssistant,
  LovelaceCard,
  LovelaceCardConfig,
} from 'custom-card-helpers';

import * as entityIds from './entity-ids';
import { showTakeControlDialog } from './show-dialogs';
import { isHandoverBusy, isQuasar, isReleased } from './util/charger-control';
import { partial, setLanguage } from './util/translate';

const tp = partial('charge-mode-card');
const tcc = partial('settings.charger.control');

/**
 * A card made of Home Assistant's own button cards, so that they look and
 * behave as every other button on the dashboard.
 */
abstract class ButtonsCard extends LitElement {
  @state() protected _hass: HomeAssistant;
  @state() protected _buttons: LovelaceCard[] = [];
  private _shownConfigs = '';

  protected abstract _buttonConfigs(): LovelaceCardConfig[];

  setConfig(config: LovelaceCardConfig) {}

  set hass(hass: HomeAssistant) {
    this._hass = hass;
    setLanguage(hass.locale?.language ?? (hass as any).language);
    this._updateButtons();
  }

  private async _updateButtons() {
    const configs = this._buttonConfigs();
    const wanted = JSON.stringify(configs);
    if (wanted !== this._shownConfigs) {
      this._shownConfigs = wanted;
      const helpers = await (window as any).loadCardHelpers();
      // Overtaken by a newer state while the helpers were loading.
      if (wanted !== this._shownConfigs) return;
      this._buttons = configs.map(config => helpers.createCardElement(config));
    }
    this._buttons.forEach(button => (button.hass = this._hass));
  }
}

/** The four charge modes, covered while the Wallbox app has control. */
@customElement('v2g-liberty-charge-mode-card')
export class ChargeModeCard extends ButtonsCard {
  private get _isCovered(): boolean {
    return isReleased(this._hass) || isHandoverBusy(this._hass);
  }

  protected _buttonConfigs() {
    return [
      ['auto', 'mdi:auto-fix', entityIds.chargeModeAutomatic],
      ['charge', 'mdi:battery-arrow-up-outline', entityIds.chargeModeCharge],
      [
        'discharge',
        'mdi:battery-arrow-down-outline',
        entityIds.chargeModeDischarge,
      ],
      ['pause', 'mdi:pause-box-outline', entityIds.chargeModePause],
    ].map(([name, icon, entity]) => ({
      type: 'button',
      name: tp(name),
      icon,
      icon_height: '30px',
      show_state: false,
      hold_action: { action: 'none' },
      // Turned on, not toggled: a second tap on the current mode would switch
      // it off and leave no mode selected.
      tap_action: {
        action: 'call-service',
        service: 'input_boolean.turn_on',
        target: { entity_id: entity },
      },
      // Without its entity no button shows as selected.
      ...(this._isCovered ? {} : { entity }),
    }));
  }

  private _renderBar() {
    if (!this._isCovered) return nothing;
    const isBusy = isHandoverBusy(this._hass);
    const isDark = (this._hass as any).themes?.darkMode;
    return html`
      <div class="bar ${isDark ? 'dark' : ''}" role="status">
        <span>${isBusy ? tcc('busy') : tcc('notice')}</span>
        ${isBusy
          ? html`<ha-spinner size="small"></ha-spinner>`
          : html`
              <ha-button
                appearance="filled"
                variant="brand"
                size="s"
                test-id="take-over"
                @click=${() => showTakeControlDialog(this)}
              >
                ${tcc('take.button')}
              </ha-button>
            `}
      </div>
    `;
  }

  render() {
    if (!this._hass) return nothing;
    const hasTooltip = isQuasar(this._hass) && !this._isCovered;
    return html`
      <div class="modes" ?inert=${this._isCovered}>
        ${this._buttons.map(button => html`<div>${button}</div>`)}
        ${hasTooltip
          ? html`<div class="tooltip" role="tooltip">
              ${tp('pause-tooltip')}
            </div>`
          : nothing}
      </div>
      ${this._renderBar()}
    `;
  }

  static styles = css`
    :host {
      display: block;
      position: relative;
      height: 100%;
    }
    .modes {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: var(--ha-section-grid-column-gap, 8px);
      height: 100%;
    }
    .bar {
      position: absolute;
      inset: 0;
      box-sizing: border-box;
      display: flex;
      align-items: center;
      gap: 12px;
      padding: 8px 12px 8px 16px;
      border: 1px solid var(--divider-color);
      border-radius: var(--ha-card-border-radius, 12px);
      background: color-mix(
        in srgb,
        var(--primary-text-color) 85%,
        transparent
      );
      color: var(--card-background-color);
      backdrop-filter: blur(1.5px);
      font-weight: 500;
    }
    /* A dark theme: a shade lighter than the cards, not a bright block. */
    .bar.dark {
      background: color-mix(
        in srgb,
        color-mix(
            in srgb,
            var(--primary-text-color) 20%,
            var(--card-background-color)
          )
          88%,
        transparent
      );
      color: var(--primary-text-color);
    }
    .bar span {
      flex: 1;
      min-width: 0;
    }
    .bar ha-button {
      flex: none;
    }
    .tooltip {
      display: none;
      position: absolute;
      z-index: 110;
      top: 90%;
      right: 10px;
      width: 180px;
      padding: 8px 16px;
      border: 1px solid var(--divider-color);
      border-radius: 8px;
      background: var(--primary-background-color);
      color: var(--primary-text-color);
      font-size: 80%;
      pointer-events: none;
    }
    .modes > div:nth-child(4):hover ~ .tooltip {
      display: block;
    }
  `;
}

/** Unplug: stops the charger. Explains itself while the Wallbox app has control. */
@customElement('v2g-liberty-unplug-card')
export class UnplugCard extends ButtonsCard {
  protected _buttonConfigs() {
    return [
      {
        type: 'button',
        name: tp('unplug'),
        icon: 'mdi:power-plug-off-outline',
        icon_height: '40px',
        show_state: false,
        hold_action: { action: 'none' },
        tap_action: isReleased(this._hass)
          ? { action: 'fire-dom-event' }
          : { action: 'call-service', service: 'script.disconnectnow' },
      },
    ];
  }

  render() {
    return html`
      <div @ll-custom=${() => showTakeControlDialog(this)}>${this._buttons}</div>
    `;
  }

  static styles = css`
    :host,
    div {
      display: block;
      height: 100%;
    }
  `;
}
