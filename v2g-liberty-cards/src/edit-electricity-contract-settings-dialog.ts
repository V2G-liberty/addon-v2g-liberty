import { css, CSSResultGroup, html, nothing } from 'lit';
import { customElement, state } from 'lit/decorators';
import { HassEntity } from 'home-assistant-js-websocket';

import { callFunction, SETTINGS_LOAD_TIMEOUT_MS } from './util/appdaemon';
import {
  InputText,
  renderButton,
  renderDialogHeader,
  renderInputNumber,
  numberFieldValue,
  parseNumberField,
  renderInputSelect,
  renderInputText,
  renderControlSelect,
  isNewHaDialogAPI,
} from './util/render';
import { partial, to } from './util/translate';
import { numberInputStyles } from './card.styles';
import { defaultState, DialogBase } from './dialog-base';
import * as entityIds from './entity-ids';

export const tagName = 'edit-electricity-contract-settings-dialog';
const tp = partial('settings.electricity-contract');

// Contracts that can only be chosen from a given moment. Until 1 January 2027
// FlexMeasures gives Frank Energie's feed-in price the bonus on every quarter
// of an hour, at night too, so a schedule would charge and discharge the car
// all night for it. From then on the bonus only counts in daylight.
const AVAILABLE_FROM: Record<string, Date> = {
  nl_frank_energie_bonus: new Date('2027-01-01T00:00:00+01:00'),
};

@customElement(tagName)
class EditElectricityContractSettingsDialog extends DialogBase {
  @state() private _currentPage: string;
  @state() private _electricityContract: string;
  @state() private _energyPriceVat: string;
  @state() private _energyPriceMarkup: string;
  @state() private _energyPriceFeedInPayment: string;
  @state() private _ownConsumptionPriceEntityId: string;
  @state() private _ownProductionPriceEntityId: string;
  @state() private _octopusImportCode: string;
  @state() private _octopusExportCode: string;
  @state() private _gbDnoRegion: string;
  @state() private _hasTriedToSave: boolean;
  @state() private _saveError: string;
  @state() private _saving = false;

  public async showDialog(): Promise<void> {
    super.showDialog();
    this._currentPage = 'contract-selection';
    this._hasTriedToSave = false;
    this._saveError = null;
    this._saving = false;
    this._electricityContract =
      this.hass.states[entityIds.electricityContract].state;
    // Empty unless the generic contract is the stored one: whoever picks it
    // enters both values, nothing is filled in for them. 0 is a valid answer.
    const isGenericStored =
      this._electricityContract === 'nl_generic' &&
      this.hass.states[entityIds.electricityContractSettingsInitialised]
        ?.state === 'on';
    this._energyPriceVat = isGenericStored
      ? numberFieldValue(
          this.hass.states[entityIds.energyPriceVat].state,
          this.hass
        )
      : '';
    this._energyPriceMarkup = isGenericStored
      ? numberFieldValue(
          this.hass.states[entityIds.energyPriceMarkup].state,
          this.hass
        )
      : '';
    // 0 when nothing is stored yet: it is the bare market price, what the
    // app planned with before this setting existed. Home Assistant starts a
    // new input_number at its minimum, -10 here, until the app has written
    // the stored value; saving that would store -10, so it counts as nothing
    // stored too.
    const feedInState = this.hass.states[entityIds.energyPriceFeedInPayment];
    const isFeedInStored =
      isGenericStored &&
      Number(feedInState?.state) !== Number(feedInState?.attributes.min);
    this._energyPriceFeedInPayment = feedInState
      ? numberFieldValue(isFeedInStored ? feedInState.state : '0', this.hass)
      : '';
    this._ownConsumptionPriceEntityId = defaultState(
      this.hass.states[entityIds.ownConsumptionPriceEntityId],
      ''
    );
    this._ownProductionPriceEntityId = defaultState(
      this.hass.states[entityIds.ownProductionPriceEntityId],
      ''
    );
    this._octopusImportCode = defaultState(
      this.hass.states[entityIds.octopusImportCode],
      ''
    );
    this._octopusExportCode = defaultState(
      this.hass.states[entityIds.octopusExportCode],
      ''
    );
    this._gbDnoRegion = this.hass.states[entityIds.gbDnoRegion].state;
    await this.updateComplete;
  }

