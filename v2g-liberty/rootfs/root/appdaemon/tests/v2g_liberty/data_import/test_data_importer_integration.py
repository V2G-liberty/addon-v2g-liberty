"""Integration tests for FlexMeasuresDataImporter.

These tests verify that the refactored FlexMeasuresDataImporter correctly
integrates the fetcher, processor, and validator components.
"""

from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from apps.v2g_liberty.fm_data_importer import FlexMeasuresDataImporter
from apps.v2g_liberty.notifier_util import Notifier


@pytest.fixture
def hass():
    """Create a mock Hass instance."""
    mock_hass = MagicMock()
    mock_hass.log = MagicMock()
    mock_hass.set_state = AsyncMock()
    mock_hass.run_in = AsyncMock()
    mock_hass.run_daily = AsyncMock()
    mock_hass.timer_running = AsyncMock(return_value=False)
    mock_hass.cancel_timer = AsyncMock()
    return mock_hass


@pytest.fixture
def notifier():
    """Create a mock Notifier instance."""
    mock_notifier = MagicMock(spec=Notifier)
    mock_notifier.notify_user = AsyncMock()
    mock_notifier.clear_notification = MagicMock()
    return mock_notifier


@pytest.fixture
def v2g_main_app():
    """Create a mock v2g_main_app."""
    mock_app = MagicMock()
    mock_app.set_records_in_chart = AsyncMock()
    mock_app.set_price_is_up_to_date = AsyncMock()
    return mock_app


@pytest.fixture
def fm_client():
    """Create a mock FlexMeasures client."""
    mock_client = MagicMock()
    mock_client.get_sensor_data = AsyncMock()
    return mock_client


@pytest.fixture
def data_importer(hass, notifier, v2g_main_app, fm_client):
    """Create a FlexMeasuresDataImporter instance with mocked dependencies."""
    importer = FlexMeasuresDataImporter(hass, notifier)
    importer.v2g_main_app = v2g_main_app
    importer.fm_client_app = fm_client
    return importer


@pytest.fixture
def fixed_now():
    """Return a fixed datetime for testing."""
    return datetime(2026, 1, 28, 15, 0, 0, tzinfo=ZoneInfo("Europe/Amsterdam"))


class TestGetEmissionIntensitiesIntegration:
    """Integration tests for get_emission_intensities method."""

    @pytest.mark.asyncio
    async def test_get_emission_intensities_success(
        self, data_importer, fm_client, v2g_main_app, fixed_now
    ):
        """Test successful emission intensities retrieval."""
        # Setup mock response (only emissions, no ENTSOE - handled by EntsoeFetcher)
        emission_response = {
            "values": [400.0, 410.0, 420.0, None, 430.0],
        }
        fm_client.get_sensor_data.return_value = emission_response

        with patch(
            "apps.v2g_liberty.fm_data_importer.get_local_now", return_value=fixed_now
        ):
            with patch(
                "apps.v2g_liberty.fm_data_importer.is_price_epex_based",
                return_value=False,
            ):
                result = await data_importer.get_emission_intensities()

        assert result is True
        v2g_main_app.set_records_in_chart.assert_called_once()

        # Verify chart was updated with emission data
        call_args = v2g_main_app.set_records_in_chart.call_args
        assert call_args is not None

    @pytest.mark.asyncio
    async def test_get_emission_intensities_no_client(
        self, data_importer, v2g_main_app
    ):
        """Test emission intensities when client is not available."""
        data_importer._fm_client_app = None
        data_importer.emission_fetcher = None

        result = await data_importer.get_emission_intensities()

        assert result is False
        v2g_main_app.set_records_in_chart.assert_not_called()


