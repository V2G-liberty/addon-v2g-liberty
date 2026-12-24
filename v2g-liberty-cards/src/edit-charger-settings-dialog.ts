import { css, html, nothing } from 'lit';
import { customElement, query, state } from 'lit/decorators';
import { HassEvent } from 'home-assistant-js-websocket';

import { callFunction } from './util/appdaemon';
import {
  isFuseGuardActive,
  renderSpinner,
  renderButton,
  InputText,
  renderDialogHeader,
  renderInputBoolean,
  renderInputNumber,
  isNumberFieldValid,
  numberFieldValue,
  parseNumberField,
  renderInputText,
  renderSelectOptionWithLabel,
  isNewHaDialogAPI,
  renderRadioIndicator,
} from './util/render';
import { partial } from './util/translate';
import { styles } from './card.styles';
import { defaultState, DialogBase } from './dialog-base';
import * as entityIds from './entity-ids';

export const tagName = 'edit-charger-settings-dialog';
const tp = partial('settings.charger');
const tc = partial('settings.common');

const enum ConnectionStatus {
  Connected = 'Successfully connected',
  Connecting = 'Trying to connect...',
  Failed = 'Failed to connect',
  TimedOut = 'Timed out',
  NotRecognised = 'Charger not recognised',
  NoActivePlug = 'No active plug found',
}

const enum ChargerType {
  EVtecBiDiPro10 = 'evtec-bidi-pro-10',
  WallboxQuasar1 = 'wallbox-quasar-1',
}

// The type id doubles as the strings.json key of its human-readable label.
const CHARGER_OPTIONS: {
  value: ChargerType;
  defaultPort: string;
  phases: number;
}[] = [
  { value: ChargerType.EVtecBiDiPro10, defaultPort: '5020', phases: 3 },
  { value: ChargerType.WallboxQuasar1, defaultPort: '502', phases: 1 },
];

function chargerOption(type: string | null | undefined) {
  return CHARGER_OPTIONS.find(option => option.value === type) ?? null;
}

// The setting holds a phase *set*, so a charger on L2 is stored as [2]. The
// manual selection compares against a bare phase number, so a single-phase set
// is unwrapped for it -- without this the stored phase never lights up. Larger
// sets belong to chargers that skip the selection altogether.
function asSelectablePhase(
  value: number | number[] | null | undefined
): number | number[] | null {
  if (Array.isArray(value) && value.length === 1) return value[0];
  return value ?? null;
}

type DialogPage =
  | '1-select-charger-type'
  | '2-connection-details'
  | '3-power-details';

@customElement(tagName)
class EditChargerSettingsDialog extends DialogBase {
  @state() private _currentPage: DialogPage = '1-select-charger-type';
  @state() private _selectedChargerType: ChargerType | null = null;
  @state() private _hasTriedToSelectType: boolean = false;
  @state() private _chargerHost: string;
  @state() private _chargerPort: string;
  @state() private _useReducedMaxPower: string;
  @state() private _chargerMaxChargingPower: string;
  @state() private _chargerMaxDischargingPower: string;
  @state() private _hasTriedToContinue: boolean = false;
  @state() private _chargerConnectionStatus: string;
  @state() private _hasTriedToConnect: boolean;

  // Phase step state
  @state() private _showPhaseStep: boolean = false;
  @state() private _gridPhases: number | null = null;
  @state() private _selectedPhase: number | number[] | null = null;
  @state() private _triedSavePhase: boolean = false;
  @state() private _savingPhase: boolean = false;
  @state() private _phaseSaveError: string | null = null;
  @state() private _detecting: boolean = false;
  @state() private _detectStep: string = '';
  @state() private _detectError: string = '';
  @state() private _detectSuccess: string = '';
  // The running detection's result, and its number: a result that arrives
  // after a cancel belongs to an older number and is ignored. The id goes
  // with the start and with a cancel, so a cancel that overtakes its start
  // still stops that run.
  private _detectResult: Promise<{ [key: string]: any }> | null = null;
  private _detectRun: number = 0;
  private _detectRunId: string = '';

  @query(`[test-id='${entityIds.chargerHostname}']`) private _chargerHostField;
  @query(`[test-id='${entityIds.chargerPort}']`) private _chargerPortField;

