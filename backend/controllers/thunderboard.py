"""
Thunderboard Sense 2 BLE Controller
Handles BLE connection and reading environment sensor data
"""
# Fix for Windows BLE (bleak) compatibility
# MUST be set before ANY imports that might use pywin32 or COM
import sys

if sys.platform == 'win32':
    # Set COM threading model to MTA (Multi-Threaded Apartment) for Bleak
    # This must be done BEFORE importing pywin32 or any package that uses it
    # 0 = COINIT_MULTITHREADED (MTA), which is required for Bleak
    sys.coinit_flags = 0
    
    # Set event loop policy for bleak BLE library
    # This must be set before any asyncio operations
    import asyncio
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
else:
    import asyncio

import struct
from datetime import datetime
from typing import Optional, Callable, Dict, Any
from bleak import BleakClient, BleakScanner
import logging
import getpass
import os
import platform
import subprocess

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# BLE Characteristic UUIDs for Thunderboard Sense 2
TEMP_UUID = "00002A6E-0000-1000-8000-00805f9b34fb"  # Temperature
HUM_UUID = "00002A6F-0000-1000-8000-00805f9b34fb"  # Humidity
PRESSURE_UUID = "00002A6D-0000-1000-8000-00805f9b34fb"  # Pressure
UV_INDEX_UUID = "00002A76-0000-1000-8000-00805f9b34fb"  # UV Index
LIGHT_UUID = "c8546913-bfd9-45eb-8dde-9f8754f4a32e"  # Ambient Light
SOUND_UUID = "c8546913-bf02-45eb-8dde-9f8754f4a32e"  # Sound Level
CO2_UUID = "efd658ae-c401-ef33-76e7-91b00019103b"  # eCO2 (ppm)
TVOC_UUID = "efd658ae-c402-ef33-76e7-91b00019103b"  # TVOC (ppb)
MAGNETIC_FIELD_UUID = "f598dbc5-2f02-4ec5-9936-b3d1aa4f957f"  # Magnetic Field


