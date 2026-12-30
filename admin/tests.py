import io
from openpyxl import load_workbook
import json
from datetime import date, datetime, timedelta, timezone as datetime_timezone
import re
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth.models import User
from django.db import IntegrityError, connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase
from django.urls import resolve, reverse
from django.utils import timezone

from mqtt_receiver.models import Telemetry

from .models import DataSoil, DataWeather, Device, Pot, PertumbuhanPot
from .forms import PotForm, PertumbuhanPotForm
from .templatetags.format_id import angka_id, delta_id, desimal_id, tgl_id, tgl_id_panjang, waktu_id
from .views import klasifikasi_status_tanah, natural_pot_sort_key

WIB = ZoneInfo("Asia/Jakarta")


def make_reading(device_id, channels=None, at=None, **kwargs):
    """Telemetry dengan node tanah per channel ({address: adc}) seperti payload MQTT."""
    fields = {
        "device_id": device_id, "temperature": 25.2, "air_humidity": 61.1,
        "soil_adc": 386, "pump": False, "valve": False,
        "raw_payload": {"soil": {"nodes": [
            {"address": address, "online": True, "adc": adc}
            for address, adc in (channels or {}).items()
        ]}} if channels is not None else {},
    }
    fields.update(kwargs)
    row = Telemetry.objects.create(**fields)
    if at is not None:
        Telemetry.objects.filter(pk=row.pk).update(received_at=at)
        row.refresh_from_db()
    return row


def channel_adc(history_row, channel):
    return next(c["adc"] for c in history_row["soil_channels"] if c["channel"] == channel)


def all_history(client, query):
    """Gabungkan seluruh halaman /sensor/data/ untuk filter yang sama."""
    first = client.get("/sensor/data/", {**query, "page": 1}).json()
    rows = list(first["sensor_history"])
    for page in range(2, first["pagination"]["total_pages"] + 1):
        rows.extend(client.get("/sensor/data/", {**query, "page": page}).json()["sensor_history"])
    return rows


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
        cls.staff_user = User.objects.create_user("staf-uji", is_staff=True)

    def setUp(self):
        # /sensor/* mewajibkan login; aturan akses diuji di AccessControlTests.
        super().setUp()
        self.client.force_login(self.staff_user)


