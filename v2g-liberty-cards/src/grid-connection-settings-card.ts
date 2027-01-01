import { html, css, LitElement, nothing } from 'lit';
import { customElement, state } from 'lit/decorators';
import { HomeAssistant, LovelaceCardConfig } from 'custom-card-helpers';

import { renderButton, renderLoadFailedCard, isFuseGuardActive } from './util/render';
import { styles } from './card.styles';
import { callFunction, SETTINGS_LOAD_TIMEOUT_MS } from './util/appdaemon';
import { showGridConnectionSettingsDialog } from './show-dialogs';
import {
  RoleDefinition,
  statusOf,
  aggregateStatus,
  sensorNames,
} from './grid-connection-status';
import {
  powerRoles,
  meterRoles,
  sharedPowerSensors,
} from './grid-connection-roles';
import { partial } from './util/translate';
import * as entityIds from './entity-ids';
import { ResultSubscriptions } from './util/result-subscriptions';

const tp = partial('settings.grid-connection');

@customElement('v2g-liberty-grid-connection-settings-card')
export class GridConnectionSettingsCard extends LitElement {
  @state() private _isConfigured = false;
  @state() private _phases: number | null = null;
  @state() private _capacityPerPhase: number | null = null;
  @state() private _consumptionEntities: string[] = [];
  @state() private _productionEntities: string[] = [];
  @state() private _consumptionRegisters: string[] = [];
  @state() private _productionRegisters: string[] = [];
  @state() private _loading = true;
  @state() private _loadFailed = false;

  private _hass!: HomeAssistant;
  private _subscriptions = new ResultSubscriptions(
    ['save_grid_connection_settings.result'],
    () => this._loadSettings()
  );
  private _rebootedAt: string | null = null;

  setConfig(_config: LovelaceCardConfig) {}

  set hass(hass: HomeAssistant) {
    const old = this._hass;
    this._hass = hass;
    if (!old) {
      this._rebootedAt = hass.states[entityIds.appRebootedAt]?.state ?? null;
      this._loadSettings();
      this._subscriptions.start(hass);
      return;
    }
    // The add-on stamps this at the end of every start-up. Reloading on a
    // change covers the page being open (or refreshed) while the add-on was
    // still starting, and the add-on restarting afterwards.
    const rebootedAt = hass.states[entityIds.appRebootedAt]?.state ?? null;
    if (rebootedAt && rebootedAt !== this._rebootedAt) {
      this._rebootedAt = rebootedAt;
      this._loadSettings();
      return;
    }
    // Re-render only when a configured entity's state object changed (including
    // it appearing or disappearing), so the status dot / Problem state stays
    // current without re-rendering on every hass tick.
    const ids = [
      ...this._consumptionEntities,
      ...this._productionEntities,
      ...this._consumptionRegisters,
      ...this._productionRegisters,
      entityIds.fuseGuardLimit,
    ].filter(Boolean);
    if (ids.some(id => old.states[id] !== hass.states[id])) {
      this.requestUpdate();
    }
  }

  // Home Assistant keeps the card when the user switches views and puts it
  // back on return without setting hass anew: subscribe again, and reload
  // what a dialog may have saved meanwhile.
  connectedCallback() {
    super.connectedCallback();
    if (this._hass && !this._subscriptions.active) {
      this._subscriptions.start(this._hass);
      this._loadSettings();
    }
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this._subscriptions.stop();
  }

  private async _loadSettings() {
    this._loading = true;
    try {
      const data = await callFunction(
        this._hass,
        'get_grid_connection_settings',
        {},
        SETTINGS_LOAD_TIMEOUT_MS
      );
      this._phases = data.phases ?? null;
      this._capacityPerPhase = data.capacity_per_phase ?? null;
      this._consumptionEntities = data.consumption_entities ?? [];
      this._productionEntities = data.production_entities ?? [];
      this._consumptionRegisters = data.consumption_registers ?? [];
      this._productionRegisters = data.production_registers ?? [];
      this._isConfigured = this._consumptionEntities.length > 0;
      this._loadFailed = false;
    } catch (e) {
      // Not reaching the add-on is not the same as nothing being configured:
      // saying "not set up" would invite the user to set up what is already
      // there. Say what actually happened and offer a Retry.
      console.error('Failed to load grid connection settings', e);
      this._loadFailed = true;
    }
    this._loading = false;
  }

  private _roles(): RoleDefinition[] {
    return [
      ...powerRoles(
        this._phases ?? 1,
        this._consumptionEntities,
        this._productionEntities
      ),
      ...meterRoles(this._consumptionRegisters, this._productionRegisters),
    ];
  }

  private _state(): 'ok' | 'problem' | 'incomplete' | 'not_set' {
    if (!this._isConfigured) return 'not_set';
    if (this._sharedSensors().length > 0) return 'problem';
    return aggregateStatus(this._roles().map(r => statusOf(this._hass, r)));
  }

  // Settings stored before the add-on refused this: the fuse guard is off.
  private _sharedSensors(): string[] {
    return sharedPowerSensors(this._consumptionEntities, this._productionEntities);
  }

  private _roleLabel(role: RoleDefinition): string {
    const p = role.key.match(/^(consumption|production)_l(\d+)$/);
    if (p) {
      return tp(p[1] === 'consumption' ? 'role.consumption' : 'role.production', {
        n: p[2],
      });
    }
    const m = role.key.match(/^(import|export)_t(\d+)$/);
    if (m) {
      return tp(m[1] === 'import' ? 'role.import' : 'role.export', { n: m[2] });
    }
    return role.key;
  }

