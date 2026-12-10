import io
from openpyxl import load_workbook
import json
from datetime import date, datetime, timezone as datetime_timezone
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from django.db import IntegrityError, connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase
from django.urls import resolve, reverse
from django.utils import timezone

from mqtt_receiver.models import Telemetry

from .models import DataSoil, DataWeather, Device, Pot, PertumbuhanPot
from .forms import PotForm, PertumbuhanPotForm
from .views import klasifikasi_status_tanah, natural_pot_sort_key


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


class AdminTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        # Isolasi fixture dari seed migrasi, hanya di database test Django.
        Pot.objects.all().delete()


class SensorMonitoringTests(AdminTestCase):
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

    def test_out_of_range_pages_keep_filters_in_html_and_json(self):
        for _ in range(12):
            self.reading(soil_adc=2700)
        for _ in range(15):
            self.reading(soil_adc=800)
        for page, expected in (("999", 2), ("-1", 2), ("abc", 1), ("", 1)):
            with self.subTest(page=page):
                query = {"status": "KERING", "page": page}
                payload = self.client.get("/sensor/data/", query).json()
                html = self.client.get("/sensor/", query)
                self.assertEqual(payload["pagination"]["current_page"], expected)
                self.assertEqual(payload["pagination"]["active_status"], "kering")
                self.assertEqual(payload["pagination"], html.context["pagination"])
                self.assertEqual(payload["sensor_history"], html.context["sensor_history"])
                self.assertTrue(all(row["status_tanah"] == "Kering" for row in payload["sensor_history"]))
        # Halaman menyusut saat polling: gunakan halaman tersedia, filter tetap.
        Telemetry.objects.filter(soil_adc=2700).delete()
        query = {"status": "kering", "page": "999"}
        payload = self.client.get("/sensor/data/", query).json()
        self.assertEqual(payload["pagination"]["current_page"], 1)
        self.assertEqual(payload["pagination"]["active_status"], "kering")
        self.assertEqual(payload["sensor_history"], [])
        self.assertEqual(payload["pagination"], self.client.get("/sensor/", query).context["pagination"])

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


class WateringAlertTests(AdminTestCase):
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


class DeviceCrudTests(AdminTestCase):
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


class PotNaturalSortingTests(AdminTestCase):
    def test_pot_table_and_sensor_history_use_natural_order(self):
        device = Device.objects.create(device_id="SORT-DEVICE")
        expected = ["POT 1", "POT-2", "POT-10", "POT-11"]
        for code in reversed(expected):
            Pot.objects.create(
                kode_pot=code, jenis_tanaman="Hanjeli", tanggal_tanam="2026-11-24",
                fase_pertumbuhan="Bibit", device_terpasang=device,
            )
        page = self.client.get("/sensor/pot/")
        self.assertEqual(page.status_code, 200)
        self.assertEqual([pot.kode_pot for pot in page.context["pots"]], expected)
        html = " ".join(page.content.decode().split())
        positions = []
        for number, code in enumerate(expected, start=1):
            detail_url = reverse("administrasi:pot_detail", args=[code])
            row_cells = f'<td>{number}</td> <td><a href="{detail_url}">{code}</a></td>'
            self.assertIn(row_cells, html)
            positions.append(html.index(row_cells))
        self.assertEqual(positions, sorted(positions))

        Telemetry.objects.create(device_id=device.pk, soil_adc=1500)
        payload = self.client.get("/sensor/data/").json()
        self.assertEqual(payload["sensor_history"][0]["pots"], expected)
        sensor_page = self.client.get("/sensor/")
        self.assertEqual(sensor_page.context["sensor_history"][0]["pots"], expected)

    def test_separators_case_and_leading_zeros_have_stable_order(self):
        codes = ["POT_10", "pot-2", "POT_2", "POT-2", "POT-02", "POT 2", " pot__1 "]
        pots = [Pot(kode_pot=code) for code in codes]
        expected = [" pot__1 ", "POT 2", "POT-02", "POT-2", "pot-2", "POT_2", "POT_10"]
        for items in (pots, list(reversed(pots))):
            self.assertEqual(
                [pot.kode_pot for pot in sorted(items, key=natural_pot_sort_key)],
                expected,
            )

    def test_multiple_numeric_parts_and_codes_without_numbers(self):
        codes = ["POT-2-B10", "POT-10", "POT-2-B2", "POT", "10", "2", ""]
        self.assertEqual(
            [pot.kode_pot for pot in sorted(
                [Pot(kode_pot=code) for code in codes], key=natural_pot_sort_key,
            )],
            ["", "2", "10", "POT", "POT-2-B2", "POT-2-B10", "POT-10"],
        )


