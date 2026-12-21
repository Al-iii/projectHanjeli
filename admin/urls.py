"""
urls.py - Konfigurasi URL untuk modul administrasi Smart Agriculture Hanjeli.

Semua URL modul administrasi diawali dengan prefix 'sensor/'
yang didefinisikan di urls.py tingkat proyek (hanjeli/urls.py).
"""

from django.urls import path

from . import views

# Namespace untuk reverse URL, contoh: reverse('administrasi:kelola_sensor')
app_name = "administrasi"

urlpatterns = [
    # Halaman daftar & kelola sensor
    # URL lengkap: /sensor/
    path(
        "",
        views.kelola_sensor,
        name="kelola_sensor",
    ),
    path(
        "data/",
        views.data_sensor_json,
        name="data_sensor_json",
    ),
    path(
        "dashboard/data/",
        views.telemetry_latest_json,
        name="telemetry_latest_json",
    ),

    # --- Placeholder untuk fitur mendatang ---
    # path("pot/",        views.kelola_pot,        name="kelola_pot"),
    # path("penyiraman/", views.kelola_penyiraman,  name="kelola_penyiraman"),
]

# Rute CRUD Pot ditambahkan setelah rute yang sudah ada.
urlpatterns += [
    path("export-csv/", views.export_sensor_csv, name="export_sensor_csv"),
    path("device/create/", views.device_create, name="device_create"),
    path("device/<str:device_id>/edit/", views.device_update, name="device_update"),
    path("device/<str:device_id>/delete/", views.device_delete, name="device_delete"),
    path("pot/", views.pot_list, name="pot_list"),
    path("pot/export-csv/", views.export_pots_csv, name="export_pots_csv"),
    # Rute statis harus berada di atas pot/<str:kode_pot>/ agar tidak dianggap kode pot.
    path("pot/input-massal/", views.input_massal_pertumbuhan, name="input_massal_pertumbuhan"),
    path("pot/create/", views.pot_create, name="pot_create"),
    path("pot/<str:kode_pot>/edit/", views.pot_update, name="pot_update"),
    path("pot/<str:kode_pot>/delete/", views.pot_delete, name="pot_delete"),
    path("pot/<str:kode_pot>/", views.pot_detail, name="pot_detail"),
    path("pot/<str:kode_pot>/export-csv/", views.export_pot_growth_csv, name="export_pot_growth_csv"),
    path("pot/<str:kode_pot>/pertumbuhan/<int:log_id>/edit/", views.pertumbuhan_update, name="pertumbuhan_update"),
    path("pot/<str:kode_pot>/pertumbuhan/<int:log_id>/delete/", views.pertumbuhan_delete, name="pertumbuhan_delete"),
    path("api/pots/", views.api_pots, name="api_pots"),
    path("api/pots/<str:kode_pot>/growth/", views.api_pot_growth, name="api_pot_growth"),
]