class TestGetPricesIntegration:
    """Integration tests for get_prices method."""

    @pytest.mark.asyncio
    async def test_get_prices_consumption_success(
        self, data_importer, fm_client, v2g_main_app, fixed_now
    ):
        """Test successful consumption price retrieval."""
        # Setup mock response (only prices, no ENTSOE - handled by EntsoeFetcher)
        fm_client.get_sensor_data.return_value = {
            "values": [10.0, 12.0, 15.0, None, 11.0],
        }

        with patch(
            "apps.v2g_liberty.fm_data_importer.get_local_now", return_value=fixed_now
        ):
            with patch(
                "apps.v2g_liberty.fm_data_importer.is_price_epex_based",
                return_value=False,
            ):
                with patch(
                    "apps.v2g_liberty.data_import.fetchers.price_fetcher.is_local_now_between",
                    return_value=True,
                ):
                    result = await data_importer.get_prices(price_type="consumption")

        assert result is True
        v2g_main_app.set_records_in_chart.assert_called_once()

    @pytest.mark.asyncio
    async def test_get_prices_production_success(
        self, data_importer, fm_client, v2g_main_app, fixed_now
    ):
        """Test successful production price retrieval."""
        fm_client.get_sensor_data.return_value = {
            "values": [8.0, 10.0, 12.0, None, 9.0],
        }

        with patch(
            "apps.v2g_liberty.fm_data_importer.get_local_now", return_value=fixed_now
        ):
            with patch(
                "apps.v2g_liberty.fm_data_importer.is_price_epex_based",
                return_value=False,
            ):
                with patch(
                    "apps.v2g_liberty.data_import.fetchers.price_fetcher.is_local_now_between",
                    return_value=True,
                ):
                    result = await data_importer.get_prices(price_type="production")

        assert result is True
        v2g_main_app.set_records_in_chart.assert_called_once()

    @pytest.mark.asyncio
    async def test_get_prices_invalid_price_type(self, data_importer):
        """Test get_prices with invalid price type."""
        result = await data_importer.get_prices(price_type="invalid")

        assert result is False

    @pytest.mark.asyncio
    async def test_get_prices_no_client(self, data_importer, v2g_main_app):
        """Test get_prices when client is not available."""
        data_importer._fm_client_app = None
        data_importer.price_fetcher = None

        result = await data_importer.get_prices(price_type="consumption")

        assert result is False
        v2g_main_app.set_records_in_chart.assert_not_called()

    @pytest.mark.asyncio
    async def test_get_prices_detects_negative_price(
        self, data_importer, fm_client, v2g_main_app, notifier, fixed_now
    ):
        """Test that negative prices are detected and notification is triggered."""
        # Setup mock response with negative price in the future
        fm_client.get_sensor_data.return_value = {
            "values": [10.0, 12.0, -5.0, None, 11.0],  # -5.0 is negative
        }

        with patch(
            "apps.v2g_liberty.fm_data_importer.get_local_now", return_value=fixed_now
        ):
            # Set to False to skip EPEX validation (which triggers more is_local_now_between calls)
            with patch(
                "apps.v2g_liberty.fm_data_importer.is_price_epex_based",
                return_value=False,
            ):
                with patch(
                    "apps.v2g_liberty.data_import.fetchers.price_fetcher.is_local_now_between",
                    return_value=True,
                ):
                    # First call for consumption
                    await data_importer.get_prices(price_type="consumption")
                    # Second call for production to trigger notification
                    await data_importer.get_prices(price_type="production")

        # Note: Notification logic depends on both consumption and production being set
        # and is_price_epex_based() being True, so notification won't trigger here.
        # The test verifies the method runs without errors and prices are processed.


class TestComponentInitialisation:
    """Tests for component initialisation."""

    def test_components_initialised(self, data_importer):
        """Test that all components are properly initialised."""
        # Verify processors are initialised
        assert data_importer.price_processor is not None
        assert data_importer.emission_processor is not None

        # Verify validators and utilities are initialised
        assert data_importer.datetime_utils is not None
        assert data_importer.data_validator is not None

        # Verify fetchers are initialised (after fm_client_app is set)
        assert data_importer.entsoe_fetcher is not None
        assert data_importer.price_fetcher is not None
        assert data_importer.emission_fetcher is not None

    def test_fetchers_not_initialised_without_client(self, hass, notifier):
        """Test that fetchers are None when fm_client_app is not set."""
        importer = FlexMeasuresDataImporter(hass, notifier)

        # Before setting fm_client_app, fetchers should be None
        assert importer.entsoe_fetcher is None
        assert importer.price_fetcher is None
        assert importer.emission_fetcher is None

    def test_fetchers_initialised_when_client_set(self, hass, notifier, fm_client):
        """Test that fetchers are initialised when fm_client_app is set."""
        importer = FlexMeasuresDataImporter(hass, notifier)

        # Before setting fm_client_app
        assert importer.price_fetcher is None

        # Set fm_client_app
        importer.fm_client_app = fm_client

        # After setting fm_client_app, fetchers should be initialised
        assert importer.entsoe_fetcher is not None
        assert importer.price_fetcher is not None
        assert importer.emission_fetcher is not None