class PotCodeValidationTests(AdminTestCase):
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

    def test_reserved_route_codes_rejected_on_create_and_edit(self):
        pot = Pot.objects.create(**{**self.data("POT-1"), "device_terpasang": None})
        urls = (reverse("administrasi:pot_create"), reverse("administrasi:pot_update", args=[pot.pk]))
        for url in urls:
            for word in ("create", "tambah", "edit", "delete", "hapus", "api", "data", "pertumbuhan", "export-csv"):
                for code in (word, word.upper(), f" {word.title()} "):
                    with self.subTest(url=url, code=code):
                        response = self.client.post(url, self.data(code))
                        self.assertContains(response, "Kode pot tidak boleh menggunakan kata cadangan sistem")
                        self.assertIn("kode_pot", response.context["form"].errors)
        self.assertEqual(list(Pot.objects.values_list("pk", flat=True)), ["POT-1"])
        self.assertRedirects(self.client.post(urls[0], self.data("create-1")), "/sensor/pot/")

    def test_planting_date_cannot_pass_earliest_history_even_during_rename(self):
        pot = Pot.objects.create(**{**self.data("POT-1"), "device_terpasang": None})
        for day in ("2026-12-08", "2026-12-01"):
            PertumbuhanPot.objects.create(pot=pot, tanggal=day, tinggi_cm=20, jumlah_batang=2)
        before = list(pot.riwayat_pertumbuhan.values())
        url = reverse("administrasi:pot_update", args=[pot.pk])
        for code in ("POT-1", "POT-NEW"):
            response = self.client.post(url, {**self.data(code), "tanggal_tanam": "2026-12-02"})
            self.assertContains(response, "Tanggal tanam tidak boleh melewati tanggal pengukuran paling awal (2026-12-01).")
            self.assertIn("tanggal_tanam", response.context["form"].errors)
        pot.refresh_from_db()
        self.assertEqual(pot.tanggal_tanam, date(2026, 11, 24))
        self.assertFalse(Pot.objects.filter(pk="POT-NEW").exists())
        self.assertEqual(list(pot.riwayat_pertumbuhan.values()), before)
        # Batas tepat pada pengukuran pertama dan tanggal lebih awal tetap sah.
        for day in ("2026-12-01", "2026-11-20"):
            self.assertRedirects(self.client.post(url, {**self.data(pot.pk), "tanggal_tanam": day}), "/sensor/pot/")
            payload = self.client.get(reverse("administrasi:api_pot_growth", args=[pot.pk])).json()
            self.assertTrue(all(row["hari_ke"] >= 0 for row in payload["riwayat_pertumbuhan"]))

    def test_planting_date_without_history_can_be_changed(self):
        pot = Pot.objects.create(**{**self.data("POT-1"), "device_terpasang": None})
        self.assertRedirects(self.client.post(reverse("administrasi:pot_update", args=[pot.pk]), {
            **self.data(pot.pk), "tanggal_tanam": "2027-01-01",
        }), "/sensor/pot/")
        pot.refresh_from_db()
        self.assertEqual(pot.tanggal_tanam, date(2027, 1, 1))

    def test_unchanged_legacy_pot_code_is_valid_and_unlocked(self):
        pot = Pot.objects.create(
            kode_pot="POT 1", jenis_tanaman="Hanjeli", tanggal_tanam="2026-10-16",
            fase_pertumbuhan="Bibit",
        )
        form = PotForm(instance=pot)
        self.assertFalse(form.fields["kode_pot"].disabled)
        data = self.data("  POT 1  ")
        data["fase_pertumbuhan"] = "Vegetatif"
        self.assertRedirects(self.client.post(
            reverse("administrasi:pot_update", args=[pot.pk]), data,
        ), "/sensor/pot/")
        pot.refresh_from_db()
        self.assertEqual(pot.kode_pot, "POT 1")
        self.assertEqual(pot.fase_pertumbuhan, "Vegetatif")
        self.assertEqual(Pot.objects.count(), 1)

    def test_rename_preserves_growth_device_and_natural_order(self):
        device = Device.objects.create(device_id="RENAME-DEVICE")
        pot = Pot.objects.create(**{**self.data("POT 1"), "device_terpasang": device})
        for code in ("POT-11", "POT-2", "POT-10"):
            Pot.objects.create(**{**self.data(code), "device_terpasang": None})
        for day in ("2026-11-24", "2026-12-01"):
            PertumbuhanPot.objects.create(pot=pot, tanggal=day, tinggi_cm=21, jumlah_batang=4)
        fields = ("id", "tanggal", "tinggi_cm", "jumlah_batang", "created_at")
        original = list(pot.riwayat_pertumbuhan.values_list(*fields))
        for old_code, new_code in (("POT 1", "POT-1"), ("POT-1", "pot-1")):
            url = reverse("administrasi:pot_update", args=[old_code])
            page = self.client.get(url)
            widget = str(page.context["form"]["kode_pot"])
            self.assertNotIn("disabled", widget)
            self.assertNotIn("readonly", widget)
            data = self.data("  " + new_code + "  ")
            data["device_terpasang"] = device.pk
            self.assertRedirects(self.client.post(url, data), "/sensor/pot/")
            self.assertFalse(Pot.objects.filter(pk=old_code).exists())
            renamed = Pot.objects.get(pk=new_code)
            self.assertEqual(renamed.device_terpasang_id, device.pk)
            self.assertEqual(list(renamed.riwayat_pertumbuhan.values_list(*fields)), original)
            connection.check_constraints()
            self.assertEqual(Pot.objects.count(), 4)
            page = self.client.get(reverse("administrasi:pot_detail", args=[new_code]))
            self.assertEqual(len(page.context["riwayat"]), 2)
            payload = self.client.get(reverse("administrasi:api_pot_growth", args=[new_code])).json()
            self.assertEqual([row["id"] for row in payload["riwayat_pertumbuhan"]], [row[0] for row in original])
            self.assertEqual(payload["pot"]["kode_pot"], new_code)
            expected = [new_code, "POT-2", "POT-10", "POT-11"]
            self.assertEqual([p.pk for p in self.client.get("/sensor/pot/").context["pots"]], expected)
            self.assertEqual([p["kode_pot"] for p in self.client.get("/sensor/api/pots/").json()["pots"]], expected)

    def test_duplicate_codes_rejected_case_insensitively_on_create_and_edit(self):
        for code in ("POT-1", "POT-2"):
            Pot.objects.create(**{**self.data(code), "device_terpasang": None})
        for url in (reverse("administrasi:pot_create"), reverse("administrasi:pot_update", args=["POT-1"])):
            for code in ("POT-2", "pot-2", " PoT-2 "):
                page = self.client.post(url, self.data(code))
                self.assertContains(page, "Kode pot sudah digunakan oleh pot lain")
                self.assertIn("kode_pot", page.context["form"].errors)
        self.assertEqual(set(Pot.objects.values_list("pk", flat=True)), {"POT-1", "POT-2"})

    def test_invalid_edit_cannot_change_code_or_metadata(self):
        pot = Pot.objects.create(**{**self.data("POT-1"), "device_terpasang": None})
        url = reverse("administrasi:pot_update", args=[pot.pk])
        for code in ("", "   ", "BAD/ID", "BAD ID", "BAD?ID", "BAD#ID", "BAD%2FID", "BAD\\ID"):
            data = self.data(code)
            data["fase_pertumbuhan"] = "Vegetatif"
            page = self.client.post(url, data)
            self.assertEqual(page.status_code, 200)
            self.assertIn("kode_pot", page.context["form"].errors)
        pot.refresh_from_db()
        self.assertEqual(pot.fase_pertumbuhan, "Bibit")
        self.assertEqual(Pot.objects.count(), 1)

    def test_rename_rolls_back_if_history_update_fails(self):
        pot = Pot.objects.create(**{**self.data("POT-1"), "device_terpasang": None})
        log = PertumbuhanPot.objects.create(pot=pot, tanggal="2026-11-24", tinggi_cm=21, jumlah_batang=4)
        with patch("admin.views.PertumbuhanPot.objects.filter") as mocked:
            mocked.return_value.update.side_effect = IntegrityError("simulated write failure")
            page = self.client.post(reverse("administrasi:pot_update", args=[pot.pk]), self.data("POT-NEW"))
        self.assertContains(page, "Perubahan gagal disimpan")
        self.assertTrue(Pot.objects.filter(pk=pot.pk).exists())
        self.assertFalse(Pot.objects.filter(pk="POT-NEW").exists())
        log.refresh_from_db()
        self.assertEqual(log.pot_id, pot.pk)
        connection.check_constraints()


