"""The price of taking from the grid for the generic Dutch contract (``nl_generic``).

Until 2027 net metering lets a Dutch household offset what it feeds in against
what it takes from the grid: a kWh fed in earns what a kWh taken costs, so the
bare day-ahead price serves for both. Net metering ends on 1 January 2027. From
then on a kWh fed in earns the bare price, while a kWh taken also costs the
energy tax, the supplier's markup and VAT.

For the suppliers V2G Liberty lists, FlexMeasures fills a price sensor per
supplier. For the generic contract the user enters the markup (including the
energy tax) and the VAT, and the app works out the price of taking from the
grid itself, per price slot:

    (day-ahead price + markup) × (100 + VAT) / 100

It goes to FlexMeasures as a time series in the schedule request; feeding in
keeps the bare day-ahead price of the sensor. The chart and the local price
log show the price of feeding in bare from the same moment, so they show what
FlexMeasures plans with.
"""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

# From this moment on markup and VAT count for taking from the grid and feeding
# in earns the bare price; before it both have the same price.
NET_METERING_END = datetime(2027, 1, 1, tzinfo=ZoneInfo("Europe/Amsterdam"))


def consumption_price_segments(
    start: datetime,
    prices: list[float | None],
    resolution: timedelta,
    vat: int,
    markup: float,
    net_metering_end: datetime = NET_METERING_END,
) -> list[dict]:
    """The price of taking from the grid, as time-series segments for FlexMeasures.

    Args:
        start: the start of the first price.
        prices: the day-ahead prices in ct/kWh, one per ``resolution``; ``None``
            where a price is unknown.
        resolution: the length of each price slot.
        vat: the VAT in whole percent, as the setting holds it.
        markup: the markup in ct/kWh, energy tax included.
        net_metering_end: the moment from which markup and VAT count.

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
        if slot_start >= net_metering_end:
            price = (price + markup) * (100 + vat) / 100
        segments.append(
            {
                "start": slot_start.isoformat(),
                "end": slot_end.isoformat(),
                # 1 ct/kWh is 10 EUR/MWh.
                "value": f"{round(price * 10, 4)} EUR/MWh",
            }
        )
    return segments