class SensorMonitoringTests(AdminTestCase):
    def setUp(self):
        super().setUp()
        self.device = Device.objects.create(device_id="TEST-SENSOR", status_koneksi="online")
        self.pot = Pot.objects.create(
            kode_pot="POT-TEST", jenis_tanaman="Hanjeli", tanggal_tanam="2026-11-24",
            fase_pertumbuhan="Bibit", device_terpasang=self.device,
        )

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
        self.assertContains(page, "Tidak ada data pembacaan sensor yang sesuai dengan filter saat ini.")
        self.assertRedirects(self.client.get("/sensor"), "/sensor/", status_code=301)
        for old_url in ("/admin", "/admin/", "/admin/sensor/", "/admin-dashboard/", "/main-dashboard/"):
            with self.subTest(old_url=old_url):
                self.assertEqual(self.client.get(old_url).status_code, 404)

    def reading(self, channels=None, at=None, **kwargs):
        return make_reading(self.device.pk, channels, at, **kwargs)

    def test_history_is_paginated_and_polling_never_writes(self):
        DataWeather.objects.create(device=self.device, temp=25.2, rh=61.1, lux=0)
        DataSoil.objects.create(device=self.device, address=18, adc=386)
        for adc in range(21):
            self.reading({18: adc})
        response = self.client.get(reverse("administrasi:data_sensor_json"))
        data = response.json()
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(len(data["sensor_history"]), 10)
        self.assertEqual(channel_adc(data["sensor_history"][0], 18), 20)
        self.assertEqual(channel_adc(data["sensor_history"][-1], 18), 11)
        self.assertEqual(data["total_count"], 21)
        self.assertEqual(data["filters"], {"status": "all", "start_date": "", "end_date": ""})
        self.assertEqual(data["pagination"], {
            "current_page": 1, "total_pages": 3, "total_items": 21,
            "start_index": 1, "end_index": 10,
            "has_previous": False, "has_next": True,
            "previous_page_number": None, "next_page_number": 2,
            "active_status": "all", "start_date": "", "end_date": "",
        })
        second = self.client.get("/sensor/data/?page=2").json()
        self.assertEqual([channel_adc(r, 18) for r in second["sensor_history"]], list(range(10, 0, -1)))
        last = self.client.get("/sensor/data/?page=3").json()
        self.assertEqual([channel_adc(r, 18) for r in last["sensor_history"]], [0])
        self.assertEqual((last["pagination"]["start_index"], last["pagination"]["end_index"]), (21, 21))
        self.assertFalse(last["pagination"]["has_next"])
        self.assertEqual(data["sensor_history"][0]["pots"], [self.pot.pk])
        self.assertEqual(
            [(c["channel"], c["status"]) for c in data["sensor_history"][0]["soil_channels"]],
            [(17, None), (18, "Basah"), (19, None)],
        )
        self.assertEqual(data["devices"][0]["soil"], [{"address": 18, "adc": 386}])
        self.assertEqual(data["summary"]["online"], 1)
        self.client.get(reverse("administrasi:data_sensor_json"))
        self.assertEqual(Telemetry.objects.count(), 21)
        page = self.client.get("/sensor/")
        self.assertContains(page, "POT-TEST")
        self.assertContains(page, "Menampilkan 1–10 dari 21 pembacaan")
        self.assertEqual(page.context["total_count"], 21)

    def make_status_matrix(self):
        """Satu baris per skenario; label = device_id."""
        rows = {
            "MIX": {17: 3000, 18: 500, 19: 1500},       # Kering, Basah, Normal sekaligus
            "WET-17": {17: 1199},
            "ZERO-17": {17: 0},
            "NORMAL-18-LOW": {18: 1200},
            "NORMAL-19-HIGH": {19: 2500},
            "DRY-19": {19: 2501},
            "DRY-18": {18: 4095},
            "NO-NODES": None,
        }
        for label, channels in rows.items():
            make_reading(label, channels)
        # Node tidak valid/offline/di luar channel 17–19 tidak boleh memenuhi kondisi.
        make_reading("OFFLINE-DRY", raw_payload={"soil": {"nodes": [{"address": 19, "online": False, "adc": 3000}]}})
        make_reading("INVALID", raw_payload={"soil": {"nodes": [
            {"address": 17, "adc": "3000"}, {"address": 18, "adc": -1}, {"address": 19, "adc": True},
        ]}})
        make_reading("OTHER-ADDR", raw_payload={"soil": {"nodes": [{"address": 20, "adc": 3000}, {"address": 1, "adc": 100}]}})
        make_reading("SHUFFLED", raw_payload={"soil": {"nodes": [
            {"address": 1, "adc": 9}, {"address": 99}, {"address": 19, "online": True, "adc": 2600},
            {"address": 17, "adc": 100},
        ]}})
        make_reading("NO-ONLINE-KEY", raw_payload={"soil": {"nodes": [{"address": 18, "adc": 1800, "online": None}]}})
        make_reading("LEGACY", soil_adc=3000, raw_payload={})
        make_reading("BROKEN", raw_payload={"soil": {"nodes": "invalid"}})

    def test_status_filter_matches_any_of_three_channels(self):
        self.make_status_matrix()
        expected = {
            "Basah": {"MIX", "WET-17", "ZERO-17", "SHUFFLED"},
            "Normal": {"MIX", "NORMAL-18-LOW", "NORMAL-19-HIGH", "NO-ONLINE-KEY"},
            "Kering": {"MIX", "DRY-19", "DRY-18", "SHUFFLED"},
        }
        total = Telemetry.objects.count()
        for raw_status, status in (("Basah", "Basah"), ("normal", "Normal"), (" KERING ", "Kering"),
                                   ("all", "all"), ("", "all"), ("unknown", "all")):
            with self.subTest(status=raw_status):
                query = {"status": raw_status, "page": "1"}
                payload = self.client.get("/sensor/data/", query).json()
                ids = {row["device_id"] for row in all_history(self.client, query)}
                if status == "all":
                    self.assertEqual(payload["total_count"], total)
                else:
                    self.assertEqual(ids, expected[status])
                    # Filter SQL identik dengan klasifikasi per channel yang ditampilkan.
                    shown = {
                        row["device_id"] for row in all_history(self.client, {})
                        if status in [c["status"] for c in row["soil_channels"]]
                    }
                    self.assertEqual(ids, shown)
                self.assertEqual(payload["pagination"]["active_status"], status)
                self.assertEqual(payload["total_count"], len(ids) if status != "all" else total)
                page = self.client.get("/sensor/", query)
                self.assertEqual(page.context["sensor_history"], payload["sensor_history"])
                self.assertEqual(page.context["pagination"], payload["pagination"])
                self.assertEqual(page.context["total_count"], payload["total_count"])

    def test_date_range_is_inclusive_in_wib_and_invalid_dates_are_ignored(self):
        for label, moment in (
            ("BEFORE", datetime(2026, 11, 30, 23, 59, 59, tzinfo=WIB)),
            ("START", datetime(2026, 12, 1, 0, 0, tzinfo=WIB)),
            ("MIDDLE", datetime(2026, 12, 5, 12, 0, tzinfo=WIB)),
            ("END", datetime(2026, 12, 10, 23, 59, 59, 999999, tzinfo=WIB)),
            ("AFTER", datetime(2026, 12, 11, 0, 0, tzinfo=WIB)),
        ):
            make_reading(label, {17: 1500}, moment)
        cases = (
            ({"start_date": "2026-12-01"}, ["AFTER", "END", "MIDDLE", "START"], ("2026-12-01", "")),
            ({"end_date": "2026-12-10"}, ["END", "MIDDLE", "START", "BEFORE"], ("", "2026-12-10")),
            ({"start_date": "2026-12-01", "end_date": "2026-12-10"}, ["END", "MIDDLE", "START"],
             ("2026-12-01", "2026-12-10")),
            ({"start_date": "2026-12-05", "end_date": "2026-12-05"}, ["MIDDLE"], ("2026-12-05", "2026-12-05")),
            ({"start_date": "2026-12-10", "end_date": "2026-12-01"}, [], ("2026-12-10", "2026-12-01")),
        )
        everything = ["AFTER", "END", "MIDDLE", "START", "BEFORE"]
        for bad in ("abc", "2026-13-01", "2026-02-30", "2026/12/01", "20261201", "2026-12-1", " ", "0000-01-01"):
            cases += (({"start_date": bad, "end_date": bad}, everything, ("", "")),)
        cases += (({"start_date": "0001-01-01", "end_date": "9999-12-31"}, everything, ("0001-01-01", "9999-12-31")),)
        for query, expected, normalized in cases:
            with self.subTest(query=query):
                response = self.client.get("/sensor/data/", query)
                self.assertEqual(response.status_code, 200)
                payload = response.json()
                self.assertEqual([row["device_id"] for row in payload["sensor_history"]], expected)
                self.assertEqual(payload["total_count"], len(expected))
                self.assertEqual((payload["filters"]["start_date"], payload["filters"]["end_date"]), normalized)
                self.assertEqual((payload["pagination"]["start_date"], payload["pagination"]["end_date"]), normalized)
                page = self.client.get("/sensor/", query)
                self.assertEqual(page.status_code, 200)
                self.assertEqual(page.context["total_count"], len(expected))
                self.assertEqual(self.client.get("/sensor/export-csv/", query).status_code, 200)
                if not expected:
                    self.assertContains(page, "Tidak ada data pembacaan sensor yang sesuai dengan filter saat ini.")
                    self.assertContains(page, "Menampilkan 0 dari 0 pembacaan")

    def test_filter_bar_is_compact_and_reflects_active_filters(self):
        page = self.client.get("/sensor/", {"status": "kering", "start_date": "2026-12-01", "end_date": "bad"})
        html = page.content.decode()
        self.assertContains(page, 'id="history-filter-form"')
        self.assertContains(page, '<option value="all">Semua Kondisi</option>', html=True)
        for value in ("Basah", "Normal"):
            self.assertContains(page, f'<option value="{value}">{value}</option>', html=True)
        self.assertContains(page, '<option value="Kering" selected>Kering</option>', html=True)
        self.assertContains(page, 'name="start_date" value="2026-12-01"')
        self.assertContains(page, 'name="end_date" value=""')
        self.assertContains(page, "Dari Tanggal")
        self.assertContains(page, "Sampai Tanggal")
        self.assertContains(page, "Terapkan Filter")
        self.assertContains(page, 'id="filter-reset" href="/sensor/"')
        self.assertContains(page, 'href="/sensor/export-csv/?status=Kering&amp;start_date=2026-12-01"')
        self.assertContains(page, 'id="history-pagination-data"')
        # Tidak ada dropdown perangkat/channel maupun tombol filter lama.
        for removed in ('name="device"', 'name="channel"', 'id="history-filters"'):
            self.assertNotIn(removed, html)
        # Perlindungan polling tetap ada.
        for guard in ("navigationDelay = 300", "requestTimeout = 8000", "refreshInterval = 5000",
                      "AbortController", "latestRequestId"):
            self.assertIn(guard, html)
        self.assertEqual(page.context["filters"], {"status": "Kering", "start_date": "2026-12-01", "end_date": ""})

    def test_filter_applies_before_pagination_across_all_history(self):
        dry_ids = [self.reading({17: 800, 19: 2700}).pk for _ in range(14)]
        for _ in range(23):
            self.reading({17: 800, 18: 1500})
        baseline_devices = self.client.get("/sensor/data/").json()["devices"]
        query = {"status": "Kering", "page": 2}
        response = self.client.get("/sensor/data/", query).json()
        self.assertEqual(response["total_count"], 14)
        self.assertEqual(response["pagination"]["current_page"], 2)
        self.assertEqual(response["pagination"]["total_pages"], 2)
        self.assertEqual((response["pagination"]["start_index"], response["pagination"]["end_index"]), (11, 14))
        self.assertEqual([r["id"] for r in response["sensor_history"]], list(reversed(dry_ids[:4])))
        self.assertEqual(response["devices"], baseline_devices)
        self.reading({18: 2800})
        polled = self.client.get("/sensor/data/", query).json()
        self.assertEqual(polled["pagination"]["current_page"], 2)
        self.assertEqual(polled["pagination"]["active_status"], "Kering")
        self.assertEqual(polled["total_count"], 15)
        self.assertEqual(len(polled["sensor_history"]), 5)

    def test_invalid_pages_status_and_empty_results_are_safe(self):
        for _ in range(11):
            self.reading({17: 1500})
        for page_number, expected in (("bad", 1), ("", 1), ("99999", 2), ("0", 2), ("-1", 2)):
            payload = self.client.get("/sensor/data/", {"status": "unknown", "page": page_number}).json()
            self.assertEqual(payload["pagination"]["current_page"], expected)
            self.assertEqual(payload["pagination"]["active_status"], "all")
        payload = self.client.get("/sensor/data/?status=basah&page=99").json()
        self.assertEqual(payload["sensor_history"], [])
        self.assertEqual(payload["total_count"], 0)
        self.assertEqual(payload["pagination"], {
            "current_page": 1, "total_pages": 1, "total_items": 0,
            "start_index": 0, "end_index": 0,
            "has_previous": False, "has_next": False,
            "previous_page_number": None, "next_page_number": None,
            "active_status": "Basah", "start_date": "", "end_date": "",
        })

    def test_equal_timestamps_have_stable_id_order(self):
        ids = [self.reading({18: 1500}).pk for _ in range(12)]
        Telemetry.objects.filter(pk__in=ids).update(
            received_at=datetime(2026, 11, 25, tzinfo=datetime_timezone.utc),
        )
        first = self.client.get("/sensor/data/?status=Normal&page=1").json()
        second = self.client.get("/sensor/data/?status=Normal&page=2").json()
        self.assertEqual(
            [row["id"] for row in first["sensor_history"] + second["sensor_history"]],
            list(reversed(ids)),
        )

    def test_out_of_range_pages_keep_filters_in_html_and_json(self):
        dry = [self.reading({18: 2700}).pk for _ in range(12)]
        for _ in range(15):
            self.reading({18: 800})
        for page, expected in (("999", 2), ("-1", 2), ("abc", 1), ("", 1)):
            with self.subTest(page=page):
                query = {"status": "KERING", "page": page}
                payload = self.client.get("/sensor/data/", query).json()
                html = self.client.get("/sensor/", query)
                self.assertEqual(payload["pagination"]["current_page"], expected)
                self.assertEqual(payload["pagination"]["active_status"], "Kering")
                self.assertEqual(payload["pagination"], html.context["pagination"])
                self.assertEqual(payload["sensor_history"], html.context["sensor_history"])
                self.assertTrue(all(row["soil_channels"][1]["status"] == "Kering" for row in payload["sensor_history"]))
        # Halaman menyusut saat polling: gunakan halaman tersedia, filter tetap.
        Telemetry.objects.filter(pk__in=dry).delete()
        query = {"status": "kering", "page": "999"}
        payload = self.client.get("/sensor/data/", query).json()
        self.assertEqual(payload["pagination"]["current_page"], 1)
        self.assertEqual(payload["pagination"]["active_status"], "Kering")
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
            self.assertContains(page, f'{alert["device_id"]} — Channel {alert["channel"]} (ADC: {angka_id(alert["adc"])}) — Kering')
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
            make_reading(device.pk, {17: 800})
        payload = self.assert_alerts([
            {"device_id": device.pk, "channel": 18, "adc": 2700, "status": "Kering"},
        ], {"status": "basah", "page": 2})
        self.assertEqual(payload["pagination"]["current_page"], 2)
        self.assertEqual(payload["pagination"]["active_status"], "Basah")
        self.assertEqual(len(payload["sensor_history"]), 1)
        self.assertEqual(payload["sensor_history"][0]["soil_channels"][0]["status"], "Basah")