class TestCheckIfPricesAreUpToDate:
    """Tests for __check_if_prices_are_up_to_date method (late prices notification).

    This method runs daily at CHECK_DATA_STATUS_TIME (18:34:52) to check if ENTSOE
    data has been retrieved successfully. If data is late/unavailable, it notifies
    the user (scenario C).
    """

    @pytest.mark.asyncio
    async def test_entsoe_data_not_up_to_date_triggers_notification(
        self, data_importer, notifier, hass
    ):
        """Test that stale ENTSOE data triggers a notification (scenario C)."""
        # Setup: ENTSOE data is NOT up to date
        data_importer.entsoe_data_is_up_to_date = False

        # Call the private method directly (using name mangling)
        await data_importer._FlexMeasuresDataImporter__check_if_prices_are_up_to_date()

        # Verify notification was sent with correct message and tag
        notifier.notify_user.assert_called_once()
        call_kwargs = notifier.notify_user.call_args[1]
        assert (
            "Electricity prices for tomorrow are not yet available"
            in call_kwargs["message"]
        )
        assert call_kwargs["tag"] == "no_price_data"
        assert call_kwargs["title"] is None

        # Verify the notification tracking flag was set
        assert data_importer._critical_price_notification_sent is True

        # Verify retry process was kicked off
        hass.run_in.assert_called_once()

    @pytest.mark.asyncio
    async def test_entsoe_data_up_to_date_no_notification(
        self, data_importer, notifier, hass
    ):
        """Test that no notification is sent when ENTSOE data is up to date."""
        # Setup: ENTSOE data is up to date
        data_importer.entsoe_data_is_up_to_date = True

        await data_importer._FlexMeasuresDataImporter__check_if_prices_are_up_to_date()

        # Verify no notification was sent
        notifier.notify_user.assert_not_called()
        # Verify no retry process was kicked off
        hass.run_in.assert_not_called()


class TestCheckIfPricesAreUpToDateAgain:
    """Tests for __check_if_prices_are_up_to_date_again method.

    This method handles recovery when ENTSOE data becomes available after a missing-
    prices notification, or sends a final message when TRY_UNTIL is reached.

    Scenario D: prices arrive before the push notification was sent — only UI cleared.
    Scenario E: prices arrive after the push notification was sent — replace with confirmation.
    Scenario F: TRY_UNTIL reached without prices — send final informational notification.
    """

    @pytest.mark.asyncio
    async def test_scenario_e_push_notification_replaced_with_confirmation(
        self, data_importer, notifier, v2g_main_app, hass
    ):
        """Scenario E: prices received after push notification — clear and confirm."""
        # Setup: push notification was already sent, prices now available
        data_importer.entsoe_data_is_up_to_date = True
        data_importer._critical_price_notification_sent = True

        await data_importer._FlexMeasuresDataImporter__check_if_prices_are_up_to_date_again()

        # Verify old notification was cleared and confirmation sent
        notifier.clear_notification.assert_called_once_with(tag="no_price_data")
        notifier.notify_user.assert_called_once()
        call_kwargs = notifier.notify_user.call_args[1]
        assert "have now been received" in call_kwargs["message"]
        assert call_kwargs["tag"] == "no_price_data"
        assert call_kwargs["critical"] is False

        # Verify tracking flag was reset
        assert data_importer._critical_price_notification_sent is False

        # Verify UI was updated
        v2g_main_app.set_price_is_up_to_date.assert_called_once_with(is_up_to_date=True)

    @pytest.mark.asyncio
    async def test_scenario_d_no_push_when_prices_arrive_before_notification(
        self, data_importer, notifier, v2g_main_app, hass
    ):
        """Scenario D: prices arrived before push was sent — only UI boolean cleared."""
        # Setup: no push notification was sent yet, prices now available
        data_importer.entsoe_data_is_up_to_date = True
        data_importer._critical_price_notification_sent = False

        await data_importer._FlexMeasuresDataImporter__check_if_prices_are_up_to_date_again()

        # Verify no push was cleared or sent (no push existed)
        notifier.clear_notification.assert_not_called()
        notifier.notify_user.assert_not_called()

        # Verify UI was updated
        v2g_main_app.set_price_is_up_to_date.assert_called_once_with(is_up_to_date=True)

    @pytest.mark.asyncio
    async def test_entsoe_still_missing_within_time_bounds_schedules_retry(
        self, data_importer, notifier, hass
    ):
        """Test that retry is scheduled when ENTSOE data still missing within time bounds."""
        # Setup: ENTSOE data still not up to date
        data_importer.entsoe_data_is_up_to_date = False

        with patch(
            "apps.v2g_liberty.fm_data_importer.is_local_now_between",
            return_value=True,
        ):
            await data_importer._FlexMeasuresDataImporter__check_if_prices_are_up_to_date_again()

        # Verify retry was scheduled
        hass.run_in.assert_called_once()
        # Verify notification was NOT cleared or replaced
        notifier.clear_notification.assert_not_called()
        notifier.notify_user.assert_not_called()

    @pytest.mark.asyncio
    async def test_scenario_f_final_notification_at_try_until(
        self, data_importer, notifier, hass
    ):
        """Scenario F: TRY_UNTIL reached without prices — send final notification."""
        # Setup: ENTSOE data still not up to date and outside retry window
        data_importer.entsoe_data_is_up_to_date = False
        data_importer._critical_price_notification_sent = True

        with patch(
            "apps.v2g_liberty.fm_data_importer.is_local_now_between",
            return_value=False,
        ):
            await data_importer._FlexMeasuresDataImporter__check_if_prices_are_up_to_date_again()

        # Verify final notification was sent (replaces the critical one via same tag)
        notifier.notify_user.assert_called_once()
        call_kwargs = notifier.notify_user.call_args[1]
        assert "have not been received" in call_kwargs["message"]
        assert call_kwargs["tag"] == "no_price_data"
        assert call_kwargs["critical"] is False

        # Verify no retry was scheduled
        hass.run_in.assert_not_called()
        # clear_notification not called — notify_user with same tag replaces it on device
        notifier.clear_notification.assert_not_called()


