import pika
import json
import base64
import traceback
import threading
from typing import Optional, Dict, Any
from config import load_settings
from rabbitMQ.connection import (
    connection_parameters, message_ttl_ms, DEFAULT_CALLBACK_MESSAGE_TTL_MS,
)


class RabbitMQSenderCallback:
    def __init__(self):
        self.connection: Optional[pika.BlockingConnection] = None
        self.channel: Optional[pika.channel.Channel] = None
        self._lock = threading.Lock()

        settings = load_settings()
        rabbitmq_config = settings.get("rabbitmq", {})
        self.rabbitmq_config = rabbitmq_config
        # A reply nobody collects (the dashboard gave up waiting) expires instead of piling up
        self.message_ttl = message_ttl_ms(
            rabbitmq_config, "callback_message_ttl_ms", DEFAULT_CALLBACK_MESSAGE_TTL_MS
        )

        self.host = rabbitmq_config.get("host")
        self.port = rabbitmq_config.get("port")
        self.username = rabbitmq_config.get("username")
        self.password = rabbitmq_config.get("password")

        # preview queue
        self.callback_queue_name = rabbitmq_config.get("callback_queue_name")

        # optional (safe defaults)
        self.heartbeat = rabbitmq_config.get("heartbeat", 30)
        self.blocked_connection_timeout = rabbitmq_config.get("blocked_connection_timeout", 30)

    def _disconnect(self):
        """Close RabbitMQ connection/channel and reset state."""
        try:
            if self.channel and self.channel.is_open:
                try:
                    self.channel.close()
                except Exception:
                    pass
            if self.connection and not self.connection.is_closed:
                try:
                    self.connection.close()
                except Exception:
                    pass
        finally:
            self.channel = None
            self.connection = None

    def _connect(self) -> bool:
        """
        Ensure we have an OPEN connection AND an OPEN channel.
        Connection may be open while channel is closed -> must recreate.
        """
        try:
            if (
                self.connection and not self.connection.is_closed
                and self.channel and self.channel.is_open
            ):
                return True

            # clean up half-open state
            self._disconnect()

            params = connection_parameters(
                self.rabbitmq_config,
                heartbeat=self.heartbeat,
                blocked_connection_timeout=self.blocked_connection_timeout,
                connection_attempts=3,
                retry_delay=2,
            )

            self.connection = pika.BlockingConnection(params)
            self.channel = self.connection.channel()

            self.channel.queue_declare(queue=self.callback_queue_name, durable=False)

            return True

        except Exception as e:
            print(f"[RabbitMQ Sender] Connect error: {e}")
            traceback.print_exc()
            self._disconnect()
            return False

    def send_callback_message(self, correlation_id: str, message: Dict[str, Any]) -> bool:
        """
        Send message; self-heal on channel/connection errors.
        Callback messages should be non-persistent.
        """

        def _publish_once() -> bool:
            if not self._connect():
                return False

            self.channel.basic_publish(
                exchange="",
                routing_key=self.callback_queue_name,
                body=json.dumps(message),
                properties=pika.BasicProperties(
                    correlation_id=correlation_id,
                    delivery_mode=1,  # NON-persistent for callback
                    content_type="application/json",
                    expiration=self.message_ttl,
                ),
            )
            return True

        with self._lock:
            try:
                return _publish_once()

            except (
                pika.exceptions.ChannelWrongStateError,
                pika.exceptions.ChannelClosedByBroker,
                pika.exceptions.StreamLostError,
                pika.exceptions.ConnectionClosed,
                pika.exceptions.AMQPConnectionError,
            ) as e:
                print(f"[RabbitMQ Sender] Publish failed ({type(e).__name__}): {e}. Reconnecting and retrying...")
                traceback.print_exc()
                self._disconnect()
                try:
                    return _publish_once()
                except Exception as e2:
                    print(f"[RabbitMQ Sender] Retry failed: {e2}")
                    traceback.print_exc()
                    self._disconnect()
                    return False

            except Exception as e:
                print(f"[RabbitMQ Sender] Error sending message: {e}")
                traceback.print_exc()
                self._disconnect()
                return False