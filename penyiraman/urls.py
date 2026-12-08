from django.urls import path

from . import views

app_name = "penyiraman"

urlpatterns = [
    path("", views.daftar, name="daftar"),
    path("<str:device_id>/", views.detail, name="detail"),
    path("<str:device_id>/status/", views.status_json, name="status_json"),
]
