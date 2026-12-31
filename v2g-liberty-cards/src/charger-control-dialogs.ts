import { css, html, nothing } from 'lit';
import { customElement, state } from 'lit/decorators';

import { DialogBase } from './dialog-base';
import * as entityIds from './entity-ids';
import { callFunction, SETTINGS_LOAD_TIMEOUT_MS } from './util/appdaemon';
import {
  exceedsCapacity,
  isHandoverBusy,
  isReleased,
} from './util/charger-control';
import {
  isNewHaDialogAPI,
  renderButton,
  renderDialogHeader,
  renderSpinner,
} from './util/render';
import { partial } from './util/translate';

export const giveControlTagName = 'give-charger-control-dialog';
export const takeControlTagName = 'take-charger-control-dialog';

const tp = partial('settings.charger.control');

// The charger can answer slowly: 35 to 55 seconds were measured. Before that,
// the app lets a reading of the car's charge level finish: up to 90 seconds.
const HANDOVER_TIMEOUT_MS = 180 * 1000;
// Nothing is wrong: trying again later is enough.
const TEMPORARY_ERRORS = ['timeout', 'phase_detection_running'];
const NOMINAL_VOLTAGE = 230;

/** What giving and taking control of the charger have in common. */
abstract class ChargerControlDialog extends DialogBase {
  static styles = css`
    ha-alert {
      display: block;
      margin-bottom: 16px;
    }
    p {
      margin: 0 0 16px;
    }
    p.secondary {
      color: var(--secondary-text-color);
    }
  `;

  @state() private _isWaiting = false;
  @state() private _error: string | null = null;
  // An answer to a request of before the dialog was closed must not land in
  // the dialog as it was opened again.
  private _run = 0;

  protected abstract readonly _action: 'give' | 'take';

  /** Returns null when done, otherwise the code for why not. */
  protected abstract _request(): Promise<string | null>;

  protected abstract _renderContent(): unknown;

  protected abstract _renderAction(): unknown;

  public async showDialog(): Promise<void> {
    this._run++;
    this._isWaiting = false;
    this._error = null;
    await super.showDialog();
  }

  protected updated() {
    // Done, also when the answer got lost or it was done in another window.
    if (this.isOpen && isReleased(this.hass) === (this._action === 'give')) {
      this.closeDialog();
    }
  }

  protected async _changeControl() {
    const run = ++this._run;
    this._error = null;
    this._isWaiting = true;
    let error: string | null;
    try {
      error = await this._request();
    } catch {
      error = 'timeout';
    }
    if (run !== this._run || !this.isOpen) return;
    this._isWaiting = false;
    this._error = error;
    if (error === null) this.closeDialog();
  }

  private _renderError() {
    if (this._error === null) return nothing;
    const text =
      tp(`${this._action}.error.${this._error}`) ??
      tp(`${this._action}.error.no_response`);
    const type = TEMPORARY_ERRORS.includes(this._error) ? 'warning' : 'error';
    return html`<ha-alert alert-type=${type}>${text}</ha-alert>`;
  }

  protected render() {
    if (!this.isOpen) return nothing;

    const header = tp(`${this._action}.header`);
    const isNew = isNewHaDialogAPI(this.hass);
    const isBusy = this._isWaiting || isHandoverBusy(this.hass);

    return html`
      <ha-dialog
        open
        @closed=${this.closeDialog}
        .heading=${isNew ? null : renderDialogHeader(this.hass, header)}
        .headerTitle=${isNew ? header : null}
      >
        ${isBusy
          ? html`<p role="status">${tp('busy')}</p>`
          : html`${this._renderError()}${this._renderContent()}`}
        ${isBusy ? renderSpinner(this.hass) : this._renderAction()}
      </ha-dialog>
    `;
  }
}

@customElement(giveControlTagName)
export class GiveChargerControlDialog extends ChargerControlDialog {
  protected readonly _action = 'give';

  @state() private _isChecking = false;
  // The maximum set in the charger itself, in W. Not the reduced maximum of
  // the V2G Liberty settings: that one does not apply after the handover.
  @state() private _maxPower: number | null = null;
  @state() private _isLastKnown = false;
  // In A per phase; null when it is not set up or could not be loaded.
  @state() private _capacity: number | null = null;

  public async showDialog(): Promise<void> {
    await super.showDialog();
    await this._check();
  }

  protected async _request() {
    const result = await callFunction(
      this.hass,
      'give_charger_control',
      {},
      HANDOVER_TIMEOUT_MS
    );
    return result.success ? null : result.error;
  }