class PotGrowthTests(AdminTestCase):
    def setUp(self):
        self.pot = Pot.objects.create(
            kode_pot="POT 1", jenis_tanaman="Hanjeli", tanggal_tanam=date(2026, 10, 21),
            fase_pertumbuhan="Bibit", keterangan="Tanaman uji",
        )
        self.detail_url = reverse("administrasi:pot_detail", args=[self.pot.pk])
        self.api_url = reverse("administrasi:api_pot_growth", args=[self.pot.pk])

    def entry(self, day="2026-10-28", height=20.5, stems=4, pot=None):
        return PertumbuhanPot.objects.create(
            pot=pot or self.pot, tanggal=day, tinggi_cm=height, jumlah_batang=stems,
        )

    def test_measurement_before_planting_rejected_on_create_and_edit(self):
        entry = self.entry()
        before = list(self.pot.riwayat_pertumbuhan.values())
        edit_url = reverse("administrasi:pertumbuhan_update", args=[self.pot.pk, entry.pk])
        data = {"tanggal": "2026-10-20", "tinggi_cm": 99, "jumlah_batang": 9}
        for url in (self.detail_url, edit_url):
            with self.subTest(url=url):
                response = self.client.post(url, data)
                self.assertContains(response, "Tanggal pengukuran tidak boleh lebih awal dari tanggal tanam pot (2026-10-21).")
                self.assertIn("tanggal", response.context["form"].errors)
                self.assertEqual(response.context["form"].pot.pk, self.pot.pk)
        self.assertEqual(list(self.pot.riwayat_pertumbuhan.values()), before)
        # Form edit juga dapat memperoleh konteks pot dari instance-nya.
        form = PertumbuhanPotForm(data, instance=entry)
        self.assertFalse(form.is_valid())
        self.assertIn("tanggal", form.errors)

    def test_measurement_on_planting_date_allowed_on_create_and_edit(self):
        entry = self.entry()
        edit_url = reverse("administrasi:pertumbuhan_update", args=[self.pot.pk, entry.pk])
        data = {"tanggal": "2026-10-21", "tinggi_cm": 10, "jumlah_batang": 1}
        for url in (self.detail_url, edit_url):
            self.assertRedirects(self.client.post(url, data), self.detail_url)
        payload = self.client.get(self.api_url).json()
        self.assertEqual([row["hari_ke"] for row in payload["riwayat_pertumbuhan"]], [0, 0])

    def test_dataset_notice_describes_current_25_pot_seed(self):
        page = self.client.get(self.detail_url)
        self.assertContains(page, "25 pot, POT-1 sampai POT-25")
        self.assertContains(page, "5 titik pengukuran mingguan")
        self.assertContains(page, "hari ke-7, 14, 21, 28, dan 35")
        self.assertNotContains(page, "termasuk tanggal mendatang")

    def test_append_keeps_old_entries_including_same_date(self):
        first = self.entry()
        for day, height in (("2026-11-04", 33), ("2026-11-04", 34)):
            self.assertRedirects(self.client.post(self.detail_url, {
                "tanggal": day, "tinggi_cm": height, "jumlah_batang": 5,
            }), self.detail_url)
        first.refresh_from_db()
        self.assertEqual(first.tinggi_cm, 20.5)
        entries = list(self.pot.riwayat_pertumbuhan.all())
        self.assertEqual([row.tinggi_cm for row in entries], [20.5, 33, 34])
        page = self.client.get(self.detail_url)
        self.assertEqual(list(page.context["riwayat"]), list(reversed(entries)))
        self.assertEqual(page.context["terkini"].pk, entries[-1].pk)
        self.assertContains(page, "34.0 cm")
        self.assertEqual(page.context["form"]["tanggal"].value(), timezone.localdate())

    def test_invalid_values_never_create_or_overwrite_entries(self):
        first = self.entry()
        edit_url = reverse("administrasi:pertumbuhan_update", args=[self.pot.pk, first.pk])
        cases = [("tinggi_cm", value) for value in ("0", "-2", "nan", "inf", "abc", "")]
        cases += [("jumlah_batang", value) for value in ("0", "-1", "2.5", "abc", "")]
        cases += [("tanggal", "2026-02-30"), ("tanggal", "")]
        for url in (self.detail_url, edit_url):
            for field, value in cases:
                with self.subTest(url=url, field=field, value=value):
                    data = {"tanggal": "2026-11-04", "tinggi_cm": 33, "jumlah_batang": 5, field: value}
                    page = self.client.post(url, data)
                    self.assertEqual(page.status_code, 200)
                    self.assertIn(field, page.context["form"].errors)
        first.refresh_from_db()
        self.assertEqual(first.tinggi_cm, 20.5)
        self.assertEqual(first.tanggal, date(2026, 10, 28))
        self.assertEqual(first.jumlah_batang, 4)
        self.assertEqual(PertumbuhanPot.objects.count(), 1)

    def test_edit_and_delete_affect_only_selected_entry_and_refresh_latest(self):
        older = self.entry()
        newer = self.entry("2026-11-04", 33, 5)
        edit_url = reverse("administrasi:pertumbuhan_update", args=[self.pot.pk, older.pk])
        self.assertContains(self.client.get(edit_url), 'value="2026-10-28"')
        self.assertRedirects(self.client.post(edit_url, {
            "tanggal": "2026-11-11", "tinggi_cm": 48.5, "jumlah_batang": 7,
        }), self.detail_url)
        self.assertEqual(PertumbuhanPot.objects.count(), 2)
        newer.refresh_from_db()
        self.assertEqual(newer.tinggi_cm, 33)
        self.assertEqual(self.client.get(self.api_url).json()["terkini"]["tinggi_cm"], 48.5)
        delete_url = reverse("administrasi:pertumbuhan_delete", args=[self.pot.pk, older.pk])
        self.assertEqual(self.client.get(delete_url).status_code, 200)
        self.assertEqual(PertumbuhanPot.objects.count(), 2)
        self.assertEqual(self.client.delete(delete_url).status_code, 405)
        self.assertRedirects(self.client.post(delete_url), self.detail_url)
        self.assertTrue(PertumbuhanPot.objects.filter(pk=newer.pk).exists())
        self.assertEqual(self.client.get(self.api_url).json()["terkini"]["tinggi_cm"], 33)
        self.assertEqual(self.client.get("/sensor/api/pots/").json()["pots"][0]["jumlah_catatan"], 1)

    def test_entry_must_belong_to_pot_in_url(self):
        other = Pot.objects.create(
            kode_pot="POT-2", jenis_tanaman="Hanjeli", tanggal_tanam=date(2026, 10, 21),
            fase_pertumbuhan="Bibit",
        )
        entry = self.entry(pot=other)
        for name in ("pertumbuhan_update", "pertumbuhan_delete"):
            for pot_code, entry_id in ((self.pot.pk, entry.pk), (other.pk, entry.pk + 1000)):
                url = reverse("administrasi:" + name, args=[pot_code, entry_id])
                self.assertEqual(self.client.get(url).status_code, 404)
                self.assertEqual(self.client.post(url, {}).status_code, 404)
        self.assertTrue(PertumbuhanPot.objects.filter(pk=entry.pk, pot=other).exists())

    def test_growth_writes_require_csrf_and_get_has_no_side_effects(self):
        entry = self.entry()
        csrf_client = Client(enforce_csrf_checks=True)
        urls = [self.detail_url] + [reverse("administrasi:" + name, args=[self.pot.pk, entry.pk])
                                   for name in ("pertumbuhan_update", "pertumbuhan_delete")]
        for url in urls:
            self.assertContains(csrf_client.get(url), "csrfmiddlewaretoken")
            self.assertEqual(csrf_client.post(url, {}).status_code, 403)
        self.assertEqual(PertumbuhanPot.objects.count(), 1)
        self.assertRedirects(csrf_client.post(urls[-1], {
            "csrfmiddlewaretoken": csrf_client.cookies["csrftoken"].value,
        }), self.detail_url)
        self.assertEqual(PertumbuhanPot.objects.count(), 0)

    def test_natural_list_and_api_show_latest_by_date_then_id(self):
        for code in ("POT-11", "POT-10", "POT-2"):
            Pot.objects.create(kode_pot=code, jenis_tanaman="Hanjeli", tanggal_tanam=date(2026, 10, 21), fase_pertumbuhan="Bibit")
        self.entry("2026-11-04", 33, 5)
        self.entry("2026-11-04", 34, 6)
        self.entry("2026-10-28", 20.5, 4)
        page = self.client.get("/sensor/pot/")
        expected = ["POT 1", "POT-2", "POT-10", "POT-11"]
        self.assertEqual([pot.pk for pot in page.context["pots"]], expected)
        self.assertContains(page, "34.0 cm")
        self.assertContains(page, "6 batang")
        self.assertContains(page, f'href="{self.detail_url}"', count=2)
        payload = self.client.get("/sensor/api/pots/").json()["pots"]
        self.assertEqual([pot["kode_pot"] for pot in payload], expected)
        self.assertEqual(payload[0]["tinggi_terkini_cm"], 34)
        self.assertEqual(payload[0]["jumlah_batang_terkini"], 6)
        self.assertEqual(payload[0]["tanggal_update_terakhir"], "2026-11-04")
        self.assertEqual(payload[0]["jumlah_catatan"], 3)
        self.assertIsNone(payload[1]["tinggi_terkini_cm"])
        self.assertIsNone(payload[1]["jumlah_batang_terkini"])
        self.assertIsNone(payload[1]["tanggal_update_terakhir"])
        self.assertEqual(payload[1]["jumlah_catatan"], 0)

    def test_growth_api_chronology_metadata_and_read_only_contract(self):
        last = self.entry("2026-11-04", 33, 5)
        first = self.entry("2026-10-21", 12, 3)
        middle = self.entry("2026-10-28", 20.5, 4)
        latest = self.entry("2026-11-04", 34, 6)
        response = self.client.get(self.api_url)
        self.assertIn("no-store", response.headers["Cache-Control"])
        payload = response.json()
        self.assertEqual([row["id"] for row in payload["riwayat_pertumbuhan"]], [first.pk, middle.pk, last.pk, latest.pk])
        self.assertEqual([row["hari_ke"] for row in payload["riwayat_pertumbuhan"]], [0, 7, 14, 14])
        self.assertEqual(payload["terkini"], {"tinggi_cm": 34, "jumlah_batang": 6, "tanggal": "2026-11-04"})
        self.assertEqual(payload["pot"], {
            "kode_pot": "POT 1", "jenis_tanaman": "Hanjeli", "tanggal_tanam": "2026-10-21",
            "umur_hari": max(0, (timezone.localdate() - self.pot.tanggal_tanam).days),
            "fase_pertumbuhan": "Bibit", "keterangan": "Tanaman uji",
        })
        for url in (self.api_url, "/sensor/api/pots/"):
            self.assertEqual(self.client.post(url, {}).status_code, 405)
            self.assertEqual(self.client.delete(url).status_code, 405)
        self.assertEqual(PertumbuhanPot.objects.count(), 4)
        self.assertEqual(Pot.objects.count(), 1)

    def test_empty_growth_no_devices_and_missing_pot(self):
        self.assertContains(self.client.get(self.detail_url), "Belum ada catatan pertumbuhan.")
        payload = self.client.get(self.api_url).json()
        self.assertIsNone(payload["terkini"])
        self.assertEqual(payload["riwayat_pertumbuhan"], [])
        env = payload["lingkungan"]
        self.assertIsNone(env["device_id"])
        self.assertIsNone(env["suhu_c"])
        self.assertFalse(env["fallback"])
        self.assertEqual(env["status_tanah_dominan"], "Belum ada data")
        self.assertEqual([row["channel"] for row in env["soil_channels"]], [17, 18, 19])
        self.assertTrue(all(row["adc"] is None and row["status"] is None for row in env["soil_channels"]))
        response = self.client.get("/sensor/api/pots/MISSING/growth/")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"error": "Pot tidak ditemukan."})
        self.assertEqual(self.client.get("/sensor/pot/MISSING/").status_code, 404)

    def test_linked_offline_device_has_priority_and_independent_channels(self):
        device = Device.objects.create(device_id="LINKED", status_koneksi="offline")
        other = Device.objects.create(device_id="OTHER", status_koneksi="online")
        DataWeather.objects.create(device=other, temp=99, rh=99)
        DataWeather.objects.create(device=device, temp=25.2, rh=61.1)
        for channel, adc in ((17, 820), (18, 1650), (19, 2710)):
            DataSoil.objects.create(device=device, address=channel, adc=adc)
        self.pot.device_terpasang = device
        self.pot.save()
        env = self.client.get(self.api_url).json()["lingkungan"]
        self.assertEqual(env["device_id"], "LINKED")
        self.assertEqual(env["status_koneksi"], "offline")
        self.assertFalse(env["fallback"])
        self.assertEqual(env["suhu_c"], 25.2)
        self.assertEqual(env["kelembapan_udara_persen"], 61.1)
        self.assertEqual([(row["channel"], row["adc"], row["status"]) for row in env["soil_channels"]],
                         [(17, 820, "Basah"), (18, 1650, "Normal"), (19, 2710, "Kering")])
        self.assertEqual(env["status_tanah_dominan"], "Kering")
        DataSoil.objects.filter(device=device, address=17).update(adc=2500)
        self.assertEqual(self.client.get(self.api_url).json()["lingkungan"]["status_tanah_dominan"], "Normal")

    def test_environment_fallback_prefers_data_then_online_then_recency(self):
        Device.objects.create(device_id="EMPTY", status_koneksi="online")
        offline = Device.objects.create(device_id="OFFLINE", status_koneksi="offline")
        DataSoil.objects.create(device=offline, address=17, adc=2800)
        self.assertEqual(self.client.get(self.api_url).json()["lingkungan"]["device_id"], offline.pk)
        online = Device.objects.create(device_id="ONLINE", status_koneksi="online")
        first = DataWeather.objects.create(device=online, temp=25)
        DataWeather.objects.filter(pk=first.pk).update(diperbarui_pada=datetime(2026, 10, 1, tzinfo=datetime_timezone.utc))
        self.assertEqual(self.client.get(self.api_url).json()["lingkungan"]["device_id"], online.pk)
        newer = Device.objects.create(device_id="NEWER", status_koneksi="online")
        DataWeather.objects.create(device=newer, temp=26)
        env = self.client.get(self.api_url).json()["lingkungan"]
        self.assertEqual(env["device_id"], newer.pk)
        self.assertTrue(env["fallback"])
        self.assertEqual(env["suhu_c"], 26)

    def test_deleting_pot_cascades_only_its_growth(self):
        self.entry()
        other = Pot.objects.create(kode_pot="POT-2", jenis_tanaman="Hanjeli", tanggal_tanam=date(2026, 10, 21), fase_pertumbuhan="Bibit")
        survivor = self.entry(pot=other)
        self.assertRedirects(self.client.post(reverse("administrasi:pot_delete", args=[self.pot.pk])), "/sensor/pot/")
        self.assertEqual(list(PertumbuhanPot.objects.values_list("pk", flat=True)), [survivor.pk])