  protected render() {
    if (!this.isOpen) return nothing;

    const header = tp('header');
    const _isNew = isNewHaDialogAPI(this.hass);
    const isSelection = this._currentPage === 'contract-selection';
    const content = isSelection
      ? this._renderContractSelection()
      : this._renderContractDetails();
    const subtitle = isSelection ? undefined : this._contractSubtitle();
    return html`
      <ha-dialog
        open
        @closed=${this.closeDialog}
        .heading=${_isNew ? null : renderDialogHeader(this.hass, header)}
        .headerTitle=${_isNew ? header : null}
        .headerSubtitle=${_isNew ? subtitle : undefined}
      >
        ${subtitle && !_isNew
          ? html`<p><strong>${subtitle}</strong></p>`
          : nothing}
        ${content}
        ${this._saveError
          ? html`<ha-alert alert-type="error">${this._saveError}</ha-alert>`
          : nothing}
      </ha-dialog>
    `;
  }

  private _renderContractSelection() {
    const header = tp('selection-header');
    const stateObj = this.hass.states[entityIds.electricityContract];
    const nlProviders = filterNLProviders(stateObj.attributes.options);
    const current = this._electricityContract;
    const callback = evt => (this._electricityContract = evt.target.value);
    const availableFrom = AVAILABLE_FROM[current];
    const isAvailable = !availableFrom || new Date() >= availableFrom;
    const isSelectionValid =
      stateObj.attributes.options.includes(current) && isAvailable;

    return html`
      <p>${header}</p>
      <p><strong>${tp('nl')}</strong></p>
      ${renderControlSelect(
        current,
        [...nlProviders, 'nl_generic'],
        callback,
        undefined,
        option => {
          if (option !== current) return nothing;
          if (!isAvailable) {
            return html`<ha-alert alert-type="warning" class="under-option"
              >${tp('available-from-1-january')}</ha-alert
            >`;
          }
          // Customers who did not tick Slim Terugleveren pay a fee per kWh fed
          // in; the price FlexMeasures gives for Frank Energie does not.
          if (option === 'nl_frank_energie') {
            return html`<ha-alert alert-type="info" class="under-option"
              >${tp('frank-no-slim-terugleveren')}</ha-alert
            >`;
          }
          return nothing;
        }
      )}
      ${nlProviders.includes('nl_frank_energie_bonus')
        ? html`
            <details class="hint under-options">
              <summary>${tp('frank-hint-summary')}</summary>
              <p>
                ${tp('frank-hint-body')}
                ${new Date() < AVAILABLE_FROM.nl_frank_energie_bonus
                  ? tp('frank-hint-until-1-january')
                  : nothing}
              </p>
            </details>
          `
        : nothing}
      <p><strong>${tp('au')}</strong></p>
      ${renderControlSelect(current, ['au_amber_electric'], callback)}
      <p><strong>${tp('gb')}</strong></p>
      ${renderControlSelect(current, ['gb_octopus_energy'], callback)}
      ${renderButton(
        this.hass,
        this._continue,
        true,
        this.hass.localize('ui.common.continue'),
        !isSelectionValid,
        null,
      )}
    `;

    function filterNLProviders(options) {
      const result = options.filter(
        option => option.startsWith('nl_') && option !== 'nl_generic'
      );
      result.sort();
      return result;
    }
  }

