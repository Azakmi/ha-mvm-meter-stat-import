"""Tests for MVM import status, refresh, and diagnostics controls."""

from datetime import UTC, datetime
from decimal import Decimal
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from custom_components.mvm_meter_stat_import import (
    MvmMeterCoordinator,
    async_migrate_entry,
)
from custom_components.mvm_meter_stat_import.button import MvmRefreshButton
from custom_components.mvm_meter_stat_import.config_flow import ConfigFlow
from custom_components.mvm_meter_stat_import.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.mvm_meter_stat_import.importer import (
    MeterData,
    MeterReading,
    ReportData,
    ReportError,
    build_saldo_cost_statistics,
)
from custom_components.mvm_meter_stat_import.sensor import (
    MvmEnergySensor,
    MvmImportStatusSensor,
    MvmLastSuccessfulRefreshSensor,
    SENSORS,
)
from homeassistant.helpers.update_coordinator import UpdateFailed


class ImportControlsTests(unittest.IsolatedAsyncioTestCase):
    """Verify refresh state remains visible and diagnostics are safe."""

    def setUp(self) -> None:
        """Create a coordinator stand-in with a representative imported reading."""
        self.last_successful_refresh = datetime(2000, 1, 1, tzinfo=UTC)
        reading = MeterReading(
            timestamp=datetime(2026, 11, 12, 0, 0, tzinfo=UTC),
            value=987654.321,
            priority=(1, "private-report.csv", 2),
        )
        self.coordinator = Mock()
        self.coordinator.data = ReportData(
            meters={
                "private-meter-serial": MeterData(
                    meter_id="private-meter-serial",
                    series={
                        "daily_import": (reading,),
                        "daily_export": (),
                        "interval_import": (),
                        "interval_export": (),
                        "daily_net": (),
                    },
                )
            }
        )
        self.coordinator.last_update_success = True
        self.coordinator.last_successful_refresh = self.last_successful_refresh
        self.coordinator.async_add_listener.return_value = lambda: None
        self.status = MvmImportStatusSensor(self.coordinator, "private-meter-serial")
        self.last_success = MvmLastSuccessfulRefreshSensor(
            self.coordinator, "private-meter-serial"
        )

    def test_status_tracks_failure_and_recovery(self) -> None:
        """Status sensors show failed refreshes without losing the last success."""
        self.assertTrue(self.status.available)
        self.assertEqual(self.status.native_value, "Success")
        self.assertEqual(
            self.status.extra_state_attributes["reading_counts"]["daily_import"], 1
        )

        self.coordinator.last_update_success = False
        self.assertTrue(self.status.available)
        self.assertTrue(self.last_success.available)
        self.assertEqual(self.status.native_value, "Failed")
        self.assertEqual(self.last_success.native_value, self.last_successful_refresh)

        self.coordinator.last_update_success = True
        self.coordinator.last_successful_refresh = datetime(
            2026, 11, 13, 19, 15, tzinfo=UTC
        )
        self.assertEqual(self.status.native_value, "Success")
        self.assertEqual(
            self.last_success.native_value,
            datetime(2026, 11, 13, 19, 15, tzinfo=UTC),
        )

    def test_removed_meter_remains_safe_in_status_entities(self) -> None:
        """A missing meter's entities do not break other folder refreshes."""
        self.coordinator.data = ReportData(meters={})

        sensor = MvmEnergySensor(self.coordinator, SENSORS[0], "private-meter-serial")

        self.assertFalse(sensor.available)
        self.assertIsNone(sensor.native_value)
        self.assertTrue(self.status.available)
        self.assertFalse(self.status.extra_state_attributes["meter_present"])

    async def test_coordinator_refresh_timestamp_survives_failure_and_recovers(
        self,
    ) -> None:
        """Only successful report loads update the last-success timestamp."""
        meter = MeterData(
            meter_id="private-meter-serial",
            series={
                key: () for key in self.coordinator.data.meters[
                    "private-meter-serial"
                ].series
            },
        )
        data = ReportData(meters={meter.meter_id: meter})
        coordinator = object.__new__(MvmMeterCoordinator)
        coordinator.hass = SimpleNamespace(
            config=SimpleNamespace(time_zone="UTC", currency="USD"),
            async_add_executor_job=AsyncMock(return_value=data)
        )
        coordinator.entry = SimpleNamespace(data={"directory": "/private"})
        coordinator.entry.options = {}
        coordinator._signature = data.signature
        coordinator.last_successful_refresh = self.last_successful_refresh

        await coordinator._async_update_data()
        first_success = coordinator.last_successful_refresh
        self.assertGreater(first_success, self.last_successful_refresh)

        coordinator.hass.async_add_executor_job.side_effect = ReportError("bad report")
        with self.assertRaises(UpdateFailed):
            await coordinator._async_update_data()
        self.assertEqual(coordinator.last_successful_refresh, first_success)

        coordinator.hass.async_add_executor_job.side_effect = None
        coordinator.hass.async_add_executor_job.return_value = data
        await coordinator._async_update_data()
        self.assertGreater(coordinator.last_successful_refresh, first_success)

    async def test_statistics_are_imported_with_meter_specific_ids(self) -> None:
        """Energy and cost statistics have meter-specific IDs and currency."""
        readings = {
            "meter-1": MeterReading(
                datetime(2026, 11, 12, tzinfo=UTC),
                Decimal("10"),
                (1, "one.csv", 2),
            ),
            "meter-2": MeterReading(
                datetime(2026, 11, 12, tzinfo=UTC),
                Decimal("-100"),
                (1, "two.csv", 2),
            ),
        }
        data = ReportData(
            meters={
                meter_id: MeterData(
                    meter_id=meter_id,
                    series={
                        "daily_import": (reading,) if meter_id == "meter-1" else (),
                        "daily_export": (),
                        "interval_import": (),
                        "interval_export": (),
                        "daily_net": (reading,),
                    },
                )
                for meter_id, reading in readings.items()
            }
        )
        coordinator = object.__new__(MvmMeterCoordinator)
        coordinator.hass = SimpleNamespace(
            config=SimpleNamespace(time_zone="UTC", currency="EUR"),
            async_add_executor_job=AsyncMock(return_value=data),
        )
        coordinator.entry = SimpleNamespace(data={"directory": "/private"})
        coordinator.entry.options = {
            "export_price": 0.05,
            "import_price_first_tier": 0.2,
            "import_price_above_threshold": 0.3,
        }
        coordinator._signature = None
        coordinator.last_successful_refresh = None

        with patch(
            "custom_components.mvm_meter_stat_import.async_add_external_statistics"
        ) as add_statistics:
            await coordinator._async_update_data()

        statistics = {
            call.args[1]["statistic_id"]: (
                call.args[1],
                call.args[2][0]["state"],
            )
            for call in add_statistics.call_args_list
        }
        self.assertEqual(
            {stat_id: item[1] for stat_id, item in statistics.items()},
            {
                "mvm_meter_stat_import:meter-1_daily_import": 10.0,
                "mvm_meter_stat_import:meter-1_daily_net": 10.0,
                "mvm_meter_stat_import:meter-2_daily_net": -100.0,
                "mvm_meter_stat_import:meter-1_yearly_import_cost": 2.0,
                "mvm_meter_stat_import:meter-1_yearly_export_compensation": 0.0,
                "mvm_meter_stat_import:meter-2_yearly_import_cost": 0.0,
                "mvm_meter_stat_import:meter-2_yearly_export_compensation": 5.0,
            },
        )
        for statistic_id in (
            "mvm_meter_stat_import:meter-1_yearly_import_cost",
            "mvm_meter_stat_import:meter-1_yearly_export_compensation",
            "mvm_meter_stat_import:meter-2_yearly_import_cost",
            "mvm_meter_stat_import:meter-2_yearly_export_compensation",
        ):
            metadata = statistics[statistic_id][0]
            self.assertEqual(metadata["unit_of_measurement"], "EUR")
            self.assertIsNone(metadata["unit_class"])
            self.assertTrue(metadata["has_sum"])

    async def test_existing_entry_migrates_to_folder_uniqueness(self) -> None:
        """One-meter entries retain their data while uniqueness moves to folder."""
        entry = SimpleNamespace(
            version=1,
            entry_id="entry-1",
            data={"directory": "/private/reports"},
            options={
                "monthly_fixed_cost": 12,
                "currency": "EUR",
                "export_price": 0.05,
            },
        )
        update_entry = Mock()
        registry = Mock()
        legacy_entity = SimpleNamespace(
            unique_id="meter-1_estimated_yearly_electricity_bill",
            entity_id="sensor.estimated_bill",
        )
        retained_entity = SimpleNamespace(
            unique_id="meter-1_daily_import",
            entity_id="sensor.daily_import",
        )
        hass = SimpleNamespace(
            config_entries=SimpleNamespace(async_update_entry=update_entry)
        )

        with (
            patch(
                "custom_components.mvm_meter_stat_import.er.async_get",
                return_value=registry,
            ),
            patch(
                "custom_components.mvm_meter_stat_import.er."
                "async_entries_for_config_entry",
                return_value=[legacy_entity, retained_entity],
            ),
        ):
            self.assertTrue(await async_migrate_entry(hass, entry))

        self.assertEqual(update_entry.call_count, 2)
        self.assertEqual(
            update_entry.call_args_list[0].kwargs,
            {
                "unique_id": "/private/reports",
                "title": "MVM reports (reports)",
                "version": 2,
            },
        )
        self.assertEqual(
            update_entry.call_args_list[1].kwargs,
            {
                "options": {"export_price": 0.05},
                "version": 3,
            },
        )
        registry.async_remove.assert_called_once_with("sensor.estimated_bill")

    def test_meter_entities_use_separate_devices_and_stable_ids(self) -> None:
        """Each meter's entities remain attached to its own device."""
        other_meter = MeterData(
            meter_id="other-meter",
            series={key: () for key in self.coordinator.data.meters[
                "private-meter-serial"
            ].series},
        )
        self.coordinator.data = ReportData(
            meters={
                **self.coordinator.data.meters,
                other_meter.meter_id: other_meter,
            }
        )

        first = MvmEnergySensor(self.coordinator, SENSORS[0], "private-meter-serial")
        second = MvmEnergySensor(self.coordinator, SENSORS[0], "other-meter")

        self.assertEqual(first.unique_id, "private-meter-serial_daily_import")
        self.assertEqual(second.unique_id, "other-meter_daily_import")
        self.assertNotEqual(
            first.device_info["identifiers"], second.device_info["identifiers"]
        )

    async def test_refresh_button_requests_coordinator_refresh(self) -> None:
        """The button requests an immediate coordinator refresh."""
        self.coordinator.async_request_refresh = AsyncMock()
        button = MvmRefreshButton(self.coordinator, "private-meter-serial")

        await button.async_press()

        self.coordinator.async_request_refresh.assert_awaited_once_with()
        self.coordinator.last_update_success = False
        self.assertTrue(button.available)

    async def test_diagnostics_omit_sensitive_configuration_and_reports(self) -> None:
        """Diagnostics include useful health data but no identifying content."""
        entry = SimpleNamespace(
            runtime_data=self.coordinator,
            version=1,
            state=SimpleNamespace(value="loaded"),
            data={
                "directory": "/private/config/mvm-reports",
                "rollover_month": 1,
                "rollover_day": 1,
            },
            title="private-meter-serial",
        )

        diagnostics = await async_get_config_entry_diagnostics(None, entry)
        serialized = json.dumps(diagnostics, default=str)

        self.assertTrue(diagnostics["import"]["last_refresh_succeeded"])
        self.assertEqual(diagnostics["import"]["reading_counts"]["daily_import"], 1)
        self.assertNotIn("private-meter-serial", serialized)
        self.assertNotIn("/private/config/mvm-reports", serialized)
        self.assertNotIn("private-report.csv", serialized)
        self.assertNotIn("987654.321", serialized)


