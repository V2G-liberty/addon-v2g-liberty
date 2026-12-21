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
  private _unsubscribes: Array<() => unknown> = [];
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
    try {
      for (const eventType of this._eventTypes) {
        const unsubscribe = await hass.connection.subscribeEvents<HassEvent>(
          () => this._onEvent(),
          eventType
        );
        if (run !== this._run) {
          safeUnsubscribe(unsubscribe);
          return;
        }
        this._unsubscribes.push(unsubscribe);
      }
    } catch (e) {
      // The connection dropped while subscribing. Undo this run and release
      // the claim, so the next connectedCallback can try again.
      console.warn('V2G Liberty: subscribing to result events failed', e);
      if (run === this._run) this.stop();
    }
  }

  stop(): void {
    this._run++;
    this._active = false;
    this._unsubscribes.forEach(safeUnsubscribe);
    this._unsubscribes = [];
  }
}

// Unsubscribing rejects when the connection is already closed; there is
// nothing left to undo then, so the rejection is dropped.
function safeUnsubscribe(unsubscribe: () => unknown): void {
  try {
    Promise.resolve(unsubscribe()).catch(() => {});
  } catch {
    // A synchronous throw means the same.
  }
}
