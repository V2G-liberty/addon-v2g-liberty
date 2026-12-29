import { html, nothing } from 'lit';
import { customElement, state } from 'lit/decorators';

import { DialogBase } from './dialog-base';
import { callFunction, SETTINGS_LOAD_TIMEOUT_MS } from './util/appdaemon';
import {
  isNewHaDialogAPI,
  renderButton,
  renderDialogHeader,
  renderSpinner,
} from './util/render';
import { partial } from './util/translate';

export const tagName = 'factory-reset-dialog';
const tp = partial('settings.factory-reset-dialog');

@customElement(tagName)
export class FactoryResetDialog extends DialogBase {
  @state() private _failed = false;
  @state() private _isResetting = false;

  public async showDialog(): Promise<void> {
    this._failed = false;
    this._isResetting = false;
    super.showDialog();
  }

  private async _reset() {
    this._failed = false;
    this._isResetting = true;
    try {
      // The app answers just before it restarts Home Assistant. No answer
      // means the app is not running, and then nothing was reset.
      await callFunction(
        this.hass,
        'reset_to_factory_defaults',
        {},
        SETTINGS_LOAD_TIMEOUT_MS
      );
      this.closeDialog();
    } catch {
      this._failed = true;
    } finally {
      this._isResetting = false;
    }
  }

  protected render() {
    if (!this.isOpen) return nothing;

    const header = tp('header');
    const isNew = isNewHaDialogAPI(this.hass);

    return html`
      <ha-dialog
        open
        @closed=${this.closeDialog}
        .heading=${isNew ? null : renderDialogHeader(this.hass, header)}
        .headerTitle=${isNew ? header : null}
      >
        <ha-alert alert-type="warning">${tp('warning')}</ha-alert>
        <p>${tp('restart')}</p>
        ${this._failed
          ? html`<ha-alert alert-type="error">${tp('error')}</ha-alert>`
          : nothing}
        ${this._isResetting
          ? renderSpinner(this.hass)
          : renderButton(this.hass, () => this._reset(), true, tp('confirm'))}
      </ha-dialog>
    `;
  }
}
