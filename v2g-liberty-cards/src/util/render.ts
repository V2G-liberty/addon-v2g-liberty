import { mdiClose, mdiPencil } from '@mdi/js';
import { HomeAssistant } from 'custom-card-helpers';
import { HassEntity } from 'home-assistant-js-websocket';
import { html, nothing, TemplateResult } from 'lit';
import { ifDefined } from 'lit/directives/if-defined';

import { t, to, partial } from '../util/translate';

// HA 2026.3 migrated ha-dialog from MDC (mwc-dialog) to WebAwesome (wa-dialog).
// The primaryAction/secondaryAction slots and TemplateResult .heading were removed.
// New API: slot="footer" for buttons, .headerTitle string property for the title.
export function isNewHaDialogAPI(hass: HomeAssistant): boolean {
  const [year, month] = hass.config.version.split('.').map(Number);
  return year > 2026 || (year === 2026 && month >= 3);
}

/**
 * Whether the fuse guard is limiting the charger. Its sensor is unavailable
 * while the guard is not active: no grid connection set up, or a 3-phase one
 * without the charger phase. A backend without the sensor counts as inactive.
 */
export function isFuseGuardActive(limit: HassEntity | undefined): boolean {
  return !!limit && limit.state !== 'unavailable' && limit.state !== 'unknown';
}

function _haDialogFooterSlot(hass: HomeAssistant): string {
  return isNewHaDialogAPI(hass) ? 'footer' : null;
}

/**
 * What a settings card shows when it could not load its data. Saying it plainly
 * matters: drawing the configured layout without values leaves an empty card,
 * and drawing the "not set up" one invites the user to configure something that
 * is already configured.
 */
export function renderLoadFailedCard(
  hass: HomeAssistant,
  header: string,
  onRetry: () => void
) {
  const tc = partial('settings.common');
  return html`<ha-card header=${header}>
    <div class="card-content">
      <ha-alert alert-type="error">${tc('load-failed')}</ha-alert>
    </div>
    <div class="card-actions">
      ${renderButton(hass, onRetry, true, tc('retry'))}
    </div>
  </ha-card>`;
}

export function renderButton(
  hass: HomeAssistant,
  action: (() => void),
  isPrimaryAction: boolean = true,
  label: string = null,
  isDisabled: boolean = false,
  testId: string = null,
  isBackButton: boolean = false,
  isDanger: boolean = false
) {
  if (label === null) {
    if (isPrimaryAction) {
      label = hass.localize('ui.common.continue')
    } else {
      label = hass.localize('ui.common.back');
    }
  }
  const footerSlot = _haDialogFooterSlot(hass);
  const slot = footerSlot ?? (isPrimaryAction ? 'primaryAction' : 'secondaryAction');
  // ha-button accepts appearance accent|filled|outlined|plain and variant
  // brand|neutral|success|warning|danger (default brand). 'secondary' was
  // never one of them, so every non-primary button silently fell back to the
  // brand styling -- which is why the back button's outline read as heavy as
  // the primary action. 'neutral' is the muted variant that was meant.
  // Leaving appearance off is not an option: the component's default is a
  // filled button, which made the back button louder than the primary action.
  // 'outlined' with 'neutral' is the muted pairing that was intended all
  // along; 'plain' (no border at all) is the next step down if wanted.
  const appearance = isPrimaryAction ? 'filled' : 'outlined';
  const variant = isDanger
    ? 'danger'
    : isPrimaryAction
      ? 'brand'
      : 'neutral';
  const chevronIcon = isBackButton
    ? html`<ha-icon icon="mdi:chevron-left" slot="start"></ha-icon>`
    : nothing;

  if (testId === null) {
    testId = isPrimaryAction
      ? 'continue'
      : 'previous'
  }

  return html`
    <ha-button @click=${action} slot=${slot} appearance=${appearance} variant=${variant} test-id=${testId} .disabled=${isDisabled} size='s' style="width: auto; min-width: 5em;">
      ${chevronIcon}
      ${label}
    </ha-button>
  `;
}

export function renderSpinner(hass: HomeAssistant = null) {
  if (hass && isNewHaDialogAPI(hass)) {
    // wa-dialog (HA ≥ 2026.3): the footer lays out its slotted *buttons* (right
    // aligned, fixed height); a bare element instead lands on its own centred
    // row. So host the spinner inside a plain footer ha-button: it then sits
    // exactly where the primary button was, in line with the other buttons.
    return html`
      <ha-button
        slot="footer"
        appearance="plain"
        size="s"
        style="width:auto"
        test-id="progress"
      >
        <ha-spinner size="small"></ha-spinner>
      </ha-button>
    `;
  }
  return html`
    <ha-spinner test-id="progress" size="small" slot="primaryAction"></ha-spinner>
  `;
}

