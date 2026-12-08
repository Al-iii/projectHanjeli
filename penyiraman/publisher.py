"""Kirim perintah ke control box lewat MQTT dan catat di PerintahPerangkat."""

import json
import uuid

from django.conf import settings
from paho.mqtt import publish

from .models import PerintahPerangkat
from .protocol import topic as buat_topic


def _auth():
    username = getattr(settings, "MQTT_USERNAME", "")
    if not username:
        return None
    return {"username": username, "password": getattr(settings, "MQTT_PASSWORD", "")}


def kirim(device, suffix, payload, jenis, user=None):
    """Publish satu perintah QoS 1. Saat MQTT_CONTROL_ENABLED=False hanya dicatat (dry-run)."""
    topic_name = buat_topic(device.device_id, suffix)
    log = PerintahPerangkat(
        device=device,
        topic=topic_name,
        payload=payload or {},
        jenis=jenis,
        user=user if getattr(user, "is_authenticated", False) else None,
    )

    if not getattr(settings, "MQTT_CONTROL_ENABLED", False):
        log.status = PerintahPerangkat.STATUS_DRY_RUN
    else:
        try:
            publish.single(
                topic_name,
                payload=json.dumps(payload) if payload is not None else "",
                qos=1,
                retain=False,
                hostname=settings.MQTT_BROKER_HOST,
                port=settings.MQTT_BROKER_PORT,
                client_id=f"hanjeli-web-{uuid.uuid4().hex[:12]}",
                keepalive=15,
                auth=_auth(),
                tls={} if getattr(settings, "MQTT_USE_TLS", False) else None,
            )
            log.status = PerintahPerangkat.STATUS_TERKIRIM
        except Exception as exc:  # jaringan/broker; jangan sampai view crash
            log.status = PerintahPerangkat.STATUS_GAGAL
            log.pesan_error = str(exc)[:500]

    log.save()
    return log
