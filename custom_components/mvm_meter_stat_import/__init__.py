"""MVM smart meter statistics importer integration."""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from homeassistant.components import panel_custom, websocket_api
from homeassistant.components.http import StaticPathConfig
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
from homeassistant.helpers.typing import ConfigType
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

from .const import (
    CONF_DIRECTORY,
    CONF_ROLLOVER_DAY,
    CONF_ROLLOVER_MONTH,
    DATASET_DAILY,
    DIRECTION_NET,
    DOMAIN,
    PLATFORMS,
    SERIES_KEYS,
    STATISTIC_NAMES,
    UPDATE_INTERVAL,
)
from .importer import ReportData, ReportError, build_statistics, load_reports
from .websocket import websocket_api_history

_LOGGER = logging.getLogger(__name__)
MvmConfigEntry = ConfigEntry[DataUpdateCoordinator[ReportData]]
_PANEL_PATH = "mvm-power-history"
_PANEL_STATIC_PATH = f"/{DOMAIN}"
_PANEL_JS = Path(__file__).with_name("history-panel.js")


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the authenticated historical power panel."""
    hass.data.setdefault(DOMAIN, {})
    websocket_api.async_register_command(hass, websocket_api_history)
    await hass.http.async_register_static_paths(
        [StaticPathConfig(_PANEL_STATIC_PATH, str(_PANEL_JS), cache_headers=False)]
    )
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=_PANEL_PATH,
        webcomponent_name="mvm-power-history-panel",
        sidebar_title="Power history",
        sidebar_icon="mdi:chart-line",
        module_url=f"{_PANEL_STATIC_PATH}/history-panel.js",
        handle_safe_area=True,
    )
    return True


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

        if data.signature != self._signature:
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
            except (HomeAssistantError, ValueError) as err:
                _LOGGER.exception("Unable to import MVM meter statistics")
                raise UpdateFailed(
                    f"Unable to import meter statistics: {err}"
                ) from err

            self._signature = data.signature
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
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MvmConfigEntry) -> bool:
    """Unload the integration platforms."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return unloaded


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
            "export_price",
            "import_price_first_tier",
            "import_price_above_threshold",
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
