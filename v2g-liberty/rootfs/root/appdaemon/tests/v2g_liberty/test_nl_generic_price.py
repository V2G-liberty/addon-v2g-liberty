"""The price of taking from the grid for the generic Dutch contract.

Before 1 January 2027 it is the bare day-ahead price; from then on markup and
VAT come on top. The segments go to FlexMeasures as a time series.
"""

from datetime import UTC, datetime, timedelta
from itertools import pairwise
from zoneinfo import ZoneInfo

from apps.v2g_liberty.nl_generic_price import (
    NET_METERING_END,
    consumption_price_segments,
)

NL = ZoneInfo("Europe/Amsterdam")
QUARTER = timedelta(minutes=15)


def _values(segments: list[dict]) -> list[str]:
    return [segment["value"] for segment in segments]


def test_net_metering_ends_at_midnight_dutch_time():
    assert NET_METERING_END == datetime(2027, 1, 1, tzinfo=NL)
    assert NET_METERING_END.astimezone(UTC) == datetime(2026, 12, 31, 23, tzinfo=UTC)


def test_before_the_end_of_net_metering_the_bare_price_is_sent():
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
            "value": "100.0 EUR/MWh",
        },
        {
            "start": "2026-12-10T14:15:00+01:00",
            "end": "2026-12-10T14:30:00+01:00",
            "value": "125.0 EUR/MWh",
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


def test_a_series_across_new_year_switches_at_midnight():
    segments = consumption_price_segments(
        start=datetime(2026, 12, 31, 23, 45, tzinfo=NL),
        prices=[10.0, 10.0],
        resolution=QUARTER,
        vat=21,
        markup=15.0,
    )
    assert [s["start"] for s in segments] == [
        "2026-12-31T23:45:00+01:00",
        "2027-01-01T00:00:00+01:00",
    ]
    assert _values(segments) == ["100.0 EUR/MWh", "302.5 EUR/MWh"]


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
        "100.0 EUR/MWh",
        "100.0 EUR/MWh",
        "120.0 EUR/MWh",
        "120.0 EUR/MWh",
    ]


def test_a_repeated_price_gets_markup_and_vat_after_new_year():
    # The price carried over midnight is bare; markup and VAT come on top.
    segments = consumption_price_segments(
        start=datetime(2026, 12, 31, 23, 45, tzinfo=NL),
        prices=[10.0, None],
        resolution=QUARTER,
        vat=21,
        markup=15.0,
    )
    assert _values(segments) == ["100.0 EUR/MWh", "302.5 EUR/MWh"]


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
