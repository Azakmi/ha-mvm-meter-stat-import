"""MVM smart meter statistics importer integration."""

from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from homeassistant.components.recorder.models import (
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import async_add_external_statistics
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

from .const import (
    CONF_DIRECTORY,
    CONF_EXPORT_PRICE,
    CONF_IMPORT_PRICE_ABOVE_THRESHOLD,
    CONF_IMPORT_PRICE_FIRST_TIER,
    CONF_ROLLOVER_DAY,
    CONF_ROLLOVER_MONTH,
    COST_STATISTIC_NAMES,
    DATASET_DAILY,
    DIRECTION_NET,
    DOMAIN,
    PLATFORMS,
    SERIES_KEYS,
    STATISTIC_NAMES,
    UPDATE_INTERVAL,
)
from .importer import (
    ReportData,
    ReportError,
    build_saldo_cost_statistics,
    build_statistics,
    load_reports,
)

_LOGGER = logging.getLogger(__name__)
MvmConfigEntry = ConfigEntry[DataUpdateCoordinator[ReportData]]


class MvmMeterCoordinator(DataUpdateCoordinator[ReportData]):
    """Load reports and refresh the imported long-term statistics."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.entry = entry
        self._signature: tuple | None = None
        self.last_successful_refresh: datetime | None = None

    async def _async_update_data(self) -> ReportData:
        """Read reports and replace statistics only when their data changes."""
        try:
            data = await self.hass.async_add_executor_job(
                load_reports,
                Path(self.entry.data[CONF_DIRECTORY]),
                self.hass.config.time_zone,
            )
        except ReportError as err:
            raise UpdateFailed(str(err)) from err

        try:
            tariff_values = _tariff_values(self.entry.options)
        except ValueError as err:
            raise UpdateFailed(str(err)) from err
        signature = (
            data.signature,
            tariff_values,
            self.hass.config.currency,
        )
        if signature != self._signature:
            try:
                for meter in data.meters.values():
                    for key in SERIES_KEYS:
                        readings = meter.series[key]
                        if not readings:
                            continue
                        metadata: StatisticMetaData = {
                            "mean_type": StatisticMeanType.NONE,
                            "has_sum": True,
                            "name": f"{meter.meter_id} {STATISTIC_NAMES[key]}",
                            "source": DOMAIN,
                            "statistic_id": f"{DOMAIN}:{meter.meter_id}_{key}",
                            "unit_class": EnergyConverter.UNIT_CLASS,
                            "unit_of_measurement": UnitOfEnergy.KILO_WATT_HOUR,
                        }
                        async_add_external_statistics(
                            self.hass,
                            metadata,
                            build_statistics(
                                readings,
                                cumulative_register=key.startswith(DATASET_DAILY),
                                signed_register=key == f"{DATASET_DAILY}_{DIRECTION_NET}",
                                rollover_month=self.entry.data.get(CONF_ROLLOVER_MONTH),
                                rollover_day=self.entry.data.get(CONF_ROLLOVER_DAY),
                            ),
                        )
                    if tariff_values is not None:
                        import_cost, export_compensation = (
                            build_saldo_cost_statistics(
                                meter.series[f"{DATASET_DAILY}_{DIRECTION_NET}"],
                                **tariff_values,
                                rollover_month=self.entry.data.get(
                                    CONF_ROLLOVER_MONTH
                                ),
                                rollover_day=self.entry.data.get(CONF_ROLLOVER_DAY),
                            )
                        )
                        for key, statistics in zip(
                            COST_STATISTIC_NAMES,
                            (import_cost, export_compensation),
                            strict=True,
                        ):
                            if not statistics:
                                continue
                            metadata: StatisticMetaData = {
                                "mean_type": StatisticMeanType.NONE,
                                "has_sum": True,
                                "name": (
                                    f"{meter.meter_id} "
                                    f"{COST_STATISTIC_NAMES[key]}"
                                ),
                                "source": DOMAIN,
                                "statistic_id": f"{DOMAIN}:{meter.meter_id}_{key}",
                                "unit_class": None,
                                "unit_of_measurement": self.hass.config.currency,
                            }
                            async_add_external_statistics(
                                self.hass,
                                metadata,
                                statistics,
                            )
            except (HomeAssistantError, ValueError) as err:
                _LOGGER.exception("Unable to import MVM meter statistics")
                raise UpdateFailed(
                    f"Unable to import meter statistics: {err}"
                ) from err

            self._signature = signature
        self.last_successful_refresh = dt_util.utcnow()
        return data


async def async_setup_entry(hass: HomeAssistant, entry: MvmConfigEntry) -> bool:
    """Set up the MVM smart meter statistics importer."""
    coordinator = MvmMeterCoordinator(hass, entry)
    try:
        await coordinator.async_config_entry_first_refresh()
    except UpdateFailed as err:
        raise ConfigEntryNotReady(str(err)) from err

    entry.runtime_data = coordinator
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MvmConfigEntry) -> bool:
    """Unload the integration platforms."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_reload_entry(hass: HomeAssistant, entry: MvmConfigEntry) -> None:
    """Reload tariff settings after the options flow updates them."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_migrate_entry(
    hass: HomeAssistant, entry: ConfigEntry[DataUpdateCoordinator[ReportData]]
) -> bool:
    """Migrate entries and remove the obsolete standalone bill estimate."""
    if entry.version != 1:
        if entry.version != 2:
            return False
    else:
        directory = Path(entry.data[CONF_DIRECTORY]).expanduser().resolve()
        hass.config_entries.async_update_entry(
            entry,
            unique_id=directory.as_posix(),
            title=f"MVM reports ({directory.name})",
            version=2,
        )

    options = {
        key: value
        for key, value in entry.options.items()
        if key
        not in {
            "monthly_fixed_cost",
            "currency",
        }
    }
    registry = er.async_get(hass)
    for registry_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if registry_entry.unique_id.endswith("_estimated_yearly_electricity_bill"):
            registry.async_remove(registry_entry.entity_id)
    hass.config_entries.async_update_entry(
        entry,
        options=options,
        version=3,
    )
    return True


def _tariff_values(options: dict[str, Any]) -> dict[str, Decimal] | None:
    """Return configured non-negative saldo tariff rates, if all are present."""
    keys = (
        CONF_EXPORT_PRICE,
        CONF_IMPORT_PRICE_FIRST_TIER,
        CONF_IMPORT_PRICE_ABOVE_THRESHOLD,
    )
    if not all(key in options for key in keys):
        return None
    try:
        values = {key: Decimal(str(options[key])) for key in keys}
    except (InvalidOperation, TypeError, ValueError) as err:
        raise ValueError("Invalid MVM saldo tariff rates") from err
    if any(not value.is_finite() or value < 0 for value in values.values()):
        raise ValueError("MVM saldo tariff rates must be finite and non-negative")
    return {
        "export_price": values[CONF_EXPORT_PRICE],
        "import_price_first_tier": values[CONF_IMPORT_PRICE_FIRST_TIER],
        "import_price_above_threshold": values[CONF_IMPORT_PRICE_ABOVE_THRESHOLD],
    }