class DeviceCrudTests(AdminTestCase):
    def setUp(self):
        super().setUp()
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
        client.force_login(self.staff_user)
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
        self.assertEqual(device["last_seen_label"], "25 Nov 2026 10:56:49 WIB")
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
            self.assertContains(response, "Tanggal tanam tidak boleh melewati tanggal pengukuran paling awal (01 Des 2026).")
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
        super().setUp()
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
                self.assertContains(response, "Tanggal pengukuran tidak boleh lebih awal dari tanggal tanam pot (21 Okt 2026).")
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
        self.assertContains(page, "34,0 cm")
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
        csrf_client.force_login(self.staff_user)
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
        self.assertContains(page, "34,0 cm")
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
        super().setUp()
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
        super().setUp()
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
        with self.assertNumQueries(3):  # sesi + user login + 1 query data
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
        self.assertIn("Tanggal tanam: 21 Okt 2026", self.sheet["A2"].value)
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
        for value in (0, 1199, 1200, 2500, 2501):
            make_reading(f"ADC-{value}", {19: value})
        make_reading("NO-SOIL")
        for number in range(12):
            make_reading(f"DRY-{number}", {17: 500, 18: 2700})
        for status, label in (("all", "Semua Kondisi"), ("basah", "Basah"), ("Normal", "Normal"),
                              ("kering", "Kering"), (" KERING ", "Kering"), ("unknown", "Semua Kondisi")):
            with self.subTest(status=status):
                query = {"status": status, "page": "999"}
                rows = self.download("/sensor/export-csv/", query)
                self.assertIn(f"Filter: Kondisi={label} | Tanggal=Semua Tanggal", self.sheet["A2"].value)
                json_data = self.client.get("/sensor/data/", query).json()
                html = self.client.get("/sensor/", query)
                self.assertEqual(len(rows) - 1, json_data["total_count"])
                self.assertEqual(html.context["total_count"], json_data["total_count"])
                self.assertIn(f"Total {json_data['total_count']} pembacaan", self.sheet["A2"].value)
                expected = [row["device_id"] for row in all_history(self.client, {"status": status})]
                self.assertEqual([row[2] for row in rows[1:]], expected)
        self.assertEqual(len(self.download("/sensor/export-csv/", {"status": "kering", "page": "abc"})), 14)

    def test_sensor_export_status_and_date_range_match_table_and_json(self):
        for label, channels, moment in (
            ("DRY-BEFORE", {17: 3000}, datetime(2026, 11, 30, 23, 59, tzinfo=WIB)),
            ("DRY-FIRST", {18: 2600}, datetime(2026, 12, 1, 0, 0, tzinfo=WIB)),
            ("WET-INSIDE", {17: 100}, datetime(2026, 12, 4, 8, 0, tzinfo=WIB)),
            ("DRY-LAST", {17: 100, 19: 2501}, datetime(2026, 12, 10, 23, 59, 59, tzinfo=WIB)),
            ("DRY-AFTER", {19: 4000}, datetime(2026, 12, 11, 0, 0, tzinfo=WIB)),
        ):
            make_reading(label, channels, moment)
        query = {"status": "Kering", "start_date": "2026-12-01", "end_date": "2026-12-10"}
        rows = self.download("/sensor/export-csv/", query, filename="rekap_data_sensor")
        self.assertIn("Filter: Kondisi=Kering | Tanggal=01 Des 2026 s.d. 10 Des 2026", self.sheet["A2"].value)
        self.assertEqual([row[2] for row in rows[1:]], ["DRY-LAST", "DRY-FIRST"])
        self.assertEqual(rows[1][1], datetime(2026, 12, 10, 23, 59, 59))
        self.assertEqual(rows[1][5:], [100, "Basah", "-", "-", 2501, "Kering"])
        json_data = self.client.get("/sensor/data/", query).json()
        html = self.client.get("/sensor/", query)
        self.assertEqual(json_data["total_count"], 2)
        self.assertEqual(html.context["total_count"], 2)
        self.assertEqual([row["device_id"] for row in json_data["sensor_history"]], ["DRY-LAST", "DRY-FIRST"])
        self.assertEqual(html.context["sensor_history"], json_data["sensor_history"])
        self.assertContains(html, "Menampilkan 1–2 dari 2 pembacaan")
        self.assertContains(html, 'href="/sensor/export-csv/?status=Kering&amp;start_date=2026-12-01&amp;end_date=2026-12-10"')
        # Sebagian rentang & tanggal tidak valid tercermin di ringkasan.
        self.download("/sensor/export-csv/", {"start_date": "2026-12-05"})
        self.assertIn("Filter: Kondisi=Semua Kondisi | Tanggal=sejak 05 Des 2026", self.sheet["A2"].value)
        self.download("/sensor/export-csv/", {"end_date": "2026-12-05", "start_date": "invalid"})
        self.assertIn("Tanggal=s.d. 05 Des 2026", self.sheet["A2"].value)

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
                            'href="/sensor/export-csv/?status=Kering"')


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
        # Dua pesan pada jam yang sama -> satu baris riwayat (hourly upsert).
        self.assertEqual(Telemetry.objects.count(), 1)
        payload["soil"]["nodes"][1]["adc"] = 2501
        deliver("telemetry", json.dumps(payload).encode())
        self.assertEqual(DataSoil.objects.get().adc, 2501)
        self.assertEqual(Telemetry.objects.first().soil_adc, 2501)
        deliver("status", b"offline")
        self.assertEqual(Device.objects.get(pk="TEST-WORKER").status_koneksi, "offline")
        deliver("config", b"ignored")
        self.assertEqual(Telemetry.objects.count(), 1)


