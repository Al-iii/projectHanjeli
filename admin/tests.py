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

    def test_history_is_paginated_and_polling_never_writes(self):
        DataWeather.objects.create(device=self.device, temp=25.2, rh=61.1, lux=0)
        DataSoil.objects.create(device=self.device, address=18, adc=386)
        for adc in range(21):
            self.reading(soil_adc=adc)
        response = self.client.get(reverse("administrasi:data_sensor_json"))
        data = response.json()
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(len(data["sensor_history"]), 10)
        self.assertEqual(data["sensor_history"][0]["adc"], 20)
        self.assertEqual(data["sensor_history"][-1]["adc"], 11)
        self.assertEqual(data["pagination"], {
            "current_page": 1, "total_pages": 3, "total_items": 21,
            "has_previous": False, "has_next": True,
            "previous_page_number": None, "next_page_number": 2, "active_status": "all",
        })
        second = self.client.get("/sensor/data/?page=2").json()
        self.assertEqual([r["adc"] for r in second["sensor_history"]], list(range(10, 0, -1)))
        last = self.client.get("/sensor/data/?page=3").json()
        self.assertEqual([r["adc"] for r in last["sensor_history"]], [0])
        self.assertFalse(last["pagination"]["has_next"])
        self.assertEqual(data["sensor_history"][0]["pots"], [self.pot.pk])
        self.assertEqual(data["sensor_history"][0]["status_tanah"], "Basah")
        self.assertEqual(data["devices"][0]["soil"], [{"address": 18, "adc": 386}])
        self.assertEqual(data["summary"]["online"], 1)
        self.client.get(reverse("administrasi:data_sensor_json"))
        self.assertEqual(Telemetry.objects.count(), 21)
        self.assertContains(self.client.get("/sensor/"), "POT-TEST")

    def test_status_filters_use_boundaries_and_exclude_invalid_adc(self):
        for adc in (None, -1, 0, 1199, 1200, 2500, 2501):
            self.reading(soil_adc=adc)
        for status, values in (
            ("basah", [1199, 0]), ("normal", [2500, 1200]), ("kering", [2501]),
            ("all", [2501, 2500, 1200, 1199, 0]),
        ):
            with self.subTest(status=status):
                query = {"status": status.upper(), "page": "1"}
                response = self.client.get("/sensor/data/", query)
                self.assertEqual(response.status_code, 200)
                payload = response.json()
                self.assertEqual([row["adc"] for row in payload["sensor_history"]], values)
                self.assertEqual(payload["pagination"]["active_status"], status)
                self.assertEqual(payload["pagination"]["total_items"], len(values))
                page = self.client.get("/sensor/", query)
                self.assertEqual(page.context["sensor_history"], payload["sensor_history"])
                self.assertEqual(page.context["pagination"], payload["pagination"])
                self.assertContains(page, 'id="history-filters"')
                self.assertContains(page, 'id="history-pagination-data"')

    def test_filter_applies_before_pagination_across_all_history(self):
        dry_ids = [self.reading(soil_adc=2700).pk for _ in range(14)]
        for _ in range(23):
            self.reading(soil_adc=800)
        baseline_devices = self.client.get("/sensor/data/").json()["devices"]
        query = {"status": "kering", "page": 2}
        response = self.client.get("/sensor/data/", query).json()
        self.assertEqual(response["pagination"]["total_items"], 14)
        self.assertEqual(response["pagination"]["current_page"], 2)
        self.assertEqual(response["pagination"]["total_pages"], 2)
        self.assertEqual([r["id"] for r in response["sensor_history"]], list(reversed(dry_ids[:4])))
        self.assertEqual(response["devices"], baseline_devices)
        self.reading(soil_adc=2800)
        polled = self.client.get("/sensor/data/", query).json()
        self.assertEqual(polled["pagination"]["current_page"], 2)
        self.assertEqual(polled["pagination"]["active_status"], "kering")
        self.assertEqual(polled["pagination"]["total_items"], 15)
        self.assertEqual(len(polled["sensor_history"]), 5)

    def test_invalid_pages_status_and_empty_results_are_safe(self):
        for _ in range(11):
            self.reading(soil_adc=1500)
        for page_number, expected in (("bad", 1), ("", 1), ("99999", 2), ("0", 2), ("-1", 2)):
            payload = self.client.get("/sensor/data/", {"status": "unknown", "page": page_number}).json()
            self.assertEqual(payload["pagination"]["current_page"], expected)
            self.assertEqual(payload["pagination"]["active_status"], "all")
        payload = self.client.get("/sensor/data/?status=basah&page=99").json()
        self.assertEqual(payload["sensor_history"], [])
        self.assertEqual(payload["pagination"], {
            "current_page": 1, "total_pages": 1, "total_items": 0,
            "has_previous": False, "has_next": False,
            "previous_page_number": None, "next_page_number": None, "active_status": "basah",
        })

    def test_equal_timestamps_have_stable_id_order(self):
        ids = [self.reading(soil_adc=1500).pk for _ in range(12)]
        Telemetry.objects.filter(pk__in=ids).update(
            received_at=datetime(2026, 11, 25, tzinfo=datetime_timezone.utc),
        )
        first = self.client.get("/sensor/data/?status=normal&page=1").json()
        second = self.client.get("/sensor/data/?status=normal&page=2").json()
        self.assertEqual(
            [row["id"] for row in first["sensor_history"] + second["sensor_history"]],
            list(reversed(ids)),
        )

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


