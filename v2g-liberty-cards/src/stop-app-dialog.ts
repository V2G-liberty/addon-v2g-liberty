import { css, html, nothing } from 'lit';
import { customElement } from 'lit/decorators';

import { DialogBase } from './dialog-base';
import * as entityIds from './entity-ids';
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

  // Only the Quasar stays under remote control after the app has stopped.
  private get _hasQuasar(): boolean {
    const { states } = this.hass;
    return (
      states[entityIds.chargerSettingsInitialised]?.state === 'on' &&
      states[entityIds.chargerType]?.state === 'wallbox-quasar-1'
    );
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
        ${this._hasQuasar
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
