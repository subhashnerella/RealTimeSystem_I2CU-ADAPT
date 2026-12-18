"""
Test script for Thunderboard Sense 2 BLE environmental sensor
Tests connection, data reading, streaming, and CSV recording

Configuration:
    Set MAC_ADDRESS to your Thunderboard's BLE MAC address
    Set UPDATE_INTERVAL to desired data update interval in seconds
    Set TEST_DURATION to how long to run streaming test (seconds)
    Set DISCOVER_SERVICES to True to discover and print all services/characteristics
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

import os
import time
import signal
from datetime import datetime

# ============================================================================
# CONFIGURATION - Modify these variables for testing
# ============================================================================

# Thunderboard BLE MAC address
# Example: "04:CD:15:73:07:8B"
MAC_ADDRESS = None  # Set to your MAC address, or None to load from settings.json

# Data update interval in seconds
UPDATE_INTERVAL = 1.0  # How often to read data (1.0 = 1 second)

# Test duration for streaming test (seconds)
TEST_DURATION = 30  # How long to run the streaming test

# Whether to discover and print all services/characteristics
DISCOVER_SERVICES = False  # Set to True to see all available BLE services

# Whether to test CSV recording (requires ThunderboardManager)
TEST_CSV_RECORDING = True  # Set to True to test CSV file recording

# ============================================================================

# Add backend to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from controllers.thunderboard import ThunderboardController
from utils.thunderboard_manager import ThunderboardManager
from config import get_thunderboard_mac_address, get_thunderboard_update_interval


# Global flag for graceful shutdown
running = True


def signal_handler(sig, frame):
    """Handle Ctrl+C gracefully"""
    global running
    print("\n\n[Test] Received interrupt signal, shutting down...")
    running = False


def print_separator(title=""):
    """Print a visual separator"""
    if title:
        print("\n" + "="*70)
        print(f"  {title}")
        print("="*70)
    else:
        print("\n" + "-"*70)


def format_data(data):
    """Format sensor data for display"""
    if not data:
        return "No data available"
    
    parts = []
    if data.get('temperature') is not None:
        parts.append(f"🌡 Temp: {data['temperature']:.2f} °C")
    if data.get('humidity') is not None:
        parts.append(f"💧 Humidity: {data['humidity']:.2f} %")
    if data.get('pressure') is not None:
        parts.append(f"📊 Pressure: {data['pressure']:.2f} hPa")
    if data.get('light') is not None:
        parts.append(f"💡 Light: {data['light']:.2f} lux")
    if data.get('noise') is not None:
        parts.append(f"🔊 Noise: {data['noise']:.2f} dB")
    if data.get('uv_index') is not None:
        parts.append(f"☀️ UV Index: {data['uv_index']}")
    if data.get('co2') is not None:
        parts.append(f"🌬️ CO2: {data['co2']} ppm")
    if data.get('tvoc') is not None:
        parts.append(f"💨 TVOC: {data['tvoc']} ppb")
    if data.get('magnetic_field') is not None:
        parts.append(f"🧲 Mag Field: {data['magnetic_field']:.2f} µT")
    if data.get('timestamp'):
        parts.append(f"⏰ {data['timestamp']}")
    
    return " | ".join(parts) if parts else "No valid data"


def test_controller_basic():
    """Test basic ThunderboardController functionality"""
    print_separator("Test 1: Basic Controller Connection and Single Read")
    
    # Load MAC address from settings if not provided
    mac = MAC_ADDRESS
    if mac is None:
        try:
            mac = get_thunderboard_mac_address()
            print(f"[Test] Loaded MAC address from settings: {mac}")
        except Exception as e:
            print(f"[Test] Error loading MAC address from settings: {e}")
            print("[Test] Please set MAC_ADDRESS in the script")
            return False
    
    # Create controller
    print(f"[Test] Creating ThunderboardController with MAC: {mac}")
    controller = ThunderboardController(mac_address=mac, update_interval=UPDATE_INTERVAL)
    
    # Test connection
    print("[Test] Attempting to connect...")
    if not controller.connect():
        print("[Test] ❌ Failed to connect to Thunderboard")
        return False
    
    print("[Test] ✅ Connected successfully!")
    
    # Wait a moment for connection to stabilize
    time.sleep(1.0)
    
    # Test single read
    print("\n[Test] Reading data once...")
    data = controller.read_once()
    
    if data:
        print(f"[Test] ✅ Data read successfully:")
        print(f"       {format_data(data)}")
    else:
        print("[Test] ❌ Failed to read data")
        controller.disconnect()
        return False
    
    # Test discover services if requested
    if DISCOVER_SERVICES:
        print_separator("Service Discovery")
        controller.discover_services()
    
    # Disconnect
    print("\n[Test] Disconnecting...")
    controller.disconnect()
    time.sleep(0.5)
    
    return True


def test_controller_streaming():
    """Test ThunderboardController streaming functionality"""
    print_separator("Test 2: Controller Streaming")
    
    # Load MAC address from settings if not provided
    mac = MAC_ADDRESS
    if mac is None:
        try:
            mac = get_thunderboard_mac_address()
        except Exception as e:
            print(f"[Test] Error loading MAC address: {e}")
            return False
    
    # Create controller
    print(f"[Test] Creating ThunderboardController with MAC: {mac}")
    controller = ThunderboardController(mac_address=mac, update_interval=UPDATE_INTERVAL)
    
    # Set up data callback
    data_count = [0]  # Use list to allow modification in nested function
    
    def on_data_received(data):
        """Callback for received data"""
        data_count[0] += 1
        print(f"[Stream] [{data_count[0]}] {format_data(data)}")
    
    controller.set_data_callback(on_data_received)
    
    # Connect
    print("[Test] Attempting to connect...")
    if not controller.connect():
        print("[Test] ❌ Failed to connect to Thunderboard")
        return False
    
    print("[Test] ✅ Connected successfully!")
    time.sleep(1.0)
    
    # Start streaming
    print(f"\n[Test] Starting streaming for {TEST_DURATION} seconds...")
    print("[Test] Press Ctrl+C to stop early\n")
    
    if not controller.start_streaming():
        print("[Test] ❌ Failed to start streaming")
        controller.disconnect()
        return False
    
    # Stream for TEST_DURATION seconds
    start_time = time.time()
    try:
        while running and (time.time() - start_time) < TEST_DURATION:
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("\n[Test] Interrupted by user")
    
    # Stop streaming
    print(f"\n[Test] Stopping streaming...")
    controller.stop_streaming()
    
    print(f"[Test] ✅ Streaming test complete. Received {data_count[0]} data points")
    
    # Disconnect
    print("[Test] Disconnecting...")
    controller.disconnect()
    time.sleep(0.5)
    
    return True


def test_manager_with_csv():
    """Test ThunderboardManager with CSV recording"""
    print_separator("Test 3: Manager with CSV Recording")
    
    # Load MAC address and update interval from settings if not provided
    mac = MAC_ADDRESS
    update_interval = UPDATE_INTERVAL
    
    if mac is None:
        try:
            mac = get_thunderboard_mac_address()
            print(f"[Test] Loaded MAC address from settings: {mac}")
        except Exception as e:
            print(f"[Test] Error loading MAC address: {e}")
            return False
    
    if update_interval is None:
        try:
            update_interval = get_thunderboard_update_interval()
            print(f"[Test] Loaded update interval from settings: {update_interval}s")
        except:
            pass
    
    # Create manager
    print(f"[Test] Creating ThunderboardManager with MAC: {mac}, interval: {update_interval}s")
    manager = ThunderboardManager(mac_address=mac, update_interval=update_interval)
    
    # Connect
    print("[Test] Attempting to connect...")
    if not manager.connect():
        print("[Test] ❌ Failed to connect to Thunderboard")
        return False
    
    print("[Test] ✅ Connected successfully!")
    time.sleep(1.0)
    
    # Start streaming (this will also start CSV recording)
    print(f"\n[Test] Starting streaming and CSV recording for {TEST_DURATION} seconds...")
    print("[Test] Press Ctrl+C to stop early\n")
    
    if not manager.start_streaming():
        print("[Test] ❌ Failed to start streaming")
        manager.disconnect()
        return False
    
    # Stream for TEST_DURATION seconds
    start_time = time.time()
    try:
        while running and (time.time() - start_time) < TEST_DURATION:
            # Print latest data every 5 seconds
            time.sleep(5.0)
            latest = manager.get_latest_data()
            if latest:
                print(f"[Manager] Latest: {format_data(latest)}")
    except KeyboardInterrupt:
        print("\n[Test] Interrupted by user")
    
    # Stop streaming (this will close CSV file)
    print(f"\n[Test] Stopping streaming and closing CSV file...")
    manager.stop_streaming()
    
    print("[Test] ✅ Manager test complete")
    
    # Disconnect
    print("[Test] Disconnecting...")
    manager.disconnect()
    time.sleep(0.5)
    
    return True


def main():
    """Main test function"""
    global running
    
    # Set up signal handler for graceful shutdown
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    
    print("\n" + "="*70)
    print("  Thunderboard Sense 2 Test Script")
    print("="*70)
    print(f"\nConfiguration:")
    print(f"  MAC Address: {MAC_ADDRESS or 'Will load from settings.json'}")
    print(f"  Update Interval: {UPDATE_INTERVAL}s")
    print(f"  Test Duration: {TEST_DURATION}s")
    print(f"  Discover Services: {DISCOVER_SERVICES}")
    print(f"  Test CSV Recording: {TEST_CSV_RECORDING}")
    
    print("\n" + "="*70)
    print("  Starting Tests")
    print("="*70)
    
    results = {}
    
    # Test 1: Basic connection and single read
    try:
        results['basic'] = test_controller_basic()
    except Exception as e:
        print(f"\n[Test] ❌ Basic test failed with exception: {e}")
        import traceback
        traceback.print_exc()
        results['basic'] = False
    
    if not results.get('basic', False):
        print("\n[Test] ⚠️  Basic test failed. Skipping remaining tests.")
        return
    
    # Test 2: Streaming
    running = True  # Reset flag
    try:
        results['streaming'] = test_controller_streaming()
    except Exception as e:
        print(f"\n[Test] ❌ Streaming test failed with exception: {e}")
        import traceback
        traceback.print_exc()
        results['streaming'] = False
    
    # Test 3: Manager with CSV (if enabled)
    if TEST_CSV_RECORDING:
        running = True  # Reset flag
        try:
            results['manager'] = test_manager_with_csv()
        except Exception as e:
            print(f"\n[Test] ❌ Manager test failed with exception: {e}")
            import traceback
            traceback.print_exc()
            results['manager'] = False
    
    # Print summary
    print_separator("Test Summary")
    
    print("\nResults:")
    print(f"  Basic Connection/Read: {'✅ PASSED' if results.get('basic') else '❌ FAILED'}")
    print(f"  Streaming: {'✅ PASSED' if results.get('streaming') else '❌ FAILED'}")
    if TEST_CSV_RECORDING:
        print(f"  Manager with CSV: {'✅ PASSED' if results.get('manager') else '❌ FAILED'}")
    
    all_passed = all(results.values())
    
    print("\n" + "="*70)
    if all_passed:
        print("  ✅ All tests completed successfully!")
    else:
        print("  ⚠️  Some tests failed. Check output above for details.")
    print("="*70 + "\n")


if __name__ == "__main__":
    main()

