import { HomeAssistant } from 'custom-card-helpers';
import { HassEvent } from 'home-assistant-js-websocket';

/**
 * A settings card's subscriptions to the app's result events, which make the
 * card reload when a dialog saved something.
 *
 * Home Assistant keeps a card when the user switches to another view: it
 * calls disconnectedCallback, and on return connectedCallback, without
 * setting hass anew. A card that subscribes only on its first hass and stops
 * in disconnectedCallback therefore hears nothing after a view switch, until
 * the browser is refreshed. Call start() on the first hass and again in
 * connectedCallback when the subscriptions are not active, and stop() in
 * disconnectedCallback.
 */
export class ResultSubscriptions {
  private _unsubscribes: Array<() => void> = [];
  // Bumped by stop(): a start() still subscribing then undoes what it
  // subscribed, so a quick disconnect and reconnect cannot leave two sets.
  private _run = 0;
  private _active = false;

  constructor(
    private readonly _eventTypes: string[],
    private readonly _onEvent: () => void
  ) {}

  /** Whether the subscriptions are in place or being made. */
  get active(): boolean {
    return this._active;
  }

  async start(hass: HomeAssistant): Promise<void> {
    // Claimed before the first await: two calls in a row subscribe once.
    if (this._active) return;
    this._active = true;
    const run = ++this._run;
    for (const eventType of this._eventTypes) {
      const unsubscribe = await hass.connection.subscribeEvents<HassEvent>(
        () => this._onEvent(),
        eventType
      );
      if (run !== this._run) {
        unsubscribe();
        return;
      }
      this._unsubscribes.push(unsubscribe);
    }
  }

  stop(): void {
    this._run++;
    this._active = false;
    this._unsubscribes.forEach(unsubscribe => unsubscribe());
    this._unsubscribes = [];
  }
}