  /** The chosen contract under the title, for the Dutch contracts. */
  private _contractSubtitle(): string | undefined {
    const contract = this._electricityContract;
    if (contract === 'au_amber_electric' || contract === 'gb_octopus_energy') {
      return undefined;
    }
    return `${to(contract)} (${tp('nl')})`;
  }

  private _renderContractDetails() {
    switch (this._electricityContract) {
      case 'au_amber_electric':
        return this._renderAmberContractDetails();
      case 'gb_octopus_energy':
        return this._renderOctopusContractDetails();
      default:
        return this._renderNLContractDetails();
    }
  }

  private _renderAmberContractDetails() {
    const description = tp('amber-description');
    const consumptionPriceIdState =
      this.hass.states[entityIds.ownConsumptionPriceEntityId];
    const productionPriceIdState =
      this.hass.states[entityIds.ownProductionPriceEntityId];

    const consumptionPriceEntityIdChanged = evt =>
      (this._ownConsumptionPriceEntityId = evt.target.value);
    const productionPriceEntityIdChanged = evt =>
      (this._ownProductionPriceEntityId = evt.target.value);

    return html`
      <ha-markdown breaks .content=${description}></ha-markdown>
      ${renderInputText(
        InputText.EntityId,
        this._ownConsumptionPriceEntityId,
        consumptionPriceIdState,
        consumptionPriceEntityIdChanged,
        "",
        "text",
        this.hass
      )}
      ${renderInputText(
        InputText.EntityId,
        this._ownProductionPriceEntityId,
        productionPriceIdState,
        productionPriceEntityIdChanged,
        "",
        "text",
        this.hass
      )}
      ${renderButton(
        this.hass,
        this._back,
        false,
        this.hass.localize('ui.common.back'),
        false,
        'back',
        true
      )}
      ${this._renderSaveButton()}
    `;
  }

  private _renderOctopusContractDetails() {
    const description = tp('octopus-description');
    const importCodeState = this.hass.states[entityIds.octopusImportCode];
    const exportCodeState = this.hass.states[entityIds.octopusExportCode];
    const dnoRegionState = this.hass.states[entityIds.gbDnoRegion];

    const importCodeChanged = evt =>
      (this._octopusImportCode = evt.target.value);
    const exportCodeChanged = evt =>
      (this._octopusExportCode = evt.target.value);
    const dnoRegionChanged = evt => (this._gbDnoRegion = evt.target.value);

    return html`
      <ha-markdown breaks .content=${description}></ha-markdown>
      ${renderInputText(
        InputText.OctopusCode,
        this._octopusImportCode,
        importCodeState,
        importCodeChanged,
        "",
        "text",
        this.hass
      )}
      ${renderInputText(
        InputText.OctopusCode,
        this._octopusExportCode,
        exportCodeState,
        exportCodeChanged,
        "",
        "text",
        this.hass
      )}
      ${renderInputSelect(this._gbDnoRegion, dnoRegionState, dnoRegionChanged)}
      ${renderButton(
        this.hass,
        this._back,
        false,
        this.hass.localize('ui.common.back'),
        false,
        'back',
        true
      )}
      ${this._renderSaveButton()}
    `;
  }

  private _renderNLContractDetails() {
    // The generic contract gets the bare market price, not an all-in one.
    const isGeneric = this._electricityContract === 'nl_generic';
    const subHeader = tp(
      isGeneric ? 'nl-generic-description' : 'nl-sub-header'
    );
    return html`
      <ha-markdown breaks .content=${subHeader}></ha-markdown>
      ${this._renderNLGenericContractDetails()}
      ${renderButton(
        this.hass,
        this._back,
        false,
        this.hass.localize('ui.common.back'),
        false,
        'back',
        true
      )}
      ${this._renderSaveButton()}

    `;
  }