export function renderEntityBlock(
  hass: HomeAssistant,
  stateObj: HassEntity,
  { state }: { state?: string } = {}
) {
  state = state || to(stateObj.state) || stateObj.state;
  const name = t(stateObj.entity_id) || stateObj.attributes.friendly_name;
  if (isNewHaDialogAPI(hass)) {
    return html`
      <div test-id="${stateObj.entity_id}" style="display: flex; align-items: center; padding: 8px 0;">
        <ha-icon .icon=${stateObj.attributes.icon}></ha-icon>
        <span style="margin-left: 8px; display: inline-flex; flex-direction: column;">
          <span style="font-size: 0.875rem; color: var(--secondary-text-color);">${name}</span>
          <span>${state}</span>
        </span>
      </div>
    `;
  }
  return html`
    <ha-settings-row>
      <span slot="heading" test-id="${stateObj.entity_id}">
        <ha-icon .icon=${stateObj.attributes.icon}></ha-icon>
        <span style="display:inline-block"
          ><span
            style="font-size: var(--mdc-typography-body2-font-size, 0.875rem); color: var(--secondary-text-color)"
            >${name}</span
          >
          <div>${state}</div></span
        >
      </span>
    </ha-settings-row>
  `;
}

/**
 * One read-only row of a settings card: icon, label, value.
 *
 * The label is kept on one line on purpose. ha-settings-row puts the value in
 * a wrapper its own stylesheet gives `flex: 1 1 0%`, so that column grows
 * greedily and the heading is left with its minimum width; a heading that may
 * wrap has a minimum of one word, which is how "Charger type" ended up broken
 * over two lines with room to spare. With nowrap the label's full width *is*
 * the minimum, and the greedy column can only take what is left. A label that
 * genuinely does not fit is cut with an ellipsis rather than bent around the
 * icon. The icon is a flex sibling rather than inline text for the same
 * reason -- inline, a second line slides back underneath it.
 */
export function renderSettingsRowHeading(
  icon: string | undefined,
  label: string
): TemplateResult {
  return html`
    <span slot="heading" style="display: flex; align-items: center;">
      <ha-icon .icon=${icon}></ha-icon>
      <span
        style="margin-left: 12px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;"
        >${label}</span
      >
    </span>
  `;
}

export function renderSettingsRow(
  icon: string | undefined,
  label: string,
  value: unknown,
  { callback, testId }: { callback?: any; testId?: string } = {}
) {
  return html`
    <ha-settings-row test-id=${ifDefined(testId)}>
      ${renderSettingsRowHeading(icon, label)}
      <div
        class="text-content value state"
        style="flex: 0 0 auto; white-space: nowrap;"
      >
        ${value}
      </div>
      ${callback
        ? html`
            <ha-icon-button
              .path=${mdiPencil}
              @click=${callback}
            ></ha-icon-button>
          `
        : nothing}
    </ha-settings-row>
  `;
}

export function renderEntityRow(
  stateObj: HassEntity,
  { callback, state }: { callback?: any; state?: string } = {}
) {
  state = state || to(stateObj.state) || stateObj.state;
  const name = t(stateObj.entity_id) || stateObj.attributes.friendly_name;
  return renderSettingsRow(stateObj.attributes.icon, name, state, { callback });
}

export function renderDialogHeader(
  hass: HomeAssistant,
  title: string
): TemplateResult {
  return html`
    <div class="header_title">
      <span>${title}</span>
      <ha-icon-button
        .label=${hass.localize('ui.dialogs.generic.close') ?? 'Close'}
        .path="${mdiClose}"
        dialogAction="close"
        class="header_button"
        style="margin-left: auto;"
      ></ha-icon-button>
    </div>
  `;
  // Style 'margin-left' is added to repair flexbox behaviour and make button right-align.
}

export function renderInputBoolean(
  isOn: boolean,
  stateObj: HassEntity,
  changedCallback
): TemplateResult {
  const name = t(stateObj.entity_id) || stateObj.attributes.friendly_name;
  return html`
    <ha-settings-row>
      ${renderSettingsRowHeading(stateObj.attributes.icon, name)}
      <ha-switch
        .checked=${isOn}
        @change=${changedCallback}
        test-id="${stateObj.entity_id}"
      ></ha-switch>
    </ha-settings-row>
  `;
}