class HourlyTelemetryStorageTests(AdminTestCase):
    """Riwayat Telemetry: 1 baris per jam WIB per perangkat, maksimal 24 baris."""

    DEVICE = "HOURLY-DEVICE"

    @staticmethod
    def payload(device_id, temp, rh, ch17, ch18, ch19, **extra):
        return {
            "device_id": device_id, "pump": False, "valve": False, "state": "idle", "status": "ok",
            "weather": {"nodes": [{"address": 1, "online": True, "temp": temp, "rh": rh, "lux": 10}]},
            "soil": {"nodes": [
                {"address": 17, "online": True, "adc": ch17},
                {"address": 18, "online": True, "adc": ch18},
                {"address": 19, "online": True, "adc": ch19},
            ]},
            **extra,
        }

    def save(self, moment, temp=25.0, rh=60.0, ch17=1500, ch18=1500, ch19=1500, device_id=None):
        from mqtt_receiver.mqtt_client import save_telemetry

        device_id = device_id or self.DEVICE
        return save_telemetry(self.payload(device_id, temp, rh, ch17, ch18, ch19), waktu=moment)

    def rows(self, device_id=None):
        return list(Telemetry.objects.filter(device_id=device_id or self.DEVICE).order_by("received_at"))

    def test_same_hour_updates_single_row_with_latest_values(self):
        first = self.save(datetime(2026, 12, 14, 10, 0, tzinfo=WIB), temp=24.0, ch17=800)
        self.save(datetime(2026, 12, 14, 10, 30, tzinfo=WIB), temp=26.0, ch18=2000)
        last = self.save(datetime(2026, 12, 14, 10, 59, 59, 999999, tzinfo=WIB),
                         temp=28.5, rh=71.0, ch17=900, ch18=1300, ch19=2600)
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row.pk, first.pk)
        self.assertEqual(last.pk, first.pk)
        self.assertEqual(row.received_at, datetime(2026, 12, 14, 10, 59, 59, 999999, tzinfo=WIB))
        self.assertEqual((row.temperature, row.air_humidity, row.soil_adc), (28.5, 71.0, 900))
        self.assertEqual(
            {node["address"]: node["adc"] for node in row.raw_payload["soil"]["nodes"]},
            {17: 900, 18: 1300, 19: 2600},
        )

    def test_hour_boundaries_use_wib_and_create_separate_rows(self):
        self.save(datetime(2026, 12, 14, 10, 59, 59, tzinfo=WIB), ch17=100)
        self.save(datetime(2026, 12, 14, 11, 0, tzinfo=WIB), ch17=200)
        # 04:30 UTC = 11:30 WIB -> slot jam yang sama dengan 11:00 WIB.
        self.save(datetime(2026, 12, 14, 4, 30, tzinfo=datetime_timezone.utc), ch17=300)
        # Tengah malam WIB adalah jam baru walau di UTC masih tanggal sebelumnya.
        self.save(datetime(2026, 12, 15, 0, 5, tzinfo=WIB), ch17=400)
        rows = self.rows()
        self.assertEqual(
            [(timezone.localtime(row.received_at, WIB).strftime("%Y-%m-%d %H:%M"), row.soil_adc) for row in rows],
            [("2026-12-14 10:59", 100), ("2026-12-14 11:30", 300), ("2026-12-15 00:05", 400)],
        )

    def test_extra_rows_in_same_hour_are_cleaned_up(self):
        moment = datetime(2026, 12, 14, 9, 0, tzinfo=WIB)
        for minute in (1, 2, 3):
            make_reading(self.DEVICE, {17: 1000 + minute}, moment.replace(minute=minute))
        make_reading(self.DEVICE, {17: 1}, moment - timedelta(hours=1))
        saved = self.save(moment.replace(minute=45), ch17=2222)
        rows = self.rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1].pk, saved.pk)
        self.assertEqual(rows[-1].soil_adc, 2222)
        self.assertEqual(rows[0].soil_adc, 386)  # jam sebelumnya tidak tersentuh

    def test_rolling_window_keeps_24_newest_hours_per_device(self):
        start = datetime(2026, 12, 1, 0, 15, tzinfo=WIB)
        other = self.save(start, device_id="OTHER-DEVICE")
        for hour in range(26):
            self.save(start + timedelta(hours=hour), ch19=hour)
            rows = self.rows()
            with self.subTest(hour=hour + 1):
                self.assertEqual(len(rows), min(hour + 1, 24))
                self.assertEqual(rows[-1].raw_payload["soil"]["nodes"][2]["adc"], hour)
        rows = self.rows()
        # Jam ke-25 dan ke-26 menggeser dua jam paling lama (jam 0 dan 1).
        self.assertEqual([row.raw_payload["soil"]["nodes"][2]["adc"] for row in rows], list(range(2, 26)))
        self.assertEqual(rows[0].received_at, start + timedelta(hours=2))
        slots = {timezone.localtime(row.received_at, WIB).replace(minute=0) for row in rows}
        self.assertEqual(len(slots), 24)
        # Perangkat lain tidak ikut terpangkas.
        self.assertEqual([row.pk for row in self.rows("OTHER-DEVICE")], [other.pk])
        # Pembaruan di jam terbaru tidak menambah baris.
        self.save(start + timedelta(hours=25, minutes=30), ch19=999)
        self.assertEqual(len(self.rows()), 24)
        self.assertEqual(self.rows()[-1].raw_payload["soil"]["nodes"][2]["adc"], 999)

    def test_legacy_per_second_history_is_compacted_on_next_save(self):
        start = datetime(2026, 11, 1, 0, 0, tzinfo=WIB)
        legacy = []
        for hour in range(30):
            for second in (5, 20, 40):
                legacy.append(make_reading(self.DEVICE, {17: hour * 100 + second},
                                           start + timedelta(hours=hour, seconds=second)))
        self.save(start + timedelta(hours=30))
        rows = self.rows()
        self.assertEqual(len(rows), 24)
        slots = [timezone.localtime(row.received_at, WIB).replace(minute=0, second=0) for row in rows]
        self.assertEqual(len(set(slots)), 24)
        # Tiap jam lama mempertahankan pembacaan terakhirnya (detik ke-40).
        self.assertEqual(rows[0].raw_payload["soil"]["nodes"][0]["adc"], 7 * 100 + 40)

    def test_admin_pages_json_export_and_alert_work_with_24_hourly_rows(self):
        from mqtt_worker import process_telemetry

        start = datetime(2026, 12, 1, 8, 0, tzinfo=WIB)
        for hour in range(26):
            dry = 2600 if hour % 2 else 900
            self.save(start + timedelta(hours=hour), ch17=dry, ch18=1500, ch19=300)
        # Pesan terbaru lewat worker: memperbarui snapshot -> banner penyiraman.
        process_telemetry(self.DEVICE, self.payload(self.DEVICE, 27.0, 65.0, 3000, 1500, 300))
        self.assertEqual(len(self.rows()), 24)

        payload = self.client.get("/sensor/data/").json()
        self.assertEqual(payload["total_count"], 24)
        self.assertEqual(payload["pagination"]["total_pages"], 3)
        self.assertTrue(payload["needs_watering"])
        self.assertEqual(payload["watering_alerts"][0]["channel"], 17)
        self.assertEqual(payload["sensor_history"][0]["soil_channels"][0]["status"], "Kering")

        page = self.client.get("/sensor/")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["total_count"], 24)
        self.assertContains(page, "Menampilkan 1–10 dari 24 pembacaan")
        self.assertContains(page, "Channel 17 (ADC: 3.000)")

        response = self.client.get("/sensor/export-csv/")
        self.assertEqual(response.status_code, 200)
        sheet = load_workbook(io.BytesIO(response.content)).active
        self.assertEqual(sheet.max_row, 4 + 24)

        for status in ("Kering", "Basah", "Normal"):
            with self.subTest(status=status):
                data = self.client.get("/sensor/data/", {"status": status}).json()
                workbook = load_workbook(io.BytesIO(self.client.get("/sensor/export-csv/", {"status": status}).content))
                self.assertEqual(workbook.active.max_row - 4, data["total_count"])
                self.assertEqual(self.client.get("/sensor/", {"status": status}).context["total_count"],
                                 data["total_count"])
        # Basah & Normal ada di setiap jam (ch19=300, ch18=1500).
        self.assertEqual(self.client.get("/sensor/data/", {"status": "Basah"}).json()["total_count"], 24)


