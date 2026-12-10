from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from mqtt_receiver.models import Telemetry

from . import services


class EvaluateTests(TestCase):
    R = {"normal": (22, 32), "warn": (18, 36)}

    def test_levels(self):
        self.assertEqual(services.evaluate(25, self.R), "ok")
        self.assertEqual(services.evaluate(34, self.R), "warn")
        self.assertEqual(services.evaluate(40, self.R), "bad")
        self.assertEqual(services.evaluate(None, self.R), "unknown")
        self.assertEqual(services.evaluate(True, self.R), "unknown")

    def test_soil_percent(self):
        self.assertEqual(services.soil_percent(1850), (50.0, False))
        self.assertEqual(services.soil_percent(64), (100.0, True))
        self.assertEqual(services.soil_percent(None), (None, False))


class SensorApiTests(TestCase):
    def test_empty(self):
        d = self.client.get(reverse("digitaltwin:sensor_json")).json()
        self.assertFalse(d["available"])

    def test_live_and_stale(self):
        t = Telemetry.objects.create(device_id="X", temperature=28, air_humidity=70, soil_adc=1850)
        d = self.client.get(reverse("digitaltwin:sensor_json")).json()
        self.assertEqual(d["connection"]["state"], "live")
        self.assertEqual(d["parameters"]["temperature"]["level"], "ok")
        self.assertEqual(d["parameters"]["soil_moisture"]["value"], 50.0)
        Telemetry.objects.filter(pk=t.pk).update(received_at=timezone.now() - timedelta(days=2))
        d = self.client.get(reverse("digitaltwin:sensor_json")).json()
        self.assertEqual(d["connection"]["state"], "stale")

    def test_out_of_calibration_is_flagged(self):
        Telemetry.objects.create(device_id="X", temperature=28, air_humidity=70, soil_adc=64)
        s = self.client.get(reverse("digitaltwin:sensor_json")).json()["parameters"]["soil_moisture"]
        self.assertEqual(s["level"], "bad")
        self.assertTrue(s["out_of_calibration"])

    def test_page_renders(self):
        self.assertRedirects(self.client.get(reverse("digitaltwin:index")), "/")


class GrowthTests(TestCase):
    def setUp(self):
        # Migrasi mengisi pot contoh; tes ini butuh daftar pot kosong.
        from admin.models import Pot
        Pot.objects.all().delete()

    def test_height_interpolation_and_clamp(self):
        self.assertEqual(services.height_at(0), 0)
        self.assertEqual(services.height_at(7), 3)
        self.assertEqual(services.height_at(10.5), 5.5)
        self.assertEqual(services.height_at(10_000), 200)
        self.assertIsNone(services.height_at(None))

    def test_phase(self):
        self.assertEqual(services.phase_at(0), "Bibit")
        self.assertEqual(services.phase_at(21), "Vegetatif")
        self.assertEqual(services.phase_at(100), "Generatif")
        self.assertEqual(services.phase_at(140), "Panen")

    def test_api_without_pot_has_no_current(self):
        d = self.client.get(reverse("digitaltwin:growth_json")).json()
        self.assertIsNone(d["current"])
        self.assertEqual(d["model"]["kind"], "estimation")

    def test_api_with_pot_uses_database_date(self):
        from datetime import date
        from admin.models import Pot
        Pot.objects.create(kode_pot="P1", jenis_tanaman="Hanjeli",
                           tanggal_tanam=date(2026, 1, 1), fase_pertumbuhan="Bibit")
        today = date(2026, 1, 15)
        c = services.build_growth_payload(services.list_pots(), today=today)["current"]
        self.assertEqual(c["hst"], 14)
        self.assertEqual(c["fase_estimasi"], "Bibit")
        self.assertEqual(c["tinggi_estimasi_cm"], 8)
        # tanggal tanam di masa depan -> HST tidak tersedia, bukan angka negatif
        c = services.build_growth_payload(services.list_pots(), today=date(2025, 12, 1))["current"]
        self.assertIsNone(c["hst"])


    def test_layout_follows_config(self):
        d = self.client.get(reverse("digitaltwin:growth_json")).json()
        self.assertEqual(d["layout"]["pot_columns"], [6, 6, 6, 7])
        self.assertEqual(d["layout"]["pot_total"], 25)


