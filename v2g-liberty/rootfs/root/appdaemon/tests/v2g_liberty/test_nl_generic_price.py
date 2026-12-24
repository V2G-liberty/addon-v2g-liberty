"""The prices of the generic Dutch contract.

Taking from the grid costs the day-ahead price with markup and VAT, before 1
January 2027 and after. Feeding in earns the same until then, as net metering
offsets it against taking; from then on it earns the bare price plus the
feed-in payment the user entered. The segments go to FlexMeasures as time
series.
"""

from datetime import UTC, datetime, timedelta
from itertools import pairwise
from zoneinfo import ZoneInfo

from apps.v2g_liberty.nl_generic_price import (
    NET_METERING_END,
    consumption_price_segments,
    production_price_segments,
)

NL = ZoneInfo("Europe/Amsterdam")
QUARTER = timedelta(minutes=15)


def _values(segments: list[dict]) -> list[str]:
    return [segment["value"] for segment in segments]


def test_net_metering_ends_at_midnight_dutch_time():
    assert NET_METERING_END == datetime(2027, 1, 1, tzinfo=NL)
    assert NET_METERING_END.astimezone(UTC) == datetime(2026, 12, 31, 23, tzinfo=UTC)


def test_before_the_end_of_net_metering_markup_and_vat_count_too():
    # (10 + 15) x 1.21 = 30.25 ct/kWh; (12.5 + 15) x 1.21 = 33.275 ct/kWh.
    segments = consumption_price_segments(
        start=datetime(2026, 12, 10, 14, 0, tzinfo=NL),
        prices=[10.0, 12.5],
        resolution=QUARTER,
        vat=21,
        markup=15.0,
    )
    assert segments == [
        {
            "start": "2026-12-10T14:00:00+01:00",
            "end": "2026-12-10T14:15:00+01:00",
            "value": "302.5 EUR/MWh",
        },
        {
            "start": "2026-12-10T14:15:00+01:00",
            "end": "2026-12-10T14:30:00+01:00",
            "value": "332.75 EUR/MWh",
        },
    ]


def test_from_the_end_of_net_metering_markup_and_vat_come_on_top():
    # (10 + 15) ct/kWh x 1.21 = 30.25 ct/kWh = 302.5 EUR/MWh.
    segments = consumption_price_segments(
        start=datetime(2027, 1, 1, 0, 0, tzinfo=NL),
        prices=[10.0],
        resolution=QUARTER,
        vat=21,
        markup=15.0,
    )
    assert _values(segments) == ["302.5 EUR/MWh"]


def test_across_new_year_only_the_price_of_feeding_in_drops_to_bare():
    """Taking from the grid runs on without a jump, so the plan has no reason
    to buy before midnight what the car needs after it."""
    args = {
        "start": datetime(2026, 12, 31, 23, 45, tzinfo=NL),
        "prices": [10.0, 10.0],
        "resolution": QUARTER,
        "vat": 21,
        "markup": 15.0,
    }
    consumption = consumption_price_segments(**args)
    production = production_price_segments(**args)
    for segments in (consumption, production):
        assert [s["start"] for s in segments] == [
            "2026-12-31T23:45:00+01:00",
            "2027-01-01T00:00:00+01:00",
        ]
    assert _values(consumption) == ["302.5 EUR/MWh", "302.5 EUR/MWh"]
    assert _values(production) == ["302.5 EUR/MWh", "100.0 EUR/MWh"]


def test_after_new_year_feeding_in_earns_the_bare_price():
    segments = production_price_segments(
        start=datetime(2027, 1, 2, 12, 0, tzinfo=NL),
        prices=[10.0, -5.0],
        resolution=QUARTER,
        vat=21,
        markup=15.0,
    )
    assert _values(segments) == ["100.0 EUR/MWh", "-50.0 EUR/MWh"]


def test_after_new_year_feeding_in_earns_the_feed_in_payment_on_top():
    """No VAT and no markup on it: a fee of 2.53 ct/kWh comes off as it is."""
    segments = production_price_segments(
        start=datetime(2027, 1, 2, 12, 0, tzinfo=NL),
        prices=[10.0, -5.0],
        resolution=QUARTER,
        vat=21,
        markup=15.0,
        feed_in_payment=-2.53,
    )
    assert _values(segments) == ["74.7 EUR/MWh", "-75.3 EUR/MWh"]


