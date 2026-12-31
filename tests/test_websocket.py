"""Tests for the historical power WebSocket API."""

import unittest
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from custom_components.mvm_meter_stat_import import async_setup
from custom_components.mvm_meter_stat_import.const import DOMAIN
from custom_components.mvm_meter_stat_import.importer import MeterData, MeterReading
from custom_components.mvm_meter_stat_import.websocket import websocket_api_history


class HistoricalPowerWebSocketTests(unittest.IsolatedAsyncioTestCase):
    """Verify authenticated panel requests return reconciled interval data."""

    def setUp(self) -> None:
        """Create a coordinator with readings on either side of a date boundary."""
        readings = {
            "interval_import": (
                MeterReading(
                    datetime(2026, 10, 31, 23, 45, tzinfo=UTC),
                    Decimal("0.1"),
                    (1, "report.csv", 2),
                ),
                MeterReading(
                    datetime(2026, 11, 1, 0, 0, tzinfo=UTC),
                    Decimal("0.2"),
                    (1, "report.csv", 3),
                ),
            ),
            "interval_export": (
                MeterReading(
                    datetime(2026, 11, 1, 0, 0, tzinfo=UTC),
                    Decimal("0.05"),
                    (1, "report.csv", 4),
                ),
            ),
        }
        series = {
            "daily_import": (),
            "daily_export": (),
            **readings,
            "daily_net": (),
        }
        coordinator = SimpleNamespace(
            data=SimpleNamespace(
                meters={
                    "meter-1": MeterData(meter_id="meter-1", series=series),
                }
            )
        )
        self.hass = SimpleNamespace(
            data={DOMAIN: {"entry-1": coordinator}},
        )
        self.connection = Mock()

    def test_meter_list_includes_interval_coverage(self) -> None:
        """The selector gets UTC coverage bounds for each configured meter."""
        websocket_api_history(
            self.hass,
            self.connection,
            {"id": 1, "type": f"{DOMAIN}/history"},
        )

        self.connection.send_result.assert_called_once_with(
            1,
            {
                "meters": [
                    {
                        "key": "entry-1:meter-1",
                        "meter_id": "meter-1",
                        "first": "2026-10-31T23:45:00+00:00",
                        "last": "2026-11-01T00:00:00+00:00",
                    }
                ]
            },
        )

    def test_history_filters_dates_and_keeps_directions_separate(self) -> None:
        """Date filters use inclusive UTC dates and return average kW."""
        websocket_api_history(
            self.hass,
            self.connection,
            {
                "id": 2,
                "type": f"{DOMAIN}/history",
                "meter_key": "entry-1:meter-1",
                "start": "2026-11-01",
                "end": "2026-11-01",
            },
        )

        self.connection.send_result.assert_called_once_with(
            2,
            {
                "meter_id": "meter-1",
                "points": [
                    {
                        "timestamp": "2026-11-01T00:00:00+00:00",
                        "import_kw": 0.8,
                        "export_kw": 0.2,
                    }
                ],
            },
        )

    def test_invalid_date_range_returns_websocket_error(self) -> None:
        """Malformed filters fail explicitly instead of returning empty data."""
        websocket_api_history(
            self.hass,
            self.connection,
            {
                "id": 3,
                "type": f"{DOMAIN}/history",
                "meter_key": "entry-1:meter-1",
                "start": "invalid",
            },
        )

        self.connection.send_error.assert_called_once_with(
            3, "invalid_format", "Dates must use the YYYY-MM-DD format."
        )

    async def test_setup_registers_panel_static_file_and_command(self) -> None:
        """Integration setup exposes the panel and its authenticated API."""
        self.hass.http = SimpleNamespace(async_register_static_paths=AsyncMock())
        with (
            patch(
                "custom_components.mvm_meter_stat_import.websocket_api."
                "async_register_command"
            ) as register_command,
            patch(
                "custom_components.mvm_meter_stat_import.panel_custom."
                "async_register_panel",
                new_callable=AsyncMock,
            ) as register_panel,
        ):
            self.assertTrue(await async_setup(self.hass, {}))

        register_command.assert_called_once()
        self.hass.http.async_register_static_paths.assert_awaited_once()
        config = self.hass.http.async_register_static_paths.await_args.args[0][0]
        self.assertFalse(config.cache_headers)
        register_panel.assert_awaited_once_with(
            self.hass,
            frontend_url_path="mvm-power-history",
            webcomponent_name="mvm-power-history-panel",
            sidebar_title="Power history",
            sidebar_icon="mdi:chart-line",
            module_url=f"/{DOMAIN}/history-panel.js",
            handle_safe_area=True,
        )
