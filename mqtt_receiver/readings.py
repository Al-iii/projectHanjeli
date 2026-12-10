"""Pembacaan tiga sensor tanah dari payload MQTT yang tersimpan di Telemetry."""

import math

# (nomor sensor di tampilan, alamat node pada raw_payload["soil"]["nodes"])
SOIL_SENSORS = ((1, 17), (2, 18), (3, 19))


def _nodes(telemetry):
    raw = getattr(telemetry, "raw_payload", None)
    soil = raw.get("soil") if isinstance(raw, dict) else None
    nodes = soil.get("nodes") if isinstance(soil, dict) else None
    return nodes if isinstance(nodes, list) else None


def has_soil_nodes(telemetry):
    return _nodes(telemetry) is not None


def _valid_adc(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )


def soil_readings(telemetry):
    """{nomor sensor: ADC atau None}. Node offline / tidak ada / tidak valid -> None."""
    by_address = {
        node.get("address"): node
        for node in (_nodes(telemetry) or [])
        if isinstance(node, dict)
    }
    values = {}
    for number, address in SOIL_SENSORS:
        node = by_address.get(address)
        adc = node.get("adc") if node and node.get("online") is not False else None
        values[number] = adc if _valid_adc(adc) else None
    return values


def soil_average(readings):
    """Rata-rata hanya jika KETIGA sensor valid; selain itu None (tidak menyesatkan)."""
    values = list(readings.values())
    if len(values) != len(SOIL_SENSORS) or any(v is None for v in values):
        return None
    return round(sum(values) / len(values), 1)