  private _maxAvailablePower: string;
  // The charger type the power fields were filled for in this dialog session.
  private _powerFieldsType: string | null = null;
  // True once the user has edited the port in this dialog session; until then
  // switching the charger type prefills that type's default Modbus port.
  private _hasTypedPort: boolean = false;
  // Whether a port was already stored in the settings. Selecting another
  // charger type then keeps it: an existing user may run a deliberate
  // non-default port.
  private _hasConfiguredPort: boolean = false;

  private get _chargerPhases(): number {
    return chargerOption(this._selectedChargerType)?.phases ?? 1;
  }

  // True while the type, host or port in this dialog differ from what is
  // stored. Detection measures the charger the running driver talks to, which
  // is the stored one until this flow is saved -- so with unsaved changes it
  // would measure the wrong charger.
  private get _chargerSettingsChanged(): boolean {
    const storedType =
      chargerOption(this.hass.states[entityIds.chargerType]?.state)?.value ??
      null;
    const storedHost = defaultState(
      this.hass.states[entityIds.chargerHostname],
      ''
    );
    const storedPort = parseInt(
      this.hass.states[entityIds.chargerPort]?.state ?? '',
      10
    );
    return (
      this._selectedChargerType !== storedType ||
      this._chargerHost !== storedHost ||
      parseInt(`${this._chargerPort}`, 10) !== storedPort
    );
  }

  public async showDialog(): Promise<void> {
    super.showDialog();
    this._currentPage = '1-select-charger-type';
    this._hasTriedToSelectType = false;
    this._hasTypedPort = false;
    this._hasConfiguredPort =
      this.hass.states[entityIds.chargerPort]?.state !== 'unknown';
    this._selectedChargerType =
      chargerOption(this.hass.states[entityIds.chargerType]?.state)?.value ??
      null;
    this._chargerHost = defaultState(
      this.hass.states[entityIds.chargerHostname],
      ''
    );
    this._chargerPort = numberFieldValue(
      defaultState(this.hass.states[entityIds.chargerPort], this._defaultPort()),
      this.hass
    );
    this._chargerConnectionStatus = '';
    this._useReducedMaxPower =
      this.hass.states[entityIds.useReducedMaxChargePower].state;
    this._hasTriedToConnect = false;
    this._hasTriedToContinue = false;
    this._powerFieldsType = null;
    this._showPhaseStep = false;
    this._triedSavePhase = false;
    this._savingPhase = false;
    this._phaseSaveError = null;
    this._detecting = false;
    this._detectStep = '';
    this._detectError = '';
    this._detectSuccess = '';

    // Load grid and charger phase info
    try {
      const gridData = await callFunction(this.hass, 'get_grid_connection_settings');
      this._gridPhases = gridData.configured ? (gridData.phases ?? null) : null;
    } catch (e) {
      this._gridPhases = null;
    }
    try {
      const phaseData = await callFunction(this.hass, 'get_charger_phase');
      this._selectedPhase = asSelectablePhase(phaseData.connected_to_phase);
    } catch (e) {
      this._selectedPhase = null;
    }

    await this.updateComplete;
  }

  protected render() {
    if (!this.isOpen) return nothing;

    const header = this._getDialogHeader();
    const _isNew = isNewHaDialogAPI(this.hass);
    const content = this._showPhaseStep
      ? this._renderPhaseStep()
      : this._currentPage === '1-select-charger-type'
        ? this._renderChargerSelection()
        : this._currentPage === '2-connection-details'
          ? this._renderConnectionDetails()
          : this._renderPowerDetails();
    return html`
      <ha-dialog
        open
        @closed=${this.closeDialog}
        .heading=${_isNew ? null : renderDialogHeader(this.hass, header)}
        .headerTitle=${_isNew ? header : null}
      >
        ${content}
      </ha-dialog>
    `;
  }

  private _getDialogHeader(): string {
    if (this._showPhaseStep) return tp('header');
    const typeLabel = this._selectedChargerType
      ? tp(this._selectedChargerType)
      : '';
    switch (this._currentPage) {
      case '1-select-charger-type':
        return tp('1-select-charger-type.header');
      case '2-connection-details':
        return `${typeLabel}: ${tp('2-connection-details.header')}`;
      case '3-power-details':
        return `${typeLabel}: ${tp('3-power-details.header')}`;
      default:
        return tp('header');
    }
  }