class PotGrowthSeedTests(AdminTestCase):
    def setUp(self):
        self.migration = import_module("admin.migrations.0007_seed_pertumbuhan_pot")
        self.apps = MigrationExecutor(connection).loader.project_state([
            ("administrasi", "0007_seed_pertumbuhan_pot"),
        ]).apps
        self.editor = SimpleNamespace(connection=connection)

    def seed(self):
        self.migration.seed_pertumbuhan(self.apps, self.editor)

    def test_seed_empty_database_is_idempotent_and_chronological(self):
        self.seed()
        self.seed()
        self.assertEqual(Pot.objects.count(), 6)
        self.assertEqual(PertumbuhanPot.objects.count(), 30)
        for pot in Pot.objects.all():
            rows = list(pot.riwayat_pertumbuhan.all())
            self.assertEqual([(row.tanggal - pot.tanggal_tanam).days for row in rows], [0, 7, 14, 21, 28])
            self.assertEqual([row.tinggi_cm for row in rows], [12, 20.5, 33, 48.5, 65])
            self.assertEqual([row.jumlah_batang for row in rows], [3, 4, 5, 7, 9])

    def test_seed_preserves_existing_pots_measurements_and_future_simulation(self):
        pot = Pot.objects.create(kode_pot="POT-4", jenis_tanaman="Hanjeli lokal", tanggal_tanam=date(2026, 12, 7), fase_pertumbuhan="Vegetatif", keterangan="Data operator")
        # Dua pengukuran pada hari sama tidak boleh menyebabkan MultipleObjectsReturned.
        for height in (15, 16):
            PertumbuhanPot.objects.create(pot=pot, tanggal=pot.tanggal_tanam, tinggi_cm=height, jumlah_batang=2)
        self.seed()
        self.seed()
        pot.refresh_from_db()
        self.assertEqual((pot.jenis_tanaman, pot.fase_pertumbuhan, pot.keterangan), ("Hanjeli lokal", "Vegetatif", "Data operator"))
        rows = list(pot.riwayat_pertumbuhan.all())
        self.assertEqual([row.tinggi_cm for row in rows], [15, 16, 20.5, 33, 48.5, 65])
        self.assertEqual(rows[-1].tanggal, date(2027, 1, 4))
        self.migration.reverse_seed(self.apps, self.editor)
        self.assertEqual(PertumbuhanPot.objects.count(), 31)
        self.assertEqual(Pot.objects.count(), 6)