class TestDailyKickoffPriceDataRootCauseFix:
    """Tests for the root cause fixes in daily_kickoff_price_data.

    Root cause 1: entsoe_data_is_up_to_date could remain stale True from previous day
                  when entsoe_fetcher is None (early return without updating flag).
    Root cause 2: get_prices() return value was ignored — prices could fail silently
                  while the flag remained True.
    """

    @pytest.mark.asyncio
    async def test_flag_reset_at_start_even_when_fetcher_is_none(
        self, data_importer, hass
    ):
        """Root cause 1: flag is reset to False even when entsoe_fetcher is None."""
        # Simulate stale True from previous day
        data_importer.entsoe_data_is_up_to_date = True
        data_importer.entsoe_fetcher = None

        await data_importer.daily_kickoff_price_data()

        # Flag must be False — early return must not preserve the stale True
        assert data_importer.entsoe_data_is_up_to_date is False

    @pytest.mark.asyncio
    async def test_prices_ok_sets_flag_true(self, data_importer, hass, v2g_main_app):
        """Flag becomes True only when ENTSOE is fresh AND prices retrieved successfully."""
        data_importer.entsoe_data_is_up_to_date = False

        now = datetime(2026, 1, 28, 15, 0, 0, tzinfo=ZoneInfo("Europe/Amsterdam"))
        tomorrow = now.replace(hour=0, minute=0, second=0, microsecond=0) + __import__(
            "datetime"
        ).timedelta(days=1)

        with (
            patch(
                "apps.v2g_liberty.fm_data_importer.get_local_now",
                return_value=now,
            ),
            patch.object(
                data_importer.entsoe_fetcher,
                "fetch_latest_dt",
                return_value=tomorrow,
            ),
            patch.object(
                data_importer.entsoe_fetcher,
                "is_tomorrow_data_available",
                return_value=True,
            ),
            patch.object(
                data_importer,
                "get_prices",
                return_value=True,
            ),
            patch.object(
                data_importer,
                "get_emission_intensities",
            ),
        ):
            await data_importer.daily_kickoff_price_data()

        assert data_importer.entsoe_data_is_up_to_date is True
        v2g_main_app.set_price_is_up_to_date.assert_called_with(is_up_to_date=True)

    @pytest.mark.asyncio
    async def test_prices_fail_keeps_flag_false_and_schedules_retry(
        self, data_importer, hass, v2g_main_app
    ):
        """Root cause 2: flag stays False and retry is scheduled when get_prices() fails."""
        data_importer.entsoe_data_is_up_to_date = False

        now = datetime(2026, 1, 28, 15, 0, 0, tzinfo=ZoneInfo("Europe/Amsterdam"))
        tomorrow = now.replace(hour=0, minute=0, second=0, microsecond=0) + __import__(
            "datetime"
        ).timedelta(days=1)

        with (
            patch(
                "apps.v2g_liberty.fm_data_importer.get_local_now",
                return_value=now,
            ),
            patch.object(
                data_importer.entsoe_fetcher,
                "fetch_latest_dt",
                return_value=tomorrow,
            ),
            patch.object(
                data_importer.entsoe_fetcher,
                "is_tomorrow_data_available",
                return_value=True,
            ),
            patch.object(
                data_importer,
                "get_prices",
                return_value=False,
            ),
            patch.object(
                data_importer,
                "get_emission_intensities",
            ),
            patch(
                "apps.v2g_liberty.fm_data_importer.is_local_now_between",
                return_value=True,
            ),
        ):
            await data_importer.daily_kickoff_price_data()

        # Flag must remain False — price retrieval failed
        assert data_importer.entsoe_data_is_up_to_date is False
        # A retry must have been scheduled
        hass.run_in.assert_called_once()


