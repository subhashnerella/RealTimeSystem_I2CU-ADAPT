"""
RabbitMQ connection settings shared by the receiver, the preview sender and the callback sender.

TLS: with "tls": {"enabled": true} in the rabbitmq settings, the connection is encrypted and the
server's certificate is checked, so camera previews and the cart's login cannot be read on the
network. The RabbitMQ server must have a TLS listener (usually port 5671) before this is turned on.
"""
import os
import ssl
from typing import Any, Dict

import pika

DEFAULT_PORT = 5672
DEFAULT_TLS_PORT = 5671

# Unread messages are dropped by RabbitMQ after this long, so nothing piles up on the server when
# nobody is reading (for example a dashboard closed while a preview was on). Milliseconds.
DEFAULT_PREVIEW_MESSAGE_TTL_MS = 5000
DEFAULT_CALLBACK_MESSAGE_TTL_MS = 60000


def tls_enabled(rabbitmq_config: Dict[str, Any]) -> bool:
    return bool((rabbitmq_config.get("tls") or {}).get("enabled"))


def _ssl_options(rabbitmq_config: Dict[str, Any], host: str) -> pika.SSLOptions:
    tls = rabbitmq_config.get("tls") or {}
    ca_file = (tls.get("ca_file") or "").strip() or None
    if ca_file and not os.path.isfile(ca_file):
        raise FileNotFoundError(f"RabbitMQ TLS ca_file not found: {ca_file}")
    # Verifies the certificate and the host name; a self-signed server needs its CA in ca_file
    context = ssl.create_default_context(cafile=ca_file)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    server_hostname = (tls.get("server_hostname") or "").strip() or host
    return pika.SSLOptions(context, server_hostname)


def connection_parameters(rabbitmq_config: Dict[str, Any], **extra: Any) -> pika.ConnectionParameters:
    """pika.ConnectionParameters from the "rabbitmq" settings block, with TLS when enabled."""
    host = rabbitmq_config.get("host")
    use_tls = tls_enabled(rabbitmq_config)
    port = rabbitmq_config.get("port") or (DEFAULT_TLS_PORT if use_tls else DEFAULT_PORT)
    if use_tls:
        extra["ssl_options"] = _ssl_options(rabbitmq_config, host)
    return pika.ConnectionParameters(
        host=host,
        port=port,
        credentials=pika.PlainCredentials(rabbitmq_config.get("username"), rabbitmq_config.get("password")),
        **extra,
    )


def message_ttl_ms(rabbitmq_config: Dict[str, Any], key: str, default: int) -> str:
    """A per-message expiration for pika.BasicProperties (RabbitMQ wants a string of milliseconds)."""
    try:
        value = int(rabbitmq_config.get(key, default))
    except (TypeError, ValueError):
        value = default
    return str(max(value, 1))
