import { css, html, LitElement, nothing } from 'lit';
import { customElement, state } from 'lit/decorators';
import { HassEntity } from 'home-assistant-js-websocket';
import { HomeAssistant, LovelaceCardConfig } from 'custom-card-helpers';

import { renderEntityBlock, renderEntityRow, renderSettingsRow, renderButton, isFuseGuardActive } from './util/render';
import { partial, setLanguage } from './util/translate';
import { elapsedTimeSince } from './util/time';
import { callFunction } from './util/appdaemon';
import { styles } from './card.styles';
import {
  showChargerSettingsDialog,
  showGiveControlDialog,
  showTakeControlDialog,
} from './show-dialogs';
import * as entityIds from './entity-ids';
import { isHandoverBusy, isQuasar, isReleased } from './util/charger-control';
import { ResultSubscriptions } from './util/result-subscriptions';

const tp = partial('settings.charger');
const tc = partial('settings.common');

enum ChargerConnectionStatus {
  Connected = 'Successfully connected',
  Failed = 'Failed to connect',
  ConnectionError = 'Connection error',
}

@customElement('v2g-liberty-charger-settings-card')
export class ChargerSettingsCard extends LitElement {
  @state() private _chargerSettingsInitialised: HassEntity;
  @state() private _chargerType: HassEntity;
  @state() private _chargerHost: HassEntity;
  @state() private _chargerPort: HassEntity;
  @state() private _chargerConnectionStatus: HassEntity;
  @state() private _useReducedMaxPower: HassEntity;
  @state() private _chargerMaxChargingPower: HassEntity;
  @state() private _chargerMaxDischargingPower: HassEntity;
  @state() private _fuseGuardLimit: HassEntity;
  @state() private _isReleased = false;
  @state() private _isHandoverBusy = false;

  // Charger phase (from JSON settings, not HA entity)
  @state() private _connectedToPhase: number | number[] | null = null;
  @state() private _phaseRequired: boolean = false;
  @state() private _phaseValid: boolean = false;

  private _hass: HomeAssistant;
  private _phaseLoaded: boolean = false;
  // The phase is saved as part of the charger settings, in one call at the
  // end of the settings flow. A grid settings change clears the charger
  // phase (and changes whether it is required), so reload the phase info on
  // that too.
  private _subscriptions = new ResultSubscriptions(
    ['save_charger_settings.result', 'save_grid_connection_settings.result'],
    () => this._loadPhaseInfo()
  );

  setConfig(config: LovelaceCardConfig) {}

  set hass(hass: HomeAssistant) {
    const firstSet = !this._hass;
    this._hass = hass;
    setLanguage(hass.locale?.language ?? (hass as any).language);
    if (firstSet) {
      this._loadPhaseInfo();
      this._subscriptions.start(hass);
    }
    this._chargerSettingsInitialised =
      hass.states[entityIds.chargerSettingsInitialised];
    this._chargerType = hass.states[entityIds.chargerType];
    this._chargerHost = hass.states[entityIds.chargerHostname];
    this._chargerPort = hass.states[entityIds.chargerPort];
    this._chargerConnectionStatus =
      hass.states[entityIds.chargerConnectionStatus];
    this._useReducedMaxPower = hass.states[entityIds.useReducedMaxChargePower];
    this._chargerMaxChargingPower =
      hass.states[entityIds.chargerMaxChargingPower];
    this._chargerMaxDischargingPower =
      hass.states[entityIds.chargerMaxDischargingPower];
    this._fuseGuardLimit = hass.states[entityIds.fuseGuardLimit];
    this._isReleased = isReleased(hass);
    this._isHandoverBusy = isHandoverBusy(hass);
  }

  render() {
    const header = tp('header');
    const isInitialised = this._chargerSettingsInitialised.state === 'on';
    const content = isInitialised
      ? this._renderInitialisedContent()
      : this._renderUninitialisedContent();
    return html`<ha-card header="${header}">${content}</ha-card>`;
  }

  private _renderUninitialisedContent() {
    const editCallback = () => showChargerSettingsDialog(this);

    return html`
      <div class="card-content">
        <ha-alert alert-type="warning">${tp('alert')}</ha-alert>
      </div>
      <div class="card-actions">
        ${renderButton(
          this._hass,
          editCallback,
          true,
          tc('configure')
        )}
      </div>
    `;
  }

  private _renderInitialisedContent() {
    const editCallback = () => showChargerSettingsDialog(this);
    return html`
      <div class="card-content">
        ${this._renderChargerConnectionStatus()}
        ${this._renderChargerType()}
        ${renderEntityBlock(this._hass, this._chargerHost)}
        ${renderEntityRow(this._chargerPort)}
        ${this._renderMaxChargeConfiguration()}
        ${this._renderChargerPhase()}
        ${this._isReleased ? nothing : this._renderGridLimit()}
        ${this._renderControl()}
      </div>
      <div class="card-actions">
        ${renderButton(
          this._hass,
          editCallback,
          true,
          this._hass.localize('ui.common.edit')
        )}
        ${isQuasar(this._hass) && !this._isReleased
          ? renderButton(
              this._hass,
              () => showGiveControlDialog(this),
              false,
              tp('control.give.button'),
              this._isHandoverBusy,
              'give-control'
            )
          : nothing}
      </div>
    `;
  }