class BulkGrowthInputTests(AdminTestCase):
    """Input Massal Pertumbuhan: banyak pot dalam satu form dan satu transaksi."""

    URL = "/sensor/pot/input-massal/"
    DAY = "2026-12-21"

    def setUp(self):
        super().setUp()
        # Dibuat acak agar urutan alami benar-benar diuji.
        numbers = list(range(1, 26))
        for number in numbers[::2] + numbers[1::2]:
            Pot.objects.create(
                kode_pot=f"POT-{number}", jenis_tanaman="Hanjeli",
                tanggal_tanam=date(2026, 11, 1), fase_pertumbuhan="Vegetatif",
            )

    def post_rows(self, rows, tanggal=None, **extra):
        data = {"tanggal": self.DAY if tanggal is None else tanggal, **extra}
        for code, (tinggi, batang) in rows.items():
            data[f"tinggi_cm::{code}"] = tinggi
            data[f"jumlah_batang::{code}"] = batang
        return self.client.post(self.URL, data)

    def row_errors(self, response):
        return {row["pot"].pk: row["errors"] for row in response.context["rows"] if row["errors"]}

    def test_get_lists_pots_in_natural_order_with_latest_reference_and_today(self):
        PertumbuhanPot.objects.create(pot_id="POT-2", tanggal="2026-11-10", tinggi_cm=10, jumlah_batang=2)
        PertumbuhanPot.objects.create(pot_id="POT-2", tanggal="2026-12-01", tinggi_cm=21.5, jumlah_batang=4)
        PertumbuhanPot.objects.create(pot_id="POT-2", tanggal="2026-11-20", tinggi_cm=15, jumlah_batang=3)
        self.assertEqual(resolve(self.URL).url_name, "input_massal_pertumbuhan")
        self.assertEqual(reverse("administrasi:input_massal_pertumbuhan"), self.URL)
        with self.assertNumQueries(3):  # sesi + user login + 1 query data
            response = self.client.get(self.URL)
        self.assertEqual(response.status_code, 200)
        codes = [row["pot"].pk for row in response.context["rows"]]
        self.assertEqual(codes, [f"POT-{n}" for n in range(1, 26)])
        html = response.content.decode()
        positions = [html.index(f'name="tinggi_cm::POT-{n}"') for n in (1, 2, 9, 10, 25)]
        self.assertEqual(positions, sorted(positions))
        today = timezone.localdate(timezone.now(), ZoneInfo("Asia/Jakarta")).isoformat()
        self.assertEqual(response.context["tanggal"], today)
        self.assertContains(response, f'name="tanggal" value="{today}"')
        # Referensi = pengukuran tanggal terbaru (bukan yang terakhir dibuat).
        self.assertContains(response, "01 Des 2026 · 21,5 cm · 4 batang")
        self.assertContains(response, "Belum ada pengukuran")
        for text in ("Tanggal Pengukuran", "Kode Pot", "Pengukuran Terakhir (Referensi)", "Tinggi (cm)",
                     "Jumlah Batang", "Simpan Semua Pengukuran", "Kosongkan Isian", "Kembali ke Kelola Pot",
                     "0 dari 25 pot terisi", "csrfmiddlewaretoken"):
            self.assertContains(response, text)
        # Route detail pot tetap berfungsi dan "input-massal" tidak bisa jadi kode pot.
        self.assertEqual(self.client.get("/sensor/pot/POT-1/").status_code, 200)
        self.assertEqual(resolve("/sensor/pot/POT-1/").url_name, "pot_detail")
        form = PotForm(data={"kode_pot": "Input-Massal", "jenis_tanaman": "Hanjeli",
                             "tanggal_tanam": "2026-11-01", "fase_pertumbuhan": "Bibit"})
        self.assertFalse(form.is_valid())
        self.assertIn("kata cadangan sistem", form.errors["kode_pot"][0])
        self.assertEqual(self.client.put(self.URL).status_code, 405)

    def test_kelola_pot_has_bulk_input_button(self):
        self.assertContains(self.client.get("/sensor/pot/"), f'href="{self.URL}"')
        self.assertContains(self.client.get("/sensor/pot/"), "Input Massal Pertumbuhan")

    def test_post_all_25_pots_saves_exact_values_and_redirects_with_message(self):
        rows = {f"POT-{n}": (f"{10 + n}.5", str(n % 7 + 1)) for n in range(1, 26)}
        response = self.post_rows(rows)
        # Jangan ikuti redirect di sini agar pesan sukses belum terbaca.
        self.assertRedirects(response, "/sensor/pot/", fetch_redirect_response=False)
        saved = {row.pot_id: row for row in PertumbuhanPot.objects.all()}
        self.assertEqual(len(saved), 25)
        for n in range(1, 26):
            row = saved[f"POT-{n}"]
            self.assertEqual(row.tanggal, date(2026, 12, 21))
            self.assertEqual(row.tinggi_cm, 10 + n + 0.5)
            self.assertEqual(row.jumlah_batang, n % 7 + 1)
        page = self.client.get("/sensor/pot/")
        self.assertContains(page, "Berhasil menyimpan pengukuran 25 pot untuk tanggal 21 Des 2026.")
        self.assertContains(page, "35,5 cm")  # POT-25 kini memakai tinggi terbaru

    def test_blank_rows_are_skipped_and_only_filled_rows_saved(self):
        rows = {f"POT-{n}": ("", "") for n in range(1, 26)}
        rows.update({"POT-3": ("12", "2"), "POT-7": ("8.25", "1"), "POT-10": (" 30 ", " 5 "),
                     "POT-18": ("14", "3"), "POT-25": ("40", "6")})
        response = self.post_rows(rows)
        self.assertRedirects(response, "/sensor/pot/", fetch_redirect_response=False)
        self.assertEqual(
            sorted(PertumbuhanPot.objects.values_list("pot_id", "tinggi_cm", "jumlah_batang")),
            sorted([("POT-3", 12, 2), ("POT-7", 8.25, 1), ("POT-10", 30, 5), ("POT-18", 14, 3), ("POT-25", 40, 6)]),
        )
        self.assertContains(self.client.get("/sensor/pot/"), "Berhasil menyimpan pengukuran 5 pot")

    def test_any_invalid_row_cancels_everything_and_preserves_input(self):
        PertumbuhanPot.objects.create(pot_id="POT-9", tanggal="2026-11-15", tinggi_cm=9, jumlah_batang=2)
        before = list(PertumbuhanPot.objects.values())
        rows = {
            "POT-1": ("12.5", "3"),          # valid, tetap tidak boleh tersimpan
            "POT-2": ("15", ""),             # hanya tinggi
            "POT-3": ("", "4"),              # hanya batang
            "POT-4": ("-5", "2"),            # negatif
            "POT-5": ("abc", "2"),           # bukan angka
            "POT-6": ("0", "2"),             # tinggi harus > 0
            "POT-7": ("10", "1.5"),          # batang bukan bulat
            "POT-8": ("10", "0"),            # batang minimal 1
            "POT-11": ("nan", "2"),          # bukan angka berhingga
            "POT-12": ("22", "5"),           # valid
        }
        response = self.post_rows(rows)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(PertumbuhanPot.objects.values()), before)
        errors = self.row_errors(response)
        self.assertEqual(set(errors), {"POT-2", "POT-3", "POT-4", "POT-5", "POT-6", "POT-7", "POT-8", "POT-11"})
        for code in ("POT-2", "POT-3"):
            self.assertIn("Isi tinggi tanaman dan jumlah batang sekaligus", errors[code][0])
        self.assertIn("Tinggi tanaman harus berupa angka lebih dari 0 cm.", errors["POT-4"])
        self.assertIn("Tinggi tanaman harus berupa angka lebih dari 0 cm.", errors["POT-5"])
        self.assertIn("Tinggi tanaman harus berupa angka lebih dari 0 cm.", errors["POT-6"])
        self.assertIn("Jumlah batang harus bilangan bulat minimal 1.", errors["POT-7"])
        self.assertIn("Jumlah batang harus bilangan bulat minimal 1.", errors["POT-8"])
        self.assertContains(response, "Data belum disimpan.")
        self.assertContains(response, "Perbaiki 8 baris pot")
        self.assertContains(response, "bulk-row-error")
        self.assertContains(response, 'id="bulk-error-2"')
        # Semua isian (valid maupun salah) dikembalikan utuh.
        for code, (tinggi, batang) in rows.items():
            self.assertContains(response, f'name="tinggi_cm::{code}" value="{tinggi}"')
            self.assertContains(response, f'name="jumlah_batang::{code}" value="{batang}"')
        self.assertContains(response, f'name="tanggal" value="{self.DAY}"')

    def test_measurement_before_planting_date_is_rejected_per_row(self):
        Pot.objects.filter(pk="POT-4").update(tanggal_tanam=date(2026, 12, 25))
        response = self.post_rows({"POT-1": ("10", "2"), "POT-4": ("10", "2")})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.row_errors(response), {"POT-4": [
            "Tanggal pengukuran tidak boleh lebih awal dari tanggal tanam pot (25 Des 2026)."
        ]})
        self.assertFalse(PertumbuhanPot.objects.exists())

    def test_invalid_or_missing_global_date_saves_nothing_and_keeps_values(self):
        for tanggal in ("", "2026-13-40", "21/12/2026", "2026-12-1", "kemarin"):
            with self.subTest(tanggal=tanggal):
                response = self.post_rows({"POT-1": ("10", "2"), "POT-2": ("-1", "2")}, tanggal=tanggal)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "Tanggal pengukuran wajib diisi dengan format YYYY-MM-DD yang valid.")
                self.assertContains(response, 'name="tinggi_cm::POT-1" value="10"')
                # Kesalahan nilai tetap dilaporkan; tanggal tidak diulang per baris.
                self.assertEqual(set(self.row_errors(response)), {"POT-2"})
                self.assertFalse(PertumbuhanPot.objects.exists())

    def test_empty_submission_shows_warning_and_creates_nothing(self):
        for rows in ({}, {f"POT-{n}": ("", " ") for n in range(1, 26)}):
            with self.subTest(rows=len(rows)):
                response = self.post_rows(rows)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "Belum ada pot yang diisi.")
                self.assertNotContains(response, "Data belum disimpan.")
                self.assertFalse(PertumbuhanPot.objects.exists())

    def test_duplicate_pot_and_date_is_reported_without_overwriting(self):
        old = PertumbuhanPot.objects.create(pot_id="POT-5", tanggal=self.DAY, tinggi_cm=11, jumlah_batang=2)
        response = self.post_rows({"POT-5": ("99", "9"), "POT-6": ("20", "3")})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.row_errors(response), {"POT-5": [
            "Pengukuran POT-5 untuk tanggal 21 Des 2026 sudah ada. Ubah data tersebut lewat halaman detail pot."
        ]})
        self.assertContains(response, 'href="/sensor/pot/POT-5/"')
        self.assertContains(response, "Buka detail POT-5 untuk mengedit")
        self.assertEqual(list(PertumbuhanPot.objects.values_list("pk", "tinggi_cm", "jumlah_batang")),
                         [(old.pk, 11, 2)])
        # Tanggal lain untuk pot yang sama tetap boleh.
        self.assertRedirects(self.post_rows({"POT-5": ("99", "9")}, tanggal="2026-12-22"), "/sensor/pot/")
        self.assertEqual(PertumbuhanPot.objects.filter(pot_id="POT-5").count(), 2)

    def test_duplicate_created_during_save_rolls_back_whole_batch(self):
        from django.db.models.query import QuerySet

        original = QuerySet.select_for_update

        def concurrent_insert(queryset, *args, **kwargs):
            # Simulasikan input bersamaan yang menyimpan POT-2 tepat sebelum pemeriksaan ulang.
            if not PertumbuhanPot.objects.filter(pot_id="POT-2", tanggal=self.DAY).exists():
                PertumbuhanPot.objects.create(pot_id="POT-2", tanggal=self.DAY, tinggi_cm=5, jumlah_batang=1)
            return original(queryset, *args, **kwargs)

        with patch.object(QuerySet, "select_for_update", concurrent_insert):
            response = self.post_rows({"POT-1": ("10", "2"), "POT-2": ("12", "3")})
        self.assertEqual(response.status_code, 200)
        self.assertIn("sudah ada", self.row_errors(response)["POT-2"][0])
        # Batch dibatalkan; tidak ada data baru dari form ini.
        self.assertFalse(PertumbuhanPot.objects.filter(tinggi_cm__in=[10, 12]).exists())

    def test_unknown_pot_in_submission_is_rejected(self):
        response = self.post_rows({"POT-1": ("10", "2"), "POT-99": ("10", "2")})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Pot POT-99 tidak ditemukan lagi.")
        self.assertFalse(PertumbuhanPot.objects.exists())

    def test_bulk_data_appears_chronologically_in_growth_api(self):
        PertumbuhanPot.objects.create(pot_id="POT-3", tanggal="2026-11-20", tinggi_cm=10, jumlah_batang=2)
        PertumbuhanPot.objects.create(pot_id="POT-3", tanggal="2026-12-10", tinggi_cm=30, jumlah_batang=4)
        self.assertRedirects(self.post_rows({"POT-3": ("20.5", "3")}, tanggal="2026-12-01"), "/sensor/pot/")
        data = self.client.get("/sensor/api/pots/POT-3/growth/").json()
        self.assertEqual(
            [(row["tanggal"], row["tinggi_cm"], row["jumlah_batang"], row["hari_ke"]) for row in data["riwayat_pertumbuhan"]],
            [("2026-11-20", 10, 2, 19), ("2026-12-01", 20.5, 3, 30), ("2026-12-10", 30, 4, 39)],
        )
        self.assertEqual(data["terkini"]["tinggi_cm"], 30)
        pots = {pot["kode_pot"]: pot for pot in self.client.get("/sensor/api/pots/").json()["pots"]}
        self.assertEqual(pots["POT-3"]["jumlah_catatan"], 3)
        self.assertEqual(list(pots)[:3], ["POT-1", "POT-2", "POT-3"])

    def test_bulk_input_requires_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.staff_user)
        self.assertEqual(client.post(self.URL, {"tanggal": self.DAY, "tinggi_cm::POT-1": "1",
                                                 "jumlah_batang::POT-1": "1"}).status_code, 403)
        self.assertFalse(PertumbuhanPot.objects.exists())


