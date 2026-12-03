import json
from datetime import datetime, timezone as datetime_timezone
from types import SimpleNamespace

from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase
from django.urls import resolve, reverse

from mqtt_receiver.models import Telemetry

from .models import DataSoil, DataWeather, Device, Pot
from .forms import PotForm
from .views import klasifikasi_status_tanah


class SoilClassificationTests(SimpleTestCase):
    def test_thresholds_and_missing_values(self):
        cases = [
            (0, "Basah"), (1199, "Basah"), (1200, "Normal"),
            (2500, "Normal"), (2501, "Kering"), (None, "Tidak Ada Data"),
            (True, "Tidak Ada Data"), (-1, "Tidak Ada Data"),
            ("invalid", "Tidak Ada Data"), (float("nan"), "Tidak Ada Data"),
        ]
        for adc, expected in cases:
            with self.subTest(adc=adc):
                self.assertEqual(klasifikasi_status_tanah(adc), expected)


class SensorMonitoringTests(TestCase):
    def setUp(self):
        self.device = Device.objects.create(device_id="TEST-SENSOR", status_koneksi="online")
        self.pot = Pot.objects.create(
            kode_pot="POT-TEST", jenis_tanaman="Hanjeli", tanggal_tanam="2026-11-24",
            fase_pertumbuhan="Bibit", device_terpasang=self.device,
        )

    def reading(self, **kwargs):
        fields = {
            "device_id": self.device.pk, "temperature": 25.2,
            "air_humidity": 61.1, "soil_adc": 386,
            "pump": False, "valve": False,
        }
        fields.update(kwargs)
        return Telemetry.objects.create(**fields)

    def test_routes_sidebar_and_empty_states(self):
        self.assertEqual(reverse("dashboard_main"), "/")
        self.assertEqual(reverse("administrasi:kelola_sensor"), "/sensor/")
        self.assertEqual(reverse("administrasi:data_sensor_json"), "/sensor/data/")
        self.assertEqual(reverse("administrasi:pot_list"), "/sensor/pot/")
        self.assertEqual(reverse("admin:index"), "/django-admin/")
        self.assertEqual(resolve("/").func.__name__, "dashboard_main")
        for url in ("/", "/sensor/", "/sensor/data/"):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)
        self.assertContains(self.client.get("/"), 'href="/sensor/"')
        page = self.client.get("/sensor/")
        self.assertContains(page, 'href="/"')
        self.assertContains(page, 'data-json-url="/sensor/data/"')
        self.assertContains(page, "Belum ada riwayat pembacaan sensor.")
        self.assertRedirects(self.client.get("/sensor"), "/sensor/", status_code=301)
        for old_url in ("/admin", "/admin/", "/admin/sensor/", "/admin-dashboard/", "/main-dashboard/"):
            with self.subTest(old_url=old_url):
                self.assertEqual(self.client.get(old_url).status_code, 404)

    def test_history_is_latest_twenty_and_polling_never_writes(self):
        DataWeather.objects.create(device=self.device, temp=25.2, rh=61.1, lux=0)
        DataSoil.objects.create(device=self.device, address=18, adc=386)
        for adc in range(21):
            self.reading(soil_adc=adc)
        response = self.client.get(reverse("administrasi:data_sensor_json"))
        data = response.json()
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(len(data["sensor_history"]), 20)
        self.assertEqual(data["sensor_history"][0]["adc"], 20)
        self.assertEqual(data["sensor_history"][-1]["adc"], 1)
        self.assertEqual(data["sensor_history"][0]["pots"], [self.pot.pk])
        self.assertEqual(data["sensor_history"][0]["status_tanah"], "Basah")
        self.assertEqual(data["devices"][0]["soil"], [{"address": 18, "adc": 386}])
        self.assertEqual(data["summary"]["online"], 1)
        self.client.get(reverse("administrasi:data_sensor_json"))
        self.assertEqual(Telemetry.objects.count(), 21)
        self.assertContains(self.client.get("/sensor/"), "POT-TEST")

    def test_existing_pot_crud_at_new_urls(self):
        data = {
            "kode_pot": "POT-NEW", "jenis_tanaman": "Hanjeli",
            "tanggal_tanam": "2026-11-24", "fase_pertumbuhan": "Bibit",
            "device_terpasang": self.device.pk, "keterangan": "",
        }
        response = self.client.post(reverse("administrasi:pot_create"), data)
        self.assertRedirects(response, "/sensor/pot/")
        edit_url = reverse("administrasi:pot_update", args=["POT-NEW"])
        self.assertEqual(self.client.get(edit_url).status_code, 200)
        data["fase_pertumbuhan"] = "Vegetatif"
        self.assertRedirects(self.client.post(edit_url, data), "/sensor/pot/")
        self.assertEqual(Pot.objects.get(pk="POT-NEW").fase_pertumbuhan, "Vegetatif")
        delete_url = reverse("administrasi:pot_delete", args=["POT-NEW"])
        self.assertEqual(self.client.get(delete_url).status_code, 200)
        self.assertTrue(Pot.objects.filter(pk="POT-NEW").exists())
        self.assertRedirects(self.client.post(delete_url), "/sensor/pot/")
        self.assertFalse(Pot.objects.filter(pk="POT-NEW").exists())