  private _isConnected() {
    return this._chargerConnectionStatus === ConnectionStatus.Connected;
  }

  // ── Step 1: charger type ─────────────────────────────────────────────

  private _renderChargerSelection() {
    const showError =
      this._hasTriedToSelectType && this._selectedChargerType === null;

    return html`
      <ha-markdown
        breaks
        .content=${tp('1-select-charger-type.description')}
      ></ha-markdown>
      ${showError
        ? html`
            <ha-alert test-id="charger-type-error" alert-type="error">
              ${tp('1-select-charger-type.validation-error')}
            </ha-alert>
          `
        : nothing}
      <div role="radiogroup" test-id="charger-type">
        ${CHARGER_OPTIONS.map(option =>
          renderSelectOptionWithLabel(
            option.value,
            tp(option.value),
            this._selectedChargerType === option.value,
            () => this._selectChargerType(option.value)
          )
        )}
      </div>
      ${renderButton(
        this.hass,
        this._goToConnectionDetails,
        true,
        this.hass.localize('ui.common.continue')
      )}
    `;
  }

  private _selectChargerType(type: ChargerType) {
    if (type === this._selectedChargerType) return;
    this._selectedChargerType = type;
    if (!this._hasTypedPort && !this._hasConfiguredPort) {
      this._chargerPort = this._defaultPort();
    }
  }

  private _defaultPort(): string {
    return chargerOption(this._selectedChargerType)?.defaultPort ?? '502';
  }

  private _goToConnectionDetails() {
    this._hasTriedToSelectType = true;
    if (this._selectedChargerType === null) return;
    this._currentPage = '2-connection-details';
    this._hasTriedToConnect = false;
    this._chargerConnectionStatus = '';
  }

  private _goBackToChargerSelection() {
    this._currentPage = '1-select-charger-type';
    this._hasTriedToConnect = false;
    this._chargerConnectionStatus = '';
  }

  // ── Step 2: connection details ───────────────────────────────────────

  private _renderConnectionDetails() {
    const chargerHostState = this.hass.states[entityIds.chargerHostname];
    const chargerPortState = this.hass.states[entityIds.chargerPort];
    const portDescription = tp('2-connection-details.port-description', {
      value: this._defaultPort(),
    });

    return html`
      ${this._renderConnectionError()}
      <ha-markdown breaks .content=${tp('2-connection-details.description.generic')}></ha-markdown>
      <ha-markdown breaks .content=${tp(`2-connection-details.description.${this._selectedChargerType}`)}></ha-markdown><br/>
      ${renderInputText(
        InputText.Hostname,
        this._chargerHost,
        chargerHostState,
        evt => (this._chargerHost = evt.target.value),
        tp('invalid-host-error'),
        "text",
        this.hass
      )}
      ${this._renderInvalidHostError()}
      ${renderInputNumber(
        this._chargerPort,
        chargerPortState,
        evt => {
          this._hasTypedPort = true;
          this._chargerPort = evt.target.value;
        },
        '[0-9]+'
      )}
      ${this._renderInvalidPortError()}
      <ha-markdown breaks .content=${portDescription}></ha-markdown><br/>
      ${renderButton(
        this.hass,
        this._goBackToChargerSelection,
        false,
        this.hass.localize('ui.common.back'),
        this._isBusyConnecting(),
        'back',
        true
      )}
      ${this._isBusyConnecting()
        ? renderSpinner(this.hass)
        : renderButton(
          this.hass,
          this._goToPowerDetails,
          true,
          this.hass.localize('ui.common.continue')
        )}
    `;
  }

  private _renderConnectionError() {
    switch (this._chargerConnectionStatus) {
      case ConnectionStatus.NotRecognised:
        return this._renderConnectionAlert(
          'warning',
          'not-recognised-error',
          tp('charger-not-recognised-error')
        );
      case ConnectionStatus.NoActivePlug:
        return this._renderConnectionAlert(
          'warning',
          'no-active-plug-error',
          tp('no-active-plug-error')
        );
      case ConnectionStatus.Failed:
      case ConnectionStatus.TimedOut:
        return this._renderConnectionAlert(
          'error',
          'connection-error',
          tp('connection-error')
        );
      default:
        return nothing;
    }
  }

