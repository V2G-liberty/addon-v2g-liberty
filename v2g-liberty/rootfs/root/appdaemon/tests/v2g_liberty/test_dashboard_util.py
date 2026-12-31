"""Unit tests for replacing the price sensors on a FlexMeasures dashboard."""

import copy

import pytest
from apps.v2g_liberty.util.dashboard_util import replace_price_sensors

TIBBER = (58, 70)
ZONNEPLAN = (1244, 1245)
GENERIC = (14, 14)


@pytest.mark.parametrize(
    "graphs, old, new, expected",
    [
        # Each notation FlexMeasures accepts for a graph
        ([[58, 70], 5], TIBBER, ZONNEPLAN, [[1244, 1245], 5]),
        ([58, 70, 5], TIBBER, ZONNEPLAN, [1244, 1245, 5]),
        ([{"sensor": 58}], TIBBER, ZONNEPLAN, [{"sensor": 1244}]),
        (
            [{"title": "Mine", "plots": [{"sensors": [58, 70]}, {"sensor": 5}]}],
            TIBBER,
            ZONNEPLAN,
            [{"title": "Mine", "plots": [{"sensors": [1244, 1245]}, {"sensor": 5}]}],
        ),
        # One price to two, and back
        ([14, 30], GENERIC, TIBBER, [[58, 70], 30]),
        ([{"sensor": 14}], GENERIC, TIBBER, [{"sensors": [58, 70]}]),
        ([[58, 70], 30], TIBBER, GENERIC, [[14], 30]),
        # Two graphs that would become the same one, and back
        ([58, 70, 5], TIBBER, GENERIC, [14, 5]),
        ([14, 5], GENERIC, TIBBER, [[58, 70], 5]),
        (
            [{"title": "Prices", "plots": [{"sensor": 58}, {"sensor": 70}]}],
            TIBBER,
            GENERIC,
            [{"title": "Prices", "plots": [{"sensor": 14}]}],
        ),
        # Not left out: it shows more than prices
        ([58, [70, 5]], TIBBER, GENERIC, [14, [14, 5]]),
        (
            [58, {"plots": [{"sensor": 70}, {"asset": 1, "flex-model": "soc-max"}]}],
            TIBBER,
            GENERIC,
            [14, {"plots": [{"sensor": 14}, {"asset": 1, "flex-model": "soc-max"}]}],
        ),
        # Not left out: the user had this repeat already
        ([[58, 70], 58], TIBBER, ZONNEPLAN, [[1244, 1245], 1244]),
        # Suppliers that share a sensor
        ([[437, 1261]], (437, 1261), (437, 438), [[437, 438]]),
        # A graph that compares suppliers shows none of them twice
        ([[14, 58, 70, 90]], GENERIC, TIBBER, [[58, 70, 90]]),
    ],
)
def test_replaces_the_old_prices(graphs, old, new, expected):
    before = copy.deepcopy(graphs)
    assert replace_price_sensors(graphs, old, new) == expected
    assert graphs == before


def test_keeps_the_other_graphs_as_arranged():
    others = [
        {"title": "My battery", "sensors": [16]},
        {"title": "Power", "y-axis": "shared", "plots": [{"sensors": [5, 4]}]},
        {"title": "Limit", "plots": [{"asset": 1, "flex-model": "soc-max"}]},
        15,
    ]
    graphs = [others[0], {"title": "Tariff", "sensors": [58, 70]}, *others[1:]]

    assert replace_price_sensors(graphs, TIBBER, ZONNEPLAN) == [
        others[0],
        {"title": "Tariff", "sensors": [1244, 1245]},
        *others[1:],
    ]


def test_adds_a_graph_when_no_prices_are_shown():
    assert replace_price_sensors([30, 28], TIBBER, ZONNEPLAN) == [
        {"title": "Prices", "sensors": [1244, 1245]},
        30,
        28,
    ]
    assert replace_price_sensors([30], TIBBER, GENERIC)[0]["sensors"] == [14]


@pytest.mark.parametrize(
    "graphs",
    [
        [[1244, 1245], 30],
        [{"title": "Prices", "plots": [{"sensor": 1244}, {"sensor": 1245}]}],
        [],
        None,
    ],
)
def test_leaves_alone_what_shows_the_new_prices_or_nothing(graphs):
    assert replace_price_sensors(graphs, TIBBER, ZONNEPLAN) == graphs


def test_same_prices_change_nothing():
    assert replace_price_sensors([30], TIBBER, TIBBER) == [30]
