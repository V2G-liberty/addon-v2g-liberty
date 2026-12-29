import { html, nothing } from 'lit';
import { customElement, state } from 'lit/decorators';

import { DialogBase } from './dialog-base';
import {
  isNewHaDialogAPI,
  renderButton,
  renderDialogHeader,
} from './util/render';
import { partial } from './util/translate';

export const tagName = 'factory-reset-dialog';
const tp = partial('settings.factory-reset-dialog');

@customElement(tagName)
export class FactoryResetDialog extends DialogBase {
  @state() private _failed = false;

  public async showDialog(): Promise<void> {
    this._failed = false;
    super.showDialog();
  }

  private async _reset() {
    this._failed = false;
    try {
      await this.hass.callService('script', 'reset_to_factory_defaults');
      this.closeDialog();
    } catch {
      this._failed = true;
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
        ${renderButton(this.hass, () => this._reset(), true, tp('confirm'))}
      </ha-dialog>
    `;
  }
}
