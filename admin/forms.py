"""Form Bootstrap untuk membuat dan mengedit pot serta perangkat."""

import math
import re

from django import forms
from django.utils import timezone

from .models import Device, Pot, PertumbuhanPot


class PertumbuhanPotForm(forms.ModelForm):
    tanggal = forms.DateField(
        initial=timezone.localdate,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
        error_messages={"required": "Tanggal pengukuran wajib diisi.", "invalid": "Masukkan tanggal yang valid."},
    )
    tinggi_cm = forms.FloatField(
        label="Tinggi tanaman (cm)", min_value=0,
        widget=forms.NumberInput(attrs={"step": "any"}),
        error_messages={
            "required": "Tinggi tanaman wajib diisi.",
            "invalid": "Tinggi tanaman harus berupa angka lebih dari 0 cm.",
            "min_value": "Tinggi tanaman harus berupa angka lebih dari 0 cm.",
        },
    )
    jumlah_batang = forms.IntegerField(
        label="Jumlah batang", min_value=1,
        error_messages={
            "required": "Jumlah batang wajib diisi.",
            "invalid": "Jumlah batang harus bilangan bulat minimal 1.",
            "min_value": "Jumlah batang harus bilangan bulat minimal 1.",
        },
    )

    class Meta:
        model = PertumbuhanPot
        fields = ["tanggal", "tinggi_cm", "jumlah_batang"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control"

    def clean_tinggi_cm(self):
        value = self.cleaned_data["tinggi_cm"]
        if not math.isfinite(value) or value <= 0:
            raise forms.ValidationError("Tinggi tanaman harus berupa angka lebih dari 0 cm.")
        return value

class DeviceForm(forms.ModelForm):
    class Meta:
        model = Device
        fields = ["device_id", "status_koneksi"]
        labels = {"device_id": "ID perangkat", "status_koneksi": "Status koneksi"}
        help_texts = {
            "device_id": "Gunakan ID yang sama dengan perangkat MQTT. ID tidak dapat diubah setelah disimpan.",
            "status_koneksi": "Status ini akan diperbarui otomatis saat pesan MQTT diterima.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            )
        if not self.instance._state.adding:
            self.fields["device_id"].disabled = True

    def clean_device_id(self):
        value = self.cleaned_data["device_id"]
        if self.instance._state.adding and not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise forms.ValidationError(
                "ID perangkat hanya boleh berisi huruf A–Z, angka, tanda hubung (-), dan garis bawah (_)."
            )
        return value


class PotForm(forms.ModelForm):
    class Meta:
        model = Pot
        fields = [
            "kode_pot",
            "jenis_tanaman",
            "tanggal_tanam",
            "fase_pertumbuhan",
            "device_terpasang",
            "keterangan",
        ]
        widgets = {
            "tanggal_tanam": forms.DateInput(attrs={"type": "date"}),
            "keterangan": forms.Textarea(attrs={"rows": 3}),
        }
        error_messages = {"kode_pot": {"required": "Kode pot wajib diisi."}}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            )
        self.fields["device_terpasang"].required = False
        self.original_pk = self.instance.pk if not self.instance._state.adding else None

    def clean_kode_pot(self):
        value = (self.cleaned_data.get("kode_pot") or "").strip()
        if not value:
            raise forms.ValidationError("Kode pot wajib diisi.")
        # Izinkan kode legacy berspasi hanya jika tetap memakai kode miliknya.
        if value != self.original_pk and not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise forms.ValidationError(
                "Kode pot hanya boleh berisi huruf A–Z, angka, tanda hubung (-), dan garis bawah (_); tanpa spasi atau garis miring (/)."
            )
        others = Pot.objects.filter(kode_pot__iexact=value)
        if self.original_pk is not None:
            others = others.exclude(pk=self.original_pk)
        if others.exists():
            raise forms.ValidationError("Kode pot sudah digunakan oleh pot lain (huruf besar/kecil dianggap sama).")
        return value