  private _renderConnectionAlert(
    alertType: string,
    testId: string,
    message: string
  ) {
    return html`
      <p>
        <ha-alert test-id=${testId} alert-type=${alertType}>
          ${message}
        </ha-alert>
      </p>
    `;
  }

  private _renderInvalidHostError() {
    return !this._hasTriedToConnect || this._isChargerHostValid()
      ? nothing
      : html`<div test-id="invalid-host" class="invalid">
          ${tp('invalid-host-error')}
        </div>`;
  }

  private _isChargerHostValid() {
    return (
      !this._chargerHostField ||
      typeof this._chargerHostField.checkValidity !== 'function' ||
      (this._chargerHost && this._chargerHostField.checkValidity())
    );
  }

  private _renderInvalidPortError() {
    return !this._hasTriedToConnect || this._isChargerPortValid()
      ? nothing
      : html`<div test-id="invalid-port" class="invalid">
          ${tp('invalid-port-error')}
        </div>`;
  }

  private _isChargerPortValid() {
    const portState = this.hass.states[entityIds.chargerPort];
    return !portState || isNumberFieldValid(this._chargerPort, portState);
  }

  private _isBusyConnecting() {
    return this._chargerConnectionStatus === ConnectionStatus.Connecting;
  }

  // ── Step 3: power details ────────────────────────────────────────────

  // Same rule as the charger card: only an active fuse guard earns the
  // promise, and the "no margin needed" advice goes with it.
  private _renderGridLimit() {
    if (isFuseGuardActive(this.hass.states[entityIds.fuseGuardLimit])) {
      return html`<p>${tp('grid-limit')} ${tp('3-power-details.no-fuse-margin')}</p>`;
    }
    return html`<ha-alert alert-type="warning">${tp('grid-limit-inactive')}</ha-alert>`;
  }

  private _renderPowerDetails() {
    const description = tp('3-power-details.description', {
      value: this._maxAvailablePower,
    });
    const useReducedMaxPowerState =
      this.hass.states[entityIds.useReducedMaxChargePower];
    const isUsingReducedMaxPower = this._useReducedMaxPower === 'on';

    return html`
      ${this._renderPhaseSaveError()}
      <ha-alert alert-type="success">${tp('connection-success')}</ha-alert>
      <ha-markdown breaks .content=${description}></ha-markdown>
      ${renderInputBoolean(
        isUsingReducedMaxPower,
        useReducedMaxPowerState,
        evt => (this._useReducedMaxPower = evt.target.checked ? 'on' : 'off')
      )}
      ${isUsingReducedMaxPower ? this._renderReducedMaxPower() : nothing}
      ${this._renderGridLimit()}
      ${renderButton(
        this.hass,
        this._goBackToConnectionDetails,
        false,
        this.hass.localize('ui.common.back'),
        false,
        'back',
        true
      )}
      ${renderButton(
        this.hass,
        this._continue,
        true,
        this.hass.localize('ui.common.continue'),
        false,
        'continue'
      )}
    `;
  }

  private _goBackToConnectionDetails() {
    this._currentPage = '2-connection-details';
    this._hasTriedToConnect = false;
    this._chargerConnectionStatus = '';
  }

  private _renderReducedMaxPower() {
    const reduceMaxPowerDescription = tp(
      '3-power-details.reduce-max-power-description'
    );
    const chargerMaxChargingPowerState =
      this.hass.states[entityIds.chargerMaxChargingPower];
    const chargerMaxDischargingPowerState =
      this.hass.states[entityIds.chargerMaxDischargingPower];

    chargerMaxChargingPowerState.attributes.max = this._maxAvailablePower;
    chargerMaxDischargingPowerState.attributes.max = this._maxAvailablePower;

    return html`
      <ha-markdown breaks .content=${reduceMaxPowerDescription}></ha-markdown>
      ${renderInputNumber(
        this._chargerMaxChargingPower,
        chargerMaxChargingPowerState,
        evt => (this._chargerMaxChargingPower = evt.target.value),
        '[0-9]+'
      )}
      ${this._renderPowerError(
        this._chargerMaxChargingPower,
        entityIds.chargerMaxChargingPower,
        'invalid-charging-power'
      )}
      ${renderInputNumber(
        this._chargerMaxDischargingPower,
        chargerMaxDischargingPowerState,
        evt => (this._chargerMaxDischargingPower = evt.target.value),
        '[0-9]+'
      )}
      ${this._renderPowerError(
        this._chargerMaxDischargingPower,
        entityIds.chargerMaxDischargingPower,
        'invalid-discharging-power'
      )}
    `;
  }

