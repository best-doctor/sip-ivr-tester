from __future__ import annotations

import functools

from prometheus_client import CollectorRegistry, Gauge, push_to_gateway
from prometheus_client.exposition import basic_auth_handler

from settings import Settings


def push_probe_result(
    settings: Settings, gateway_url: str, dial_success: bool, ivr_success: bool | None
) -> None:
    registry = CollectorRegistry()
    success = Gauge(
        'call_tester_dial_success',
        'Whether the last probe reached ringing or answer.',
        registry=registry,
    )
    completed_at = Gauge(
        'call_tester_probe_last_completed_timestamp_seconds',
        'Unix timestamp of the last completed call check.',
        registry=registry,
    )
    success.set(int(dial_success))
    if ivr_success is not None:
        ivr = Gauge(
            'call_tester_ivr_success',
            'Whether the last probe passed the IVR text check.',
            registry=registry,
        )
        ivr.set(int(ivr_success))
    completed_at.set_to_current_time()

    authentication = {}
    if settings.pushgateway_username and settings.pushgateway_password:
        authentication['handler'] = functools.partial(
            basic_auth_handler,
            username=settings.pushgateway_username,
            password=settings.pushgateway_password.get_secret_value(),
        )
    push_to_gateway(
        gateway_url,
        job='call-tester',
        grouping_key={'check': settings.metrics_check},
        registry=registry,
        timeout=10,
        **authentication,
    )