class ThunderboardController:
    """Controller for Thunderboard Sense 2 BLE environmental sensor"""
    
    def __init__(self, mac_address: str, update_interval: float = 1.0):
        """
        Initialize Thunderboard controller
        
        Args:
            mac_address: BLE MAC address of the Thunderboard (format: "XX:XX:XX:XX:XX:XX")
            update_interval: Time in seconds between data reads (default: 1.0)
        """
        self.mac_address = mac_address
        self.update_interval = update_interval
        self.client: Optional[BleakClient] = None
        self.is_connected = False
        self.is_streaming = False
        self.data_callback: Optional[Callable[[Dict[str, Any]], None]] = None
        self._streaming_task: Optional[asyncio.Task] = None
        self._sound_notification_enabled = False
        self._latest_sound_value: Optional[float] = None
        
    async def connect(self) -> bool:
        """
        Connect to the Thunderboard device
        
        Returns:
            True if connection successful, False otherwise
        """
        if self.is_connected:
            logger.info("[Thunderboard] Already connected")
            return True
        
        try:
            # Ensure COM is in MTA mode for Bleak compatibility (Windows only)
            # This is critical - some modules (like win32ts) may initialize COM in STA mode
            # We call this right before connecting to ensure MTA mode is active
            if sys.platform == 'win32':
                try:
                    from bleak.backends.winrt.util import uninitialize_sta
                    uninitialize_sta()  # Force MTA mode for Bleak
                    logger.debug("[Thunderboard] Ensured COM is in MTA mode for Bleak")
                except (ImportError, AttributeError) as e:
                    # Bleak's uninitialize_sta might not be available in all versions
                    logger.warning(f"[Thunderboard] Could not uninitialize STA mode: {e}. Connection may fail.")
            
            logger.info(f"[Thunderboard] Connecting to {self.mac_address}...")
            
            target = None
            async def find_thunderboard(retries=4, scan_timeout=3):
                for i in range(retries):
                    devices = await BleakScanner.discover(timeout=scan_timeout)
                    for d in devices:
                        if d.name and "Thunderboard" in d.name and d.address == self.mac_address:
                            return d
                    await asyncio.sleep(0.5 + i * 0.5)  # backoff
                return None

            target = await find_thunderboard()
            if not target:
                logger.error("[Thunderboard] Device not found in scan")
                return False

            logger.info("[Thunderboard] Found %s (%s), trying to connect", target.name, target.address)
            self.client = BleakClient(target)
            await self.client.connect(timeout=30.0)

            if self.client.is_connected:
                self.is_connected = True
                logger.info("[Thunderboard] Connected successfully")
                # Try to enable notifications for sound characteristic if supported
                await self._try_enable_sound_notifications()
                return True
            else:
                logger.error("[Thunderboard] Failed to connect")
                return False
                
        except Exception as e:
            logger.error("[Thunderboard] Connection error type=%s repr=%r", type(e), e)
            import traceback
            traceback.print_exc()
            self.is_connected = False
            return False
    
    async def disconnect(self):
        """Disconnect from the Thunderboard device"""
        if self.is_streaming:
            await self.stop_streaming()
        
        if self.client and self.is_connected:
            try:
                # Disable notifications if enabled
                if self._sound_notification_enabled:
                    try:
                        await self.client.stop_notify(SOUND_UUID)
                        self._sound_notification_enabled = False
                    except Exception as e:
                        logger.debug(f"[Thunderboard] Error stopping sound notifications: {e}")
                
                await self.client.disconnect()
                logger.info("[Thunderboard] Disconnected successfully")
            except Exception as e:
                logger.error(f"[Thunderboard] Error disconnecting: {e}")
            finally:
                self.is_connected = False
                self.client = None
                self._latest_sound_value = None
    
    async def read_once(self) -> Optional[Dict[str, Any]]:
        """
        Read all sensor data once
        
        Returns:
            Dictionary with sensor readings, or None if read failed
        """
        if not self.is_connected or not self.client:
            logger.error("[Thunderboard] Not connected. Call connect() first.")
            return None
        
        try:
            data = {}
            
            # Read temperature (signed int16, divide by 100)
            try:
                temp_raw = await self.client.read_gatt_char(TEMP_UUID)
                temp_c = struct.unpack('<h', temp_raw)[0] / 100.0
                data['temperature'] = temp_c
            except Exception as e:
                logger.warning(f"[Thunderboard] Error reading temperature: {e}")
                data['temperature'] = None
            
            # Read humidity (uint16, divide by 100)
            try:
                hum_raw = await self.client.read_gatt_char(HUM_UUID)
                hum = struct.unpack('<H', hum_raw)[0] / 100.0
                data['humidity'] = hum
            except Exception as e:
                logger.warning(f"[Thunderboard] Error reading humidity: {e}")
                data['humidity'] = None
            
            # Read pressure (uint32, divide by 1000)
            try:
                pressure_raw = await self.client.read_gatt_char(PRESSURE_UUID)
                pressure = struct.unpack('<I', pressure_raw)[0] / 1000.0
                data['pressure'] = pressure
            except Exception as e:
                logger.warning(f"[Thunderboard] Error reading pressure: {e}")
                data['pressure'] = None
            
            # Read UV Index (uint8)
            try:
                uv_raw = await self.client.read_gatt_char(UV_INDEX_UUID)
                uv_index = struct.unpack('<B', uv_raw)[0]
                data['uv_index'] = uv_index
            except Exception as e:
                logger.warning(f"[Thunderboard] Error reading UV index: {e}")
                data['uv_index'] = None
            
            # Read ambient light (uint32, divide by 100)
            try:
                light_raw = await self.client.read_gatt_char(LIGHT_UUID)
                light = struct.unpack('<I', light_raw)[0] / 100.0
                data['light'] = light
            except Exception as e:
                logger.warning(f"[Thunderboard] Error reading light: {e}")
                data['light'] = None
            
            # Read sound level (uint32, divide by 100)
            # If notifications are enabled, use the latest notified value
            if self._sound_notification_enabled and self._latest_sound_value is not None:
                data['noise'] = self._latest_sound_value
            else:
                try:
                    sound_raw = await self.client.read_gatt_char(SOUND_UUID)
                    # Check if we got valid data
                    if len(sound_raw) == 0:
                        logger.warning(f"[Thunderboard] Sound characteristic returned empty data")
                        data['noise'] = None
                    else:
                        # Try different parsing methods based on data length
                        if len(sound_raw) == 4:
                            # uint32, little endian
                            sound = struct.unpack('<I', sound_raw)[0] / 100.0
                        elif len(sound_raw) == 2:
                            # uint16, little endian
                            sound = struct.unpack('<H', sound_raw)[0] / 100.0
                        else:
                            # Try as unsigned integer with available bytes
                            sound = int.from_bytes(sound_raw, byteorder='little', signed=False) / 100.0
                        
                        # Log if we get 0 to help debug
                        if sound == 0.0:
                            logger.debug(f"[Thunderboard] Sound reading is 0 (raw bytes: {sound_raw.hex()}, length: {len(sound_raw)})")
                        
                        data['noise'] = sound
                        # Store for notification fallback
                        self._latest_sound_value = sound
                except Exception as e:
                    logger.warning(f"[Thunderboard] Error reading sound: {e}")
                    data['noise'] = None
            
            # Read CO2 (uint16, ppm)
            try:
                co2_raw = await self.client.read_gatt_char(CO2_UUID)
                co2 = struct.unpack('<H', co2_raw)[0]
                data['co2'] = co2
            except Exception as e:
                logger.warning(f"[Thunderboard] Error reading CO2: {e}")
                data['co2'] = None
            
            # Read TVOC (uint16, ppb)
            try:
                tvoc_raw = await self.client.read_gatt_char(TVOC_UUID)
                tvoc = struct.unpack('<H', tvoc_raw)[0]
                data['tvoc'] = tvoc
            except Exception as e:
                logger.warning(f"[Thunderboard] Error reading TVOC: {e}")
                data['tvoc'] = None
            
            # Read magnetic field (uint32, microtesla)
            try:
                mag_raw = await self.client.read_gatt_char(MAGNETIC_FIELD_UUID)
                mag_field = struct.unpack('<I', mag_raw)[0]
                data['magnetic_field'] = mag_field
            except Exception as e:
                logger.warning(f"[Thunderboard] Error reading magnetic field: {e}")
                data['magnetic_field'] = None
            
            # Add timestamp
            data['timestamp'] = datetime.now().isoformat()
            
            return data
            
        except Exception as e:
            # Never let read errors crash the service - return partial data or empty dict
            logger.error(f"[Thunderboard] Error reading sensor data (continuing): {e}")
            import traceback
            logger.debug(f"[Thunderboard] Read error traceback: {traceback.format_exc()}")
            # Return empty dict with timestamp so streaming continues
            return {'timestamp': datetime.now().isoformat()}
    
    def set_data_callback(self, callback: Callable[[Dict[str, Any]], None]):
        """
        Set callback function to be called when new data is received during streaming
        
        Args:
            callback: Function that takes a dictionary of sensor data as argument
        """
        self.data_callback = callback
    
    async def start_streaming(self) -> bool:
        """
        Start streaming sensor data at the configured update interval
        
        Returns:
            True if streaming started successfully, False otherwise
        """
        if not self.is_connected:
            logger.error("[Thunderboard] Not connected. Call connect() first.")
            return False
        
        if self.is_streaming:
            logger.warning("[Thunderboard] Already streaming")
            return True
        
        self.is_streaming = True
        self._streaming_task = asyncio.create_task(self._stream_loop())
        logger.info(f"[Thunderboard] Started streaming with interval: {self.update_interval:.3f}s")
        return True
    
    async def stop_streaming(self):
        """Stop streaming sensor data"""
        if not self.is_streaming:
            return
        
        self.is_streaming = False
        
        if self._streaming_task:
            self._streaming_task.cancel()
            try:
                await self._streaming_task
            except asyncio.CancelledError:
                pass
            self._streaming_task = None
        
        logger.info("[Thunderboard] Stopped streaming")
    
    async def _try_enable_sound_notifications(self):
        """Try to enable notifications for the sound characteristic"""
        if not self.client or not self.is_connected:
            return
        
        try:
            # Check if the characteristic supports notifications
            services = await self.client.get_services()
            sound_char = None
            for service in services:
                for char in service.characteristics:
                    if char.uuid.lower() == SOUND_UUID.lower():
                        sound_char = char
                        break
                if sound_char:
                    break
            
            if sound_char and 'notify' in sound_char.properties:
                # Enable notifications
                def sound_notification_handler(sender, data):
                    """Handle sound notification updates"""
                    try:
                        if len(data) == 4:
                            sound_value = struct.unpack('<I', data)[0] / 100.0
                        elif len(data) == 2:
                            sound_value = struct.unpack('<H', data)[0] / 100.0
                        else:
                            sound_value = int.from_bytes(data, byteorder='little', signed=False) / 100.0
                        self._latest_sound_value = sound_value
                        logger.debug(f"[Thunderboard] Sound notification: {sound_value:.2f} dB")
                    except Exception as e:
                        logger.warning(f"[Thunderboard] Error parsing sound notification: {e}")
                
                await self.client.start_notify(SOUND_UUID, sound_notification_handler)
                self._sound_notification_enabled = True
                logger.info("[Thunderboard] Enabled notifications for sound characteristic")
            else:
                logger.debug("[Thunderboard] Sound characteristic does not support notifications")
        except Exception as e:
            logger.debug(f"[Thunderboard] Could not enable sound notifications: {e}")
            # Not a critical error, continue with direct reads
    
    async def _stream_loop(self):
        """Internal loop for streaming data - never stops on error"""
        while self.is_streaming and self.is_connected:
            try:
                data = await self.read_once()
                if data and self.data_callback:
                    try:
                        self.data_callback(data)
                    except Exception as callback_error:
                        # Don't let callback errors stop streaming
                        logger.error(f"[Thunderboard] Error in data callback: {callback_error}")
                await asyncio.sleep(self.update_interval)
            except asyncio.CancelledError:
                break
            except Exception as e:
                # Log error but continue streaming - never stop the service
                logger.error(f"[Thunderboard] Error in stream loop (continuing): {e}")
                import traceback
                logger.debug(f"[Thunderboard] Stream loop error traceback: {traceback.format_exc()}")
                # Wait before retrying to avoid tight error loop
                await asyncio.sleep(self.update_interval)
    
    async def discover_services(self):
        """Discover and print all BLE services and characteristics"""
        if not self.is_connected or not self.client:
            logger.error("[Thunderboard] Not connected. Call connect() first.")
            return
        
        try:
            services = await self.client.get_services()
            logger.info("\n[Thunderboard] Discovered Services and Characteristics:")
            logger.info("=" * 70)
            for service in services:
                logger.info(f"\nService: {service.uuid}")
                for char in service.characteristics:
                    props = ", ".join(char.properties)
                    logger.info(f"  Characteristic: {char.uuid} [{props}]")
            logger.info("=" * 70)
        except Exception as e:
            logger.error(f"[Thunderboard] Error discovering services: {e}")