  private async _check() {
    this._isChecking = true;
    const { states } = this.hass;
    const [charger, grid] = await Promise.allSettled([
      callFunction(
        this.hass,
        'test_charger_connection',
        {
          charger_type: states[entityIds.chargerType]?.state,
          host: states[entityIds.chargerHostname]?.state,
          port: parseInt(states[entityIds.chargerPort]?.state, 10),
        },
        SETTINGS_LOAD_TIMEOUT_MS
      ),
      callFunction(
        this.hass,
        'get_grid_connection_settings',
        {},
        SETTINGS_LOAD_TIMEOUT_MS
      ),
    ]);
    const fresh =
      charger.status === 'fulfilled' ? charger.value.max_available_power : null;
    // The value the app read when it connected to the charger.
    const lastKnown = Number(states[entityIds.chargerMaxAvailablePower]?.state);
    this._isLastKnown = !fresh;
    this._maxPower = fresh || lastKnown || null;
    this._capacity =
      grid.status === 'fulfilled' && grid.value.configured
        ? (grid.value.capacity_per_phase ?? null)
        : null;
    this._isChecking = false;
  }

  private get _isAboveCapacity(): boolean {
    return (
      this._maxPower !== null &&
      this._capacity !== null &&
      exceedsCapacity(this._maxPower, this._capacity)
    );
  }

  private _renderCapacityCheck() {
    if (this._isChecking) {
      return html`<ha-alert alert-type="info">${tp('give.checking')}</ha-alert>`;
    }
    if (this._maxPower === null || this._capacity === null) {
      return html`<ha-alert alert-type="warning">
        ${tp('give.not-compared')}
      </ha-alert>`;
    }
    if (this._isAboveCapacity) {
      return html`<ha-alert
        alert-type="error"
        .title=${tp('give.overload-title')}
      >
        ${tp('give.overload', {
          max: this._maxPower,
          capacityW: this._capacity * NOMINAL_VOLTAGE,
          capacityA: this._capacity,
        })}
        ${this._isLastKnown ? tp('give.last-known') : nothing}
      </ha-alert>`;
    }
    return this._isLastKnown
      ? html`<ha-alert alert-type="info">
          ${tp('give.within-last-known', { max: this._maxPower })}
        </ha-alert>`
      : nothing;
  }

  protected _renderContent() {
    return html`
      ${this._renderCapacityCheck()}
      <p>${tp('give.what')}</p>
      <ha-alert alert-type="warning" .title=${tp('give.starts-title')}>
        ${tp('give.starts')}<br />
        ${tp('give.starts-unprotected')}<br />
        ${tp('give.starts-not-applied')}
      </ha-alert>
      <p class="secondary">${tp('give.until')}</p>
    `;
  }

  protected _renderAction() {
    return renderButton(
      this.hass,
      () => this._changeControl(),
      true,
      this._isAboveCapacity ? tp('give.anyway') : tp('give.button'),
      this._isChecking,
      'give-control',
      false,
      this._isAboveCapacity
    );
  }
}

@customElement(takeControlTagName)
export class TakeChargerControlDialog extends ChargerControlDialog {
  protected readonly _action = 'take';

  private _onHandoverDone: (() => void) | null = null;

  // Through a script and entities, not callFunction: the charge modes are
  // covered until control is taken back, so everyone who can use those must be
  // able to do this. callFunction works for administrators only.
  protected _request() {
    const before = this._busyChangedAt;
    return new Promise<string | null>((resolve, reject) => {
      this._onHandoverDone = () => {
        if (isHandoverBusy(this.hass) || this._busyChangedAt === before) return;
        this._onHandoverDone = null;
        clearTimeout(timeoutId);
        resolve(isReleased(this.hass) ? 'no_response' : null);
      };
      const timeoutId = setTimeout(() => resolve('timeout'), HANDOVER_TIMEOUT_MS);
      this.hass.callService('script', 'take_charger_control').catch(error => {
        clearTimeout(timeoutId);
        reject(error);
      });
    });
  }

  private get _busyChangedAt(): string | undefined {
    return this.hass.states[entityIds.chargerHandoverBusy]?.last_changed;
  }

  protected updated() {
    super.updated();
    this._onHandoverDone?.();
  }

  protected _renderContent() {
    return html`
      <p>${tp('notice')}.<br />${tp('take.why')}</p>
      <p>${tp('take.after')}</p>
    `;
  }

  protected _renderAction() {
    return renderButton(
      this.hass,
      () => this._changeControl(),
      true,
      tp('take.button'),
      false,
      'take-control'
    );
  }
}