class DiversePotSeedTests(AdminTestCase):
    def setUp(self):
        self.migration = import_module("admin.migrations.0008_seed_variasi_25_pot")
        self.apps = MigrationExecutor(connection).loader.project_state([
            ("administrasi", "0008_seed_variasi_25_pot"),
        ]).apps
        self.editor = SimpleNamespace(connection=connection)

    def seed(self):
        self.migration.seed_forward(self.apps, self.editor)

    def test_empty_database_has_25_varied_weekly_series_and_is_idempotent(self):
        self.seed()
        self.assertEqual(Pot.objects.count(), 25)
        self.assertEqual(PertumbuhanPot.objects.count(), 125)
        final_heights, final_stems = [], []
        for number in range(1, 26):
            pot = Pot.objects.get(pk=f"POT-{number}")
            rows = list(pot.riwayat_pertumbuhan.all())
            self.assertEqual(len(rows), 5)
            self.assertEqual([(row.tanggal - pot.tanggal_tanam).days for row in rows], [7, 14, 21, 28, 35])
            self.assertLessEqual(rows[-1].tanggal, date(2026, 12, 8))
            self.assertTrue(all(a.tinggi_cm < b.tinggi_cm for a, b in zip(rows, rows[1:])))
            self.assertEqual([r.jumlah_batang for r in rows], sorted(r.jumlah_batang for r in rows))
            self.assertEqual(rows[0].jumlah_batang, 1)
            final_heights.append(rows[-1].tinggi_cm)
            final_stems.append(rows[-1].jumlah_batang)
        self.assertEqual(final_stems, list(self.migration.TARGET_STEMS))
        self.assertEqual(final_stems.count(5), 2)
        self.assertGreater(len(set(final_heights)), 15)
        self.assertTrue(all(22.5 <= height <= 74.0 for height in final_heights))
        before = list(PertumbuhanPot.objects.order_by("id").values())
        self.seed()
        self.assertEqual(list(PertumbuhanPot.objects.order_by("id").values()), before)
        self.migration.seed_reverse(self.apps, self.editor)
        self.assertEqual(list(PertumbuhanPot.objects.order_by("id").values()), before)
        payload = self.client.get("/sensor/api/pots/").json()["pots"]
        self.assertEqual([p["kode_pot"] for p in payload], [f"POT-{i}" for i in range(1, 26)])
        self.assertTrue(all(p["jumlah_catatan"] == 5 and p["tinggi_terkini_cm"] is not None for p in payload))
        for number in (1, 16, 25):
            self.assertEqual(self.client.get(f"/sensor/pot/POT-{number}/").status_code, 200)
            history = self.client.get(f"/sensor/api/pots/POT-{number}/growth/").json()["riwayat_pertumbuhan"]
            self.assertEqual([row["hari_ke"] for row in history], [7, 14, 21, 28, 35])

    def test_existing_dates_legacy_names_and_non_target_data(self):
        device = Device.objects.create(device_id="SEED-DEVICE")
        for code, planted in (("POT 1", date(2026, 10, 21)), ("POT-4", date(2026, 12, 7)),
                              ("POT-16", date(2026, 12, 28)), ("POT-26", date(2026, 12, 7))):
            pot = Pot.objects.create(kode_pot=code, tanggal_tanam=planted, jenis_tanaman="Hanjeli lokal",
                                     fase_pertumbuhan="Vegetatif", device_terpasang=device, keterangan="Tetap")
            PertumbuhanPot.objects.create(pot=pot, tanggal="2027-01-01", tinggi_cm=65, jumlah_batang=9)
        outside = list(PertumbuhanPot.objects.filter(pot_id="POT-26").values())
        self.seed()
        self.assertFalse(Pot.objects.filter(pk="POT 1").exists())
        self.assertEqual(Pot.objects.get(pk="POT-1").tanggal_tanam, date(2026, 10, 21))
        for number in (4, 16):
            self.assertLessEqual(Pot.objects.get(pk=f"POT-{number}").tanggal_tanam, date(2026, 11, 3))
        for number in (1, 4, 16):
            pot = Pot.objects.get(pk=f"POT-{number}")
            self.assertEqual((pot.jenis_tanaman, pot.fase_pertumbuhan, pot.device_terpasang_id, pot.keterangan),
                             ("Hanjeli lokal", "Vegetatif", device.pk, "Tetap"))
            self.assertEqual(pot.riwayat_pertumbuhan.count(), 5)
            self.assertFalse(pot.riwayat_pertumbuhan.filter(jumlah_batang=9).exists())
        self.assertEqual(list(PertumbuhanPot.objects.filter(pot_id="POT-26").values()), outside)
        connection.check_constraints()

    def test_existing_canonical_code_does_not_overwrite_other_legacy_pot(self):
        for code in ("POT 1", "POT-1"):
            Pot.objects.create(kode_pot=code, tanggal_tanam="2026-10-21", jenis_tanaman="Hanjeli", fase_pertumbuhan="Bibit")
        legacy = PertumbuhanPot.objects.create(pot_id="POT 1", tanggal="2026-11-01", tinggi_cm=12, jumlah_batang=1)
        self.seed()
        self.assertTrue(PertumbuhanPot.objects.filter(pk=legacy.pk, pot_id="POT 1").exists())
        self.assertEqual(Pot.objects.get(pk="POT-1").riwayat_pertumbuhan.count(), 5)