class SaldoCostStatisticsTests(unittest.IsolatedAsyncioTestCase):
    """Verify cost statistics follow the signed yearly saldo."""

    async def test_missing_saldo_produces_no_cost_statistics(self) -> None:
        self.assertEqual(
            build_saldo_cost_statistics(
                (),
                export_price=Decimal("0.05"),
                import_price_first_tier=Decimal("0.2"),
                import_price_above_threshold=Decimal("0.3"),
            ),
            ([], []),
        )

    async def test_rates_are_stored_without_currency_or_fixed_cost(self) -> None:
        flow = ConfigFlow.async_get_options_flow(None)
        flow.async_create_entry = Mock(return_value={"type": "create_entry"})
        values = {
            "export_price": 0.05,
            "import_price_first_tier": 0.2,
            "import_price_above_threshold": 0.3,
        }

        result = await flow.async_step_init(values)

        self.assertEqual(result, {"type": "create_entry"})
        flow.async_create_entry.assert_called_once_with(
            title="",
            data=values,
        )

    async def test_costs_follow_signed_balance_tiers_and_zero_crossing(self) -> None:
        readings = tuple(
            MeterReading(
                datetime(2026, 1, day, tzinfo=UTC),
                value,
                (1, "report.csv", day),
            )
            for day, value in (
                (1, Decimal("1000")),
                (2, Decimal("2523")),
                (3, Decimal("3000")),
                (4, Decimal("-3000")),
            )
        )

        import_cost, compensation = build_saldo_cost_statistics(
            readings,
            export_price=Decimal("0.05"),
            import_price_first_tier=Decimal("0.2"),
            import_price_above_threshold=Decimal("0.3"),
        )

        self.assertEqual(
            [point["state"] for point in import_cost],
            [200, 504.6, 647.7, 0],
        )
        self.assertEqual(
            [point["sum"] for point in import_cost],
            [200, 504.6, 647.7, 0],
        )
        self.assertEqual(
            [point["state"] for point in compensation],
            [0, 0, 0, 150],
        )
        self.assertEqual([point["sum"] for point in compensation], [0, 0, 0, 150])

    async def test_balance_crossing_and_rollover_keep_energy_totals_correct(self) -> None:
        readings = tuple(
            MeterReading(
                datetime.fromisoformat(timestamp).replace(tzinfo=UTC),
                Decimal(value),
                (1, "report.csv", index),
            )
            for index, (timestamp, value) in enumerate(
                (
                    ("2025-05-14", "1000"),
                    ("2025-05-15", "1500"),
                    ("2026-05-14", "2000"),
                    ("2026-05-15", "-100"),
                    ("2026-05-16", "100"),
                ),
                1,
            )
        )

        import_cost, compensation = build_saldo_cost_statistics(
            readings,
            export_price=Decimal("0.05"),
            import_price_first_tier=Decimal("0.2"),
            import_price_above_threshold=Decimal("0.3"),
            rollover_month=5,
            rollover_day=15,
        )

        self.assertEqual(
            [point["sum"] for point in import_cost],
            [200, 500, 600, 600, 620],
        )
        self.assertEqual(
            [point["sum"] for point in compensation],
            [0, 0, 0, 5, 0],
        )
        changes = [
            (import_cost[index]["sum"] - import_cost[index - 1]["sum"])
            - (
                compensation[index]["sum"]
                - compensation[index - 1]["sum"]
            )
            for index in range(1, len(readings))
        ]
        self.assertEqual(changes, [300, 100, -5, 25])

    async def test_report_correction_recalculates_later_cost_statistics(self) -> None:
        def stats_for(second_balance: str) -> list[dict[str, datetime | float]]:
            readings = (
                MeterReading(
                    datetime(2026, 1, 1, tzinfo=UTC),
                    Decimal("1000"),
                    (1, "report.csv", 1),
                ),
                MeterReading(
                    datetime(2026, 1, 2, tzinfo=UTC),
                    Decimal(second_balance),
                    (2, "corrected.csv", 2),
                ),
            )
            import_cost, _ = build_saldo_cost_statistics(
                readings,
                export_price=Decimal("0.05"),
                import_price_first_tier=Decimal("0.2"),
                import_price_above_threshold=Decimal("0.3"),
            )
            return import_cost

        self.assertEqual([point["sum"] for point in stats_for("1500")], [200, 300])
        self.assertEqual([point["sum"] for point in stats_for("1200")], [200, 240])


if __name__ == "__main__":
    unittest.main()
