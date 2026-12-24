"""Tests for EntsoeFetcher class."""

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from apps.v2g_liberty.data_import.fetchers.entsoe_fetcher import EntsoeFetcher
from apps.v2g_liberty.fm_client import FMClient


@pytest.mark.asyncio
async def test_published_prices_are_asked_for_by_source_type():
    """The request to FlexMeasures names the type of source, not an ID that can change."""
    fm_client_app = FMClient(AsyncMock(), MagicMock())
    fm_client_app.client = AsyncMock()
    fm_client_app.client.get_sensor_data.return_value = {"values": [1.0, None]}
    fetcher = EntsoeFetcher(AsyncMock(), fm_client_app)

    latest_dt = await fetcher.fetch_latest_dt(datetime(2026, 12, 24, 15, 0))

    assert latest_dt == datetime(2026, 12, 23)
    request = fm_client_app.client.get_sensor_data.await_args.kwargs
    assert request["sensor_id"] == 14
    assert request["source-type"] == "market"
    assert "source" not in request
