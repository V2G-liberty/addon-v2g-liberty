"""The prices of the generic Dutch contract (``nl_generic``).

Until 2027 net metering lets a Dutch household offset what it feeds in against
what it takes from the grid: a kWh fed in earns what a kWh taken costs, energy
tax, markup and VAT included. So both prices carry markup and VAT, and a kWh
lost to charging and discharging costs the full price. Net metering ends on 1
January 2027. From then on a kWh fed in earns the bare price plus the feed-in
payment, while a kWh taken still costs the energy tax, the supplier's markup
and VAT.

For the suppliers V2G Liberty lists, FlexMeasures fills a price sensor per
supplier. For the generic contract the user enters the markup (including the
energy tax) and the VAT, and the app works out the prices itself, per price
slot:

    (day-ahead price + markup) × (100 + VAT) / 100

From 1 January a kWh fed in earns the day-ahead price plus the feed-in
payment the user entered: what the supplier pays on top of the market price,
negative when it withholds an amount. The user enters it as the contract
states it, VAT included, so the app adds no VAT to it; nor to the day-ahead
price, as a household receives neither VAT nor energy tax on what it feeds in.

They go to FlexMeasures as time series in the schedule request: taking from
the grid at that price throughout, feeding in at it until 1 January and at the
day-ahead price plus the feed-in payment from then on. The price of taking
from the grid so runs on over midnight without a jump; only the price of
feeding in drops, as feeding in on 31 December still counts in the netting
over 2026. The chart
and the local price log show the same prices, so they show what FlexMeasures
plans with.

Until 1 January the price of feeding in is an approximation, chosen on
purpose: a kWh fed in earns what a kWh taken costs only while the household
takes more from the grid over the year than it feeds in, and only without a
fee per kWh fed in. A household that feeds in more over the year earns just
the supplier's feed-in tariff for each extra kWh, and many Dutch suppliers
charged a feed-in fee in 2025 and 2026. For them discharging to the grid is
too attractive in the plan. It is a matter of weeks, and closer than the
bare price; from 1 January the feed-in payment covers such a fee and the
question is gone.
"""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

# From this moment on feeding in earns the bare price plus the feed-in payment;
# before it, it earns what taking from the grid costs.
NET_METERING_END = datetime(2027, 1, 1, tzinfo=ZoneInfo("Europe/Amsterdam"))


def consumption_price_segments(
    start: datetime,
    prices: list[float | None],
    resolution: timedelta,
    vat: int,
    markup: float,
) -> list[dict]:
    """The price of taking from the grid: markup and VAT on every slot.

    See ``_price_segments`` for the arguments and what comes back.
    """
    return _price_segments(start, prices, resolution, vat, markup, bare_from=None)


def production_price_segments(
    start: datetime,
    prices: list[float | None],
    resolution: timedelta,
    vat: int,
    markup: float,
    feed_in_payment: float = 0,
    net_metering_end: datetime = NET_METERING_END,
) -> list[dict]:
    """The price of feeding in: markup and VAT until net metering ends, the
    bare price plus the feed-in payment from then on.

    See ``_price_segments`` for the arguments and what comes back.
    """
    return _price_segments(
        start,
        prices,
        resolution,
        vat,
        markup,
        bare_from=net_metering_end,
        bare_add=feed_in_payment,
    )


def _price_segments(
    start: datetime,
    prices: list[float | None],
    resolution: timedelta,
    vat: int,
    markup: float,
    bare_from: datetime | None,
    bare_add: float = 0,
) -> list[dict]:
    """A price as time-series segments for FlexMeasures.

    Args:
        start: the start of the first price.
        prices: the day-ahead prices in ct/kWh, one per ``resolution``; ``None``
            where a price is unknown.
        resolution: the length of each price slot.
        vat: the VAT in whole percent, as the setting holds it.
        markup: the markup in ct/kWh, energy tax included.
        bare_from: the moment from which a slot gets the bare price; None for
            markup and VAT on every slot.
        bare_add: added to the bare price from ``bare_from`` on, in ct/kWh,
            as entered, VAT included: the feed-in payment.

    Returns:
        One ``{"start", "end", "value"}`` segment per price slot, the value in
        EUR/MWh. A slot without a price repeats the last known price. Inside
        the series that is needed: FlexMeasures leaves a gap open. At the end
        it changes nothing, as FlexMeasures would extend the last price anyway.
        Slots before the first known price get no segment: FlexMeasures
        extends the first price back to the start of the schedule.
    """
    # Counted in UTC, so a change to or from summer time does not shift a slot.
    first_slot = start.astimezone(UTC)
    segments = []
    last_known_price = None
    for i, price in enumerate(prices):
        if price is None:
            if last_known_price is None:
                continue
            price = last_known_price
        last_known_price = price
        slot_start = (first_slot + i * resolution).astimezone(start.tzinfo)
        slot_end = (first_slot + (i + 1) * resolution).astimezone(start.tzinfo)
        if bare_from is None or slot_start < bare_from:
            price = (price + markup) * (100 + vat) / 100
        else:
            price = price + bare_add
        segments.append(
            {
                "start": slot_start.isoformat(),
                "end": slot_end.isoformat(),
                # 1 ct/kWh is 10 EUR/MWh.
                "value": f"{round(price * 10, 4)} EUR/MWh",
            }
        )
    return segments
