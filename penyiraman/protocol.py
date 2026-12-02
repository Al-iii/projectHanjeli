"""Kontrak MQTT control box (sumber: dokumen "Dokumentasi MQTT", mqtt.pdf).

Aturan penyiraman otomatis dijalankan firmware berdasarkan parameter
tersimpan (auto_mode, soil_threshold, pulse_sec, rest_sec, target_sensor).
Backend hanya membaca/mengubah parameter itu dan mengirim perintah pompa.
"""

BASE_TOPIC = "agriculture"

# Suffix topik relatif terhadap {base_topic}/{device_id}/
TOPIC_CONFIG = "config"              # Controller -> Broker (retain)
TOPIC_CONFIG_GET = "config/get"      # Cloud -> Controller
TOPIC_CONFIG_SET = "config/set"      # Cloud -> Controller (JSON parsial)
TOPIC_CONTROL_STATE = "control/state"  # Controller -> Broker (retain)
TOPIC_CONTROL_GET = "control/get"    # Cloud -> Controller
TOPIC_CONTROL_SET = "control/set"    # Cloud -> Controller

# Rentang nilai integer menurut tabel parameter di dokumen.
RENTANG_CONFIG = {
    "soil_threshold": (0, 1023),
    "pulse_sec": (1, 600),
    "rest_sec": (10, 360),
    "mqtt_interval_sec": (1, 3600),
}
TARGET_SENSOR_RATA_RATA = 0
TARGET_SENSOR_MIN, TARGET_SENSOR_MAX = 17, 80
KEY_CONFIG = ("target_sensor", "soil_threshold", "pulse_sec", "rest_sec", "auto_mode", "mqtt_interval_sec")
# Nilai default menurut tabel parameter dokumen.
DEFAULT_CONFIG = {
    "target_sensor": 0,
    "soil_threshold": 520,
    "pulse_sec": 60,
    "rest_sec": 180,
    "auto_mode": True,
    "mqtt_interval_sec": 5,
}

# Dokumen tidak menyebut batas duration PUMP_ON; disamakan dengan pulse_sec.
DURASI_POMPA_MIN, DURASI_POMPA_MAX = 1, 600


class PayloadTidakValid(ValueError):
    """Payload tidak sesuai kontrak MQTT perangkat."""


def topic(device_id, suffix):
    return f"{BASE_TOPIC}/{device_id}/{suffix}"


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def validasi_config(data, lengkap=False):
    """Validasi payload config dan kembalikan salinan yang bersih.

    `lengkap=False` menerima sebagian parameter (sesuai config/set).
    """
    if not isinstance(data, dict) or not data:
        raise PayloadTidakValid("Config harus berupa object JSON yang tidak kosong.")

    asing = set(data) - set(KEY_CONFIG)
    if asing:
        raise PayloadTidakValid(f"Parameter tidak dikenal: {', '.join(sorted(asing))}.")
    if lengkap:
        kurang = set(KEY_CONFIG) - set(data)
        if kurang:
            raise PayloadTidakValid(f"Parameter kurang: {', '.join(sorted(kurang))}.")

    bersih = {}
    for key, value in data.items():
        if key == "auto_mode":
            if not isinstance(value, bool):
                raise PayloadTidakValid("auto_mode harus boolean.")
        elif key == "target_sensor":
            if not _is_int(value) or not (
                value == TARGET_SENSOR_RATA_RATA or TARGET_SENSOR_MIN <= value <= TARGET_SENSOR_MAX
            ):
                raise PayloadTidakValid("target_sensor harus 0 atau 17-80.")
        else:
            minimum, maksimum = RENTANG_CONFIG[key]
            if not _is_int(value) or not minimum <= value <= maksimum:
                raise PayloadTidakValid(f"{key} harus bilangan bulat {minimum}-{maksimum}.")
        bersih[key] = value
    return bersih


def perintah_pompa_on(duration):
    if not _is_int(duration) or not DURASI_POMPA_MIN <= duration <= DURASI_POMPA_MAX:
        raise PayloadTidakValid(f"Durasi harus {DURASI_POMPA_MIN}-{DURASI_POMPA_MAX} detik.")
    return {"command": "PUMP_ON", "duration": duration}


def perintah_pompa_off():
    return {"command": "PUMP_OFF"}
