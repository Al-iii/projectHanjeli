"""Form Bootstrap untuk membuat dan mengedit pot serta perangkat."""

import re

from django import forms

from .models import Device, Pot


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

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            )
        self.fields["device_terpasang"].required = False
        if not self.instance._state.adding:
            # Kode pot adalah primary key, sehingga tidak diubah saat edit.
            self.fields["kode_pot"].disabled = True

    def clean_kode_pot(self):
        value = self.cleaned_data["kode_pot"]
        # Kode lama (mis. 'POT 1') tetap terkunci dan bisa dipakai saat edit.
        if self.instance._state.adding and not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise forms.ValidationError(
                "Kode pot hanya boleh berisi huruf A–Z, angka, tanda hubung (-), dan garis bawah (_); tanpa spasi atau garis miring (/)."
            )
        return value
