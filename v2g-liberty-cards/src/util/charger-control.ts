import { HomeAssistant } from 'custom-card-helpers';

import * as entityIds from '../entity-ids';

/** Only the Quasar can be handed over to its own app. */
export function isQuasar(hass: HomeAssistant): boolean {
  const { states } = hass;
  return (
    states[entityIds.chargerSettingsInitialised]?.state === 'on' &&
    states[entityIds.chargerType]?.state === 'wallbox-quasar-1'
  );
}

/** Whether the Wallbox app controls the charger now. */
export function isReleased(hass: HomeAssistant): boolean {
  return hass.states[entityIds.chargerReleased]?.state === 'on';
}

/** Whether control of the charger is changing hands now. */
export function isHandoverBusy(hass: HomeAssistant): boolean {
  return hass.states[entityIds.chargerHandoverBusy]?.state === 'on';
}

// A Quasar set to 25 A reports 5750 W or 5937 W: some count with 230 V, some
// with 237.5 V. Compared at the higher voltage, a charger set to exactly the
// capacity of the grid connection gives no false alarm.
const HIGHEST_REPORTED_VOLTAGE = 237.5;

export function exceedsCapacity(maxPowerW: number, capacityA: number): boolean {
  return maxPowerW > capacityA * HIGHEST_REPORTED_VOLTAGE;
}