  // The field's max attribute is a hint for the input, not a check: a typed
  // number passes it. So the limits are checked here, with the charger's own
  // maximum as the ceiling.
  private _powerError(value: string, entityId: string): string | null {
    const power = parseNumberField(value);
    const min = Number(this.hass.states[entityId]?.attributes.min ?? 0);
    const max = Number(this._maxAvailablePower);
    if (!Number.isInteger(power)) {
      return tp('3-power-details.power-invalid');
    }
    if (power < min) return tp('3-power-details.power-too-low', { min });
    if (power > max) return tp('3-power-details.power-too-high', { max });
    return null;
  }

  private _renderPowerError(value: string, entityId: string, testId: string) {
    const error = this._hasTriedToContinue
      ? this._powerError(value, entityId)
      : null;
    return error
      ? html`<div test-id=${testId} class="invalid">${error}</div>`
      : nothing;
  }

  // Fills the power fields for the selected charger. For the stored charger
  // that is what was stored; for another type it is no reduction: a limit set
  // for the previous charger is not a preference for this one, and a Quasar's
  // 5100 W would silently halve an EVtec that can do 10 000 W.
  private _fillPowerFields() {
    const storedType =
      chargerOption(this.hass.states[entityIds.chargerType]?.state)?.value ??
      null;
    const isStoredCharger = this._selectedChargerType === storedType;
    this._useReducedMaxPower = isStoredCharger
      ? this.hass.states[entityIds.useReducedMaxChargePower].state
      : 'off';
    this._chargerMaxChargingPower = isStoredCharger
      ? this._storedPowerOrMax(entityIds.chargerMaxChargingPower)
      : this._maxAvailablePower;
    this._chargerMaxDischargingPower = isStoredCharger
      ? this._storedPowerOrMax(entityIds.chargerMaxDischargingPower)
      : this._maxAvailablePower;
  }

  private _storedPowerOrMax(entityId: string): string {
    const state = this.hass.states[entityId]?.state;
    // 1380 is the entity's minimum and initial value: never chosen, so not set.
    return state === undefined || state === 'unknown' || parseInt(state, 10) === 1380
      ? this._maxAvailablePower
      : numberFieldValue(state, this.hass);
  }

  private async _goToPowerDetails(): Promise<void> {
    this._hasTriedToConnect = true;
    if (!this._isChargerHostValid()) {
      this._chargerHostField.focus();
      return;
    }
    if (!this._isChargerPortValid()) {
      this._chargerPortField.focus();
      return;
    }
    this._chargerPort = `${parseNumberField(this._chargerPort)}`;
    // The test cannot be cancelled, so remember what it is testing: if the
    // user goes back and picks another type meanwhile, its answer says
    // nothing about the now-selected charger and must be dropped.
    const testedType = this._selectedChargerType;
    try {
      this._chargerConnectionStatus = ConnectionStatus.Connecting;
      const result = await callFunction(
        this.hass,
        'test_charger_connection',
        {
          charger_type: this._selectedChargerType,
          host: this._chargerHost,
          port: this._chargerPort,
        },
        5 * 1000
      );
      if (
        this._currentPage !== '2-connection-details' ||
        this._selectedChargerType !== testedType
      ) {
        return;
      }
      this._chargerConnectionStatus = result.msg;
      if (this._isConnected()) {
        this._maxAvailablePower = result.max_available_power;
        // Filled once per charger type: going back and forth keeps what the
        // user typed, choosing another type starts afresh.
        if (this._powerFieldsType !== this._selectedChargerType) {
          this._fillPowerFields();
          this._powerFieldsType = this._selectedChargerType;
        }
        this._hasTriedToContinue = false;
        this._currentPage = '3-power-details';
      }
    } catch (err) {
      if (
        this._currentPage === '2-connection-details' &&
        this._selectedChargerType === testedType
      ) {
        this._chargerConnectionStatus = ConnectionStatus.TimedOut;
      }
    }
  }