// A CSS-drawn radio indicator. We draw it by hand on purpose: the MDC ha-radio
// was removed in HA's WebAwesome migration and its replacement ha-radio-option
// is lazy-loaded, which would reintroduce the empty-dialog problem this branch
// fixes. Uses HA theme variables so it matches HA's own radios.
export function renderRadioIndicator(isChecked: boolean): TemplateResult {
  const ring = isChecked
    ? 'var(--primary-color)'
    : 'var(--secondary-text-color, #757575)';
  return html`
    <span
      aria-hidden="true"
      style="flex-shrink:0; box-sizing:border-box; width:20px; height:20px;
             border-radius:50%; border:2px solid ${ring}; display:inline-flex;
             align-items:center; justify-content:center;"
    >
      ${isChecked
        ? html`<span
            style="width:10px; height:10px; border-radius:50%;
                   background:var(--primary-color);"
          ></span>`
        : ''}
    </span>
  `;
}

// A plain, left-aligned radio list (no segmented background). Each option is a
// clickable row with a radio indicator in front. The click synthesises the same
// {target:{value}} shape the old radio @change handler gave, so callers are
// unchanged. renderAfter, if given, puts something right under an option,
// such as a note on the chosen one.
export function renderControlSelect(
  currentValue: string,
  options: string[],
  changedCallback,
  labelFor: (option: string) => string | TemplateResult = option =>
    to(option) || option,
  renderAfter?: (option: string) => unknown
): TemplateResult {
  return html`
    <div role="radiogroup">
      ${options.map(option => {
        const isChecked = option === currentValue;
        const select = () => changedCallback({ target: { value: option } });
        const background = isChecked
          ? 'color-mix(in srgb, var(--primary-color) 8%, transparent)'
          : 'transparent';
        return html`
          <div
            role="radio"
            aria-checked=${isChecked ? 'true' : 'false'}
            tabindex="0"
            @click=${select}
            @keydown=${(e: KeyboardEvent) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                select();
              }
            }}
            style="display:flex; align-items:center; gap:12px; box-sizing:border-box;
                   padding:10px 8px; border-radius:8px; cursor:pointer;
                   background:${background}; color:var(--primary-text-color);"
          >
            ${renderRadioIndicator(isChecked)}
            <span style="flex:1;">${labelFor(option)}</span>
          </div>
          ${renderAfter ? renderAfter(option) : ''}
        `;
      })}
    </div>
  `;
}

export function renderSelectOptionWithLabel(
  option: string,
  label: string | TemplateResult,
  isChecked: boolean,
  changedCallback,
  // group is kept for signature compatibility (was the radio group name).
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  group: string = null
): TemplateResult {
  // A clickable card (with border) plus a radio indicator. The card style suits
  // the richer options (title + description); the simpler lists use
  // renderControlSelect. The click synthesises the {target:{value}} shape the
  // old radio @change handler gave, so callers are unchanged.
  const select = () => changedCallback({ target: { value: option } });
  const border = isChecked
    ? '2px solid var(--primary-color)'
    : '1px solid var(--divider-color, #c4c4c4)';
  const background = isChecked
    ? 'color-mix(in srgb, var(--primary-color) 5%, transparent)'
    : 'transparent';
  return html`
    <div
      role="radio"
      aria-checked=${isChecked ? 'true' : 'false'}
      tabindex="0"
      @click=${select}
      @keydown=${(e: KeyboardEvent) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          select();
        }
      }}
      style="display:flex; align-items:flex-start; gap:12px; box-sizing:border-box;
             padding:12px 14px; margin:6px 0; border:${border}; border-radius:12px;
             cursor:pointer; background:${background}; color:var(--primary-text-color);"
    >
      ${renderRadioIndicator(isChecked)}
      <span style="flex:1;">${label}</span>
    </div>
  `;
}

export function renderInputSelect(
  currentValue: string,
  stateObj: HassEntity,
  changedCallback,
  options?: string[]
): TemplateResult {
  options = options ?? stateObj.attributes.options ?? [];
  const name = t(stateObj.entity_id) || stateObj.attributes.friendly_name;
  return html`
    <div style="padding:8px 0;">
      <div style="display:flex; align-items:center; gap:12px; margin-bottom:4px;">
        <ha-icon
          .icon="${stateObj.attributes.icon}"
          style="flex-shrink:0; color:var(--secondary-text-color);"
        ></ha-icon>
        <span style="font-weight:500; color:var(--primary-text-color);">${name}</span>
      </div>
      <div style="padding-left:36px;">
        ${renderControlSelect(currentValue, options, changedCallback)}
      </div>
    </div>
  `;
}

