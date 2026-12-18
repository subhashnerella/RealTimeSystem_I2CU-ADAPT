"""
RabbitMQ Sender Service for Camera API (Preview)

Fixes:
- ChannelWrongStateError recovery (channel can be closed while connection is open)
- Thread safety (thread-local sender; pika is not thread-safe)
- Preview should NOT be persistent (delivery_mode=1)
- Better connection robustness (heartbeat / blocked_connection_timeout)
"""

import pika
import json
import base64
import traceback
import threading
from typing import Optional, Dict, Any
from config import load_settings
from rabbitMQ.connection import (
    connection_parameters, message_ttl_ms, DEFAULT_PREVIEW_MESSAGE_TTL_MS,
)


class RabbitMQSender:
    """RabbitMQ sender service for sending preview frames"""

    def __init__(self):
        self.connection: Optional[pika.BlockingConnection] = None
        self.channel: Optional[pika.channel.Channel] = None
        self._lock = threading.Lock()

        settings = load_settings()
        rabbitmq_config = settings.get("rabbitmq", {})
        self.rabbitmq_config = rabbitmq_config
        # Frames nobody reads expire on the server instead of piling up
        self.message_ttl = message_ttl_ms(
            rabbitmq_config, "preview_message_ttl_ms", DEFAULT_PREVIEW_MESSAGE_TTL_MS
        )

        self.host = rabbitmq_config.get("host")
        self.port = rabbitmq_config.get("port")
        self.username = rabbitmq_config.get("username")
        self.password = rabbitmq_config.get("password")

        # preview queue
        self.preview_depth_queue_name = rabbitmq_config.get("preview_depth_queue_name")
        self.preview_rgb_queue_name = rabbitmq_config.get("preview_rgb_queue_name")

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

            # For preview: should be NON-durable (durable=False) ideally.
            # If you've already declared it durable on server, keep consistent.
            # Recommended: durable=False + TTL/max-length on broker.
            self.channel.queue_declare(queue=self.preview_depth_queue_name, durable=False)
            self.channel.queue_declare(queue=self.preview_rgb_queue_name, durable=False)

            return True

        except Exception as e:
            print(f"[RabbitMQ Sender] Connect error: {e}")
            traceback.print_exc()
            self._disconnect()
            return False

    def send_message(self, message: Dict[str, Any]) -> bool:
        """
        Send message; self-heal on channel/connection errors.
        Preview messages should be non-persistent.
        """
        queue_name = self.preview_rgb_queue_name if message.get("camera_id") == "amcrest" else self.preview_depth_queue_name

        def _publish_once() -> bool:
            if not self._connect():
                return False

            self.channel.basic_publish(
                exchange="",
                routing_key=queue_name,
                body=json.dumps(message),
                properties=pika.BasicProperties(
                    delivery_mode=1,  # NON-persistent for preview
                    content_type="application/json",
                    expiration=self.message_ttl,
                ),
            )
            return True

        # serialize per-sender publishes (extra safety)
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

    def send_preview_frame(self, camera_id: str, frame_data: bytes, timestamp: Optional[float] = None) -> bool:
        try:
            import time
            if timestamp is None:
                timestamp = time.time()

            frame_base64 = base64.b64encode(frame_data).decode("utf-8")

            message = {
                "type": "preview_frame",
                "camera_id": camera_id,
                "timestamp": timestamp,
                "frame": frame_base64,
                "format": "jpeg",
            }
            return self.send_message(message)

        except Exception as e:
            print(f"[RabbitMQ Sender] Error sending preview frame: {e}")
            traceback.print_exc()
            return False

    def send_preview_status(self, camera_id: str, status: str, message: Optional[str] = None) -> bool:
        try:
            import time
            status_message = {
                "type": "preview_status",
                "camera_id": camera_id,
                "status": status,
                "timestamp": time.time(),
            }
            if message:
                status_message["message"] = message
            return self.send_message(status_message)

        except Exception as e:
            print(f"[RabbitMQ Sender] Error sending preview status: {e}")
            traceback.print_exc()
            return False

    def close(self):
        with self._lock:
            self._disconnect()


# ✅ Thread-local sender (CRITICAL for your preview threads)
_thread_local = threading.local()

def get_rabbitmq_sender() -> RabbitMQSender:
    sender = getattr(_thread_local, "sender", None)
    if sender is None:
        sender = RabbitMQSender()
        _thread_local.sender = sender
    return sender
