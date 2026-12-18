"""
Thunderboard Manager
Manages Thunderboard connection, streaming, and CSV file recording
"""
import os
import csv
import asyncio
import threading
from datetime import datetime
from typing import Optional, Dict, Any
from pathlib import Path

from controllers.thunderboard import ThunderboardController
from config import get_recording_paths, get_segment_duration
import logging
import time

logger = logging.getLogger(__name__)


class _BleThread:
    """
    One background thread with its own event loop, where all Bluetooth (Bleak) work runs.

    The API's main thread can't be used: mediapipe, loaded at startup through ai/__init__.py,
    switches it to COM single-threaded (GUI) mode, where Bleak gets no replies from Windows, so
    connect() opened the link but timed out reading the board's services. The bleak
    uninitialize_sta() workaround only fixed this sometimes. A fresh thread is never in GUI mode.
    One loop for the board's whole life also keeps the BleakClient and the streaming task on the
    loop they were created on; callers (API routes, RabbitMQ, auto-reconnect) each use their own.
    """

    def __init__(self):
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    def loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is None or self._loop.is_closed() or not self._thread.is_alive():
                loop = asyncio.new_event_loop()

                def _run():
                    asyncio.set_event_loop(loop)
                    loop.run_forever()

                self._thread = threading.Thread(target=_run, daemon=True, name="ThunderboardBLE")
                self._thread.start()
                self._loop = loop
                logger.info("[Thunderboard] Started Bluetooth thread")
            return self._loop

    async def run(self, coro):
        """Await coro on the Bluetooth thread, from any thread or event loop."""
        loop = self.loop()
        try:
            current = asyncio.get_running_loop()
        except RuntimeError:
            current = None
        if current is loop:
            return await coro
        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, loop))