  private _renderNLGenericContractDetails() {
    if (this._electricityContract !== 'nl_generic') return nothing;

    const vatState = this.hass.states[entityIds.energyPriceVat];
    const markupState = this.hass.states[entityIds.energyPriceMarkup];

    // Unknown to Home Assistant until it restarts after the update: then the
    // field is left out, and the save leaves the stored value alone.
    const feedInState = this.hass.states[entityIds.energyPriceFeedInPayment];

    const vatChanged = evt => (this._energyPriceVat = `${evt.target.value}`);
    const markupChanged = evt =>
      (this._energyPriceMarkup = `${evt.target.value}`);
    const feedInChanged = evt =>
      (this._energyPriceFeedInPayment = `${evt.target.value}`);

    // One width for all three, so they line up; enough for "-10,000 ct/kWh".
    const width = '150px';
    return html`
      <p class="section-title">
        <strong>${tp('nl-generic-section-consumption')}</strong>
      </p>
      ${renderInputNumber(
        this._energyPriceMarkup,
        markupState,
        markupChanged,
        undefined,
        { description: tp('nl-generic-markup-description'), width }
      )}
      ${this._renderPriceComponentError(
        this._energyPriceMarkup,
        markupState,
        false
      )}
      <details class="hint" name="nl-generic-hint">
        <summary>${tp('nl-generic-markup-hint-summary')}</summary>
        <p>${tp('nl-generic-markup-hint-body')}</p>
      </details>
      ${renderInputNumber(this._energyPriceVat, vatState, vatChanged, undefined, {
        width,
      })}
      ${this._renderPriceComponentError(this._energyPriceVat, vatState, true)}
      ${feedInState
        ? html`
            <p class="section-title">
              <strong>${tp('nl-generic-section-feed-in')}</strong>
            </p>
            <p class="section-intro">
              ${tp('nl-generic-section-feed-in-intro')}
            </p>
            ${renderInputNumber(
              this._energyPriceFeedInPayment,
              feedInState,
              feedInChanged,
              undefined,
              {
                description: tp('nl-generic-feed-in-description'),
                signed: true,
                width,
              }
            )}
            ${this._renderPriceComponentError(
              this._energyPriceFeedInPayment,
              feedInState,
              false
            )}
            <details class="hint" name="nl-generic-hint">
              <summary>${tp('nl-generic-feed-in-hint-summary')}</summary>
              <p>${tp('nl-generic-feed-in-hint-body')}</p>
            </details>
          `
        : nothing}
    `;
  }

  private _renderPriceComponentError(
    value: string,
    stateObj: HassEntity,
    whole: boolean
  ) {
    if (!this._hasTriedToSave || isPriceComponentValid(value, stateObj, whole)) {
      return nothing;
    }
    const limits = {
      min: stateObj.attributes.min,
      max: stateObj.attributes.max,
    };
    const key = whole ? 'nl-generic-error-whole' : 'nl-generic-error-number';
    return html`<div class="invalid">${tp(key, limits)}</div>`;
  }

  // Disabled while a save is under way, so a second press cannot send it
  // twice.
  private _renderSaveButton() {
    return renderButton(
      this.hass,
      this._save,
      true,
      this._saving ? tp('saving') : this.hass.localize('ui.common.save'),
      this._saving,
      'save'
    );
  }

  private _continue(): void {
    this._currentPage = 'contract-details';
  }

  private _back(): void {
    this._hasTriedToSave = false;
    this._saveError = null;
    this._currentPage = 'contract-selection';
  }