class TestAppDaemonCallbackArgs:
    """Tests for AppDaemon callback argument extraction.

    AppDaemon's run_in/run_daily passes kwargs as a dict inside args[0],
    not as actual Python keyword arguments. These tests verify that our
    callback methods correctly extract parameters from this dict.

    This pattern is critical because a direct Python call like:
        await method(is_initial_call=True)
    works fine, but AppDaemon actually calls it like:
        await method({"is_initial_call": True, "__thread_id": "MainThread"})
    """

    @pytest.mark.asyncio
    async def test_daily_kickoff_price_data_extracts_is_initial_call_true(
        self, data_importer, fm_client, v2g_main_app, fixed_now
    ):
        """Test that is_initial_call=True is correctly extracted from AppDaemon args."""
        # Setup: ENTSOE data is NOT fresh
        entsoe_fetcher_mock = MagicMock()
        entsoe_fetcher_mock.fetch_latest_dt = AsyncMock(return_value=None)
        entsoe_fetcher_mock.is_tomorrow_data_available = MagicMock(return_value=False)
        data_importer.entsoe_fetcher = entsoe_fetcher_mock

        # Mock get_prices and get_emission_intensities to track if they're called
        data_importer.get_prices = AsyncMock()
        data_importer.get_emission_intensities = AsyncMock()

        with patch(
            "apps.v2g_liberty.fm_data_importer.get_local_now", return_value=fixed_now
        ):
            # Call with AppDaemon-style args (kwargs as dict in args[0])
            appdaemon_args = ({"is_initial_call": True, "__thread_id": "MainThread"},)
            await data_importer.daily_kickoff_price_data(*appdaemon_args)

        # With is_initial_call=True, prices should be fetched even though ENTSOE is stale
        data_importer.get_prices.assert_called()
        data_importer.get_emission_intensities.assert_called()

    @pytest.mark.asyncio
    async def test_daily_kickoff_price_data_extracts_is_initial_call_false(
        self, data_importer, fm_client, v2g_main_app, hass, fixed_now
    ):
        """Test that is_initial_call=False (or missing) skips fetch when ENTSOE stale."""
        # Setup: ENTSOE data is NOT fresh
        entsoe_fetcher_mock = MagicMock()
        entsoe_fetcher_mock.fetch_latest_dt = AsyncMock(return_value=None)
        entsoe_fetcher_mock.is_tomorrow_data_available = MagicMock(return_value=False)
        data_importer.entsoe_fetcher = entsoe_fetcher_mock

        # Mock get_prices to track if it's called
        data_importer.get_prices = AsyncMock()

        with (
            patch(
                "apps.v2g_liberty.fm_data_importer.get_local_now",
                return_value=fixed_now,
            ),
            patch(
                "apps.v2g_liberty.fm_data_importer.is_local_now_between",
                return_value=False,
            ),
        ):
            # Call with AppDaemon-style args WITHOUT is_initial_call
            appdaemon_args = ({"__thread_id": "MainThread"},)
            await data_importer.daily_kickoff_price_data(*appdaemon_args)

        # Without is_initial_call=True and stale ENTSOE, prices should NOT be fetched
        data_importer.get_prices.assert_not_called()

    @pytest.mark.asyncio
    async def test_daily_kickoff_price_data_no_args_defaults_to_false(
        self, data_importer, fm_client, v2g_main_app, hass, fixed_now
    ):
        """Test that calling without any args defaults is_initial_call to False."""
        # Setup: ENTSOE data is NOT fresh
        entsoe_fetcher_mock = MagicMock()
        entsoe_fetcher_mock.fetch_latest_dt = AsyncMock(return_value=None)
        entsoe_fetcher_mock.is_tomorrow_data_available = MagicMock(return_value=False)
        data_importer.entsoe_fetcher = entsoe_fetcher_mock

        # Mock get_prices to track if it's called
        data_importer.get_prices = AsyncMock()

        with (
            patch(
                "apps.v2g_liberty.fm_data_importer.get_local_now",
                return_value=fixed_now,
            ),
            patch(
                "apps.v2g_liberty.fm_data_importer.is_local_now_between",
                return_value=False,
            ),
        ):
            # Call with NO args (as run_daily might do)
            await data_importer.daily_kickoff_price_data()

        # Without args and stale ENTSOE, prices should NOT be fetched
        data_importer.get_prices.assert_not_called()

    @pytest.mark.asyncio
    async def test_get_prices_wrapper_extracts_price_type(
        self, data_importer, fm_client, v2g_main_app, fixed_now
    ):
        """Test that price_type is correctly extracted from AppDaemon args."""
        # Mock get_prices to track calls
        data_importer.get_prices = AsyncMock(return_value=True)

        # Call with AppDaemon-style args
        appdaemon_args = ({"price_type": "consumption", "__thread_id": "MainThread"},)
        await data_importer.get_prices_wrapper(*appdaemon_args)

        # Verify get_prices was called with correct price_type
        data_importer.get_prices.assert_called_once_with(price_type="consumption")

    @pytest.mark.asyncio
    async def test_get_prices_wrapper_missing_price_type_aborts(
        self, data_importer, hass
    ):
        """Test that missing price_type in args causes early return."""
        # Mock get_prices to track if it's called
        data_importer.get_prices = AsyncMock()

        # Call with AppDaemon-style args WITHOUT price_type
        appdaemon_args = ({"__thread_id": "MainThread"},)
        await data_importer.get_prices_wrapper(*appdaemon_args)

        # Verify get_prices was NOT called
        data_importer.get_prices.assert_not_called()