export interface HaInputOptions {
  value: string;
  onChange: (e: any) => void;
  label?: string;
  placeholder?: string;
  type?: string;
  inputmode?: string;
  required?: boolean;
  pattern?: string;
  min?: number | string;
  max?: number | string;
  step?: number | string;
  suffix?: string;
  id?: string;
  testId?: string;
  style?: string;
  noSpinButtons?: boolean;
  // Right-align as a number even with the full keyboard (a signed number).
  isNumber?: boolean;
}

// Single source of truth for our text/number inputs. Renders Home Assistant's
// current input element (ha-input, WebAwesome-based; ha-textfield was removed
// in HA 2026.5). Entity-free: callers pass plain values, not a HassEntity, so
// this works for both the legacy entity-backed settings and the newer
// entity-free dialogs (grid, solar, reset). Listens to value-changed/change/
// input so the callback fires regardless of which event ha-input emits.
export function renderHaInput(opts: HaInputOptions): TemplateResult {
  // A number field gets the class that numberInputStyles (card.styles)
  // right-aligns. A numeric keyboard marks a number field as well.
  const isNumber =
    opts.isNumber ||
    opts.type === 'number' ||
    opts.inputmode === 'numeric' ||
    opts.inputmode === 'decimal';
  return html`
    <ha-input
      class=${ifDefined(isNumber ? 'number' : undefined)}
      appearance="material"
      type=${opts.type ?? 'text'}
      inputmode=${ifDefined(opts.inputmode)}
      ?required=${!!opts.required}
      ?without-spin-buttons=${opts.noSpinButtons ?? opts.type === 'number'}
      pattern=${ifDefined(opts.pattern)}
      min=${ifDefined(opts.min)}
      max=${ifDefined(opts.max)}
      step=${ifDefined(opts.step)}
      placeholder=${ifDefined(opts.placeholder)}
      label=${ifDefined(opts.label)}
      id=${ifDefined(opts.id)}
      .value=${opts.value ?? ''}
      @value-changed=${opts.onChange}
      @change=${opts.onChange}
      @input=${opts.onChange}
      test-id=${ifDefined(opts.testId)}
      style=${ifDefined(opts.style)}
    >
      ${opts.suffix
        ? html`<span slot="end">${opts.suffix}</span>`
        : nothing}
    </ha-input>
  `;
}

/**
 * A number field that leaves what the user types alone. It is a text field
 * with a numeric keyboard, not a number field: a number field reports an
 * unfinished number such as "12." or "." as empty, and the dialog's next
 * render then wrote that back, so typing a decimal point could wipe the
 * field or turn 0.05 into 5. The dialog checks the text when the user saves,
 * with parseNumberField() and isNumberFieldValid(), and fills the field with
 * numberFieldValue(), in the number format of the user's profile.
 */
export function renderInputNumber(
  value: string,
  stateObj: HassEntity,
  changedCallback,
  // pattern is kept for signature compatibility; the dialogs validate with
  // isNumberFieldValid().
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  pattern: string = '^[0-9\\.]+$',
  {
    description,
    signed = false,
    width,
  }: {
    // A few words under the label, in ha-settings-row's description slot.
    description?: string;
    // A fixed width for the field, such as '150px', so the label and its
    // description keep the room the field does not need.
    width?: string;
    // A field that takes a negative number needs the full keyboard: the
    // numeric keyboard of iOS has no minus key.
    signed?: boolean;
  } = {}
): TemplateResult {
  const name = t(stateObj.entity_id) || stateObj.attributes.friendly_name;
  const numericMode = Number(stateObj.attributes.step) < 1 ? 'decimal' : 'numeric';
  return html`
    <ha-settings-row>
      ${renderSettingsRowHeading(stateObj.attributes.icon, name)}
      ${description
        ? html`<span slot="description">${description}</span>`
        : nothing}
      ${renderHaInput({
        value: value ?? '',
        onChange: changedCallback,
        type: 'text',
        // A step below 1 needs a decimal separator, which 'numeric' lacks on
        // phones.
        inputmode: signed ? 'text' : numericMode,
        isNumber: true,
        suffix: stateObj.attributes.unit_of_measurement || undefined,
        id: 'inputField',
        testId: stateObj.entity_id,
        style: width ? `width: ${width};` : undefined,
      })}
    </ha-settings-row>
  `;
}

/**
 * The number in a number field's text, or NaN when it holds none. A comma
 * and a point both count as the decimal separator, whatever the number
 * format, so a value typed either way is read as meant; spaces around the
 * number are ignored. Anything else, such as a unit, a thousands separator
 * or a lone separator, is no number.
 */
export function parseNumberField(value: string | null | undefined): number {
  const text = `${value ?? ''}`.trim().replace(',', '.');
  if (!/^-?(\d+(\.\d*)?|\.\d+)$/.test(text)) return NaN;
  return Number(text);
}

