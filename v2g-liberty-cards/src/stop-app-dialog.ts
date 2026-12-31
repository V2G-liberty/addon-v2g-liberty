import { css, html, nothing } from 'lit';
import { customElement } from 'lit/decorators';

import { DialogBase } from './dialog-base';
import { isQuasar, isReleased } from './util/charger-control';
import { isNewHaDialogAPI, renderDialogHeader } from './util/render';
import { partial } from './util/translate';

export const tagName = 'stop-app-dialog';
const tp = partial('settings.stop-dialog');

/** Explanation only: the app cannot stop itself, Home Assistant has to do it. */
@customElement(tagName)
export class StopAppDialog extends DialogBase {
  static styles = css`
    ha-alert {
      display: block;
      margin-top: 16px;
    }
  `;

  // Only the Quasar stays under remote control after the app has stopped, and
  // only if the Wallbox app does not have control already.
  private get _staysLocked(): boolean {
    return isQuasar(this.hass) && !isReleased(this.hass);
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
        <ha-markdown breaks .content=${tp('how')}></ha-markdown>
        ${this._staysLocked
          ? html`
              <ha-alert alert-type="warning" .title=${tp('quasar-title')}>
                ${tp('quasar')}
              </ha-alert>
            `
          : nothing}
      </ha-dialog>
    `;
  }
}
