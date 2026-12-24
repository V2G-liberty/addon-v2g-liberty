"""A memo while the generic Dutch contract has a markup of 0.

The electricity contract dialog of 0.9.1 filled in 0 for the markup and said
it could stay 0. From 1 January 2027 the markup and VAT make the price of
taking from the grid; with 0 the schedules count that energy at the bare
market price, while every kWh costs at least the energy tax. Nothing opened
the dialog again after the update and nothing on the dashboard shows it.
"""

from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from apps.v2g_liberty import constants as c
from apps.v2g_liberty.v2g_globals import V2GLibertyGlobals

MEMO_ID = "nl_generic_markup_zero"


@pytest.fixture
def instance(monkeypatch):
    monkeypatch.setattr(c, "ELECTRICITY_PROVIDER", None, raising=False)
    obj = object.__new__(V2GLibertyGlobals)
    obj._V2GLibertyGlobals__log = Mock()
    obj.notifier = MagicMock()
    obj._V2GLibertyGlobals__set_fm_optimisation_context = AsyncMock()
    return obj


async def load_contract(obj, provider, vat=21, markup=0, feed_in=0):
    """The loading at start-up, with these stored values."""
    answers = [True, provider] + (
        [vat, markup, feed_in] if provider == "nl_generic" else []
    )
    obj._V2GLibertyGlobals__process_setting = AsyncMock(side_effect=answers)
    await obj._V2GLibertyGlobals__initialise_electricity_contract_settings()


@pytest.mark.asyncio
async def test_a_markup_of_zero_gets_a_memo(instance):
    await load_contract(instance, "nl_generic", markup=0)

    memo = instance.notifier.post_sticky_memo
    memo.assert_called_once()
    assert memo.call_args.kwargs["memo_id"] == MEMO_ID
    # Dutch first, English below, for a Home Assistant in English.
    message = memo.call_args.kwargs["message"]
    assert message.index("energiebelasting") < message.index("energy tax")
    instance.notifier.dismiss_sticky_memo.assert_not_called()


@pytest.mark.parametrize(
    "provider, markup",
    [("nl_generic", 15.5), ("nl_anwb_energie", None)],
    ids=["markup-entered", "contract-with-its-own-prices"],
)
@pytest.mark.asyncio
async def test_otherwise_the_memo_is_taken_away(instance, provider, markup):
    # Also after a save that enters the markup: the save loads the contract.
    await load_contract(instance, provider, markup=markup)

    instance.notifier.post_sticky_memo.assert_not_called()
    instance.notifier.dismiss_sticky_memo.assert_called_once_with(MEMO_ID)


@pytest.mark.asyncio
async def test_the_stored_markup_and_vat_reach_the_schedule_request(
    instance, monkeypatch
):
    """The two lines that hand markup and VAT to fm_client: without them every
    request would go at the bare price, and nothing would look wrong."""
    monkeypatch.setattr(c, "ENERGY_PRICE_VAT", 0, raising=False)
    monkeypatch.setattr(c, "ENERGY_PRICE_MARKUP_PER_KWH", 0, raising=False)
    monkeypatch.setattr(c, "ENERGY_PRICE_FEED_IN_PAYMENT_PER_KWH", 0, raising=False)
    await load_contract(instance, "nl_generic", vat=21, markup=15.5, feed_in=-2.53)
    assert c.ENERGY_PRICE_VAT == 21
    assert c.ENERGY_PRICE_MARKUP_PER_KWH == 15.5
    assert c.ENERGY_PRICE_FEED_IN_PAYMENT_PER_KWH == -2.53


@pytest.mark.asyncio
async def test_another_contract_resets_the_feed_in_payment(instance, monkeypatch):
    """A contract with its own prices gets nothing added to feeding in."""
    monkeypatch.setattr(c, "ENERGY_PRICE_FEED_IN_PAYMENT_PER_KWH", -2.53, raising=False)
    await load_contract(instance, "nl_anwb_energie", markup=None)
    assert c.ENERGY_PRICE_FEED_IN_PAYMENT_PER_KWH == 0