class PotGrowthChartTests(AdminTestCase):
    """Detail pot: grafik pertumbuhan, selisih kenaikan (delta), KPI, dan pagination riwayat."""

    # (tinggi_cm, jumlah_batang) kronologis naik; mencakup naik, tetap, dan turun.
    SERIES = [
        (10.0, 2), (12.5, 3), (12.5, 3), (11.5, 2), (15.0, 4), (20.3, 4), (20.3, 5), (25.0, 5),
        (24.9, 4), (30.0, 6), (31.1, 6), (33.0, 7), (33.0, 7), (32.0, 7), (40.0, 8), (41.5, 8), (45.0, 9),
    ]

    def setUp(self):
        super().setUp()
        self.pot = Pot.objects.create(
            kode_pot="POT-7", jenis_tanaman="Hanjeli", tanggal_tanam=date(2026, 10, 25),
            fase_pertumbuhan="Vegetatif",
        )
        self.url = reverse("administrasi:pot_detail", args=[self.pot.pk])

    def day(self, index):
        # Dua catatan terakhir sengaja di tanggal yang sama: urutan memakai ID.
        return date(2026, 11, 1) + timedelta(days=7 * min(index, len(self.SERIES) - 2))

    def create_series(self):
        # Disimpan acak (kecuali pasangan bertanggal sama) agar urutan bukan dari ID semata.
        order = [15, 16] + list(range(14, -1, -1))
        created = {}
        for index in order:
            tinggi, batang = self.SERIES[index]
            created[index] = PertumbuhanPot.objects.create(
                pot=self.pot, tanggal=self.day(index), tinggi_cm=tinggi, jumlah_batang=batang,
            )
        return [created[index] for index in range(len(self.SERIES))]

    def chart_points(self, response):
        html = response.content.decode()
        start = html.index('<script id="growth-chart-data" type="application/json">') + len(
            '<script id="growth-chart-data" type="application/json">')
        return json.loads(html[start:html.index("</script>", start)])

    def test_zero_measurements_show_empty_state_without_chart(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["progres"])
        self.assertEqual(response.context["grafik_pertumbuhan"], [])
        self.assertIsNone(response.context["terkini"])
        self.assertContains(response, 'id="growth-empty-state"')
        self.assertContains(response, "Belum ada data pengukuran untuk digrafikkan.")
        self.assertContains(response, 'href="/sensor/pot/input-massal/"')
        self.assertContains(response, 'href="#form-pertumbuhan"')
        self.assertContains(response, "Belum ada catatan pertumbuhan.")
        self.assertContains(response, "0 catatan")
        html = response.content.decode()
        self.assertNotIn("growth-chart-data", html)
        self.assertNotIn("chart.umd.js", html)
        for css in ("delta-up", "delta-flat", "delta-down"):
            self.assertNotIn(f'class="delta-badge {css}"', html)

    def test_single_measurement_has_one_point_and_no_delta(self):
        entry = PertumbuhanPot.objects.create(pot=self.pot, tanggal="2026-11-08", tinggi_cm=12.5, jumlah_batang=3)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["grafik_pertumbuhan"], [{
            "tanggal": "2026-11-08", "label": "08 Nov 2026", "hari_ke": 14,
            "tinggi_cm": 12.5, "jumlah_batang": 3,
            "delta_tinggi": None, "delta_batang": None, "delta_hari": None,
        }])
        self.assertEqual(self.chart_points(response), response.context["grafik_pertumbuhan"])
        row = list(response.context["riwayat"])[0]
        self.assertEqual(row.pk, entry.pk)
        self.assertIsNone(row.delta_tinggi)
        self.assertIsNone(row.delta_batang)
        progres = response.context["progres"]
        self.assertEqual(progres["total_pengukuran"], 1)
        self.assertIsNone(progres["kenaikan_tinggi_total"])
        self.assertIsNone(progres["kenaikan_tinggi_terakhir"])
        self.assertIsNone(progres["selisih_batang_total"])
        self.assertContains(response, 'class="delta-badge delta-none"')
        self.assertContains(response, "Butuh minimal 2 pengukuran")
        self.assertContains(response, 'id="growth-chart-tinggi"')
        self.assertContains(response, 'id="growth-chart-batang"')
        self.assertNotContains(response, 'id="riwayat-page-info"')  # satu halaman saja
        # Chart.js lokal (tanpa CDN) harus benar-benar tersedia di static files.
        from django.contrib.staticfiles import finders
        self.assertContains(response, '/static/digitaltwin/vendor/chart.umd.js')
        self.assertIsNotNone(finders.find("digitaltwin/vendor/chart.umd.js"))
        self.assertNotIn("cdn.jsdelivr.net/npm/chart", response.content.decode())

    def test_many_measurements_deltas_progress_and_pagination(self):
        entries = self.create_series()
        expected = []
        previous = None
        for (tinggi, batang), entry in zip(self.SERIES, entries):
            expected.append((
                entry.pk,
                None if previous is None else round(tinggi - previous[0], 1),
                None if previous is None else batang - previous[1],
            ))
            previous = (tinggi, batang)
        # Kasus khusus yang harus terwakili: naik, tetap, turun.
        self.assertEqual(expected[1][1:], (2.5, 1))
        self.assertEqual(expected[2][1:], (0.0, 0))
        self.assertEqual(expected[3][1:], (-1.0, -1))
        self.assertEqual(expected[8][1:], (-0.1, -1))

        first = self.client.get(self.url, {"page": 1})
        second = self.client.get(self.url, {"page": 2})
        for response in (first, second):
            self.assertEqual(response.status_code, 200)
        page_rows = list(first.context["riwayat"]) + list(second.context["riwayat"])
        # Tabel: terbaru di atas, 10 + 7 baris, delta tetap kronologis naik.
        self.assertEqual([row.pk for row in first.context["riwayat"]], [e.pk for e in reversed(entries)][:10])
        self.assertEqual(len(second.context["riwayat"]), 7)
        self.assertEqual(
            [(row.pk, row.delta_tinggi, row.delta_batang) for row in page_rows],
            list(reversed(expected)),
        )
        self.assertEqual(first.context["riwayat"].paginator.num_pages, 2)
        self.assertContains(first, 'href="?page=2#riwayat"')
        self.assertContains(second, "Menampilkan 11–17 dari 17 catatan · Halaman 2 dari 2")
        self.assertContains(first, "+3,5 cm")
        for css in ("delta-up", "delta-flat", "delta-down"):
            self.assertContains(first, f'class="delta-badge {css}"')
        self.assertContains(second, 'class="delta-badge delta-none"')  # catatan paling awal
        # Jeda hari ikut dihitung; dua catatan bertanggal sama berjarak 0 hari.
        self.assertEqual(first.context["riwayat"][0].delta_hari, 0)
        self.assertEqual(first.context["riwayat"][1].delta_hari, 7)

        # Grafik selalu utuh & kronologis, di halaman mana pun.
        for response in (first, second):
            points = self.chart_points(response)
            self.assertEqual(points, response.context["grafik_pertumbuhan"])
            self.assertEqual(len(points), 17)
            self.assertEqual([p["tinggi_cm"] for p in points], [t for t, _ in self.SERIES])
            self.assertEqual([(p["delta_tinggi"], p["delta_batang"]) for p in points], [e[1:] for e in expected])
            self.assertEqual([p["tanggal"] for p in points], sorted(p["tanggal"] for p in points))
        self.assertEqual(self.chart_points(first)[0]["label"], "01 Nov 2026")
        self.assertEqual(self.chart_points(first)[4]["label"], "29 Nov 2026")

        progres = first.context["progres"]
        self.assertEqual(progres["total_pengukuran"], 17)
        self.assertEqual(progres["tinggi_terakhir"], 45.0)
        self.assertEqual(progres["kenaikan_tinggi_total"], 35.0)
        self.assertEqual(progres["kenaikan_tinggi_terakhir"], 3.5)
        self.assertEqual(progres["batang_terakhir"], 9)
        self.assertEqual(progres["selisih_batang_total"], 7)
        self.assertEqual(progres["selisih_batang_terakhir"], 1)
        self.assertEqual(progres["rentang_hari"], 7 * 15)
        self.assertEqual(first.context["terkini"].pk, entries[-1].pk)
        self.assertContains(first, "+35,0 cm")
        self.assertContains(first, "+7 batang")

        # Parameter page tidak valid aman (tanpa 500).
        for page, number in (("abc", 1), ("999", 2), ("-3", 2), ("", 1)):
            with self.subTest(page=page):
                response = self.client.get(self.url, {"page": page})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["riwayat"].number, number)

    def test_existing_growth_form_still_validates_and_saves_with_pagination(self):
        self.create_series()
        response = self.client.post(self.url, {"tanggal": "2026-10-01", "tinggi_cm": -1, "jumlah_batang": 0})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.context["form"].errors), {"tanggal", "tinggi_cm", "jumlah_batang"})
        self.assertEqual(len(response.context["grafik_pertumbuhan"]), 17)
        self.assertRedirects(self.client.post(self.url, {"tanggal": "2027-03-01", "tinggi_cm": 47.5,
                                                         "jumlah_batang": 9}), self.url)
        page = self.client.get(self.url)
        newest = page.context["riwayat"][0]
        self.assertEqual((newest.tinggi_cm, newest.delta_tinggi, newest.delta_batang), (47.5, 2.5, 0))
        self.assertEqual(page.context["progres"]["total_pengukuran"], 18)

    def test_chart_json_and_page_are_safe_with_special_characters(self):
        payload = "</script><script>alert('xss')</script>&\"'"
        pot = Pot.objects.create(
            kode_pot="POT-X", jenis_tanaman=payload, keterangan=payload,
            tanggal_tanam=date(2026, 10, 25), fase_pertumbuhan="Bibit",
        )
        PertumbuhanPot.objects.create(pot=pot, tanggal="2026-11-01", tinggi_cm=5, jumlah_batang=1)
        PertumbuhanPot.objects.create(pot=pot, tanggal="2026-11-08", tinggi_cm=4.5, jumlah_batang=1)
        response = self.client.get(reverse("administrasi:pot_detail", args=[pot.pk]))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertNotIn("<script>alert('xss')</script>", html)
        self.assertIn("&lt;/script&gt;&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;", html)
        points = self.chart_points(response)
        self.assertEqual([p["delta_tinggi"] for p in points], [None, -0.5])
        # json_script meng-escape <, >, & sehingga isi data tidak bisa menutup tag script.
        data_block = html.split('<script id="growth-chart-data" type="application/json">', 1)[1].split("</script>", 1)[0]
        self.assertNotIn("<", data_block)