  private async _save(): Promise<void> {
    const selected = this._electricityContract;
    const feedInState = this.hass.states[entityIds.energyPriceFeedInPayment];
    if (selected === 'nl_generic') {
      this._hasTriedToSave = true;
      const isValid =
        isPriceComponentValid(
          this._energyPriceVat,
          this.hass.states[entityIds.energyPriceVat],
          true
        ) &&
        isPriceComponentValid(
          this._energyPriceMarkup,
          this.hass.states[entityIds.energyPriceMarkup],
          false
        ) &&
        (!feedInState ||
          isPriceComponentValid(
            this._energyPriceFeedInPayment,
            feedInState,
            false
          ));
      if (!isValid) return;
    }
    const nlGenericArgs =
      selected === 'nl_generic'
        ? {
            vat: parseNumberField(this._energyPriceVat),
            markup: parseNumberField(this._energyPriceMarkup),
            ...(feedInState
              ? {
                  feedInPayment: parseNumberField(
                    this._energyPriceFeedInPayment
                  ),
                }
              : {}),
          }
        : {};
    const amberArgs =
      selected === 'au_amber_electric'
        ? {
            // TODO: add validation -- check for existing entity
            consumptionPriceEntity: this._ownConsumptionPriceEntityId,
            productionPriceEntity: this._ownProductionPriceEntityId,
          }
        : {};
    const octopusArgs =
      selected === 'gb_octopus_energy'
        ? {
            importCode: this._octopusImportCode,
            exportCode: this._octopusExportCode,
            region: this._gbDnoRegion,
          }
        : {};
    const args = {
      contract: this._electricityContract,
      ...nlGenericArgs,
      ...amberArgs,
      ...octopusArgs,
    };
    this._saveError = null;
    this._saving = true;
    try {
      // The app answers as soon as the settings are stored, before it
      // restarts its schedules, so a short wait is enough: a stopped or
      // restarting app should be reported, not waited a minute for.
      const result = await callFunction(
        this.hass,
        'save_electricity_contract_settings',
        args,
        SETTINGS_LOAD_TIMEOUT_MS
      );
      // A refusal stored nothing; say why and keep the dialog open.
      if (result?.error) {
        this._saveError = `${result.error}`;
        return;
      }
      this.closeDialog();
    } catch (e) {
      // Usually the app is not running, but keep the real cause for support.
      console.warn('V2G Liberty: saving the electricity contract failed', e);
      this._saveError = tp('save-error-unreachable');
    } finally {
      this._saving = false;
    }
  }

  static styles = [
    numberInputStyles,
    css`
      .select-name {
        font-weight: bold;
      }

      .select-options {
        columns: 2;
      }
      ha-dialog {
        --mdc-dialog-min-width: 350px;
      }
      .invalid {
        color: var(--error-color);
        font-size: 0.875em;
      }
      p.section-title {
        margin: 16px 0 0 0;
      }
      p.section-intro {
        margin: 4px 0 0 0;
        line-height: 1.4;
      }
      /* Close to the field it explains, with room before the next field: the
         settings row above already ends in padding of its own. */
      details.hint {
        margin-top: -8px;
        margin-bottom: 24px;
        font-size: 0.875em;
        color: var(--secondary-text-color);
      }
      details.hint summary {
        cursor: pointer;
        color: var(--primary-color);
      }
      details.hint p {
        margin: 4px 0 0 0;
        line-height: 1.4;
      }
      /* The rows of the radio list have 8px padding in front of the radio
         button, and a 20px button and a 12px gap in front of the label. The
         hint below the list lines up with the buttons, as it belongs to the
         whole list; the note under one option lines up with its label. */
      details.hint.under-options {
        margin-top: 12px;
        margin-bottom: 40px;
        margin-left: 8px;
      }
      ha-alert.under-option {
        display: block;
        margin: 4px 0 8px 40px;
      }
    `,
  ];
}

/**
 * Whether a price component of the generic contract is filled in and within
 * the limits of its helper. Empty is refused, 0 is fine: whoever picks this
 * contract enters both values. A comma counts as the decimal separator; an
 * empty field is no number (parseNumberField).
 */
function isPriceComponentValid(
  value: string,
  stateObj: HassEntity,
  whole: boolean
): boolean {
  const number = parseNumberField(value);
  return (
    !isNaN(number) &&
    number >= Number(stateObj.attributes.min) &&
    number <= Number(stateObj.attributes.max) &&
    (!whole || Number.isInteger(number))
  );
}