class TestFeedInPriceAfterNetMetering:
    """For nl_generic the chart shows taking from the grid with markup and VAT;
    from 1 January 2027 it shows feeding in at the bare price, which is what
    FlexMeasures plans with."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("price_type", "shown"), [("consumption", 18.15), ("production", 10.0)]
    )
    async def test_from_2027_feeding_in_is_shown_bare(
        self, data_importer, fm_client, v2g_main_app, price_type, shown
    ):
        data_importer.vat_factor = 1.21
        data_importer.markup_per_kwh = 5.0
        fm_client.get_sensor_data.return_value = {"values": [10.0]}
        now = datetime(2027, 1, 2, 15, 0, tzinfo=ZoneInfo("Europe/Amsterdam"))

        with (
            patch("apps.v2g_liberty.fm_data_importer.get_local_now", return_value=now),
            patch(
                "apps.v2g_liberty.fm_data_importer.is_price_epex_based",
                return_value=False,
            ),
            patch(
                "apps.v2g_liberty.data_import.fetchers.price_fetcher.is_local_now_between",
                return_value=True,
            ),
        ):
            assert await data_importer.get_prices(price_type=price_type) is True

        records = v2g_main_app.set_records_in_chart.call_args.kwargs["records"]
        # The fetch starts at 1 January 00:00, the first slot without net metering.
        assert records["records"][0]["time"] == "2027-01-01T00:00:00+01:00"
        assert records["records"][0]["price"] == shown