  private async _continue(): Promise<void> {
    if (this._useReducedMaxPower === 'on') {
      this._hasTriedToContinue = true;
      if (
        this._powerError(
          this._chargerMaxChargingPower,
          entityIds.chargerMaxChargingPower
        ) ||
        this._powerError(
          this._chargerMaxDischargingPower,
          entityIds.chargerMaxDischargingPower
        )
      ) {
        return;
      }
    }
    // Nothing is stored before the whole flow is done: the phase belongs to
    // the charger settings, and saving the type here (which swaps the driver)
    // left anyone who backed out of the phase step with a new charger and the
    // phase of the one it replaced.
    if (this._gridPhases === null) {
      // No grid connection configured, so there is no phase to ask for.
      await this._saveAll(null);
      return;
    }
    this._showPhaseStep = true;
  }

  // Writes every charger setting, the phase included, in one call. A phase of
  // null means "not asked for" and leaves the stored phase untouched.
  private async _saveAll(phase: number | number[] | null): Promise<void> {
    // NOTE: charger settings are currently local/Modbus only — this Save does
    // NOT create or edit anything on the Smart schedule server (FlexMeasures).
    // When the charger asset gets provisioned/edited from here (planned, branch
    // 359), apply the shared FM-reachability gate like the grid and solar
    // dialogs: fire `this._probeFm()` in showDialog() and block on
    // `this._fmReachable` (see DialogBase._probeFm / _renderFmGate).
    const isUsingReducedMaxPower = this._useReducedMaxPower === 'on';
    const args = {
      charger_type: this._selectedChargerType,
      host: this._chargerHost,
      port: this._chargerPort,
      useReducedMaxChargePower: isUsingReducedMaxPower,
      ...(isUsingReducedMaxPower
        ? {
            maxChargingPower: `${parseNumberField(this._chargerMaxChargingPower)}`,
            maxDischargingPower: `${parseNumberField(this._chargerMaxDischargingPower)}`,
          }
        : {}),
      ...(phase !== null ? { connected_to_phase: phase } : {}),
    };
    this._savingPhase = true;
    this._phaseSaveError = null;
    try {
      // callFunction resolves with the result event, so a refused save arrives
      // as an `error` field rather than a rejection. Closing the dialog without
      // looking at it would report success while nothing was stored.
      const result = await callFunction(this.hass, 'save_charger_settings', args);
      if (result?.error) {
        this._phaseSaveError = result.error;
        this._savingPhase = false;
        return;
      }
      this.closeDialog();
    } catch (e) {
      this._phaseSaveError = `${e}`;
      this._savingPhase = false;
    }
  }

  // ── Phase Step ──────────────────────────────────────────────────────

  private _renderPhaseSaveError() {
    return this._phaseSaveError
      ? html`<ha-alert alert-type="error">${this._phaseSaveError}</ha-alert>`
      : nothing;
  }

  private _renderPhaseStep() {
    const gridPhases = this._gridPhases;
    const chargerPhases = this._chargerPhases;

    // Scenario: 1-phase grid + 3-phase charger → error
    if (gridPhases === 1 && chargerPhases === 3) {
      return html`
        <ha-alert alert-type="error">${tp('phase.grid-mismatch')}</ha-alert>
        ${renderButton(this.hass, () => this.closeDialog(), true, this.hass.localize('ui.common.close'))}
      `;
    }

    // Scenario: 1-phase grid + 1-phase charger → informational
    if (gridPhases === 1 || gridPhases === null) {
      return html`
        ${this._renderPhaseSaveError()}
        <p>${tp('phase.single-phase')}</p>
        ${this._renderPhaseBackButton()}
        ${renderButton(this.hass, () => this._savePhase(1), true, this.hass.localize('ui.common.save'))}
      `;
    }

    // Scenario: 3-phase grid + 3-phase charger → informational
    if (chargerPhases === 3) {
      return html`
        ${this._renderPhaseSaveError()}
        <p>${tp('phase.three-phase')}</p>
        ${this._renderPhaseBackButton()}
        ${renderButton(this.hass, () => this._savePhase([1, 2, 3]), true, this.hass.localize('ui.common.save'))}
      `;
    }

    // Scenario: 3-phase grid + 1-phase charger → manual selection
    return this._renderPhaseSelection();
  }