class ThunderboardManager:
    """Manager for Thunderboard Sense 2 with CSV recording capability"""
    
    def __init__(self, mac_address: str, update_interval: float = 1.0):
        """
        Initialize Thunderboard manager
        
        Args:
            mac_address: BLE MAC address of the Thunderboard
            update_interval: Time in seconds between data reads
        """
        self.controller = ThunderboardController(mac_address, update_interval)
        self.is_connected = False
        self.is_streaming = False
        self.csv_file: Optional[csv.writer] = None
        self.csv_file_handle: Optional[Any] = None
        self.csv_file_path: Optional[str] = None
        self.latest_data: Optional[Dict[str, Any]] = None
        self._lock = threading.Lock()
        
        # Segment duration for CSV file segmentation (same as camera recordings)
        self.segment_duration = get_segment_duration()  # Default: 300 seconds (5 minutes)
        self.segment_start_time: Optional[float] = None  # Unix timestamp when current segment started

        # All Bluetooth calls run on this thread (see _BleThread)
        self._ble = _BleThread()

    # Public async API: callable from any thread or event loop; the work runs on the Bluetooth thread

    async def connect(self) -> bool:
        """Connect to the Thunderboard. True if connected."""
        return await self._ble.run(self._connect())

    async def disconnect(self):
        """Disconnect from the Thunderboard"""
        return await self._ble.run(self._disconnect())

    async def read_once(self) -> Optional[Dict[str, Any]]:
        """Read sensor data once. None if the read failed."""
        return await self._ble.run(self._read_once())

    async def start_streaming(self, save_to_csv: bool = True) -> bool:
        """Start streaming sensor data, saved to CSV if save_to_csv. True if started."""
        return await self._ble.run(self._start_streaming(save_to_csv))

    async def stop_streaming(self):
        """Stop streaming sensor data and close the CSV file"""
        return await self._ble.run(self._stop_streaming())

    async def _connect(self) -> bool:
        """
        Connect to the Thunderboard device

        Returns:
            True if connection successful, False otherwise
        """
        try:
            if self.is_connected:
                logger.info("[Thunderboard] Already connected")
                return True
            
            result = await self.controller.connect()
            
            if result:
                self.is_connected = True
                # Set callback for data received during streaming
                self.controller.set_data_callback(self._on_data_received)
                logger.info("[Thunderboard] Connected successfully")
            
            return result
        except Exception as e:
            logger.error("[Thunderboard] Connection error type=%s repr=%r", type(e), e)
            import traceback
            traceback.print_exc()
            self.is_connected = False
            return False
    
    async def _disconnect(self):
        """Disconnect from the Thunderboard device"""
        if self.is_streaming:
            await self._stop_streaming()
        
        if self.is_connected:
            try:
                await self.controller.disconnect()
                logger.info("[Thunderboard] Disconnected successfully")
            except Exception as e:
                logger.error(f"[Thunderboard] Disconnect error: {e}")
            finally:
                self.is_connected = False
    
    async def _read_once(self) -> Optional[Dict[str, Any]]:
        """
        Read sensor data once
        
        Returns:
            Dictionary with sensor readings, or None if read failed
        """
        if not self.is_connected:
            logger.error("[Thunderboard] Not connected. Call connect() first.")
            return None
        
        try:
            data = await self.controller.read_once()
            
            if data:
                with self._lock:
                    self.latest_data = data
            
            return data
        except Exception as e:
            logger.error(f"[Thunderboard] Read error: {e}")
            return None
    
    async def _start_streaming(self, save_to_csv: bool = True) -> bool:
        """
        Start streaming sensor data and optionally save to CSV
        
        Args:
            save_to_csv: If True, save data to CSV file (default: True)
        
        Returns:
            True if streaming started successfully, False otherwise
        """
        if not self.is_connected:
            logger.error("[Thunderboard Recording] Not connected. Call connect() first.")
            return False
        
        if self.is_streaming:
            logger.warning("[Thunderboard Recording] Already streaming")
            return True
        
        # Open CSV file if requested
        if save_to_csv:
            if not self._open_csv_file():
                logger.error("[Thunderboard Recording] Failed to open CSV file")
                return False
            # Initialize segment start time
            self.segment_start_time = time.time()
        
        # Start streaming
        try:
            result = await self.controller.start_streaming()
            
            if result:
                self.is_streaming = True
                fps = 1.0 / self.controller.update_interval if self.controller.update_interval > 0 else 0
                logger.info(f"[Thunderboard Recording] Starting with update_interval: {self.controller.update_interval:.3f}s (FPS: {fps:.1f}), segment_duration: {self.segment_duration}s")
            
            return result
        except Exception as e:
            logger.error(f"[Thunderboard Recording] Error starting stream: {e}")
            if save_to_csv:
                self._close_csv_file()
            return False
    
    async def _stop_streaming(self):
        """Stop streaming sensor data and close CSV file"""
        if not self.is_streaming:
            return
        
        try:
            await self.controller.stop_streaming()
        except Exception as e:
            logger.error(f"[Thunderboard Recording] Error stopping stream: {e}")
        finally:
            self.is_streaming = False
            self._close_csv_file()
            self.segment_start_time = None
            logger.info("[Thunderboard Recording] Stopped streaming")
    
    def _on_data_received(self, data: Dict[str, Any]):
        """
        Callback function called when new sensor data is received
        Never raises exceptions - all errors are caught and logged
        Also handles CSV file segmentation based on segment_duration
        
        Args:
            data: Dictionary containing sensor readings
        """
        try:
            with self._lock:
                self.latest_data = data
            
            # Check if we need to create a new CSV segment
            if self.csv_file and self.csv_file_handle and self.segment_start_time:
                current_time = time.time()
                elapsed = current_time - self.segment_start_time
                
                if elapsed >= self.segment_duration:
                    # Segment duration reached - close current file and create new one
                    try:
                        logger.info(f"[Thunderboard Recording] Segment duration reached ({elapsed:.1f}s), creating new CSV file")
                        self._close_csv_file()
                        if not self._open_csv_file():
                            logger.error("[Thunderboard Recording] Failed to open new CSV segment, continuing without CSV")
                        else:
                            self.segment_start_time = time.time()
                    except Exception as e:
                        logger.error(f"[Thunderboard Recording] Error creating new CSV segment (continuing): {e}")
                        # Continue with current file if new segment creation fails
            
            # Write to CSV if file is open
            if self.csv_file and self.csv_file_handle:
                try:
                    self._write_csv_row(data)
                except Exception as e:
                    # Log error but don't stop - continue recording
                    logger.error(f"[Thunderboard Recording] Error writing to CSV (continuing): {e}")
                    # Try to recover by checking if file handle is still valid
                    try:
                        if self.csv_file_handle and not self.csv_file_handle.closed:
                            pass  # File handle is still valid, continue
                        else:
                            logger.warning("[Thunderboard Recording] CSV file handle closed, attempting to reopen")
                            # Don't try to reopen automatically - let it continue without CSV
                    except Exception:
                        pass  # Ignore recovery errors
        except Exception as e:
            # Catch all errors in callback - never let it crash the service
            logger.error(f"[Thunderboard Recording] Critical error in data callback (continuing): {e}")
            import traceback
            logger.debug(f"[Thunderboard Recording] Callback error traceback: {traceback.format_exc()}")
    
    def check_connection(self) -> bool:
        """
        Check if the Thunderboard is still connected
        Verifies the BLE connection is still active
        
        Returns:
            True if still connected, False if disconnected
        """
        if not self.is_connected:
            return False
        
        # Check if controller's client is still connected
        if self.controller.client:
            try:
                # Check if BLE client is still connected
                if hasattr(self.controller.client, 'is_connected'):
                    if not self.controller.client.is_connected:
                        # Connection lost - update state
                        logger.warning("[Thunderboard] Connection lost - BLE client disconnected")
                        self.is_connected = False
                        return False
                return True
            except Exception as e:
                logger.warning(f"[Thunderboard] Error checking connection: {e}")
                # Assume disconnected on error
                self.is_connected = False
                return False
        else:
            # No client object - not connected
            self.is_connected = False
            return False
    
    def get_latest_data(self) -> Optional[Dict[str, Any]]:
        """
        Get the most recently received sensor data
        
        Returns:
            Dictionary with sensor readings, or None if no data available
        """
        with self._lock:
            return self.latest_data.copy() if self.latest_data else None
    
    def get_csv_file_path(self) -> Optional[str]:
        """
        Get the path of the current CSV file
        
        Returns:
            CSV file path, or None if no CSV file is open
        """
        return self.csv_file_path
    
    def _open_csv_file(self) -> bool:
        """
        Open a new CSV file for writing
        
        Returns:
            True if file opened successfully, False otherwise
        """
        try:
            # Get recording paths
            paths = get_recording_paths()
            env_data_dir = paths.get('environment_data')
            
            # Create directory if it doesn't exist
            os.makedirs(env_data_dir, exist_ok=True)
            
            # Generate filename with timestamp (format: YYYY-MM-DD_HH-MM-SS.csv)
            timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            filename = f"{timestamp}.csv"
            self.csv_file_path = os.path.join(env_data_dir, filename)
            
            # Open file and create CSV writer
            self.csv_file_handle = open(self.csv_file_path, 'w', newline='', encoding='utf-8')
            self.csv_file = csv.writer(self.csv_file_handle)
            
            # Write header row
            header = [
                'timestamp',
                'temperature_c',
                'humidity_percent',
                'pressure_hpa',
                'uv_index',
                'light_lux',
                'noise_db',
                'co2_ppm',
                'tvoc_ppb',
                'magnetic_field_ut'
            ]
            self.csv_file.writerow(header)
            
            logger.info(f"[Thunderboard Recording] Opened CSV file: {self.csv_file_path}")
            return True
            
        except Exception as e:
            logger.error(f"[Thunderboard Recording] Error opening CSV file: {e}")
            self.csv_file = None
            self.csv_file_handle = None
            self.csv_file_path = None
            return False

    def _schedule_environment_transfer(self, closed_csv_path: Optional[str]):
        """After a CSV segment is finalized: save rows to MongoDB (if enabled), then sync EnvironmentData to shared drive."""
        if not closed_csv_path or not os.path.isfile(closed_csv_path):
            return
        path_arg = closed_csv_path
        def _run():
            try:
                time.sleep(0.5)
                from config import is_inference_only
                if is_inference_only():
                    # Inference-only mode: readings go to MongoDB only; the CSV is deleted once
                    # MongoDB confirms them, or kept and retried while it is unreachable (issue #4)
                    from utils.storage_mode import settle
                    settle(path_arg)
                    return
                from utils.mongodb import get_mongodb_config, save_environment_data
                if get_mongodb_config().get("enabled"):
                    if save_environment_data(path_arg):
                        logger.info(
                            "[Thunderboard Recording] Environment segment saved to MongoDB: %s",
                            path_arg,
                        )
                # Store-and-transfer mode keeps only the encrypted CSV (issue #5)
                from utils.encryption import encrypt_file
                if not encrypt_file(path_arg):
                    logger.warning("[Thunderboard Recording] Could not encrypt %s; the encryption sweep will retry", path_arg)
                from utils.file_transfer import auto_transfer_after_recording
                auto_transfer_after_recording(
                    output_file=path_arg,
                    transfer_items=['EnvironmentData'],
                )
            except Exception as e:
                logger.exception("[Thunderboard Recording] Environment post-close (MongoDB/transfer) failed: %s", e)
        threading.Thread(target=_run, daemon=True, name="EnvMongoTransfer").start()

    def _close_csv_file(self):
        """Close the CSV file if it's open"""
        closed_path = self.csv_file_path
        if self.csv_file_handle:
            try:
                self.csv_file_handle.close()
                logger.info(f"[Thunderboard Recording] Closed CSV file: {closed_path}")
            except Exception as e:
                logger.error(f"[Thunderboard Recording] Error closing CSV file: {e}")
            finally:
                self.csv_file = None
                self.csv_file_handle = None
                # Keep csv_file_path for reference
        
        if closed_path:
            self._schedule_environment_transfer(closed_path)
    
    def _write_csv_row(self, data: Dict[str, Any]):
        """
        Write a row of sensor data to the CSV file
        Never raises exceptions - all errors are caught and logged
        
        Args:
            data: Dictionary containing sensor readings
        """
        try:
            if not self.csv_file or not self.csv_file_handle:
                return
            
            row = [
                data.get('timestamp', ''),
                data.get('temperature', ''),
                data.get('humidity', ''),
                data.get('pressure', ''),
                data.get('uv_index', ''),
                data.get('light', ''),
                data.get('noise', ''),
                data.get('co2', ''),
                data.get('tvoc', ''),
                data.get('magnetic_field', '')
            ]
            
            self.csv_file.writerow(row)
            self.csv_file_handle.flush()  # Ensure data is written immediately
        except Exception as e:
            # Never let CSV write errors stop the service
            logger.error(f"[Thunderboard Recording] Error writing CSV row (continuing): {e}")
            # Don't re-raise - continue without CSV if needed