class IntegrationTests(TestCase):
    def setUp(self):
        # Migrasi mengisi pot contoh; tes ini butuh daftar pot kosong.
        from admin.models import Pot
        Pot.objects.all().delete()

    def _pots(self):
        from datetime import date
        from admin.models import Pot
        Pot.objects.create(kode_pot="P1", jenis_tanaman="Hanjeli", tanggal_tanam=date(2026, 1, 1),
                           fase_pertumbuhan="Bibit")
        Pot.objects.create(kode_pot="P2", jenis_tanaman="Hanjeli", tanggal_tanam=date(2026, 1, 22),
                           fase_pertumbuhan="Bibit")

    def test_actual_estimation_prediction_are_separated(self):
        from datetime import date
        self._pots()
        d = services.build_growth_payload(services.list_pots(), today=date(2026, 2, 1))
        self.assertEqual(d["summary"]["pot_count"], 2)
        self.assertIsNone(d["summary"]["tinggi_aktual_cm"])      # tidak dikarang
        self.assertFalse(d["prediction"]["available"])
        c = d["current"]
        self.assertEqual(c["hst"], 31)                            # aktual dari tanggal tanam
        self.assertEqual(c["fase_tercatat"], "Bibit")             # aktual (manual)
        self.assertEqual(c["fase_estimasi"], "Vegetatif")         # estimasi dari HST
        self.assertIn("tinggi_estimasi_cm", c)
        self.assertNotIn("tinggi_cm", c)

    def test_actual_height_from_latest_measurement(self):
        from datetime import date
        from admin.models import PertumbuhanPot
        self._pots()
        PertumbuhanPot.objects.create(pot_id="P1", tanggal=date(2026, 1, 20), tinggi_cm=10.5, jumlah_batang=2)
        PertumbuhanPot.objects.create(pot_id="P1", tanggal=date(2026, 1, 27), tinggi_cm=14.0, jumlah_batang=3)
        d = services.build_growth_payload(services.list_pots(), today=date(2026, 2, 1))
        ukur = d["current"]["pengukuran_terakhir"]
        self.assertEqual((ukur["tanggal"], ukur["tinggi_cm"], ukur["jumlah_batang"]), ("2026-01-27", 14.0, 3))
        self.assertEqual(ukur["hari_ke"], 26)
        self.assertEqual(ukur["umur_hari"], 5)
        self.assertEqual(d["summary"]["tinggi_aktual_cm"], 14.0)
        p2 = next(p for p in d["pots"] if p["kode_pot"] == "P2")
        self.assertIsNone(p2["pengukuran_terakhir"])               # tidak dikarang

    def test_select_pot(self):
        self._pots()
        d = self.client.get(reverse("digitaltwin:growth_json"), {"pot": "P2"}).json()
        self.assertEqual(d["selected"], "P2")
        d = self.client.get(reverse("digitaltwin:growth_json"), {"pot": "NOPE"}).json()
        self.assertEqual(d["selected"], "P1")                     # fallback aman

    def test_no_pot_state(self):
        d = self.client.get(reverse("digitaltwin:growth_json")).json()
        self.assertEqual(d["pots"], [])
        self.assertIsNone(d["selected"])
        self.assertEqual(d["summary"]["pot_count"], 0)

    def test_history(self):
        for i in range(5):
            Telemetry.objects.create(device_id="X", temperature=20 + i, air_humidity=70, soil_adc=1800)
        d = self.client.get(reverse("digitaltwin:history_json"), {"n": 3}).json()
        self.assertEqual(d["count"], 3)
        self.assertEqual([p["temperature"] for p in d["points"]], [22, 23, 24])   # lama -> baru
        self.assertEqual(self.client.get(reverse("digitaltwin:history_json"), {"n": "abc"}).status_code, 200)


