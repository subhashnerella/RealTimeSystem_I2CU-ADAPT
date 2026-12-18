"""
RabbitMQ Receiver Service for Camera API

This module provides a RabbitMQ message receiver that listens for commands
and triggers appropriate camera API functions.
"""
import pika
import json
import threading
import time
import traceback
import asyncio
import cv2
import numpy as np
from typing import Dict, Optional, Callable, Any
from config import load_settings
from rabbitMQ.send_callback import RabbitMQSenderCallback
from rabbitMQ.connection import connection_parameters
from utils.status_manager import update_status

class RabbitMQReceiver:
    """RabbitMQ receiver service that runs in a background thread"""
    
    def __init__(self, camera_managers: Dict):
        """
        Initialize RabbitMQ receiver
        
        Args:
            camera_managers: Dictionary of camera manager objects
        """
        self.camera_managers = camera_managers
        self.connection: Optional[pika.BlockingConnection] = None
        self.channel: Optional[pika.channel.Channel] = None
        self.consumer_thread: Optional[threading.Thread] = None
        self.is_running = False
        self.should_stop = False
        
        # Preview streaming threads (one per camera)
        self.preview_streaming_threads: Dict[str, threading.Thread] = {}
        self.preview_streaming_active: Dict[str, bool] = {}
        # A preview stops by itself when the dashboard has not renewed it (sent watch_preview
        # again) by this time, so a closed dashboard does not leave frames streaming forever
        self.preview_lease_until: Dict[str, float] = {}
        
        # Thunderboard event loop thread for persistent async operations
        self.thunderboard_loop: Optional[asyncio.AbstractEventLoop] = None
        self.thunderboard_loop_thread: Optional[threading.Thread] = None
        self._thunderboard_loop_lock = threading.Lock()
        
        # Load RabbitMQ settings from config
        settings = load_settings()
        rabbitmq_config = settings.get("rabbitmq", {})
        self.rabbitmq_config = rabbitmq_config
        self.preview_lease_seconds = float(rabbitmq_config.get("preview_lease_seconds", 120))

        self.host = rabbitmq_config.get("host")
        self.port = rabbitmq_config.get("port")
        self.username = rabbitmq_config.get("username")
        self.password = rabbitmq_config.get("password")
        self.queue_name = rabbitmq_config.get("queue_name")
        self.preview_depth_queue_name = rabbitmq_config.get("preview_depth_queue_name")
        self.preview_rgb_queue_name = rabbitmq_config.get("preview_rgb_queue_name")
        self.callback_queue_name = rabbitmq_config.get("callback_queue_name")
        self.reconnect_delay = rabbitmq_config.get("reconnect_delay")
    
    def _connect(self) -> bool:
        """Establish connection to RabbitMQ server"""
        try:
            self.connection = pika.BlockingConnection(connection_parameters(self.rabbitmq_config))
            self.channel = self.connection.channel()
            self.channel.queue_declare(queue=self.queue_name)
            print(f"[RabbitMQ] Connected to {self.host}:{self.port}, queue: {self.queue_name}")
            # Create extra channels for preview and callback
            self.preview_depth_channel = self.connection.channel()
            self.preview_depth_channel.queue_declare(queue=self.preview_depth_queue_name)
            
            self.preview_rgb_channel = self.connection.channel()
            self.preview_rgb_channel.queue_declare(queue=self.preview_rgb_queue_name)
            
            self.callback_channel = self.connection.channel()
            self.callback_channel.queue_declare(queue=self.callback_queue_name)
            #
            # Now you can use self.preview_depth_channel, self.preview_rgb_channel, and self.callback_channel
            # to publish/consume independently on those queues as needed.
            return True
        except Exception as e:
            print(f"[RabbitMQ] Connection error: {e}")
            traceback.print_exc()
            return False
    
    def _disconnect(self):
        """Close RabbitMQ connection"""
        try:
            if self.channel and not self.channel.is_closed:
                self.channel.close()
            if self.connection and not self.connection.is_closed:
                self.connection.close()
            print("[RabbitMQ] Disconnected")
        except Exception as e:
            print(f"[RabbitMQ] Error disconnecting: {e}")
        finally:
            self.channel = None
            self.connection = None
    
    def _handle_message(self, ch, method, props, body):
        """Handle incoming RabbitMQ message"""
        try:
            message_str = body.decode('utf-8')
            print(f"[RabbitMQ] Received message: {message_str}")
            
            # Parse JSON message
            try:
                message = json.loads(message_str)
            except json.JSONDecodeError as e:
                print(f"[RabbitMQ] Error parsing JSON: {e}")
                ch.basic_ack(delivery_tag=method.delivery_tag)
                return
            
            # Use default handler
            self._default_message_handler(props.correlation_id, message)
            
            # Acknowledge message
            ch.basic_ack(delivery_tag=method.delivery_tag)
            
        except Exception as e:
            print(f"[RabbitMQ] Error handling message: {e}")
            traceback.print_exc()
            # Still acknowledge to prevent message from being redelivered indefinitely
            try:
                ch.basic_ack(delivery_tag=method.delivery_tag)
            except:
                pass
    
    def _connect_thunderboard(self) -> bool:
        """Helper method to connect to Thunderboard (handles async in sync context)"""
        try:
            # Use the global manager instance from routes.thunderboard to ensure consistency
            from routes.thunderboard import get_manager
            
            # Get the global manager instance (same one used by API routes)
            manager = get_manager()
            
            # Check if already connected
            if manager.is_connected:
                print("[RabbitMQ] Thunderboard already connected")
                return True
            
            # Run async connect in persistent event loop
            try:
                loop = self._get_thunderboard_event_loop()
                future = asyncio.run_coroutine_threadsafe(manager.connect(), loop)
                success = future.result(timeout=30)  # Wait up to 30 seconds for connection
                return success
            except Exception as e:
                print(f"[RabbitMQ] Error connecting Thunderboard: {e}")
                traceback.print_exc()
                return False
        except Exception as e:
            print(f"[RabbitMQ] Error in Thunderboard connection setup: {e}")
            traceback.print_exc()
            return False
    
    def _get_thunderboard_event_loop(self) -> asyncio.AbstractEventLoop:
        """Get or create a persistent event loop for Thunderboard operations"""
        with self._thunderboard_loop_lock:
            if self.thunderboard_loop is None or self.thunderboard_loop.is_closed():
                # Create a new event loop in a background thread
                def run_event_loop(loop):
                    asyncio.set_event_loop(loop)
                    loop.run_forever()
                
                self.thunderboard_loop = asyncio.new_event_loop()
                self.thunderboard_loop_thread = threading.Thread(
                    target=run_event_loop,
                    args=(self.thunderboard_loop,),
                    daemon=True,
                    name="ThunderboardEventLoop"
                )
                self.thunderboard_loop_thread.start()
                print("[RabbitMQ] Created persistent Thunderboard event loop thread")
            
            return self.thunderboard_loop
    
    def _disconnect_thunderboard(self):
        """Helper method to disconnect from Thunderboard (handles async in sync context)"""
        try:
            # Use the global manager instance from routes.thunderboard to ensure consistency
            from routes.thunderboard import get_manager
            
            # Get the global manager instance (same one used by API routes)
            manager = get_manager()
            
            # Check if already disconnected
            if not manager.is_connected:
                print("[RabbitMQ] Thunderboard already disconnected")
                return
            
            # Run async disconnect in persistent event loop
            try:
                loop = self._get_thunderboard_event_loop()
                future = asyncio.run_coroutine_threadsafe(manager.disconnect(), loop)
                future.result(timeout=10)  # Wait up to 10 seconds
            except Exception as e:
                print(f"[RabbitMQ] Error disconnecting Thunderboard: {e}")
                traceback.print_exc()
        except Exception as e:
            print(f"[RabbitMQ] Error in Thunderboard disconnection setup: {e}")
            traceback.print_exc()
    
    def _start_thunderboard_streaming(self) -> bool:
        """Helper method to start Thunderboard streaming (handles async in sync context)"""
        try:
            # Use the global manager instance from routes.thunderboard to ensure consistency
            from routes.thunderboard import get_manager
            
            # Get the global manager instance (same one used by API routes)
            manager = get_manager()
            
            # Check if connected
            if not manager.is_connected:
                print("[RabbitMQ] Thunderboard not connected, skipping streaming start")
                return False
            
            # Check if already streaming
            if manager.is_streaming:
                print("[RabbitMQ] Thunderboard already streaming")
                return True
            
            # Run async start_streaming in persistent event loop
            # This ensures the streaming task continues running
            try:
                loop = self._get_thunderboard_event_loop()
                future = asyncio.run_coroutine_threadsafe(
                    manager.start_streaming(save_to_csv=True),
                    loop
                )
                success = future.result(timeout=10)  # Wait up to 10 seconds
                if success:
                    print("[RabbitMQ] Thunderboard streaming started")
                else:
                    print("[RabbitMQ] Failed to start Thunderboard streaming")
                return success
            except Exception as e:
                print(f"[RabbitMQ] Error starting Thunderboard streaming: {e}")
                traceback.print_exc()
                return False
        except Exception as e:
            print(f"[RabbitMQ] Error in Thunderboard streaming setup: {e}")
            traceback.print_exc()
            return False
    
    def _stop_thunderboard_streaming(self):
        """Helper method to stop Thunderboard streaming (handles async in sync context)"""
        try:
            # Use the global manager instance from routes.thunderboard to ensure consistency
            from routes.thunderboard import get_manager
            
            # Get the global manager instance (same one used by API routes)
            manager = get_manager()
            
            # Check if streaming
            if not manager.is_streaming:
                print("[RabbitMQ] Thunderboard not streaming")
                return
            
            # Run async stop_streaming in persistent event loop
            try:
                loop = self._get_thunderboard_event_loop()
                future = asyncio.run_coroutine_threadsafe(manager.stop_streaming(), loop)
                future.result(timeout=10)  # Wait up to 10 seconds
                print("[RabbitMQ] Thunderboard streaming stopped")
            except Exception as e:
                print(f"[RabbitMQ] Error stopping Thunderboard streaming: {e}")
                traceback.print_exc()
        except Exception as e:
            print(f"[RabbitMQ] Error in Thunderboard streaming stop setup: {e}")
            traceback.print_exc()
    
    def _default_message_handler(self,correlation_id: str, message: Dict[str, Any]):
        """
        Default message handler that maps RabbitMQ messages to camera API functions
        
        Expected message format:
        {
            "action": "start_recording|stop_recording|pause_recording|resume_recording|connect|disconnect|start_all|stop_all|connect_all|disconnect_all|watch_preview|stop_watch_preview|ptz",
            "camera_id": "amcrest|realsense|femtomega" (optional for start_all/stop_all/connect_all/disconnect_all, required for watch_preview/stop_watch_preview/ptz),
            "auto_process": true/false (optional, for stop_recording),
            For action "ptz": "ptz_command": "move|stop|zoom|focus|goto_preset|set_preset|clear_preset",
              move: "direction": "up|down|left|right|upleft|upright|downleft|downright", "speed" (1-8, default 4), "duration" (seconds, default 0.3);
              zoom: "direction": "in|out", "speed", "duration";
              focus: "direction": "near|far", "speed", "duration";
              goto_preset/set_preset/clear_preset: "preset_number": 1-255
        }
        """
        action = message.get("action", "").lower()
        camera_id = message.get("camera_id", "")
        callback_sender = RabbitMQSenderCallback()
        
        print(f"[RabbitMQ] Processing action: {action}, camera_id: {camera_id}")
        
        try:
            if action == "start_recording":
                if not camera_id or camera_id not in self.camera_managers:
                    print(f"[RabbitMQ] Error: Camera {camera_id} not found")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Camera {camera_id} not found"
                    })
                    return
                manager = self.camera_managers[camera_id]
                success = manager.start_recording()
                print(f"[RabbitMQ] Start recording {'successful' if success else 'failed'} for {camera_id}")
                # Update status
                try:
                    update_status(self.camera_managers)
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "success",
                        "message": f"Start recording {'successful' if success else 'failed'} for {camera_id}"
                    })
                except Exception as e:
                    print(f"[RabbitMQ] Warning: Could not update status: {e}")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Could not update status: {e}"
                    })

            elif action == "stop_recording":
                if not camera_id or camera_id not in self.camera_managers:
                    print(f"[RabbitMQ] Error: Camera {camera_id} not found")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Camera {camera_id} not found"
                    })
                    return
                manager = self.camera_managers[camera_id]
                auto_process = message.get("auto_process", False)
                if camera_id == "amcrest":
                    recorded_files = manager.stop_recording()
                    print(f"[RabbitMQ] Stop recording for {camera_id}, files: {len(recorded_files) if recorded_files else 0}")
                else:
                    manager.stop_recording()
                    print(f"[RabbitMQ] Stop recording for {camera_id}")
                # Update status
                try:
                    update_status(self.camera_managers)
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "success",
                        "message": f"Stop recording for {camera_id}, files: {len(recorded_files) if recorded_files else 0}"
                    })
                except Exception as e:
                    print(f"[RabbitMQ] Warning: Could not update status: {e}")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Could not update status: {e}"
                    })
            elif action == "pause_recording":
                if not camera_id or camera_id not in self.camera_managers:
                    print(f"[RabbitMQ] Error: Camera {camera_id} not found")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Camera {camera_id} not found"
                    })
                manager = self.camera_managers[camera_id]
                manager.pause_recording()
                print(f"[RabbitMQ] Pause recording for {camera_id}")
                # Update status
                try:
                    update_status(self.camera_managers)
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "success",
                        "message": f"Pause recording for {camera_id}"
                    })
                except Exception as e:
                    print(f"[RabbitMQ] Warning: Could not update status: {e}")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Could not update status: {e}"
                    })
                
            elif action == "resume_recording":
                if not camera_id or camera_id not in self.camera_managers:
                    print(f"[RabbitMQ] Error: Camera {camera_id} not found")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Camera {camera_id} not found"
                    })
                    return
                manager = self.camera_managers[camera_id]
                manager.resume_recording()
                print(f"[RabbitMQ] Resume recording for {camera_id}")
                # Update status
                try:
                    update_status(self.camera_managers)
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "success",
                        "message": f"Resume recording for {camera_id}"
                    })
                except Exception as e:
                    print(f"[RabbitMQ] Warning: Could not update status: {e}")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Could not update status: {e}"
                    })
                
            elif action == "connect":
                if not camera_id or camera_id not in self.camera_managers:
                    print(f"[RabbitMQ] Error: Camera {camera_id} not found")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Camera {camera_id} not found"
                    })
                    return
                manager = self.camera_managers[camera_id]
                if manager.status == "connected":
                    print(f"[RabbitMQ] Camera {camera_id} already connected")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "success",
                        "message": f"Camera {camera_id} already connected"
                    })
                    return
                success = manager.connect()
                print(f"[RabbitMQ] Connect {'successful' if success else 'failed'} for {camera_id}")
                # Update status
                try:
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "success",
                        "message": f"Connect {'successful' if success else 'failed'} for {camera_id}"
                    })
                    update_status(self.camera_managers)
                except Exception as e:
                    print(f"[RabbitMQ] Warning: Could not update status: {e}")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Could not update status: {e}"
                    })
            elif action == "disconnect":
                if not camera_id or camera_id not in self.camera_managers:
                    print(f"[RabbitMQ] Error: Camera {camera_id} not found")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Camera {camera_id} not found"
                    })
                    return
                manager = self.camera_managers[camera_id]
                manager.disconnect()
                print(f"[RabbitMQ] Disconnect for {camera_id}")
                # Update status
                try:
                    update_status(self.camera_managers)
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "success",
                        "message": f"Disconnect for {camera_id}"
                    })
                except Exception as e:
                    print(f"[RabbitMQ] Warning: Could not update status: {e}")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Could not update status: {e}"
                    })
            elif action == "connect_env_sensor":
                # Connect Thunderboard
                try:
                    thunderboard_success = self._connect_thunderboard()
                    print(f"[RabbitMQ] Thunderboard connect {'successful' if thunderboard_success else 'failed'}")
                except Exception as e:
                    print(f"[RabbitMQ] Error connecting Thunderboard: {e}")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Error connecting Thunderboard: {e}"
                    })
                # Update status for all cameras and Thunderboard
                try:
                    update_status(self.camera_managers)
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "success",
                        "message": f"Thunderboard connected"
                    })
                except Exception as e:
                    print(f"[RabbitMQ] Warning: Could not update status: {e}")
            elif action == "disconnect_env_sensor":
                # Disconnect Thunderboard
                try:
                    self._disconnect_thunderboard()
                    print("[RabbitMQ] Thunderboard disconnected")
                except Exception as e:
                    print(f"[RabbitMQ] Error disconnecting Thunderboard: {e}")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Error disconnecting Thunderboard: {e}"
                    })
                    
                # Update status for all cameras and Thunderboard
                try:
                    update_status(self.camera_managers)
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "success",
                        "message": f"Thunderboard disconnected"
                    })
                except Exception as e:
                    print(f"[RabbitMQ] Warning: Could not update status: {e}")
            elif action == "start_all":
                print("[RabbitMQ] Starting all cameras")
                for cam_id, manager in self.camera_managers.items():
                    try:
                        success = manager.start_recording()
                        print(f"[RabbitMQ] Start recording {'successful' if success else 'failed'} for {cam_id}")
                    except Exception as e:
                        print(f"[RabbitMQ] Error starting {cam_id}: {e}")
                        callback_sender.send_callback_message(correlation_id, {
                            "status": "error",
                            "message": f"Error starting {cam_id}: {e}"
                        })
                # Also start Thunderboard streaming if connected
                try:
                    self._start_thunderboard_streaming()
                except Exception as e:
                    print(f"[RabbitMQ] Error starting Thunderboard streaming: {e}")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Error starting Thunderboard streaming: {e}"
                    })
                
                # Update status for all cameras and Thunderboard
                try:
                    update_status(self.camera_managers)
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "success",
                        "message": f"All cameras and Thunderboard started"
                    })
                except Exception as e:
                    print(f"[RabbitMQ] Warning: Could not update status: {e}")
                        
            elif action == "stop_all":
                auto_process = message.get("auto_process", False)
                print(f"[RabbitMQ] Stopping all cameras (auto_process={auto_process})")
                for cam_id, manager in self.camera_managers.items():
                    try:
                        if cam_id == "amcrest":
                            recorded_files = manager.stop_recording()
                            print(f"[RabbitMQ] Stop recording for {cam_id}, files: {len(recorded_files) if recorded_files else 0}")
                        else:
                            manager.stop_recording()
                            print(f"[RabbitMQ] Stop recording for {cam_id}")
                    except Exception as e:
                        print(f"[RabbitMQ] Error stopping {cam_id}: {e}")
                        callback_sender.send_callback_message(correlation_id, {
                            "status": "error",
                            "message": f"Error stopping {cam_id}: {e}"
                        })
                # Also stop Thunderboard streaming if active
                try:
                    self._stop_thunderboard_streaming()
                except Exception as e:
                    print(f"[RabbitMQ] Error stopping Thunderboard streaming: {e}")
                    # Continue even if Thunderboard streaming stop fails
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Error stopping Thunderboard streaming: {e}"
                    })
                # Update status for all cameras and Thunderboard
                try:
                    update_status(self.camera_managers)
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "success",
                        "message": f"All cameras and Thunderboard stopped"
                    })
                except Exception as e:
                    print(f"[RabbitMQ] Warning: Could not update status: {e}")
            
            elif action == "connect_all":
                print("[RabbitMQ] Connecting all cameras and Thunderboard")
                # Connect all cameras
                for cam_id, manager in self.camera_managers.items():
                    try:
                        success = manager.connect()
                        print(f"[RabbitMQ] Connect {'successful' if success else 'failed'} for {cam_id}")
                    except Exception as e:
                        print(f"[RabbitMQ] Error connecting {cam_id}: {e}")
                        callback_sender.send_callback_message(correlation_id, {
                            "status": "error",
                            "message": f"Error connecting {cam_id}: {e}"
                        })
                # Connect Thunderboard
                try:
                    thunderboard_success = self._connect_thunderboard()
                    print(f"[RabbitMQ] Thunderboard connect {'successful' if thunderboard_success else 'failed'}")
                except Exception as e:
                    print(f"[RabbitMQ] Error connecting Thunderboard: {e}")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Error connecting Thunderboard: {e}"
                    })
                # Update status
                try:
                    update_status(self.camera_managers)
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "success",
                        "message": f"All cameras and Thunderboard connected"
                    })
                except Exception as e:
                    print(f"[RabbitMQ] Warning: Could not update status: {e}")
            
            elif action == "disconnect_all":
                print("[RabbitMQ] Disconnecting all cameras and Thunderboard")
                # Disconnect all cameras
                for cam_id, manager in self.camera_managers.items():
                    try:
                        manager.disconnect()
                        print(f"[RabbitMQ] Disconnect for {cam_id}")
                    except Exception as e:
                        print(f"[RabbitMQ] Error disconnecting {cam_id}: {e}")
                        callback_sender.send_callback_message(correlation_id, {
                            "status": "error",
                            "message": f"Error disconnecting {cam_id}: {e}"
                        })
                # Disconnect Thunderboard
                try:
                    self._disconnect_thunderboard()
                    print("[RabbitMQ] Thunderboard disconnected")
                except Exception as e:
                    print(f"[RabbitMQ] Error disconnecting Thunderboard: {e}")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Error disconnecting Thunderboard: {e}"
                    })
                # Update status
                try:
                    update_status(self.camera_managers)
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "success",
                        "message": f"All cameras and Thunderboard disconnected"
                    })
                except Exception as e:
                    print(f"[RabbitMQ] Warning: Could not update status: {e}")
            
            elif action == "watch_preview":
                if not camera_id or camera_id not in self.camera_managers:
                    print(f"[RabbitMQ] Error: Camera {camera_id} not found")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Camera {camera_id} not found"
                    })
                else:
                    # Also renews the lease of a preview that is already streaming
                    ok, result_message = self._start_preview_streaming(camera_id)
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "success" if ok else "error",
                        "message": result_message,
                        "lease_seconds": self.preview_lease_seconds,
                    })
            elif action == "stop_watch_preview":
                if not camera_id or camera_id not in self.camera_managers:
                    print(f"[RabbitMQ] Error: Camera {camera_id} not found")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Camera {camera_id} not found"
                    })
                else:
                    self._stop_preview_streaming(camera_id)
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "success",
                        "message": f"Stopped preview streaming for {camera_id}"
                    })
            elif action == "ptz":
                if not camera_id or camera_id not in self.camera_managers:
                    print(f"[RabbitMQ] Error: Camera {camera_id} not found")
                    callback_sender.send_callback_message(correlation_id, {
                        "status": "error",
                        "message": f"Camera {camera_id} not found"
                    })
                    return
                manager = self.camera_managers[camera_id]
                ptz_command = (message.get("ptz_command") or message.get("command") or "").lower().strip()
                speed = message.get("speed", 4)
                duration = message.get("duration", 0.3)
                success = False
                result_message = ""
                try:
                    if ptz_command == "move":
                        direction = message.get("direction", "")
                        if not direction:
                            result_message = "PTZ move requires 'direction' (up|down|left|right|upleft|upright|downleft|downright)"
                        else:
                            success, result_message = manager.ptz_move(direction, speed=speed, duration=duration)
                    elif ptz_command == "stop":
                        success, result_message = manager.ptz_stop()
                    elif ptz_command == "zoom":
                        direction = message.get("direction", "")
                        if not direction:
                            result_message = "PTZ zoom requires 'direction' (in|out)"
                        else:
                            success, result_message = manager.ptz_zoom(direction, speed=speed, duration=duration)
                    elif ptz_command == "focus":
                        direction = message.get("direction", "")
                        if not direction:
                            result_message = "PTZ focus requires 'direction' (near|far)"
                        else:
                            success, result_message = manager.ptz_focus(direction, speed=speed, duration=duration)
                    elif ptz_command == "goto_preset":
                        preset_number = message.get("preset_number")
                        if preset_number is None:
                            result_message = "PTZ goto_preset requires 'preset_number' (1-255)"
                        else:
                            success, result_message = manager.ptz_goto_preset(int(preset_number))
                    elif ptz_command == "set_preset":
                        preset_number = message.get("preset_number")
                        if preset_number is None:
                            result_message = "PTZ set_preset requires 'preset_number' (1-255)"
                        else:
                            success, result_message = manager.ptz_set_preset(int(preset_number))
                    elif ptz_command == "clear_preset":
                        preset_number = message.get("preset_number")
                        if preset_number is None:
                            result_message = "PTZ clear_preset requires 'preset_number' (1-255)"
                        else:
                            success, result_message = manager.ptz_clear_preset(int(preset_number))
                    else:
                        result_message = (
                            "PTZ requires 'ptz_command' (or 'command'): move|stop|zoom|focus|goto_preset|set_preset|clear_preset. "
                            f"Got: {ptz_command or '(empty)'}"
                        )
                except AttributeError:
                    result_message = f"Camera {camera_id} does not support PTZ"
                except Exception as e:
                    result_message = f"PTZ error: {str(e)}"
                    print(f"[RabbitMQ] PTZ error for {camera_id}: {e}")
                    traceback.print_exc()
                print(f"[RabbitMQ] PTZ {ptz_command} for {camera_id}: success={success}, message={result_message}")
                callback_sender.send_callback_message(correlation_id, {
                    "status": "success" if success else "error",
                    "message": result_message
                })
            else:
                print(f"[RabbitMQ] Unknown action: {action}")
                
        except Exception as e:
            print(f"[RabbitMQ] Error executing action {action}: {e}")
            traceback.print_exc()
    
    def _start_preview_streaming(self, camera_id: str):
        """Start streaming preview frames to RabbitMQ, or renew the lease of a running stream.
        Returns (ok, message)."""
        try:
            # Already streaming: the dashboard is still watching, so keep it going
            if camera_id in self.preview_streaming_active and self.preview_streaming_active[camera_id]:
                self.preview_lease_until[camera_id] = time.time() + self.preview_lease_seconds
                return True, f"Preview streaming for {camera_id} renewed"

            if camera_id not in self.camera_managers:
                print(f"[RabbitMQ] Error: Camera {camera_id} not found for preview streaming")
                return False, f"Camera {camera_id} not found"
            
            manager = self.camera_managers[camera_id]
            
            # Start preview if not already active
            if not manager.preview_active:
                success = manager.start_preview()
                if not success:
                    print(f"[RabbitMQ] Failed to start preview for {camera_id}")
                    from rabbitMQ.send import get_rabbitmq_sender
                    sender = get_rabbitmq_sender()
                    sender.send_preview_status(camera_id, "error", f"Failed to start preview: {manager.last_error}")
                    return False, f"Failed to start preview for {camera_id}: {manager.last_error}"

            # Mark as active, until the dashboard stops renewing it
            self.preview_lease_until[camera_id] = time.time() + self.preview_lease_seconds
            self.preview_streaming_active[camera_id] = True
            
            # Create and start streaming thread
            streaming_thread = threading.Thread(
                target=self._preview_streaming_worker,
                args=(camera_id,),
                daemon=True
            )
            self.preview_streaming_threads[camera_id] = streaming_thread
            streaming_thread.start()
            
            print(f"[RabbitMQ] Started preview streaming for {camera_id}")
            
            # Send status update
            from rabbitMQ.send import get_rabbitmq_sender
            sender = get_rabbitmq_sender()
            sender.send_preview_status(camera_id, "started", "Preview streaming started")
            return True, f"Started preview streaming for {camera_id}"

        except Exception as e:
            print(f"[RabbitMQ] Error starting preview streaming for {camera_id}: {e}")
            traceback.print_exc()
            self.preview_streaming_active[camera_id] = False
            return False, f"Error starting preview streaming for {camera_id}: {e}"
    
    def _stop_preview_streaming(self, camera_id: str):
        """Stop streaming preview frames to RabbitMQ"""
        try:
            if camera_id not in self.preview_streaming_active or not self.preview_streaming_active[camera_id]:
                print(f"[RabbitMQ] Preview streaming not active for {camera_id}")
                return
            
            # Mark as inactive
            self.preview_streaming_active[camera_id] = False
            
            # Wait for thread to finish
            if camera_id in self.preview_streaming_threads:
                thread = self.preview_streaming_threads[camera_id]
                if thread.is_alive():
                    thread.join(timeout=2)
                del self.preview_streaming_threads[camera_id]
            
            print(f"[RabbitMQ] Stopped preview streaming for {camera_id}")
            
            # Send status update
            from rabbitMQ.send import get_rabbitmq_sender
            sender = get_rabbitmq_sender()
            sender.send_preview_status(camera_id, "stopped", "Preview streaming stopped")
            
        except Exception as e:
            print(f"[RabbitMQ] Error stopping preview streaming for {camera_id}: {e}")
            traceback.print_exc()
    
    def _preview_streaming_worker(self, camera_id: str):
        """Worker thread that continuously captures and sends preview frames to RabbitMQ"""
        try:
            from rabbitMQ.send import get_rabbitmq_sender
            sender = get_rabbitmq_sender()
            
            manager = self.camera_managers[camera_id]
            frame_interval = 0.033  # ~30 FPS (33ms per frame)
            
            print(f"[RabbitMQ Preview Stream] Started worker for {camera_id}")
            
            while self.preview_streaming_active.get(camera_id, False):
                if time.time() > self.preview_lease_until.get(camera_id, 0):
                    # Nobody renewed the preview: the dashboard was closed or lost its connection
                    print(f"[RabbitMQ Preview Stream] Lease for {camera_id} expired; stopping the stream")
                    self.preview_streaming_active[camera_id] = False
                    sender.send_preview_status(
                        camera_id, "stopped", "Preview stopped: not renewed by the dashboard"
                    )
                    break
                try:
                    # Get frame from camera manager
                    frame = manager.get_frame()
                    
                    if frame is not None:
                        # Validate frame
                        if frame.ndim != 3 or frame.shape[2] != 3:
                            print(f"[RabbitMQ Preview Stream] Invalid frame shape for {camera_id}: {frame.shape}")
                            time.sleep(frame_interval)
                            continue
                        
                        # Ensure frame is uint8
                        if frame.dtype != np.uint8:
                            frame = frame.astype(np.uint8)
                        
                        # Encode frame as JPEG
                        ret, buffer = cv2.imencode(
                            ".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85]
                        )
                        
                        if ret:
                            # Send frame to RabbitMQ
                            frame_bytes = buffer.tobytes()
                            timestamp = time.time()
                            success = sender.send_preview_frame(camera_id, frame_bytes, timestamp)
                            
                            if not success:
                                print(f"[RabbitMQ Preview Stream] Failed to send frame for {camera_id}")
                        else:
                            print(f"[RabbitMQ Preview Stream] Failed to encode frame for {camera_id}")
                    else:
                        # No frame available, wait a bit
                        time.sleep(frame_interval)
                        continue
                    
                    # Sleep to maintain frame rate
                    time.sleep(frame_interval)
                    
                except Exception as frame_error:
                    print(f"[RabbitMQ Preview Stream] Error processing frame for {camera_id}: {frame_error}")
                    traceback.print_exc()
                    # Continue streaming even if one frame fails
                    time.sleep(frame_interval)
            
            print(f"[RabbitMQ Preview Stream] Worker stopped for {camera_id}")
            
        except Exception as e:
            print(f"[RabbitMQ Preview Stream] Error in streaming worker for {camera_id}: {e}")
            traceback.print_exc()
            self.preview_streaming_active[camera_id] = False
    
    def _consumer_loop(self):
        """Main consumer loop that runs in background thread"""
        print(f"[RabbitMQ] Consumer thread started")
        
        while not self.should_stop:
            try:
                # Connect if not connected
                if not self.connection or self.connection.is_closed:
                    if not self._connect():
                        print(f"[RabbitMQ] Connection failed, retrying in {self.reconnect_delay} seconds...")
                        time.sleep(self.reconnect_delay)
                        continue
                
                # Set up consumer
                self.channel.basic_consume(
                    queue=self.queue_name,
                    on_message_callback=self._handle_message
                )
                
                self.is_running = True
                print(f"[RabbitMQ] Waiting for messages on queue '{self.queue_name}'...")
                
                # Start consuming (blocks until connection is closed or stop is called)
                self.channel.start_consuming()
                
            except pika.exceptions.ConnectionClosed:
                print("[RabbitMQ] Connection closed, will reconnect...")
                self.is_running = False
                if not self.should_stop:
                    time.sleep(self.reconnect_delay)
            except Exception as e:
                print(f"[RabbitMQ] Error in consumer loop: {e}")
                traceback.print_exc()
                self.is_running = False
                if not self.should_stop:
                    time.sleep(self.reconnect_delay)
        
        print("[RabbitMQ] Consumer thread stopped")
        self.is_running = False
    
    def start(self):
        """Start the RabbitMQ receiver in a background thread"""
        if self.consumer_thread and self.consumer_thread.is_alive():
            print("[RabbitMQ] Receiver already running")
            return
        
        self.should_stop = False
        self.consumer_thread = threading.Thread(target=self._consumer_loop, daemon=True)
        self.consumer_thread.start()
        print("[RabbitMQ] Receiver started")
    
    def stop(self):
        """Stop the RabbitMQ receiver"""
        print("[RabbitMQ] Stopping receiver...")
        self.should_stop = True
        
        # Stop all preview streaming
        for camera_id in list(self.preview_streaming_active.keys()):
            if self.preview_streaming_active.get(camera_id, False):
                self._stop_preview_streaming(camera_id)
        
        # Stop consuming
        try:
            if self.channel and not self.channel.is_closed:
                self.channel.stop_consuming()
        except:
            pass
        
        # Close connection
        self._disconnect()
        
        # Wait for thread to finish
        if self.consumer_thread and self.consumer_thread.is_alive():
            self.consumer_thread.join(timeout=5)
        
        print("[RabbitMQ] Receiver stopped")


# Global receiver instance
_receiver_instance: Optional[RabbitMQReceiver] = None


def get_rabbitmq_receiver(camera_managers: Optional[Dict] = None) -> RabbitMQReceiver:
    """Get or create the global RabbitMQ receiver instance"""
    global _receiver_instance
    
    if _receiver_instance is None:
        if camera_managers is None:
            raise ValueError("camera_managers must be provided for first initialization")
        _receiver_instance = RabbitMQReceiver(camera_managers)
    
    return _receiver_instance


def start_rabbitmq_receiver(camera_managers: Dict):
    """Start the RabbitMQ receiver service"""
    receiver = get_rabbitmq_receiver(camera_managers)
    receiver.start()


def stop_rabbitmq_receiver():
    """Stop the RabbitMQ receiver service"""
    global _receiver_instance
    if _receiver_instance:
        _receiver_instance.stop()
        _receiver_instance = None