def test_before_new_year_the_feed_in_payment_does_not_count():
    """Under net metering a kWh fed in offsets one taken, at the full price."""
    segments = production_price_segments(
        start=datetime(2026, 12, 31, 23, 45, tzinfo=NL),
        prices=[10.0, 10.0],
        resolution=QUARTER,
        vat=21,
        markup=15.0,
        feed_in_payment=1.5,
    )
    assert _values(segments) == ["302.5 EUR/MWh", "115.0 EUR/MWh"]


def test_a_negative_price_gets_markup_and_vat_too():
    # (-5 + 15) ct/kWh x 1.21 = 12.1 ct/kWh.
    segments = consumption_price_segments(
        start=datetime(2027, 1, 2, 12, 0, tzinfo=NL),
        prices=[-5.0],
        resolution=QUARTER,
        vat=21,
        markup=15.0,
    )
    assert _values(segments) == ["121.0 EUR/MWh"]


def test_with_zero_markup_and_vat_the_bare_price_remains():
    segments = consumption_price_segments(
        start=datetime(2027, 1, 2, 12, 0, tzinfo=NL),
        prices=[8.123],
        resolution=QUARTER,
        vat=0,
        markup=0,
    )
    assert _values(segments) == ["81.23 EUR/MWh"]


def test_values_are_rounded_to_four_decimals():
    segments = consumption_price_segments(
        start=datetime(2027, 1, 2, 12, 0, tzinfo=NL),
        prices=[12.345678],
        resolution=QUARTER,
        vat=0,
        markup=0,
    )
    assert _values(segments) == ["123.4568 EUR/MWh"]


def test_an_unknown_price_repeats_the_last_known_one():
    # FlexMeasures extends a series at its edges only; a gap would stay open.
    segments = consumption_price_segments(
        start=datetime(2026, 12, 10, 14, 0, tzinfo=NL),
        prices=[None, 10.0, None, 12.0, None],
        resolution=QUARTER,
        vat=21,
        markup=15.0,
    )
    assert [s["start"] for s in segments] == [
        "2026-12-10T14:15:00+01:00",
        "2026-12-10T14:30:00+01:00",
        "2026-12-10T14:45:00+01:00",
        "2026-12-10T15:00:00+01:00",
    ]
    assert _values(segments) == [
        "302.5 EUR/MWh",
        "302.5 EUR/MWh",
        "326.7 EUR/MWh",
        "326.7 EUR/MWh",
    ]


def test_a_price_carried_over_midnight_is_bare_for_feeding_in():
    # The bare price is carried over, and each slot then gets its own rule.
    segments = production_price_segments(
        start=datetime(2026, 12, 31, 23, 45, tzinfo=NL),
        prices=[10.0, None],
        resolution=QUARTER,
        vat=21,
        markup=15.0,
    )
    assert _values(segments) == ["302.5 EUR/MWh", "100.0 EUR/MWh"]


def test_no_known_prices_give_no_segments():
    start = datetime(2026, 12, 10, 14, 0, tzinfo=NL)
    assert (
        consumption_price_segments(
            start=start, prices=[None, None], resolution=QUARTER, vat=21, markup=15.0
        )
        == []
    )
    assert (
        consumption_price_segments(
            start=start, prices=[], resolution=QUARTER, vat=21, markup=15.0
        )
        == []
    )


def test_slots_follow_each_other_when_summer_time_ends():
    # On 25 October 2026 the clock goes from 03:00 back to 02:00.
    segments = consumption_price_segments(
        start=datetime(2026, 10, 25, 1, 45, tzinfo=NL),
        prices=[10.0] * 6,
        resolution=QUARTER,
        vat=0,
        markup=0,
    )
    assert [s["start"] for s in segments] == [
        "2026-10-25T01:45:00+02:00",
        "2026-10-25T02:00:00+02:00",
        "2026-10-25T02:15:00+02:00",
        "2026-10-25T02:30:00+02:00",
        "2026-10-25T02:45:00+02:00",
        "2026-10-25T02:00:00+01:00",
    ]
    for segment, following in pairwise(segments):
        assert segment["end"] == following["start"]