  render() {
    if (this._loading) {
      return html`<ha-card header=${tp('title')}>
        <div class="card-content"><ha-spinner></ha-spinner></div>
      </ha-card>`;
    }

    if (this._loadFailed) {
      return renderLoadFailedCard(this._hass, tp('title'), () =>
        this._loadSettings()
      );
    }

    const state = this._state();
    // The status dot reads the state without reading the alert: green = active,
    // red = a problem, amber = not fully set up, outlined = nothing set.
    const dotClass =
      state === 'problem'
        ? 'problem'
        : state === 'incomplete'
          ? 'incomplete'
          : state === 'not_set'
            ? 'not-set'
            : 'ok';

    return html`
      <ha-card>
        <div class="gc-header">
          <span class="dot ${dotClass}"></span>
          <span>${tp('title')}</span>
        </div>
        ${state === 'not_set'
          ? this._renderNotSetUp()
          : state === 'problem'
            ? this._renderProblem()
            : state === 'incomplete'
              ? this._renderIncomplete()
              : this._renderActive()}
      </ha-card>
    `;
  }

  private _renderActive() {
    const roles = this._roles();
    const reporting = roles.filter(
      r => statusOf(this._hass, r) === 'ok'
    ).length;
    const phaseLabel = tp(this._phases === 1 ? 'card.phase-1' : 'card.phase-3');
    return html`
      <div class="card-content">
        <ha-alert alert-type="success">
          ${tp('card.active-alert', { reporting, total: roles.length })}
        </ha-alert>
        <p>
          ${tp('card.active-summary', {
            phase: phaseLabel,
            capacity: this._capacityPerPhase ?? '',
          })}
        </p>
        ${this._renderPowerLimit()}
      </div>
      <div class="card-actions">
        ${renderButton(
          this._hass,
          () => this._openDialog(),
          true,
          this._hass.localize('ui.common.edit')
        )}
      </div>
    `;
  }

  // What the power limit is right now, from the fuse guard's sensor. The
  // sensor is unavailable while the guard is not active, which with the grid
  // connection active means the charger phase is not set; the charger card
  // says so already, so this line then says nothing. Next to an alert only a
  // limit in force is shown: "no power limit" there reads as if the protection
  // is off.
  private _renderPowerLimit(onlyInForce = false) {
    const limit = this._hass.states[entityIds.fuseGuardLimit];
    if (!isFuseGuardActive(limit)) {
      return nothing;
    }
    const attrs = limit.attributes as {
      discharge_limit_w?: number;
      limiting_phase?: number | null;
      meter_stale?: boolean;
    };
    if (onlyInForce && !attrs.meter_stale && !attrs.limiting_phase) {
      return nothing;
    }
    const charge = Math.round(Number(limit.state));
    const discharge = Math.round(Number(attrs.discharge_limit_w ?? charge));
    const text = attrs.meter_stale
      ? tp('card.limit-blind', { charge, discharge })
      : attrs.limiting_phase
        ? tp('card.limit-active', { phase: attrs.limiting_phase, charge, discharge })
        : tp('card.limit-none');
    return html`<p>${text}</p>`;
  }

  private _renderProblem() {
    const shared = this._sharedSensors();
    const failing = this._roles().find(r => {
      const s = statusOf(this._hass, r);
      return s === 'stale' || s === 'wrong_type';
    });
    const alert =
      shared.length > 0
        ? html`<ha-alert alert-type="error" title=${tp('card.shared-title')}>
            ${tp('card.shared-alert', {
              sensors: sensorNames(this._hass, shared),
            })}
          </ha-alert>`
        : html`<ha-alert alert-type="error" title=${tp('card.problem-title')}>
            ${failing
              ? tp('card.problem-alert', { role: this._roleLabel(failing) })
              : tp('card.problem-alert-generic')}
          </ha-alert>`;
    return html`
      <div class="card-content">${alert}${this._renderPowerLimit(true)}</div>
      <div class="card-actions">
        ${renderButton(this._hass, () => this._openDialog(), true, tp('card.fix'))}
      </div>
    `;
  }

  private _renderIncomplete() {
    const roles = this._roles();
    const missing = roles.filter(r => statusOf(this._hass, r) === 'not_set');
    const set = roles.length - missing.length;
    const names = missing.map(m => this._roleLabel(m)).join(', ');
    return html`
      <div class="card-content">
        <ha-alert alert-type="warning" title=${tp('card.incomplete-title')}>
          ${tp('card.incomplete-alert', {
            set,
            total: roles.length,
            names,
          })}
        </ha-alert>
        ${this._renderPowerLimit(true)}
      </div>
      <div class="card-actions">
        ${renderButton(this._hass, () => this._openDialog(), true, tp('card.fix'))}
      </div>
    `;
  }

  private _renderNotSetUp() {
    return html`
      <div class="card-content">
        <p>${tp('card.not-set-up')}</p>
      </div>
      <div class="card-actions">
        ${renderButton(this._hass, () => this._openDialog(), true, tp('card.set-up'))}
      </div>
    `;
  }

  private _openDialog() {
    showGridConnectionSettingsDialog(this);
  }

  static styles = [
    styles,
    css`
      .gc-header {
        display: flex;
        align-items: center;
        gap: 10px;
        padding: 12px 16px 0 16px;
        font-size: 1.2em;
        font-weight: 500;
      }
      .dot {
        width: 12px;
        height: 12px;
        border-radius: 50%;
        flex: 0 0 auto;
      }
      .dot.ok {
        background: var(--success-color, #4caf50);
      }
      .dot.problem {
        background: var(--error-color, #f44336);
      }
      .dot.incomplete {
        background: var(--warning-color, #ff9800);
      }
      .dot.not-set {
        background: transparent;
        border: 2px solid var(--disabled-text-color, var(--secondary-text-color));
      }
    `,
  ];
}
