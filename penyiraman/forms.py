from django import forms

from .protocol import (
    DURASI_POMPA_MAX,
    DURASI_POMPA_MIN,
    RENTANG_CONFIG,
    TARGET_SENSOR_RATA_RATA,
)


def _int_field(key, label, help_text=""):
    minimum, maksimum = RENTANG_CONFIG[key]
    return forms.IntegerField(
        label=label, min_value=minimum, max_value=maksimum,
        help_text=help_text or f"Rentang {minimum}-{maksimum}.",
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )


class KonfigurasiForm(forms.Form):
    """Parameter aturan penyiraman yang dijalankan firmware."""

    auto_mode = forms.BooleanField(
        label="Mode otomatis", required=False,
        help_text="Aktif: firmware menyiram sendiri berdasarkan ambang. Nonaktif: hanya lewat perintah.",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    target_sensor = forms.TypedChoiceField(
        label="Sensor acuan", coerce=int,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    soil_threshold = _int_field(
        "soil_threshold", "Ambang ADC tanah",
        "Siram jika ADC melampaui nilai ini (makin besar = makin kering). Rentang 0-1023.",
    )
    pulse_sec = _int_field("pulse_sec", "Durasi siram per siklus (detik)")
    rest_sec = _int_field("rest_sec", "Jeda antarsiklus (detik)")
    mqtt_interval_sec = _int_field("mqtt_interval_sec", "Interval telemetry (detik)")

    def __init__(self, *args, soil_addresses=(), **kwargs):
        super().__init__(*args, **kwargs)
        choices = [(TARGET_SENSOR_RATA_RATA, "Rata-rata semua sensor")]
        choices += [(addr, f"Soil address {addr}") for addr in sorted(set(soil_addresses))]
        self.fields["target_sensor"].choices = choices


class PompaForm(forms.Form):
    duration = forms.IntegerField(
        label="Durasi (detik)", min_value=DURASI_POMPA_MIN, max_value=DURASI_POMPA_MAX,
        initial=30, widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