  private _renderPhaseSelection() {
    return html`
      ${this._renderPhaseSaveError()}
      <p><strong>${tp('phase.question')}</strong></p>

      <div class="phase-options">
        ${[1, 2, 3].map(phase => html`
          <div
            class="phase-option ${this._selectedPhase === phase ? 'selected' : ''}"
            @click=${() => { this._selectedPhase = phase; }}
          >
            ${renderRadioIndicator(this._selectedPhase === phase)}
            <span
              ><strong>${tp('phase.option', { n: phase })}</strong>
              (L${phase})</span
            >
          </div>
        `)}
      </div>

      ${this._triedSavePhase && this._selectedPhase === null
        ? html`<div class="invalid">${tp('phase.select-error')}</div>`
        : nothing
      }

      <details class="hint">
        <summary>${tp('phase.hint-summary')}</summary>
        <p>${tp('phase.hint-body')}</p>
      </details>

      ${this._renderAutoDetect()}

      ${this._renderPhaseBackButton()}
      ${this._savingPhase
        ? renderSpinner(this.hass)
        : renderButton(
            this.hass,
            () => this._handleSavePhase(),
            true,
            this.hass.localize('ui.common.save')
          )
      }
    `;
  }

  private _renderAutoDetect() {
    if (this._detecting) {
      return html`
        <div class="auto-detect-box">
          <p><strong>${tp('phase.detect.title')}</strong></p>
          <div style="display: flex; align-items: center; gap: 8px;">
            <ha-spinner size="small"></ha-spinner>
            <span>${this._detectStep || tp('phase.detect.starting')}</span>
          </div>
          <p style="font-size: 0.875em; color: var(--secondary-text-color);">
            ${tp('phase.detect.close-stops')}
          </p>
        </div>
      `;
    }

    if (this._detectSuccess) {
      return html`
        <div class="auto-detect-box">
          <p><strong>${tp('phase.detect.title')}</strong></p>
          <ha-alert alert-type="success">${this._detectSuccess}</ha-alert>
        </div>
      `;
    }

    if (this._detectError) {
      return html`
        <div class="auto-detect-box">
          <p><strong>${tp('phase.detect.title')}</strong></p>
          <div style="margin-bottom: 12px;">
            <ha-alert alert-type="warning">${this._detectError}</ha-alert>
          </div>
          ${this._renderDetectButton(tc('retry'))}
        </div>
      `;
    }

    if (this._chargerSettingsChanged) {
      return html`
        <div class="auto-detect-box">
          <p><strong>${tp('phase.detect.title')}</strong></p>
          <p style="font-size: 0.875em; color: var(--secondary-text-color);">
            ${tp('phase.detect.unavailable')}
          </p>
        </div>
      `;
    }

    return html`
      <div class="auto-detect-box">
        <p><strong>${tp('phase.detect.title')}</strong></p>
        <p style="font-size: 0.875em; color: var(--secondary-text-color);">
          ${tp('phase.detect.explain')}
        </p>
        ${this._renderDetectButton(tp('phase.detect.start'))}
      </div>
    `;
  }

  // Between Save (filled) and Back (neutral outline) in weight: an action,
  // but not the one that ends the page. Not in the footer, so no slot.
  private _renderDetectButton(label: string) {
    return html`
      <ha-button
        @click=${() => this._startDetection()}
        appearance="outlined"
        variant="brand"
        test-id="detect"
        size="s"
        style="width: auto; min-width: 5em;"
      >
        ${label}
      </ha-button>
    `;
  }

  private async _startDetection() {
    const run = ++this._detectRun;
    // Not crypto.randomUUID: HA on a plain http address is no secure context.
    this._detectRunId = `${Date.now()}-${Math.random().toString(36).slice(2)}`;
    this._detecting = true;
    this._detectStep = '';
    this._detectError = '';
    this._detectSuccess = '';

    // Subscribe to progress events
    const unsub = await this.hass.connection.subscribeEvents<HassEvent>(
      (event: HassEvent) => {
        if (run !== this._detectRun) return;
        const step = event.data.step;
        if (step === 'baseline')
          this._detectStep = tp('phase.detect.baseline');
        else if (step === 'charge_test')
          this._detectStep = tp('phase.detect.charge-test');
        else if (step === 'discharge_test')
          this._detectStep = tp('phase.detect.discharge-test');
      },
      'charger_phase_detection.progress'
    );

    try {
      // A detection takes up to about 5.5 minutes: a minute for the charger
      // and meter to come to rest, two tests of 2 minutes, and the restore.
      this._detectResult = callFunction(
        this.hass,
        'detect_charger_phase',
        { run_id: this._detectRunId },
        6 * 60 * 1000
      );
      const result = await this._detectResult;
      if (run !== this._detectRun) return;

      if (result.success) {
        // Proposed, not stored: Save stores it, like the rest of the flow.
        this._selectedPhase = asSelectablePhase(result.connected_to_phase);
        this._detectError = '';
        const phase = result.connected_to_phase;
        const label = Array.isArray(phase)
          ? phase.map(p => `L${p}`).join(', ')
          : `L${phase}`;
        this._detectSuccess = result.charge_test_only
          ? tp('phase.detect.success-charge-test-only', { label })
          : tp('phase.detect.success', { label });
      } else {
        this._detectSuccess = '';
        this._detectError = result.error || tp('phase.detect.failed');
      }
    } catch (e) {
      if (run === this._detectRun) this._detectError = tp('phase.detect.timeout');
    } finally {
      unsub();
      if (run === this._detectRun) this._detecting = false;
    }
  }