class ExcelExportTests(AdminTestCase):
    POT_HEADER = ["No", "Kode Pot", "Jenis Tanaman", "Tanggal Tanam", "Umur (Hari)", "Fase Pertumbuhan",
                  "Perangkat Terpasang", "Keterangan", "Update Terakhir", "Tinggi Terkini (cm)",
                  "Jumlah Batang", "Total Catatan"]
    GROWTH_HEADER = ["No", "Kode Pot", "Jenis Tanaman", "Tanggal Tanam", "Fase Pertumbuhan", "Tanggal Pengukuran",
                     "Hari Ke-", "Tinggi Tanaman (cm)", "Jumlah Batang"]
    SENSOR_HEADER = ["No", "Waktu Pembacaan", "ID Perangkat", "Suhu Udara (°C)", "Kelembapan Udara (%)",
                     "Nilai ADC Ch 17", "Kondisi Tanah Ch 17", "Nilai ADC Ch 18", "Kondisi Tanah Ch 18",
                     "Nilai ADC Ch 19", "Kondisi Tanah Ch 19"]

    def pot(self, code="POT-1", **kwargs):
        return Pot.objects.create(**{
            "kode_pot": code, "jenis_tanaman": "Hanjeli", "tanggal_tanam": date(2026, 10, 21),
            "fase_pertumbuhan": "Bibit", **kwargs,
        })

    def download(self, url, query=None, filename=None):
        response = self.client.get(url, query or {})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.assertIn("no-store", response.headers["Cache-Control"])
        if filename:
            self.assertEqual(response.headers["Content-Disposition"], f'attachment; filename="{filename}_{timezone.localdate():%Y%m%d}.xlsx"')
        workbook = load_workbook(io.BytesIO(response.content))
        ws = workbook.active
        self.sheet = ws
        expected = ("Rekap Semua Pot", "REKAP DATA SELURUH POT TANAMAN HANJELI") if url == "/sensor/pot/export-csv/" else (
            ("Rekap Data Sensor", "REKAP DATA PEMBACAAN SENSOR IOT") if url == "/sensor/export-csv/" else
            ("Riwayat Pertumbuhan", "RIWAYAT PERTUMBUHAN TANAMAN — POT"))
        self.assertEqual(ws.title, expected[0])
        self.assertTrue(ws["A1"].value.startswith(expected[1]))
        self.assertTrue(ws["A1"].font.bold)
        self.assertEqual(ws["A1"].font.sz, 13)
        self.assertEqual(ws["A1"].font.color.rgb, "001B4332")
        self.assertIn("Dicetak pada:", ws["A2"].value)
        self.assertIn("WIB", ws["A2"].value)
        self.assertEqual(len(ws.merged_cells.ranges), 2)
        self.assertEqual(ws.freeze_panes, "A5")
        self.assertEqual(ws.row_dimensions[4].height, 26)
        self.assertEqual(ws["A4"].fill.fgColor.rgb, "001B4332")
        self.assertEqual(ws["A4"].font.color.rgb, "00FFFFFF")
        self.assertEqual(ws["A4"].alignment.horizontal, "center")
        self.assertTrue(all(cell.value is None for cell in ws[3]))
        for row in ws.iter_rows(min_row=4):
            for cell in row:
                self.assertNotEqual(cell.data_type, "f")
                self.assertEqual(cell.border.bottom.style, "thin")
                self.assertTrue(cell.alignment.wrap_text)
                self.assertGreaterEqual(ws.column_dimensions[cell.column_letter].width, 12)
        result = [list(row) for row in ws.iter_rows(min_row=4, values_only=True)]
        workbook.close()
        return result

    def test_pot_export_natural_order_latest_values_and_no_n_plus_one(self):
        device = Device.objects.create(device_id="CSV-DEVICE")
        for code in ("POT-25", "POT-10", "POT-2", "POT-1"):
            self.pot(code, device_terpasang=device)
        for day, height, stems in (("2026-11-04", 33, 5), ("2026-10-28", 20, 3), ("2026-11-04", 34, 6)):
            PertumbuhanPot.objects.create(pot_id="POT-1", tanggal=day, tinggi_cm=height, jumlah_batang=stems)
        with self.assertNumQueries(1):
            rows = self.download("/sensor/pot/export-csv/", filename="rekap_semua_pot")
        self.assertEqual(rows[0], self.POT_HEADER)
        self.assertEqual([row[1] for row in rows[1:]], ["POT-1", "POT-2", "POT-10", "POT-25"])
        self.assertEqual(rows[1], [1, "POT-1", "Hanjeli", datetime(2026, 10, 21),
                                    max(0, (timezone.localdate() - date(2026, 10, 21)).days),
                                    "Bibit", "CSV-DEVICE", "-", datetime(2026, 11, 4), 34, 6, 3])
        self.assertIn("Jumlah pot: 4", self.sheet["A2"].value)
        self.assertEqual(self.sheet["A5"].fill.fgColor.rgb, "00FFFFFF")
        self.assertEqual(self.sheet["A6"].fill.fgColor.rgb, "00F4F9F6")
        self.assertEqual(self.sheet["J5"].alignment.horizontal, "right")
        self.assertEqual(self.sheet["H5"].alignment.horizontal, "left")
        self.assertEqual(rows[2][-4:], ["-", "-", "-", 0])
        self.assertEqual([row[0] for row in rows[1:]], [1, 2, 3, 4])

    def test_growth_export_is_chronological_stable_and_scoped_to_pot(self):
        self.pot()
        self.pot("POT-2")
        for code, day, height in (("POT-1", "2026-11-04", 33), ("POT-1", "2026-10-28", 20),
                                  ("POT-1", "2026-11-04", 34), ("POT-2", "2026-10-28", 99)):
            PertumbuhanPot.objects.create(pot_id=code, tanggal=day, tinggi_cm=height, jumlah_batang=3)
        rows = self.download("/sensor/pot/POT-1/export-csv/", filename="riwayat_pertumbuhan_POT-1")
        self.assertEqual(rows[0], self.GROWTH_HEADER)
        self.assertIn("Tanggal tanam: 21/10/2026", self.sheet["A2"].value)
        self.assertEqual(rows[1:], [
            [1, "POT-1", "Hanjeli", datetime(2026, 10, 21), "Bibit", datetime(2026, 10, 28), 7, 20, 3],
            [2, "POT-1", "Hanjeli", datetime(2026, 10, 21), "Bibit", datetime(2026, 11, 4), 14, 33, 3],
            [3, "POT-1", "Hanjeli", datetime(2026, 10, 21), "Bibit", datetime(2026, 11, 4), 14, 34, 3],
        ])

    def test_empty_exports_have_headers_missing_pot_is_404_and_writes_are_rejected(self):
        self.assertEqual(self.download("/sensor/pot/export-csv/"), [self.POT_HEADER])
        self.assertEqual(self.download("/sensor/export-csv/"), [self.SENSOR_HEADER])
        self.pot()
        self.assertEqual(self.download("/sensor/pot/POT-1/export-csv/"), [self.GROWTH_HEADER])
        self.assertEqual(self.client.get("/sensor/pot/MISSING/export-csv/").status_code, 404)
        for url in ("/sensor/pot/export-csv/", "/sensor/pot/POT-1/export-csv/", "/sensor/export-csv/"):
            self.assertEqual(self.client.post(url).status_code, 405)
            self.assertEqual(self.client.delete(url).status_code, 405)
        self.assertEqual(Pot.objects.count(), 1)
        self.assertEqual(PertumbuhanPot.objects.count(), 0)

    def test_excel_preserves_unicode_and_formula_like_text_safely(self):
        self.pot("POT 1", jenis_tanaman='Hanjeli é, "lokal"', keterangan="Baris satu\nBaris dua")
        self.pot("POT-2", jenis_tanaman="=1+1", keterangan="  +SUM(1,2)")
        rows = self.download("/sensor/pot/export-csv/")
        self.assertEqual(rows[1][2], 'Hanjeli é, "lokal"')
        self.assertEqual(rows[1][7], "Baris satu\nBaris dua")
        self.assertEqual(rows[2][2], "=1+1")
        self.assertEqual(rows[2][7], "  +SUM(1,2)")
        self.download(reverse("administrasi:export_pot_growth_csv", args=["POT 1"]), filename="riwayat_pertumbuhan_POT_1")

    def test_sensor_export_uses_historical_channels_wib_and_preserves_zero(self):
        device = Device.objects.create(device_id="CSV-DEVICE")
        DataSoil.objects.create(device=device, address=17, adc=999)
        row = Telemetry.objects.create(device_id=device.pk, temperature=0, air_humidity=0, soil_adc=1500,
            raw_payload={"soil": {"nodes": [{"address": 17, "adc": 0}, {"address": 18, "adc": 1200},
                                              {"address": 19, "adc": 2501}]}})
        Telemetry.objects.filter(pk=row.pk).update(received_at=datetime(2026, 12, 9, 20, 30, tzinfo=datetime_timezone.utc))
        rows = self.download("/sensor/export-csv/", filename="rekap_data_sensor")
        self.assertEqual(rows[0], self.SENSOR_HEADER)
        self.assertEqual(rows[1], [1, datetime(2026, 12, 10, 3, 30), "CSV-DEVICE", 0, 0,
                                   0, "Basah", 1200, "Normal", 2501, "Kering"])
        self.assertEqual(self.sheet["G5"].fill.fgColor.rgb, "00DBEAFE")
        self.assertEqual(self.sheet["I5"].fill.fgColor.rgb, "00DCFCE7")
        self.assertEqual(self.sheet["K5"].fill.fgColor.rgb, "00FEE2E2")
        self.assertEqual(self.sheet["D5"].data_type, "n")
        self.assertEqual(self.sheet["D5"].number_format, "0.0")
        self.assertEqual(self.sheet["B5"].data_type, "d")
        self.assertIn("WIB", self.sheet["B5"].number_format)
        self.assertEqual(Telemetry.objects.count(), 1)
        self.assertEqual(DataSoil.objects.get().adc, 999)

    def test_sensor_export_filter_matches_ui_and_ignores_pagination(self):
        for value in (None, -1, 0, 1199, 1200, 2500, 2501):
            Telemetry.objects.create(device_id=f"ADC-{value}", soil_adc=value)
        for number in range(12):
            Telemetry.objects.create(device_id=f"DRY-{number}", soil_adc=2700)
        for status in ("all", "basah", "normal", "kering", " KERING ", "unknown"):
            query = {"status": status, "page": "999"}
            rows = self.download("/sensor/export-csv/", query)
            self.assertIn("Filter status riwayat:", self.sheet["A2"].value)
            json_data = self.client.get("/sensor/data/", query).json()
            self.assertEqual(len(rows) - 1, json_data["pagination"]["total_items"])
            expected = []
            for page in range(1, json_data["pagination"]["total_pages"] + 1):
                data = self.client.get("/sensor/data/", {"status": status, "page": page}).json()
                expected.extend(row["device_id"] for row in data["sensor_history"])
            self.assertEqual([row[2] for row in rows[1:]], expected)
        self.assertEqual(len(self.download("/sensor/export-csv/", {"status": "kering", "page": "abc"})), 14)

    def test_missing_invalid_and_offline_channel_history_is_blank(self):
        for payload in ({}, [], "invalid", {"soil": []}, {"soil": {"nodes": "invalid"}},
                        {"soil": {"nodes": [None, "invalid", {"address": []}, {"address": 17, "adc": "=1"},
                                            {"address": 18, "adc": -1}, {"address": 19, "adc": 3000, "online": False}]}}):
            Telemetry.objects.create(device_id="LEGACY", soil_adc=1500, raw_payload=payload)
        rows = self.download("/sensor/export-csv/")
        self.assertEqual(len(rows), 7)
        self.assertTrue(all(row[5:] == ["-"] * 6 for row in rows[1:]))

    def test_sensor_excel_text_and_formula_protection(self):
        Telemetry.objects.create(device_id="=NODE", soil_adc=1500)
        rows = self.download("/sensor/export-csv/")
        self.assertEqual(rows[1][2], "=NODE")

    def test_export_buttons_and_static_route_precedence(self):
        self.pot()
        self.assertEqual(resolve("/sensor/pot/export-csv/").url_name, "export_pots_csv")
        self.assertContains(self.client.get("/sensor/pot/"), 'href="/sensor/pot/export-csv/"')
        self.assertContains(self.client.get("/sensor/pot/POT-1/"), 'href="/sensor/pot/POT-1/export-csv/"')
        self.assertContains(self.client.get("/sensor/", {"status": "KERING", "page": 2}),
                            'href="/sensor/export-csv/?status=kering"')