  // Who controls the charger, when that is not V2G Liberty.
  private _renderControl() {
    if (this._isHandoverBusy) {
      return html`<ha-alert alert-type="info">${tp('control.busy')}</ha-alert>`;
    }
    if (!this._isReleased) return nothing;
    return html`
      <ha-alert alert-type="warning" .title=${tp('control.notice')}>
        ${tp('control.released')}
        <div class="take-over">
          ${renderButton(
            this._hass,
            () => showTakeControlDialog(this),
            true,
            tp('control.take.button'),
            false,
            'take-over'
          )}
        </div>
      </ha-alert>
    `;
  }

  private _renderChargerType() {
    // The entity holds the charger type id (e.g. "wallbox-quasar-1"); the
    // human-readable label lives in strings.json under that id.
    if (!this._chargerType) return nothing;
    return renderEntityRow(this._chargerType, {
      state: tp(this._chargerType.state),
    });
  }

  private _renderChargerConnectionStatus() {
    const state = this._chargerConnectionStatus.state;
    const isConnected = state === ChargerConnectionStatus.Connected;
    const hasConnectionError =
      state === ChargerConnectionStatus.ConnectionError || state === ChargerConnectionStatus.Failed;
    const error = tp('connection-error');
    const success = tp('connected-since', {
      time: elapsedTimeSince(this._chargerConnectionStatus.last_updated),
    });
    return isConnected
      ? html`<ha-alert alert-type="success">${success}</ha-alert>`
      : hasConnectionError
        ? html`<ha-alert alert-type="error">${error}</ha-alert>`
        : nothing;
  }

  private async _loadPhaseInfo() {
    try {
      const data = await callFunction(this._hass, 'get_charger_phase');
      this._connectedToPhase = data.connected_to_phase ?? null;
      this._phaseRequired = data.required ?? false;
      // The backend already judges whether the stored value is a usable phase
      // set. Deciding that here too (by testing for null) showed a hand-edited
      // `[null]` as "LNone" instead of as "not set".
      this._phaseValid = data.valid ?? false;
      this._phaseLoaded = true;
    } catch (e) {
      // Ignore — phase info not available
    }
  }

  // Home Assistant keeps the card when the user switches views and puts it
  // back on return without setting hass anew: subscribe again, and reload
  // what a dialog may have saved meanwhile.
  connectedCallback() {
    super.connectedCallback();
    if (this._hass && !this._subscriptions.active) {
      this._subscriptions.start(this._hass);
      this._loadPhaseInfo();
    }
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this._subscriptions.stop();
  }

  private _renderChargerPhase() {
    if (!this._phaseLoaded) return nothing;

    if (!this._phaseValid || this._connectedToPhase === null) {
      if (this._phaseRequired) {
        return html`<div style="margin-bottom: 16px;"><ha-alert alert-type="warning" title=${tp('phase.not-set-title')}>${tp('phase.not-set-alert')}</ha-alert></div>`;
      }
      return nothing;
    }

    const phaseValue = Array.isArray(this._connectedToPhase)
      ? this._connectedToPhase.map(p => `L${p}`).join(', ')
      : `L${this._connectedToPhase}`;

    return renderSettingsRow(
      'mdi:electric-switch',
      tp('phase.connected-label'),
      phaseValue
    );
  }

  // Promise the grid connection's limit only while the fuse guard is active;
  // until then nothing but the maximum (dis)charge power limits the charger,
  // and the user should hear that rather than that a margin is not needed.
  private _renderGridLimit() {
    if (isFuseGuardActive(this._fuseGuardLimit)) {
      return html`<p>${tp('grid-limit')}</p>`;
    }
    return html`<ha-alert alert-type="warning">${tp('grid-limit-inactive')}</ha-alert>`;
  }

  private _renderMaxChargeConfiguration() {
    const maxAvailablePower =
      this._hass.states[entityIds.chargerMaxAvailablePower].state;
    const maxPowerDescription = tp('max-power-description', {
      value: maxAvailablePower,
    });
    const isUsingReducedMaxPower = this._useReducedMaxPower.state === 'on';
    const usingReducedMaxPowerDescription = isUsingReducedMaxPower
      ? tp('reduce-max-power-description')
      : nothing;
    const maxChargingPowerEntityRows = isUsingReducedMaxPower
      ? html`
          ${renderEntityRow(this._chargerMaxChargingPower, {
        state: this._hass.formatEntityState(this._chargerMaxChargingPower),
      })}
          ${renderEntityRow(this._chargerMaxDischargingPower, {
        state: this._hass.formatEntityState(
          this._chargerMaxDischargingPower
        ),
      })}
        `
      : nothing;

    return html`
      <p>
        <ha-markdown breaks .content=${maxPowerDescription}></ha-markdown>
      </p>
      <p>
        <ha-markdown
          breaks
          .content=${usingReducedMaxPowerDescription}
        ></ha-markdown>
        ${maxChargingPowerEntityRows}
      </p>
    `;
  }

  static styles = [
    styles,
    css`
        .name {
          font-weight: bold;
        }
        .card-actions {
          display: flex;
          flex-wrap: wrap;
          gap: 8px;
        }
        .take-over {
          display: flex;
          justify-content: flex-end;
          padding-top: 8px;
        }
      `
  ];
}