  // Closing the dialog, going back or saving another choice stops a running
  // detection: nothing is stored before Save, and the charger should not go
  // on testing with nobody watching. Resolves once the detection has stopped
  // and restored the charge mode.
  private async _cancelDetection(): Promise<void> {
    if (!this._detecting) return;
    const running = this._detectResult;
    this._detectRun++;
    this._detecting = false;
    this._detectStep = '';
    this.hass.callApi('POST', 'events/cancel_charger_phase_detection', {
      run_id: this._detectRunId,
    });
    await running?.catch(() => undefined);
  }

  public closeDialog(): void {
    this._cancelDetection();
    super.closeDialog();
  }

  private _renderPhaseBackButton() {
    return renderButton(
      this.hass,
      () => {
        this._cancelDetection();
        this._showPhaseStep = false;
        this._triedSavePhase = false;
      },
      false,
      this.hass.localize('ui.common.back'),
      false,
      'back',
      true
    );
  }

  private async _handleSavePhase() {
    this._triedSavePhase = true;
    if (this._selectedPhase === null) return;
    const phase = this._selectedPhase;
    // A detection still running is stopped first: saving swaps in a new
    // driver, which must not happen while the detection restores the mode.
    this._savingPhase = true;
    await this._cancelDetection();
    this._savePhase(phase);
  }

  private async _savePhase(phase: number | number[]) {
    await this._saveAll(phase);
  }



  static styles = [
    styles,
    css`
      .invalid {
        color: var(--error-color);
      }

      .name {
        font-weight: bold;
      }
      .phase-options {
        display: flex;
        gap: 12px;
        margin: 12px 0;
      }
      .phase-option {
        flex: 1;
        display: flex;
        align-items: center;
        gap: 10px;
        padding: 12px 16px;
        border: 1px solid var(--divider-color);
        border-radius: 12px;
        cursor: pointer;
        transition: border-color 0.2s, background 0.2s;
      }
      .phase-option:hover {
        border-color: var(--primary-color);
      }
      .phase-option.selected {
        border-color: var(--primary-color);
        border-width: 2px;
        /* One px less, so the thicker border does not shift the content. */
        padding: 11px 15px;
        background: color-mix(in srgb, var(--primary-color) 5%, transparent);
      }
      .hint {
        margin-top: 8px;
        font-size: 0.875em;
        color: var(--secondary-text-color);
      }
      .hint summary {
        cursor: pointer;
        color: var(--primary-color);
      }
      .hint p {
        margin: 4px 0 0 0;
        line-height: 1.4;
      }
      .auto-detect-box {
        margin-top: 16px;
        padding: 12px;
        border: 1px solid var(--divider-color);
        border-radius: 12px;
        background: var(--card-background-color);
      }
      .auto-detect-box p:first-child {
        margin-top: 0;
      }

      // All of these don't seem to reach the hr element...
      // hr,
      // ha-markdown::part(hr),
      // ha-markdown::part(ha-markdown-element) hr,
      // ha-markdown::part(content) hr,
      // ha-dialog ha-markdown hr,
      // ha-markdown ha-markdown-element::part(content) hr,
      // ha-markdown ha-markdown-element hr {
      //   border-width: 2px 0 0 0;
      //   border-style: dotted;
      //   border-color: var(--divider-color);
      // }

    `
  ];

}