class ExcelSqliteConcurrencyTests(SimpleTestCase):
    def test_excel_formatting_releases_reader_lock_before_other_writer_commits(self):
        import sqlite3
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from openpyxl.worksheet.worksheet import Worksheet
        from .views import _excel_response

        # Database file terpisah: tidak menyentuh db.sqlite3 produksi.
        with TemporaryDirectory() as directory:
            path = str(Path(directory) / "export-test.sqlite3")
            reader = sqlite3.connect(path, timeout=0.1)
            writer = sqlite3.connect(path, timeout=0.1)
            try:
                reader.execute("PRAGMA journal_mode=DELETE")
                reader.execute("CREATE TABLE readings (adc INTEGER)")
                reader.executemany("INSERT INTO readings VALUES (?)", [(i,) for i in range(100)])
                reader.commit()
                cursor = reader.execute("SELECT adc FROM readings")
                cursor.fetchone()
                writer.execute("INSERT INTO readings VALUES (999)")
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    writer.commit()
                writer.rollback()
                cursor.close()

                def rows():
                    cursor = reader.execute("SELECT adc FROM readings ORDER BY adc")
                    try:
                        yield from cursor
                    finally:
                        cursor.close()

                original_cell = Worksheet.cell
                commits = []
                def cell_during_export(sheet, row, column, value=None):
                    if row == 5 and column == 1:
                        writer.execute("INSERT INTO readings VALUES (999)")
                        writer.commit()
                        commits.append(True)
                    return original_cell(sheet, row, column, value)

                with patch.object(Worksheet, "cell", cell_during_export):
                    response = _excel_response("test.xlsx", "Sensor", "SENSOR", "Uji", ["ADC"], rows())
                self.assertEqual(commits, [True])
                workbook = load_workbook(io.BytesIO(response.content))
                self.assertEqual(workbook.active.max_row, 104)
                self.assertEqual(workbook.active["A104"].value, 99)
                workbook.close()
                self.assertEqual(writer.execute("SELECT COUNT(*) FROM readings").fetchone()[0], 101)
            finally:
                reader.close()
                writer.close()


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