class IrrigationTests(TestCase):
    def _get(self, **kw):
        Telemetry.objects.create(device_id="X", temperature=28, air_humidity=70, soil_adc=1850, **kw)
        return self.client.get(reverse("digitaltwin:sensor_json")).json()["irrigation"]

    def test_pump_on(self):
        ir = self._get(pump=True, valve=False)
        self.assertEqual(ir["state"], "on")
        self.assertTrue(ir["active"])
        self.assertIn("Pompa menyala", ir["label"])

    def test_valve_only_counts_like_main_dashboard(self):
        ir = self._get(pump=False, valve=True, state="injection")
        self.assertTrue(ir["active"])
        self.assertIn("Katup terbuka", ir["label"])

    def test_both_off(self):
        ir = self._get(pump=False, valve=False, flow_lpm=0.0)
        self.assertEqual(ir["state"], "off")
        self.assertFalse(ir["active"])

    def test_unknown_when_signals_missing(self):
        self.assertEqual(self._get()["state"], "unknown")

    def test_stale_data_never_shows_water(self):
        t = Telemetry.objects.create(device_id="X", temperature=28, air_humidity=70, soil_adc=1850,
                                     pump=True, valve=True)
        Telemetry.objects.filter(pk=t.pk).update(received_at=timezone.now() - timedelta(hours=1))
        ir = self.client.get(reverse("digitaltwin:sensor_json")).json()["irrigation"]
        self.assertEqual(ir["state"], "unknown")
        self.assertFalse(ir["active"])

    def test_no_telemetry(self):
        ir = self.client.get(reverse("digitaltwin:sensor_json")).json()["irrigation"]
        self.assertFalse(ir["active"])

    def test_pump_only_setting(self):
        from . import config
        old = config.IRRIGATION_ACTIVE_WHEN
        config.IRRIGATION_ACTIVE_WHEN = ("pump",)
        try:
            self.assertFalse(self._get(pump=False, valve=True)["active"])
        finally:
            config.IRRIGATION_ACTIVE_WHEN = old


class SoilSensorTests(TestCase):
    def _create(self, nodes, **kw):
        return Telemetry.objects.create(device_id="X", temperature=28, air_humidity=70,
                                        raw_payload={"soil": {"nodes": nodes}}, **kw)

    def _sensor(self):
        return self.client.get(reverse("digitaltwin:sensor_json")).json()

    def test_mapping_follows_address_not_order(self):
        self._create([{"address": 19, "adc": 360, "online": True},
                      {"address": 17, "adc": 420, "online": True},
                      {"address": 18, "adc": 300, "online": True}], soil_adc=360)
        d = self._sensor()
        self.assertEqual([s["adc"] for s in d["soil_sensors"]], [420, 300, 360])
        self.assertEqual(d["soil_average"]["adc"], 360.0)
        point = self.client.get(reverse("digitaltwin:history_json")).json()["points"][0]
        self.assertEqual((point["soil_1"], point["soil_2"], point["soil_3"], point["soil_avg"]),
                         (420, 300, 360, 360.0))

    def test_no_average_when_a_sensor_is_missing_or_offline(self):
        self._create([{"address": 17, "adc": 420, "online": True},
                      {"address": 18, "adc": 0, "online": False}], soil_adc=420)
        d = self._sensor()
        self.assertEqual([s["adc"] for s in d["soil_sensors"]], [420, None, None])
        self.assertIsNone(d["soil_average"]["adc"])
        self.assertEqual(d["soil_average"]["valid_count"], 1)
        self.assertIsNone(d["parameters"]["soil_moisture"]["value"])

    def test_dashboard_and_thresholds(self):
        self._create([{"address": a, "adc": 2600, "online": True} for a in (17, 18, 19)], soil_adc=2600)
        self.assertEqual(self._sensor()["soil_average"]["level"], "bad")
        page = self.client.get("/")
        self.assertContains(page, "Sensor Tanah ")
        self.assertContains(page, 'id="stage3d"')
        self.assertContains(page, 'id="card-soil_3"')
        self.assertContains(page, 'data-key="soil_all"')
