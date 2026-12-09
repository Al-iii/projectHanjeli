import json
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from admin.models import DataSoil, Device

from . import publisher, services
from .models import EventPenyiraman, KonfigurasiPerangkat, PerintahPerangkat, StatusAktuator
from .protocol import PayloadTidakValid, perintah_pompa_on, topic, validasi_config

CONFIG_LENGKAP = {
    "target_sensor": 0,
    "soil_threshold": 520,
    "pulse_sec": 60,
    "rest_sec": 180,
    "auto_mode": True,
    "mqtt_interval_sec": 5,
}


class ProtocolTests(SimpleTestCase):
    def test_topic(self):
        self.assertEqual(topic("AGR-1", "config/set"), "agriculture/AGR-1/config/set")

    def test_config_lengkap_dan_parsial_valid(self):
        self.assertEqual(validasi_config(CONFIG_LENGKAP), CONFIG_LENGKAP)
        self.assertEqual(validasi_config({"soil_threshold": 510}), {"soil_threshold": 510})

    def test_batas_rentang(self):
        valid = [
            ("soil_threshold", 0), ("soil_threshold", 1023), ("pulse_sec", 1),
            ("pulse_sec", 600), ("rest_sec", 10), ("rest_sec", 360),
            ("mqtt_interval_sec", 1), ("mqtt_interval_sec", 3600),
            ("target_sensor", 0), ("target_sensor", 17), ("target_sensor", 80),
        ]
        for key, value in valid:
            with self.subTest(key=key, value=value):
                self.assertEqual(validasi_config({key: value}), {key: value})
        invalid = [
            ("soil_threshold", -1), ("soil_threshold", 1024), ("pulse_sec", 0),
            ("pulse_sec", 601), ("rest_sec", 9), ("rest_sec", 361),
            ("mqtt_interval_sec", 0), ("mqtt_interval_sec", 3601),
            ("target_sensor", 1), ("target_sensor", 16), ("target_sensor", 81),
        ]
        for key, value in invalid:
            with self.subTest(key=key, value=value):
                with self.assertRaises(PayloadTidakValid):
                    validasi_config({key: value})

    def test_tipe_dan_key_salah_ditolak(self):
        for payload in (
            {"soil_threshold": "520"}, {"soil_threshold": True}, {"soil_threshold": 5.5},
            {"auto_mode": 1}, {"tidak_dikenal": 1}, {}, [], None,
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(PayloadTidakValid):
                    validasi_config(payload)

    def test_wajib_lengkap(self):
        with self.assertRaises(PayloadTidakValid):
            validasi_config({"soil_threshold": 500}, lengkap=True)

    def test_perintah_pompa(self):
        self.assertEqual(perintah_pompa_on(45), {"command": "PUMP_ON", "duration": 45})
        for durasi in (0, 601, True, "45"):
            with self.subTest(durasi=durasi):
                with self.assertRaises(PayloadTidakValid):
                    perintah_pompa_on(durasi)


class ServiceTests(TestCase):
    def setUp(self):
        self.device = Device.objects.create(device_id="AGR-T", status_koneksi="online")
        self.t0 = timezone.now()

    def test_simpan_config(self):
        services.simpan_config("AGR-T", CONFIG_LENGKAP)
        konfig = KonfigurasiPerangkat.objects.get(device=self.device)
        self.assertEqual(konfig.soil_threshold, 520)
        self.assertTrue(konfig.auto_mode)
        self.assertIsNotNone(konfig.dilaporkan_pada)
        services.simpan_config("AGR-T", {**CONFIG_LENGKAP, "auto_mode": False})
        konfig.refresh_from_db()
        self.assertFalse(konfig.auto_mode)
        self.assertEqual(KonfigurasiPerangkat.objects.count(), 1)

    def test_simpan_config_invalid(self):
        with self.assertRaises(PayloadTidakValid):
            services.simpan_config("AGR-T", {"soil_threshold": 99999})
        self.assertFalse(KonfigurasiPerangkat.objects.exists())

    def test_simpan_control_state_membuka_dan_menutup_event(self):
        services.simpan_control_state(
            "AGR-T", {"pump": True, "valve": True, "state": "injection", "flow_lpm": 3.8},
            waktu=self.t0,
        )
        status = StatusAktuator.objects.get(device=self.device)
        self.assertTrue(status.pump)
        self.assertEqual(status.state, "injection")
        event = EventPenyiraman.objects.get()
        self.assertIsNone(event.selesai)
        self.assertEqual(event.pemicu, EventPenyiraman.PEMICU_AUTO)

        services.simpan_control_state(
            "AGR-T", {"pump": False, "valve": False, "state": "idle", "flow_lpm": 0},
            waktu=self.t0 + timedelta(seconds=45),
        )
        event.refresh_from_db()
        self.assertEqual(event.durasi_detik, 45)

    def test_telemetry_menghitung_volume(self):
        base = {"valve": True, "state": "injection", "flow_lpm": 3.0}
        services.perbarui_dari_telemetry(self.device, {**base, "pump": True, "tot_liter": 100.0}, self.t0)
        services.perbarui_dari_telemetry(
            self.device, {**base, "pump": True, "tot_liter": 101.5}, self.t0 + timedelta(seconds=5)
        )
        services.perbarui_dari_telemetry(
            self.device, {**base, "pump": False, "valve": False, "tot_liter": 102.0},
            self.t0 + timedelta(seconds=10),
        )
        event = EventPenyiraman.objects.get()
        self.assertEqual(event.volume_liter, 2.0)
        self.assertEqual(event.durasi_detik, 10)
        self.assertFalse(StatusAktuator.objects.get(device=self.device).pump)

    def test_valve_terbuka_tanpa_pompa_dihitung_penyiraman(self):
        # Firmware v2.3.5 menyiram lewat valve (state injection), pump tetap false.
        services.perbarui_dari_telemetry(
            self.device, {"pump": False, "valve": True, "state": "injection", "tot_liter": 20.2}, self.t0
        )
        services.perbarui_dari_telemetry(
            self.device, {"pump": False, "valve": False, "state": "rest", "flow_lpm": 2.8, "tot_liter": 22.5},
            self.t0 + timedelta(seconds=30),
        )
        event = EventPenyiraman.objects.get()
        self.assertEqual(event.durasi_detik, 30)
        self.assertEqual(event.volume_liter, 2.3)

    def test_rekonstruksi_dari_telemetry(self):
        from django.core.management import call_command

        from mqtt_receiver.models import Telemetry

        for detik, valve, liter in ((0, False, 1.0), (6, True, 1.0), (36, False, 3.0), (42, False, 3.0)):
            row = Telemetry.objects.create(device_id="AGR-T", pump=False, valve=valve, total_liter=liter)
            Telemetry.objects.filter(pk=row.pk).update(received_at=self.t0 + timedelta(seconds=detik))
        call_command("rekonstruksi_event_penyiraman", "AGR-T", verbosity=0)
        call_command("rekonstruksi_event_penyiraman", "AGR-T", verbosity=0)  # idempoten
        event = EventPenyiraman.objects.get()
        self.assertEqual(event.durasi_detik, 30)
        self.assertEqual(event.volume_liter, 2.0)

    def test_pump_berulang_tidak_menggandakan_event(self):
        for detik in (0, 5, 10):
            services.catat_status_pompa(self.device, True, None, self.t0 + timedelta(seconds=detik))
        self.assertEqual(EventPenyiraman.objects.count(), 1)
        services.catat_status_pompa(self.device, False, None, self.t0 + timedelta(seconds=15))
        services.catat_status_pompa(self.device, False, None, self.t0 + timedelta(seconds=20))
        self.assertEqual(EventPenyiraman.objects.get().durasi_detik, 15)

    def test_pemicu_manual_jika_ada_perintah_baru(self):
        PerintahPerangkat.objects.create(
            device=self.device, topic="t", jenis=PerintahPerangkat.JENIS_PUMP_ON,
            status=PerintahPerangkat.STATUS_TERKIRIM,
        )
        services.catat_status_pompa(self.device, True, None, timezone.now())
        self.assertEqual(EventPenyiraman.objects.get().pemicu, EventPenyiraman.PEMICU_MANUAL)


class PublisherTests(TestCase):
    def setUp(self):
        self.device = Device.objects.create(device_id="AGR-P")

    @override_settings(MQTT_CONTROL_ENABLED=False)
    def test_dry_run_tidak_publish(self):
        with mock.patch("penyiraman.publisher.publish.single") as single:
            log = publisher.kirim(self.device, "config/set", {"soil_threshold": 500},
                                  PerintahPerangkat.JENIS_CONFIG_SET)
        single.assert_not_called()
        self.assertEqual(log.status, PerintahPerangkat.STATUS_DRY_RUN)
        self.assertEqual(log.topic, "agriculture/AGR-P/config/set")

    @override_settings(MQTT_CONTROL_ENABLED=True, MQTT_BROKER_HOST="broker.test",
                       MQTT_BROKER_PORT=1883, MQTT_USERNAME="u", MQTT_PASSWORD="p",
                       MQTT_USE_TLS=False)
    def test_publish_qos1(self):
        with mock.patch("penyiraman.publisher.publish.single") as single:
            log = publisher.kirim(self.device, "control/set", {"command": "PUMP_OFF"},
                                  PerintahPerangkat.JENIS_PUMP_OFF)
        args, kwargs = single.call_args
        self.assertEqual(args[0], "agriculture/AGR-P/control/set")
        self.assertEqual(json.loads(kwargs["payload"]), {"command": "PUMP_OFF"})
        self.assertEqual(kwargs["qos"], 1)
        self.assertFalse(kwargs["retain"])
        self.assertEqual(kwargs["hostname"], "broker.test")
        self.assertEqual(kwargs["auth"], {"username": "u", "password": "p"})
        self.assertEqual(log.status, PerintahPerangkat.STATUS_TERKIRIM)

    @override_settings(MQTT_CONTROL_ENABLED=True, MQTT_USERNAME="", MQTT_PASSWORD="")
    def test_publish_gagal_tercatat(self):
        with mock.patch("penyiraman.publisher.publish.single", side_effect=OSError("down")):
            log = publisher.kirim(self.device, "config/get", None, PerintahPerangkat.JENIS_CONFIG_GET)
        self.assertEqual(log.status, PerintahPerangkat.STATUS_GAGAL)
        self.assertIn("down", log.pesan_error)


class WorkerRoutingTests(TestCase):
    def setUp(self):
        import mqtt_worker
        self.worker = mqtt_worker
        Device.objects.create(device_id="AGR-W")

    def kirim(self, topic_name, payload):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.worker.on_message(None, None, SimpleNamespace(topic=topic_name, payload=body))

    def test_config_dan_control_state_disimpan(self):
        self.kirim("agriculture/AGR-W/config", CONFIG_LENGKAP)
        self.kirim("agriculture/AGR-W/control/state",
                   {"pump": True, "valve": True, "state": "injection", "flow_lpm": 3.8})
        self.assertEqual(KonfigurasiPerangkat.objects.get().soil_threshold, 520)
        self.assertTrue(StatusAktuator.objects.get().pump)

    def test_topik_perintah_diabaikan(self):
        self.kirim("agriculture/AGR-W/config/set", {"soil_threshold": 1})
        self.kirim("agriculture/AGR-W/control/set", {"command": "PUMP_ON", "duration": 5})
        self.kirim("agriculture/AGR-W/config/get", b"")
        self.assertFalse(KonfigurasiPerangkat.objects.exists())
        self.assertFalse(StatusAktuator.objects.exists())

    def test_telemetry_memperbarui_status_aktuator(self):
        self.kirim("agriculture/AGR-W/telemetry", {
            "device_id": "AGR-W", "pump": True, "valve": True, "state": "injection",
            "status": "ok", "flow_lpm": 2.0, "tot_liter": 10,
            "weather": {"nodes": []}, "soil": {"nodes": []},
        })
        self.assertTrue(StatusAktuator.objects.get().pump)
        self.assertEqual(EventPenyiraman.objects.count(), 1)


@override_settings(MQTT_CONTROL_ENABLED=False)
class ViewTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.staff = User.objects.create_user("staff", password="x", is_staff=True)
        self.biasa = User.objects.create_user("biasa", password="x")
        self.device = Device.objects.create(device_id="AGR-V", status_koneksi="online")
        DataSoil.objects.create(device=self.device, address=18, adc=400)
        KonfigurasiPerangkat.objects.create(device=self.device, **CONFIG_LENGKAP)
        self.url = reverse("penyiraman:detail", args=["AGR-V"])

    def test_anonim_diarahkan_login(self):
        for url in (reverse("penyiraman:daftar"), self.url):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn("/django-admin/login/", response["Location"])

    def test_halaman_tampil(self):
        self.client.force_login(self.biasa)
        self.assertContains(self.client.get(reverse("penyiraman:daftar")), "AGR-V")
        page = self.client.get(self.url)
        self.assertContains(page, "Soil address 18")
        status = self.client.get(reverse("penyiraman:status_json", args=["AGR-V"])).json()
        self.assertEqual(status["konfigurasi"]["soil_threshold"], 520)

    def test_form_default_saat_config_belum_ada(self):
        KonfigurasiPerangkat.objects.all().delete()
        self.client.force_login(self.biasa)
        page = self.client.get(self.url)
        self.assertEqual(page.context["form_config"].initial["soil_threshold"], 520)
        self.assertContains(page, 'value="520"')

    def test_penanda_mode_kendali(self):
        self.client.force_login(self.biasa)
        self.assertContains(self.client.get(self.url), "Mode simulasi")
        with self.settings(MQTT_CONTROL_ENABLED=True):
            self.assertContains(self.client.get(self.url), "Kendali aktif")

    def test_non_staff_tidak_boleh_post(self):
        self.client.force_login(self.biasa)
        response = self.client.post(self.url, {"aksi": "pump_off"})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(PerintahPerangkat.objects.exists())

    def form_config(self, **ubah):
        data = {**CONFIG_LENGKAP, **ubah, "aksi": "config"}
        if not data["auto_mode"]:
            data.pop("auto_mode")
        return data

    def test_config_hanya_kirim_yang_berubah(self):
        self.client.force_login(self.staff)
        response = self.client.post(self.url, self.form_config(soil_threshold=500, auto_mode=False))
        self.assertRedirects(response, self.url)
        perintah = PerintahPerangkat.objects.get()
        self.assertEqual(perintah.payload, {"soil_threshold": 500, "auto_mode": False})
        self.assertEqual(perintah.topic, "agriculture/AGR-V/config/set")
        self.assertEqual(perintah.user, self.staff)

    def test_config_tanpa_perubahan_tidak_dikirim(self):
        self.client.force_login(self.staff)
        self.client.post(self.url, self.form_config())
        self.assertFalse(PerintahPerangkat.objects.exists())

    def test_config_invalid_tidak_dikirim(self):
        self.client.force_login(self.staff)
        response = self.client.post(self.url, self.form_config(soil_threshold=2000))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(PerintahPerangkat.objects.exists())

    def test_pompa(self):
        self.client.force_login(self.staff)
        self.client.post(self.url, {"aksi": "pump_on", "duration": 45})
        self.client.post(self.url, {"aksi": "pump_on", "duration": 601})
        self.client.post(self.url, {"aksi": "pump_off"})
        payloads = list(PerintahPerangkat.objects.order_by("id").values_list("payload", flat=True))
        self.assertEqual(payloads, [{"command": "PUMP_ON", "duration": 45}, {"command": "PUMP_OFF"}])

    def test_muat_ulang(self):
        self.client.force_login(self.staff)
        self.client.post(self.url, {"aksi": "refresh"})
        topics = set(PerintahPerangkat.objects.values_list("topic", flat=True))
        self.assertEqual(topics, {"agriculture/AGR-V/config/get", "agriculture/AGR-V/control/get"})


class TampilanTests(TestCase):
    def setUp(self):
        self.device = Device.objects.create(device_id="AGR-UI", status_koneksi="online")

    def status(self, **kw):
        fields = {"pump": False, "valve": False, "state": "idle", "flow_lpm": 0.0}
        fields.update(kw)
        return StatusAktuator(device=self.device, **fields)

    def test_status_siram(self):
        from .tampilan import status_siram

        self.assertEqual(status_siram(None)["kunci"], "tidak_ada")
        self.assertEqual(status_siram(self.status(valve=True, state="injection", flow_lpm=4.7))["warna"], "primary")
        self.assertEqual(status_siram(self.status(state="rest"))["kunci"], "jeda")
        self.assertEqual(status_siram(self.status())["kunci"], "siaga")

    def test_kondisi_tanah(self):
        from .tampilan import kondisi_tanah, nilai_acuan_tanah

        for addr, adc in ((17, 400), (18, 600), (19, 500)):
            DataSoil.objects.create(device=self.device, address=addr, adc=adc)
        konfig = KonfigurasiPerangkat(device=self.device, **{**CONFIG_LENGKAP, "soil_threshold": 750})
        self.assertEqual(nilai_acuan_tanah(self.device, konfig)[0], 500)
        self.assertEqual(kondisi_tanah(500, konfig)["warna"], "success")
        konfig.target_sensor = 18
        self.assertEqual(nilai_acuan_tanah(self.device, konfig)[0], 600)
        konfig.soil_threshold = 300
        hasil = kondisi_tanah(600, konfig)
        self.assertEqual(hasil["warna"], "warning")
        self.assertIn("terus menyiram", hasil["pesan"])


@override_settings(MQTT_CONTROL_ENABLED=False)
class PaginationTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user("p", password="x", is_staff=True)
        self.device = Device.objects.create(device_id="AGR-PG", status_koneksi="online")
        t0 = timezone.now() - timedelta(days=2)
        for i in range(23):
            EventPenyiraman.objects.create(device=self.device, mulai=t0 + timedelta(minutes=i),
                                           selesai=t0 + timedelta(minutes=i, seconds=30))
            PerintahPerangkat.objects.create(device=self.device, topic="t", jenis="pump_on", status="dry_run",
                                             payload={"command": "PUMP_ON", "duration": i + 1})
        self.url = reverse("penyiraman:detail", args=["AGR-PG"])
        self.client.force_login(self.user)

    def test_riwayat_terbagi_per_halaman(self):
        page = self.client.get(self.url)
        self.assertEqual(len(page.context["events"]), 10)
        self.assertEqual(page.context["events"].paginator.count, 23)
        self.assertEqual(page.context["events"].paginator.num_pages, 3)
        page3 = self.client.get(self.url, {"hal_siram": 3, "hal_perintah": 2})
        self.assertEqual(len(page3.context["events"]), 3)
        self.assertEqual(page3.context["perintah"].number, 2)
        self.assertContains(page3, "hal_perintah=2")  # link siram tetap membawa halaman perintah
        tab_perintah = self.client.get(self.url, {"hal_siram": 1, "hal_perintah": 2, "tab": "perintah"})
        self.assertContains(tab_perintah, "show active\" id=\"tab-perintah")

    def test_halaman_tidak_valid_aman(self):
        page = self.client.get(self.url, {"hal_siram": "abc", "hal_perintah": 999})
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["events"].number, 1)
        self.assertEqual(page.context["perintah"].number, 3)

    def test_status_json_berisi_status_siram(self):
        StatusAktuator.objects.create(device=self.device, valve=True, pump=False, state="injection")
        data = self.client.get(reverse("penyiraman:status_json", args=["AGR-PG"])).json()
        self.assertEqual(data["status_siram"]["kunci"], "menyiram")