class AccessControlTests(AdminTestCase):
    """Aturan akses /sensor/*: anonim, login non-staf, staf, dan API lintas modul."""

    LOGIN_URL = "/django-admin/login/"
    DAY = "2026-12-20"

    def setUp(self):
        super().setUp()
        self.anon = Client()
        self.member = Client()
        self.member.force_login(User.objects.create_user("anggota-uji"))
        self.device = Device.objects.create(device_id="AUTH-DEVICE", status_koneksi="online")
        self.pot = Pot.objects.create(
            kode_pot="POT-1", jenis_tanaman="Hanjeli", tanggal_tanam=date(2026, 12, 1),
            fase_pertumbuhan="Bibit", device_terpasang=self.device,
        )
        self.entry = PertumbuhanPot.objects.create(
            pot=self.pot, tanggal=date(2026, 12, 10), tinggi_cm=12.5, jumlah_batang=3,
        )
        make_reading(self.device.pk, {17: 3000})
        self.read_urls = [
            "/sensor/", "/sensor/export-csv/", "/sensor/pot/", "/sensor/pot/export-csv/",
            "/sensor/pot/POT-1/", "/sensor/pot/POT-1/export-csv/",
        ]
        growth = {"tanggal": self.DAY, "tinggi_cm": "20", "jumlah_batang": "4"}
        pot = {"jenis_tanaman": "Diubah", "tanggal_tanam": "2026-12-01", "fase_pertumbuhan": "Bibit"}
        log = f"/sensor/pot/POT-1/pertumbuhan/{self.entry.pk}/"
        # Halaman khusus tulis: GET pun wajib staf.
        self.staff_urls = {
            "/sensor/device/create/": {"device_id": "BARU", "status_koneksi": "online"},
            "/sensor/device/AUTH-DEVICE/edit/": {"status_koneksi": "offline"},
            "/sensor/device/AUTH-DEVICE/delete/": {},
            "/sensor/pot/create/": {"kode_pot": "POT-99", **pot},
            "/sensor/pot/POT-1/edit/": {"kode_pot": "POT-1", **pot},
            "/sensor/pot/POT-1/delete/": {},
            "/sensor/pot/input-massal/": {
                "tanggal": self.DAY, "tinggi_cm::POT-1": "20", "jumlah_batang::POT-1": "4"},
            log + "edit/": growth,
            log + "delete/": {},
        }
        self.write_urls = {**self.staff_urls, "/sensor/pot/POT-1/": growth}

    def snapshot(self):
        return [list(model.objects.order_by("pk").values()) for model in (Device, Pot, PertumbuhanPot)]

    def assert_login_redirect(self, response, url):
        self.assertRedirects(response, f"{self.LOGIN_URL}?next={url}", fetch_redirect_response=False)

    def test_every_route_has_an_explicit_access_rule(self):
        # Route baru wajib diputuskan aksesnya, bukan terbuka tanpa sengaja.
        from .urls import urlpatterns

        open_routes = {"api_pots", "api_pot_growth"}
        json_routes = {"data_sensor_json", "telemetry_latest_json"}
        kwargs = {"device_id": self.device.pk, "kode_pot": self.pot.pk, "log_id": self.entry.pk}
        for pattern in urlpatterns:
            names = pattern.pattern.converters
            url = reverse(f"administrasi:{pattern.name}", kwargs={name: kwargs[name] for name in names})
            expected = 200 if pattern.name in open_routes else 401 if pattern.name in json_routes else 302
            with self.subTest(route=pattern.name):
                self.assertEqual(self.anon.get(url).status_code, expected)

    def test_anonymous_is_redirected_and_cannot_write(self):
        before = self.snapshot()
        for url in [*self.read_urls, *self.staff_urls]:
            with self.subTest(url=url):
                self.assert_login_redirect(self.anon.get(url), url)
        for url, data in self.write_urls.items():
            with self.subTest(post=url):
                self.assert_login_redirect(self.anon.post(url, data), url)
        self.assertEqual(self.snapshot(), before)

    def test_internal_json_returns_401_json_for_anonymous(self):
        for url in ("/sensor/data/", "/sensor/dashboard/data/"):
            with self.subTest(url=url):
                response = self.anon.get(url)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.headers["Content-Type"], "application/json")
                self.assertIn("login", response.json()["error"])
                self.assertEqual(self.member.get(url).status_code, 200)
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_json_decorator_returns_403_json_for_non_staff(self):
        from django.http import JsonResponse
        from .auth import json_login_required

        view = json_login_required(staff=True)(lambda request: JsonResponse({"ok": True}))
        for user, expected in ((SimpleNamespace(is_authenticated=False, is_staff=False), 401),
                               (SimpleNamespace(is_authenticated=True, is_staff=False), 403),
                               (self.staff_user, 200)):
            self.assertEqual(view(SimpleNamespace(user=user)).status_code, expected)

    def test_non_staff_can_read_but_not_write(self):
        before = self.snapshot()
        for url in self.read_urls:
            with self.subTest(url=url):
                self.assertEqual(self.member.get(url).status_code, 200)
        for url in self.staff_urls:
            with self.subTest(get=url):
                self.assertEqual(self.member.get(url).status_code, 403)
        for url, data in self.write_urls.items():
            with self.subTest(post=url):
                self.assertEqual(self.member.post(url, data).status_code, 403)
        self.assertEqual(self.snapshot(), before)

    def test_write_controls_are_only_shown_to_staff(self):
        for url, controls in (
            ("/sensor/", ('href="/sensor/device/create/"', 'href="/sensor/device/AUTH-DEVICE/edit/"')),
            ("/sensor/pot/", ('href="/sensor/pot/create/"', 'href="/sensor/pot/POT-1/delete/"')),
            ("/sensor/pot/POT-1/", ("Simpan catatan baru", 'href="/sensor/pot/POT-1/edit/"')),
        ):
            for control in controls:
                with self.subTest(url=url, control=control):
                    self.assertContains(self.client.get(url), control)
                    self.assertNotContains(self.member.get(url), control)
        self.assertContains(self.client.get("/sensor/"), 'data-can-manage="true"')
        self.assertContains(self.member.get("/sensor/"), 'data-can-manage="false"')

    def test_staff_can_open_and_write_everything(self):
        for url in [*self.read_urls, *self.staff_urls]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)
        self.assertRedirects(self.client.post("/sensor/pot/input-massal/",
                                              self.staff_urls["/sensor/pot/input-massal/"]), "/sensor/pot/")
        self.assertRedirects(self.client.post("/sensor/pot/POT-1/", {
            "tanggal": "2026-12-21", "tinggi_cm": "21.5", "jumlah_batang": "4"}), "/sensor/pot/POT-1/")
        self.assertEqual(self.pot.riwayat_pertumbuhan.count(), 3)
        self.assertRedirects(self.client.post("/sensor/pot/POT-1/delete/"), "/sensor/pot/")
        self.assertRedirects(self.client.post("/sensor/device/AUTH-DEVICE/delete/"), "/sensor/")

    def test_cross_module_endpoints_stay_open_without_login(self):
        pots = self.anon.get("/sensor/api/pots/")
        self.assertEqual(pots.status_code, 200)
        self.assertEqual(pots.json()["pots"][0]["tinggi_terkini_cm"], 12.5)
        growth = self.anon.get("/sensor/api/pots/POT-1/growth/")
        self.assertEqual(growth.status_code, 200)
        self.assertEqual(set(growth.json()), {"pot", "terkini", "riwayat_pertumbuhan", "lingkungan"})
        self.assertEqual(growth.json()["terkini"], {"tinggi_cm": 12.5, "jumlah_batang": 3, "tanggal": "2026-12-10"})
        # Dashboard utama & Digital Twin memakai view/endpoint di luar /sensor/.
        for url in ("/", reverse("latest_telemetry"), reverse("digitaltwin:sensor_json"),
                    reverse("digitaltwin:growth_json")):
            with self.subTest(url=url):
                self.assertEqual(self.anon.get(url).status_code, 200)

    def test_polling_script_stops_on_401_and_403(self):
        page = self.client.get("/sensor/")
        self.assertContains(page, "response.status === 401 || response.status === 403")
        self.assertContains(page, "if (!document.hidden && !accessStopped) refreshTimer")