/**
 * Whether a number field's text is a number within the entity's min and max,
 * and a whole number when the entity's step is whole.
 */
export function isNumberFieldValid(
  value: string | null | undefined,
  stateObj: HassEntity
): boolean {
  const number = parseNumberField(value);
  const step = Number(stateObj.attributes.step ?? 1);
  return (
    !isNaN(number) &&
    number >= Number(stateObj.attributes.min) &&
    number <= Number(stateObj.attributes.max) &&
    (!(step >= 1 && Number.isInteger(step)) || Number.isInteger(number))
  );
}

/**
 * The locale Home Assistant formats numbers with, from the number format in
 * the user's profile; the same mapping as the frontend's own.
 */
function numberFormatLocale(hass: HomeAssistant): string | string[] | undefined {
  const locale = (hass as any)?.locale;
  switch (locale?.number_format) {
    case 'comma_decimal':
      return ['en-US', 'en'];
    case 'decimal_comma':
      return ['de', 'es', 'it'];
    case 'space_comma':
      return ['fr', 'sv', 'cs'];
    case 'quote_decimal':
      return ['de-CH'];
    case 'none':
      // HA shows unformatted numbers then, with a point.
      return 'en-US';
    case 'system':
      return undefined;
    default:
      return locale?.language ?? (hass as any)?.language;
  }
}

/** The decimal separator of the number format in the user's profile. */
export function decimalSeparator(hass: HomeAssistant): string {
  try {
    const parts = new Intl.NumberFormat(numberFormatLocale(hass)).formatToParts(1.5);
    return parts.find(part => part.type === 'decimal')?.value ?? '.';
  } catch {
    return '.';
  }
}

/**
 * A stored number as a field shows it, with the decimal separator of the
 * user's number format and without grouping: an input_number's state comes
 * as "12.05" or "21.0", which reads as 12,05 and 21 in Dutch. Empty, unknown
 * and unavailable give an empty field.
 */
export function numberFieldValue(
  state: string | null | undefined,
  hass: HomeAssistant
): string {
  const number = parseNumberField(state);
  return isNaN(number)
    ? ''
    : number.toString().replace('.', decimalSeparator(hass));
}

export enum InputText {
  // TODO: Fix these patterns and use the correct ones, see:
  // https://regex101.com/r/YlNtZS/1  and  https://extendsclass.com/regex-tester.html
  // An extra \ is needed as the parsing takes out one already
  EMail = '^[\\w.%+\\-]+@[a-zA-Z0-9.\\-]+\\.[a-zA-Z]{2,6}$',
  // Among others tested for 'name.surname@gmail.com', '1-2@seita.energy'
  EntityId = '^[\\w_]+\\.[\\d\\w_]+$',
  IpAddress = '^(25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\\.(25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\\.(25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\\.(25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)$',
  Hostname = "^[\\w.\\-]+$",
  // Allows word characters (letters, digits, underscore), dots, and hyphens. Rejects spaces and special chars. Actual validity checked by connection test.
  OctopusCode = '^[\\w\\d-]+$',
  URL = '^https?:\\/\\/[\\w@:%.\\+\\-~#=]{1,256}\\b([a-zA-Z0-9\\(\\)@:%_\\+\\-.~#?&\\/=]*)$',
  // Among others tested for: 'http://localhost:1234', 'https://www.icloud.com/dav', 'https://ems.seita.energy/'
  UserName = '^[\\w\\-.@]{2,}$',
  Password = '.{4,}',
}

export function renderInputText(
  pattern: InputText,
  value: string,
  stateObj: HassEntity,
  changedCallback,
  validationMessage: string = "",
  type: string = "text",
  hass: HomeAssistant = null
): TemplateResult {
  const name = t(stateObj.entity_id) || stateObj.attributes.friendly_name;

  const textField = renderHaInput({
    value,
    onChange: changedCallback,
    label: name,
    type,
    required: true,
    pattern,
    testId: stateObj.entity_id,
    style: 'width: 100%',
  });

  if (hass && isNewHaDialogAPI(hass)) {
    return html`
      <div style="display: flex; align-items: flex-start; padding: 4px 0;">
        <ha-icon .icon="${stateObj.attributes.icon}" style="margin-right: 16px; flex-shrink: 0; margin-top: 16px;"></ha-icon>
        ${textField}
      </div>
    `;
  }

  return html`
    <ha-settings-row style="height: 85px;">
      <span slot="heading"
        ><ha-icon .icon="${stateObj.attributes.icon}"></ha-icon
      ></span>
      ${textField}
    </ha-settings-row>
  `;
}