class WateringAlertTests(TestCase):
    def assert_alerts(self, expected, query=None):
        payload = self.client.get("/sensor/data/", query or {}).json()
        page = self.client.get("/sensor/", query or {})
        self.assertEqual(payload["watering_alerts"], expected)
        self.assertEqual(payload["needs_watering"], bool(expected))
        self.assertEqual(page.context["watering_alerts"], expected)
        self.assertEqual(page.context["needs_watering"], bool(expected))
        banner_tag = page.content.decode().split('id="watering-alert-banner"', 1)[1].split(">", 1)[0]
        self.assertEqual(" hidden" in banner_tag, not bool(expected))
        for alert in expected:
            self.assertContains(page, f'{alert["device_id"]} — Channel {alert["channel"]} (ADC: {alert["adc"]}) — Kering')
        return payload

    def test_collects_each_dry_channel_from_online_and_offline_devices(self):
        first = Device.objects.create(device_id="ALERT-A", status_koneksi="online")
        second = Device.objects.create(device_id="ALERT-B", status_koneksi="online")
        offline = Device.objects.create(device_id="ALERT-OFFLINE", status_koneksi="offline")
        for device, channel, adc in (
            (first, 17, 820), (first, 18, 1650), (first, 19, 2710),
            (second, 17, 2501), (second, 18, 3000), (second, 19, None),
            (offline, 19, 4000), (first, 20, 4000),
        ):
            DataSoil.objects.create(device=device, address=channel, adc=adc)
        payload = self.assert_alerts([
            {"device_id": "ALERT-A", "channel": 19, "adc": 2710, "status": "Kering"},
            {"device_id": "ALERT-B", "channel": 17, "adc": 2501, "status": "Kering"},
            {"device_id": "ALERT-B", "channel": 18, "adc": 3000, "status": "Kering"},
            {"device_id": "ALERT-OFFLINE", "channel": 19, "adc": 4000, "status": "Kering"},
        ])
        self.assertEqual(
            [node["status"] for node in payload["devices"][0]["soil_channels"]],
            ["Basah", "Normal", "Kering"],
        )

    def test_no_alert_for_empty_missing_wet_or_normal_channels(self):
        self.assert_alerts([])
        device = Device.objects.create(device_id="ALERT-SAFE", status_koneksi="online")
        self.assert_alerts([])
        for channel, adc in ((17, 0), (18, 1200), (19, 2500)):
            DataSoil.objects.create(device=device, address=channel, adc=adc)
        self.assert_alerts([])
        DataSoil.objects.filter(device=device, address=17).update(adc=None)
        self.assert_alerts([])

    def test_latest_snapshot_controls_alerts_regardless_of_connection(self):
        device = Device.objects.create(device_id="ALERT-CHANGE", status_koneksi="online")
        soil = DataSoil.objects.create(device=device, address=19, adc=2501)
        Telemetry.objects.create(device_id=device.pk, soil_adc=4000)
        expected = [{"device_id": device.pk, "channel": 19, "adc": 2501, "status": "Kering"}]
        self.assert_alerts(expected)
        soil.adc = 2500
        soil.save()
        self.assert_alerts([])
        soil.adc = 2501
        soil.save()
        self.assert_alerts(expected)
        device.status_koneksi = "offline"
        device.save()
        self.assert_alerts(expected)
        soil.adc = 2500
        soil.save()
        self.assert_alerts([])
        soil.adc = 2501
        soil.save()
        self.assert_alerts(expected)
        device.status_koneksi = "online"
        device.save()
        self.assert_alerts(expected)
        soil.delete()
        self.assert_alerts([])
        self.assertEqual(Telemetry.objects.count(), 1)

    def test_alerts_are_independent_of_history_filter_and_page(self):
        device = Device.objects.create(device_id="ALERT-FILTER", status_koneksi="online")
        DataSoil.objects.create(device=device, address=18, adc=2700)
        for _ in range(11):
            Telemetry.objects.create(device_id=device.pk, soil_adc=800)
        payload = self.assert_alerts([
            {"device_id": device.pk, "channel": 18, "adc": 2700, "status": "Kering"},
        ], {"status": "basah", "page": 2})
        self.assertEqual(payload["pagination"]["current_page"], 2)
        self.assertEqual(payload["pagination"]["active_status"], "basah")
        self.assertEqual(len(payload["sensor_history"]), 1)
        self.assertEqual(payload["sensor_history"][0]["status_tanah"], "Basah")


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