class IndonesianFormatFilterTests(SimpleTestCase):
    def test_dates(self):
        for month, short, long in ((5, "Mei", "Mei"), (8, "Agu", "Agustus"),
                                   (10, "Okt", "Oktober"), (12, "Des", "Desember")):
            self.assertEqual(tgl_id(date(2026, month, 10)), f"10 {short} 2026")
            self.assertEqual(tgl_id_panjang(date(2026, month, 10)), f"10 {long} 2026")
        self.assertEqual(tgl_id("2026-12-01"), "01 Des 2026")
        # 18:30 UTC sudah berganti hari di WIB.
        moment = datetime(2026, 12, 9, 18, 30, 5, tzinfo=datetime_timezone.utc)
        self.assertEqual(tgl_id(moment), "10 Des 2026")
        self.assertEqual(waktu_id(moment), "10 Des 2026 01:30:05 WIB")
        for empty in (None, "", "bukan tanggal"):
            self.assertEqual([tgl_id(empty), tgl_id_panjang(empty), waktu_id(empty)], ["—"] * 3)

    def test_numbers(self):
        for value, expected in ((13166, "13.166"), (1234567, "1.234.567"), (12.5, "12,5"), (100, "100"),
                                (0, "0"), (-0.0, "0"), (1200.0, "1.200"), (None, "—"), ("", "—"),
                                (float("nan"), "—"), (float("inf"), "—")):
            with self.subTest(value=value):
                self.assertEqual(angka_id(value), expected)
        for value, expected in ((28.4, "28,4"), (28.45, "28,5"), (34, "34,0"), (13166, "13.166,0"),
                                (-0.0, "0,0"), (-0.04, "0,0"), (-1.2, "-1,2"), (None, "—")):
            with self.subTest(value=value):
                self.assertEqual(desimal_id(value), expected)

    def test_deltas(self):
        for value, expected in ((6.5, "+6,5"), (0.0, "0,0"), (-0.0, "0,0"), (0.04, "0,0"), (-1.2, "-1,2"),
                                (1234.5, "+1.234,5"), (2, "+2"), (0, "0"), (-1, "-1"), (None, "—")):
            with self.subTest(value=value):
                self.assertEqual(delta_id(value), expected)


class IndonesianFormatPageTests(AdminTestCase):
    ENGLISH_MONTHS = re.compile(r"\b\d{1,2} (May|Aug|Oct|Dec) \d{4}")
    DOT_DECIMAL = re.compile(r"\d\.\d{1,2}(?!\d)")

    def setUp(self):
        super().setUp()
        self.device = Device.objects.create(device_id="FORMAT-DEVICE", status_koneksi="online")
        DataWeather.objects.create(device=self.device, temp=28.4, rh=71.25, lux=100)
        make_reading(self.device.pk, {17: 3000}, at=datetime(2026, 12, 10, 14, 5, 9, tzinfo=WIB), temperature=28.4)
        self.pot = Pot.objects.create(kode_pot="POT-1", jenis_tanaman="Hanjeli",
                                      tanggal_tanam=date(2026, 5, 1), fase_pertumbuhan="Bibit")
        for day, height, stems in (((2026, 5, 10), 6.0, 2), ((2026, 8, 10), 12.5, 4),
                                   ((2026, 10, 10), 12.5, 4), ((2026, 12, 10), 11.3, 3)):
            self.entry = PertumbuhanPot.objects.create(
                pot=self.pot, tanggal=date(*day), tinggi_cm=height, jumlah_batang=stems)

    def visible_text(self, url):
        html = self.client.get(url).content.decode()
        html = re.sub(r"<(script|style)\b.*?</\1>", " ", html, flags=re.S)
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))

    def test_pages_have_no_english_month_or_dot_decimal(self):
        for url in ("/sensor/", "/sensor/pot/", "/sensor/pot/POT-1/", "/sensor/pot/input-massal/",
                    f"/sensor/pot/POT-1/pertumbuhan/{self.entry.pk}/delete/"):
            with self.subTest(url=url):
                text = self.visible_text(url)
                self.assertNotRegex(text, self.ENGLISH_MONTHS)
                self.assertNotRegex(text, self.DOT_DECIMAL)

    def test_detail_text_is_indonesian_but_chart_and_inputs_stay_machine_readable(self):
        text = self.visible_text("/sensor/pot/POT-1/")
        for expected in ("10 Mei 2026", "10 Agu 2026", "10 Okt 2026", "10 Des 2026",
                         "+6,5 cm", "0,0 cm", "-1,2 cm", "+2 batang", "0 batang", "-1 batang"):
            self.assertIn(expected, text)
        response = self.client.get("/sensor/pot/POT-1/")
        html = response.content.decode()
        chart = json.loads(re.search(r'<script id="growth-chart-data"[^>]*>(.*?)</script>', html, re.S).group(1))
        self.assertEqual([point["tinggi_cm"] for point in chart], [6.0, 12.5, 12.5, 11.3])
        self.assertEqual(chart[0]["tanggal"], "2026-05-10")
        self.assertRegex(html, r'type="date"[^>]*value="\d{4}-\d{2}-\d{2}"|value="\d{4}-\d{2}-\d{2}"[^>]*type="date"')
        edit = self.client.get(f"/sensor/pot/POT-1/pertumbuhan/{self.entry.pk}/edit/")
        self.assertContains(edit, 'value="2026-12-10"')
        self.assertContains(edit, 'value="11.3"')

    def test_sensor_page_and_json(self):
        text = self.visible_text("/sensor/")
        for expected in ("10 Des 2026 14:05:09 WIB", "28,4", "17: 3.000 (Kering)"):
            self.assertIn(expected, text)
        page = self.client.get("/sensor/", {"start_date": "2026-12-01"})
        self.assertContains(page, 'name="start_date" value="2026-12-01"')
        payload = self.client.get("/sensor/data/").json()
        row = payload["sensor_history"][0]
        self.assertEqual((row["temp"], channel_adc(row, 17), payload["total_count"]), (28.4, 3000, 1))
        self.assertEqual(row["waktu_label"], "10 Des 2026 14:05:09 WIB")

    def test_total_count_uses_thousands_separator(self):
        Telemetry.objects.bulk_create([
            Telemetry(device_id="FORMAT-DEVICE", raw_payload={}) for _ in range(1233)
        ])
        page = self.client.get("/sensor/")
        self.assertContains(page, "Menampilkan 1–10 dari 1.234 pembacaan")
        self.assertEqual(self.client.get("/sensor/data/").json()["total_count"], 1234)

    def test_excel_title_is_indonesian_and_cells_stay_numeric(self):
        sheet = load_workbook(io.BytesIO(self.client.get("/sensor/pot/POT-1/export-csv/").content)).active
        self.assertIn("Tanggal tanam: 01 Mei 2026", sheet["A2"].value)
        self.assertEqual(sheet["H6"].value, 12.5)
        self.assertEqual(sheet["F5"].value, datetime(2026, 5, 10))
