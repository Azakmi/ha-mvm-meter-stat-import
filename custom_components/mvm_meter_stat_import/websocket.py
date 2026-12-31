"""Authenticated WebSocket API for historical interval power."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN
from .importer import build_interval_power_history

if TYPE_CHECKING:
    from . import MvmMeterCoordinator


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/history",
        vol.Optional("meter_key"): str,
        vol.Optional("start"): str,
        vol.Optional("end"): str,
    }
)
@callback
def websocket_api_history(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict,
) -> None:
    """Return available meters or their reconciled 15-minute power history."""
    coordinators: dict[str, MvmMeterCoordinator] = hass.data.get(DOMAIN, {})
    if "meter_key" not in msg:
        connection.send_result(
            msg["id"],
            {"meters": _available_meters(coordinators)},
        )
        return

    start, end = _parse_date_range(connection, msg)
    if (start is None and "start" in msg) or (end is None and "end" in msg):
        return
    if start is not None and end is not None and start >= end:
        connection.send_error(
            msg["id"],
            "invalid_format",
            "The start date must not be after the end date.",
        )
        return

    for entry_id, coordinator in coordinators.items():
        for meter_id, meter in coordinator.data.meters.items():
            if msg["meter_key"] != f"{entry_id}:{meter_id}":
                continue
            imported = meter.series["interval_import"]
            exported = meter.series["interval_export"]
            if start is not None:
                imported = tuple(
                    reading
                    for reading in imported
                    if reading.timestamp.astimezone(UTC) >= start
                )
                exported = tuple(
                    reading
                    for reading in exported
                    if reading.timestamp.astimezone(UTC) >= start
                )
            if end is not None:
                imported = tuple(
                    reading
                    for reading in imported
                    if reading.timestamp.astimezone(UTC) < end
                )
                exported = tuple(
                    reading
                    for reading in exported
                    if reading.timestamp.astimezone(UTC) < end
                )
            connection.send_result(
                msg["id"],
                {
                    "meter_id": meter_id,
                    "points": build_interval_power_history(imported, exported),
                },
            )
            return

    connection.send_error(msg["id"], "not_found", "The selected meter is unavailable.")


@callback
def _parse_date_range(
    connection: websocket_api.ActiveConnection, msg: dict
) -> tuple[datetime | None, datetime | None]:
    """Parse inclusive UTC date filters as half-open datetime bounds."""
    start: datetime | None = None
    end: datetime | None = None
    try:
        if "start" in msg:
            start_date = date.fromisoformat(msg["start"])
            if start_date.isoformat() != msg["start"]:
                raise ValueError
            start = datetime.combine(start_date, time.min, UTC)
        if "end" in msg:
            end_date = date.fromisoformat(msg["end"])
            if end_date.isoformat() != msg["end"]:
                raise ValueError
            end = datetime.combine(end_date + timedelta(days=1), time.min, UTC)
    except ValueError:
        connection.send_error(
            msg["id"], "invalid_format", "Dates must use the YYYY-MM-DD format."
        )
        return None, None
    return start, end


@callback
def _available_meters(
    coordinators: dict[str, MvmMeterCoordinator],
) -> list[dict[str, str | None]]:
    """Summarize meters with interval history for the panel's selector."""
    meters: list[dict[str, str | None]] = []
    for entry_id, coordinator in coordinators.items():
        for meter_id, meter in coordinator.data.meters.items():
            readings = (
                *meter.series["interval_import"],
                *meter.series["interval_export"],
            )
            ordered = sorted(
                reading.timestamp.astimezone(UTC) for reading in readings
            )
            meters.append(
                {
                    "key": f"{entry_id}:{meter_id}",
                    "meter_id": meter_id,
                    "first": ordered[0].isoformat() if ordered else None,
                    "last": ordered[-1].isoformat() if ordered else None,
                }
            )
    return meters