class DeviceCrudTests(TestCase):
    def setUp(self):
        self.device = Device.objects.create(device_id="TEST-DEVICE")
        self.edit_url = reverse("administrasi:device_update", args=[self.device.pk])
        self.delete_url = reverse("administrasi:device_delete", args=[self.device.pk])

    def test_create_edit_and_protected_identifier(self):
        create_url = reverse("administrasi:device_create")
        self.assertEqual(create_url, "/sensor/device/create/")
        self.assertEqual(self.edit_url, "/sensor/device/TEST-DEVICE/edit/")
        self.assertEqual(self.delete_url, "/sensor/device/TEST-DEVICE/delete/")
        self.assertEqual(self.client.get(create_url).status_code, 200)
        self.assertRedirects(self.client.post(create_url, {
            "device_id": "TEST-NEW", "status_koneksi": "offline",
        }), "/sensor/")
        self.assertTrue(Device.objects.filter(pk="TEST-NEW").exists())
        page = self.client.get(self.edit_url)
        self.assertTrue(page.context["form"].fields["device_id"].disabled)
        self.assertRedirects(self.client.post(self.edit_url, {
            "device_id": "CHANGED-ID", "status_koneksi": "online",
        }), "/sensor/")
        self.device.refresh_from_db()
        self.assertEqual(self.device.status_koneksi, "online")
        self.assertFalse(Device.objects.filter(pk="CHANGED-ID").exists())

    def test_invalid_and_duplicate_devices_are_not_created(self):
        for device_id in ("TEST-DEVICE", "BAD/ID", "BAD ID", "BAD#ID", ""):
            with self.subTest(device_id=device_id):
                page = self.client.post(reverse("administrasi:device_create"), {
                    "device_id": device_id, "status_koneksi": "offline",
                })
                self.assertEqual(page.status_code, 200)
                self.assertIn("device_id", page.context["form"].errors)
        self.assertEqual(Device.objects.count(), 1)
        page = self.client.post(self.edit_url, {"status_koneksi": "invalid"})
        self.assertIn("status_koneksi", page.context["form"].errors)

    def test_delete_preserves_pots_and_history_but_removes_snapshots(self):
        pot = Pot.objects.create(
            kode_pot="TEST-POT", jenis_tanaman="Hanjeli", tanggal_tanam="2026-11-24",
            fase_pertumbuhan="Bibit", device_terpasang=self.device,
        )
        DataWeather.objects.create(device=self.device, temp=25)
        DataSoil.objects.create(device=self.device, address=18, adc=1500)
        reading = Telemetry.objects.create(device_id=self.device.pk, soil_adc=1500)
        self.assertContains(self.client.get(self.delete_url), "Riwayat pembacaan telemetry tetap disimpan.")
        self.assertTrue(Device.objects.filter(pk=self.device.pk).exists())
        self.assertEqual(self.client.delete(self.delete_url).status_code, 405)
        self.assertRedirects(self.client.post(self.delete_url), "/sensor/")
        self.assertFalse(Device.objects.filter(pk=self.device.pk).exists())
        pot.refresh_from_db()
        self.assertIsNone(pot.device_terpasang_id)
        self.assertFalse(DataWeather.objects.exists())
        self.assertFalse(DataSoil.objects.exists())
        self.assertTrue(Telemetry.objects.filter(pk=reading.pk).exists())
        history = self.client.get("/sensor/data/").json()["sensor_history"]
        self.assertEqual(history[0]["device_id"], "TEST-DEVICE")
        self.assertEqual(history[0]["pots"], [])

    def test_csrf_required_for_all_device_writes(self):
        client = Client(enforce_csrf_checks=True)
        for url in (reverse("administrasi:device_create"), self.edit_url, self.delete_url):
            with self.subTest(url=url):
                page = client.get(url)
                self.assertContains(page, "csrfmiddlewaretoken")
                self.assertEqual(client.post(url, {}).status_code, 403)
        self.assertTrue(Device.objects.filter(pk=self.device.pk).exists())
        token = client.cookies["csrftoken"].value
        self.assertRedirects(client.post(self.delete_url, {"csrfmiddlewaretoken": token}), "/sensor/")

    def test_missing_device_returns_404(self):
        for name in ("device_update", "device_delete"):
            url = reverse("administrasi:" + name, args=["MISSING"])
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.post(url).status_code, 404)

    def test_initial_and_polling_links_and_latest_telemetry_time(self):
        newest = Telemetry.objects.create(device_id=self.device.pk, soil_adc=1500)
        older = Telemetry.objects.create(device_id=self.device.pk, soil_adc=1600)
        Telemetry.objects.filter(pk=newest.pk).update(
            received_at=datetime(2026, 11, 25, 3, 56, 49, tzinfo=datetime_timezone.utc),
        )
        Telemetry.objects.filter(pk=older.pk).update(
            received_at=datetime(2026, 11, 24, 3, 56, 49, tzinfo=datetime_timezone.utc),
        )
        # Snapshot yang lebih baru tidak boleh menggantikan waktu telemetry.
        DataWeather.objects.create(device=self.device, temp=25)
        Device.objects.create(device_id="WITHOUT-TELEMETRY")
        payload = self.client.get("/sensor/data/").json()
        device, empty = payload["devices"]
        self.assertEqual(device["last_seen"], "2026-11-25T10:56:49+07:00")
        self.assertEqual(device["last_seen_label"], "25/11/2026 10:56:49 WIB")
        self.assertEqual(device["edit_url"], self.edit_url)
        self.assertEqual(device["delete_url"], self.delete_url)
        self.assertIsNone(empty["last_seen"])
        self.assertEqual(empty["last_seen_label"], "Belum ada telemetry")
        page = self.client.get("/sensor/")
        self.assertContains(page, 'href="/sensor/device/create/"')
        self.assertContains(page, f'href="{self.edit_url}"')
        self.assertContains(page, f'href="{self.delete_url}"')
        self.assertContains(page, device["last_seen_label"])
        self.assertEqual(page.context["devices"][0].last_seen.isoformat(), device["last_seen"])
        self.assertNotContains(page, 'href="#"')


class PotCodeValidationTests(TestCase):
    def data(self, code):
        return {
            "kode_pot": code, "jenis_tanaman": "Hanjeli", "tanggal_tanam": "2026-11-24",
            "fase_pertumbuhan": "Bibit", "device_terpasang": "", "keterangan": "",
        }

    def test_invalid_codes_are_rejected_without_saving(self):
        for code in ("BAD/ID", "BAD ID", "BAD?ID", "BAD#ID", "BAD%2FID", "BAD\\ID", "POT.1", "PÖT", ""):
            with self.subTest(code=code):
                response = self.client.post(reverse("administrasi:pot_create"), self.data(code))
                self.assertEqual(response.status_code, 200)
                self.assertIn("kode_pot", response.context["form"].errors)
        self.assertEqual(Pot.objects.count(), 0)

    def test_valid_code_has_working_crud_urls(self):
        self.assertRedirects(self.client.post(
            reverse("administrasi:pot_create"), self.data("Pot-01_A"),
        ), "/sensor/pot/")
        for name in ("pot_update", "pot_delete"):
            self.assertEqual(self.client.get(reverse("administrasi:" + name, args=["Pot-01_A"])).status_code, 200)

    def test_legacy_pot_code_stays_locked_and_editable(self):
        pot = Pot.objects.create(
            kode_pot="POT 1", jenis_tanaman="Hanjeli", tanggal_tanam="2026-10-16",
            fase_pertumbuhan="Bibit",
        )
        form = PotForm(instance=pot)
        self.assertTrue(form.fields["kode_pot"].disabled)
        data = self.data("FORGED/ID")
        data["fase_pertumbuhan"] = "Vegetatif"
        self.assertRedirects(self.client.post(
            reverse("administrasi:pot_update", args=[pot.pk]), data,
        ), "/sensor/pot/")
        pot.refresh_from_db()
        self.assertEqual(pot.kode_pot, "POT 1")
        self.assertEqual(pot.fase_pertumbuhan, "Vegetatif")
        self.assertEqual(Pot.objects.count(), 1)


class WorkerHistoryIntegrationTests(TransactionTestCase):
    def test_real_payload_shape_saves_snapshots_and_history(self):
        # Jalankan callback lokal, tanpa koneksi/publish ke broker produksi.
        from mqtt_worker import on_message

        payload = {
            "device_id": "TEST-WORKER", "pump": False, "valve": False,
            "state": "idle", "status": "ok",
            "weather": {"nodes": [
                {"address": 1, "online": True, "temp": 25.2, "rh": 61.1, "lux": 0},
            ]},
            "soil": {"nodes": [
                {"address": 19, "online": False},
                {"address": 18, "online": True, "adc": 386},
            ]},
        }

        def deliver(suffix, body):
            on_message(None, None, SimpleNamespace(
                topic=f"agriculture/TEST-WORKER/{suffix}", payload=body,
            ))

        deliver("telemetry", json.dumps(payload).encode())
        deliver("telemetry", json.dumps(payload).encode())
        self.assertEqual(DataWeather.objects.count(), 1)
        self.assertEqual(DataSoil.objects.count(), 1)
        self.assertEqual(DataSoil.objects.get().adc, 386)
        self.assertEqual(Telemetry.objects.count(), 2)
        payload["soil"]["nodes"][1]["adc"] = 2501
        deliver("telemetry", json.dumps(payload).encode())
        self.assertEqual(DataSoil.objects.get().adc, 2501)
        self.assertEqual(Telemetry.objects.first().soil_adc, 2501)
        deliver("status", b"offline")
        self.assertEqual(Device.objects.get(pk="TEST-WORKER").status_koneksi, "offline")
        deliver("config", b"ignored")
        self.assertEqual(Telemetry.objects.count(), 3)
