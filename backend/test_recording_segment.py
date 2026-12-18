"""
Test script to diagnose why depth and RGB recordings only capture 45 seconds 
out of a 1-minute segment setting.

This script:
1. Temporarily sets segment duration to 60 seconds (1 minute)
2. Connects to both depth and RGB cameras
3. Starts recording
4. Monitors recording progress
5. Stops recording after expected duration
6. Analyzes actual recorded duration and frame counts
7. Provides detailed diagnostics
"""

import os
import sys
import time
import json
import glob
from datetime import datetime
from pathlib import Path

# Add backend to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from controllers.realsense import RealSenseCamera
from controllers.femto_mega import FemtoMegaCamera
from controllers.amcrest import AmcrestCamera

DEPTH_CAMERA_TYPE = "femtomega"
DepthFPS = 10
RGBFPS = 10


class RecordingTester:
    def __init__(self, test_duration=60):
        """
        Initialize the recording tester
        
        Args:
            test_duration: Duration in seconds to test (default: 60 seconds = 1 minute)
        """
        self.test_duration = test_duration
        self.depth_camera = None
        self.rgb_camera = None
        self.depth_start_time = None
        self.rgb_start_time = None
        self.depth_folders = []
        self.rgb_files = []
        
    def setup_cameras(self):
        """Initialize and connect to cameras"""
        print("=" * 80)
        print("SETTING UP CAMERAS")
        print("=" * 80)
        
        # Get FPS settings
        depth_fps = DepthFPS
        rgb_fps = RGBFPS
        print(f"\nConfigured FPS:")
        print(f"  Depth: {depth_fps} FPS")
        print(f"  RGB: {rgb_fps} FPS")
        print(f"  Expected frames for {self.test_duration}s: Depth={depth_fps * self.test_duration}, RGB={rgb_fps * self.test_duration}")
        
        # Initialize depth camera
        print(f"\n[1/2] Initializing depth camera ({DEPTH_CAMERA_TYPE})...")
        if DEPTH_CAMERA_TYPE.lower() == "femtomega":
            self.depth_camera = FemtoMegaCamera("femtomega")
        else:
            self.depth_camera = RealSenseCamera("realsense")
        
        print("  Connecting to depth camera...")
        if not self.depth_camera.connect():
            print(f"  ERROR: Failed to connect to depth camera: {self.depth_camera.last_error}")
            return False
        print("   Depth camera connected")
        
        # Temporarily override segment duration for testing
        original_duration = self.depth_camera.folder_duration
        self.depth_camera.folder_duration = self.test_duration
        print(f"  Temporarily set segment duration to {self.test_duration}s (was {original_duration}s)")
        
        # Initialize RGB camera
        print(f"\n[2/2] Initializing RGB camera...")
        self.rgb_camera = AmcrestCamera("amcrest")
        
        print("  Connecting to RGB camera...")
        if not self.rgb_camera.connect():
            print(f"  ERROR: Failed to connect to RGB camera: {self.rgb_camera.last_error}")
            return False
        print("   RGB camera connected")
        
        # Temporarily override segment duration for testing
        original_rgb_duration = self.rgb_camera.controller.segment_duration
        self.rgb_camera.controller.segment_duration = self.test_duration
        print(f"  Temporarily set segment duration to {self.test_duration}s (was {original_rgb_duration}s)")
        
        return True
    
    def start_recording(self):
        """Start recording on both cameras"""
        print("\n" + "=" * 80)
        print("STARTING RECORDING")
        print("=" * 80)
        
        # Start depth recording
        print("\n[1/2] Starting depth recording...")
        if not self.depth_camera.start_recording():
            print(f"  ERROR: Failed to start depth recording: {self.depth_camera.last_error}")
            return False
        self.depth_start_time = time.time()
        print(f"   Depth recording started at {datetime.fromtimestamp(self.depth_start_time).strftime('%H:%M:%S.%f')[:-3]}")
        
        # Start RGB recording
        print("\n[2/2] Starting RGB recording...")
        if not self.rgb_camera.start_recording():
            print(f"  ERROR: Failed to start RGB recording: {self.rgb_camera.last_error}")
            return False
        self.rgb_start_time = time.time()
        print(f"   RGB recording started at {datetime.fromtimestamp(self.rgb_start_time).strftime('%H:%M:%S.%f')[:-3]}")
        
        # Small delay to ensure recording has started
        time.sleep(0.5)
        
        return True
    
    def monitor_recording(self):
        """Monitor recording progress"""
        print("\n" + "=" * 80)
        print("MONITORING RECORDING")
        print("=" * 80)
        
        print(f"\nRecording for {self.test_duration} seconds...")
        print("Progress updates every 5 seconds:\n")
        
        start_time = time.time()
        last_update = start_time
        update_interval = 5  # Update every 5 seconds
        
        while time.time() - start_time < self.test_duration + 2:  # Add 2 seconds buffer
            current_time = time.time()
            elapsed = current_time - start_time
            
            # Update every 5 seconds
            if current_time - last_update >= update_interval:
                depth_status = self.depth_camera.recording_status.name if self.depth_camera else "N/A"
                rgb_status = self.rgb_camera.recording_status.name if self.rgb_camera else "N/A"
                
                # Get frame counts if available
                depth_frames = getattr(self.depth_camera, 'frame_counter', 0) if self.depth_camera else 0
                rgb_frames = getattr(self.rgb_camera.controller, 'frame_counter', 0) if self.rgb_camera else 0
                
                print(f"  [{elapsed:6.1f}s] Depth: {depth_status:12s} ({depth_frames:4d} frames) | "
                      f"RGB: {rgb_status:12s} ({rgb_frames:4d} frames)")
                
                last_update = current_time
            
            time.sleep(0.1)
        
        print(f"\n  Recording completed. Total elapsed: {time.time() - start_time:.2f}s")
    
    def stop_recording(self):
        """Stop recording on both cameras"""
        print("\n" + "=" * 80)
        print("STOPPING RECORDING")
        print("=" * 80)
        
        # Stop depth recording
        print("\n[1/2] Stopping depth recording...")
        depth_folders = self.depth_camera.stop_recording()
        self.depth_folders = depth_folders if depth_folders else []
        depth_stop_time = time.time()
        depth_duration = depth_stop_time - self.depth_start_time if self.depth_start_time else 0
        print(f"   Depth recording stopped")
        print(f"  Actual recording duration: {depth_duration:.2f}s")
        print(f"  Recorded folders: {len(self.depth_folders)}")
        
        # Stop RGB recording
        print("\n[2/2] Stopping RGB recording...")
        rgb_files = self.rgb_camera.stop_recording()
        self.rgb_files = rgb_files if rgb_files else []
        rgb_stop_time = time.time()
        rgb_duration = rgb_stop_time - self.rgb_start_time if self.rgb_start_time else 0
        print(f"   RGB recording stopped")
        print(f"  Actual recording duration: {rgb_duration:.2f}s")
        print(f"  Recorded files: {len(self.rgb_files)}")
        
        return depth_duration, rgb_duration
    
    def analyze_depth_recording(self):
        """Analyze depth recording results"""
        print("\n" + "=" * 80)
        print("ANALYZING DEPTH RECORDING")
        print("=" * 80)
        
        if not self.depth_folders:
            print("\n  ⚠ No depth folders recorded!")
            return
        
        depth_fps = DepthFPS
        expected_frames = depth_fps * self.test_duration
        
        print(f"\nExpected for {self.test_duration}s at {depth_fps} FPS:")
        print(f"  Frames: {expected_frames}")
        
        for folder_path in self.depth_folders:
            print(f"\n  Analyzing folder: {os.path.basename(folder_path)}")
            
            if not os.path.exists(folder_path):
                print(f"    ⚠ Folder does not exist: {folder_path}")
                continue
            
            # Count .gz files (depth frames)
            gz_files = glob.glob(os.path.join(folder_path, "*.gz"))
            actual_frames = len(gz_files)
            
            print(f"    Actual frames: {actual_frames}")
            print(f"    Expected frames: {expected_frames}")
            print(f"    Difference: {actual_frames - expected_frames:+d} frames")
            print(f"    Percentage: {actual_frames / expected_frames * 100:.1f}%")
            
            # Calculate actual duration based on frame count
            if actual_frames > 0:
                actual_duration = actual_frames / depth_fps
                print(f"    Actual duration: {actual_duration:.2f}s")
                print(f"    Expected duration: {self.test_duration:.2f}s")
                print(f"    Time difference: {actual_duration - self.test_duration:+.2f}s")
            
            # Check folder creation time vs recording start
            try:
                folder_mtime = os.path.getmtime(folder_path)
                folder_creation_time = datetime.fromtimestamp(folder_mtime)
                recording_start_time = datetime.fromtimestamp(self.depth_start_time)
                time_diff = (folder_creation_time - recording_start_time).total_seconds()
                print(f"    Folder creation time: {folder_creation_time.strftime('%H:%M:%S.%f')[:-3]}")
                print(f"    Recording start time: {recording_start_time.strftime('%H:%M:%S.%f')[:-3]}")
                print(f"    Time difference: {time_diff:+.3f}s")
            except Exception as e:
                print(f"    ⚠ Could not get folder timestamp: {e}")
            
            # Check first and last frame timestamps
            if gz_files:
                gz_files_sorted = sorted(gz_files)
                try:
                    first_frame_time = os.path.getmtime(gz_files_sorted[0])
                    last_frame_time = os.path.getmtime(gz_files_sorted[-1])
                    frame_duration = last_frame_time - first_frame_time
                    print(f"    First frame: {datetime.fromtimestamp(first_frame_time).strftime('%H:%M:%S.%f')[:-3]}")
                    print(f"    Last frame: {datetime.fromtimestamp(last_frame_time).strftime('%H:%M:%S.%f')[:-3]}")
                    print(f"    Frame span: {frame_duration:.2f}s")
                except Exception as e:
                    print(f"    ⚠ Could not get frame timestamps: {e}")
    
    def analyze_rgb_recording(self):
        """Analyze RGB recording results"""
        print("\n" + "=" * 80)
        print("ANALYZING RGB RECORDING")
        print("=" * 80)
        
        if not self.rgb_files:
            print("\n  ⚠ No RGB files recorded!")
            return
        
        rgb_fps = RGBFPS
        expected_frames = rgb_fps * self.test_duration
        
        print(f"\nExpected for {self.test_duration}s at {rgb_fps} FPS:")
        print(f"  Frames: {expected_frames}")
        
        for file_path in self.rgb_files:
            print(f"\n  Analyzing file: {os.path.basename(file_path)}")
            
            if not os.path.exists(file_path):
                print(f"    ⚠ File does not exist: {file_path}")
                continue
            
            # Get file size and modification time
            try:
                file_size = os.path.getsize(file_path)
                file_mtime = os.path.getmtime(file_path)
                file_creation_time = datetime.fromtimestamp(file_mtime)
                recording_start_time = datetime.fromtimestamp(self.rgb_start_time)
                time_diff = (file_creation_time - recording_start_time).total_seconds()
                
                print(f"    File size: {file_size / (1024*1024):.2f} MB")
                print(f"    File creation time: {file_creation_time.strftime('%H:%M:%S.%f')[:-3]}")
                print(f"    Recording start time: {recording_start_time.strftime('%H:%M:%S.%f')[:-3]}")
                print(f"    Time difference: {time_diff:+.3f}s")
            except Exception as e:
                print(f"    ⚠ Could not get file info: {e}")
            
            # Check timestamps JSON file
            timestamp_file = file_path.replace('.flv', '_timestamps.json')
            if os.path.exists(timestamp_file):
                try:
                    with open(timestamp_file, 'r') as f:
                        timestamp_data = json.load(f)
                    
                    actual_frames = timestamp_data.get('total_frames', 0)
                    frame_timestamps = timestamp_data.get('frame_timestamps', [])
                    
                    print(f"    Actual frames (from JSON): {actual_frames}")
                    print(f"    Expected frames: {expected_frames}")
                    print(f"    Difference: {actual_frames - expected_frames:+d} frames")
                    print(f"    Percentage: {actual_frames / expected_frames * 100:.1f}%")
                    
                    # Calculate actual duration
                    if actual_frames > 0:
                        actual_duration = actual_frames / rgb_fps
                        print(f"    Actual duration: {actual_duration:.2f}s")
                        print(f"    Expected duration: {self.test_duration:.2f}s")
                        print(f"    Time difference: {actual_duration - self.test_duration:+.2f}s")
                    
                    # Check first and last frame timestamps
                    if len(frame_timestamps) >= 2:
                        first_timestamp = frame_timestamps[0].get('timestamp', '')
                        last_timestamp = frame_timestamps[-1].get('timestamp', '')
                        print(f"    First frame timestamp: {first_timestamp}")
                        print(f"    Last frame timestamp: {last_timestamp}")
                        
                        # Parse timestamps and calculate duration
                        try:
                            first_dt = datetime.fromisoformat(first_timestamp.replace('Z', '+00:00'))
                            last_dt = datetime.fromisoformat(last_timestamp.replace('Z', '+00:00'))
                            frame_span = (last_dt - first_dt).total_seconds()
                            print(f"    Frame timestamp span: {frame_span:.2f}s")
                        except Exception as e:
                            print(f"    ⚠ Could not parse timestamps: {e}")
                    
                except Exception as e:
                    print(f"    ⚠ Could not read timestamp file: {e}")
            else:
                print(f"    ⚠ Timestamp file not found: {timestamp_file}")
            
            # Try to get video duration using OpenCV
            try:
                import cv2
                cap = cv2.VideoCapture(file_path)
                if cap.isOpened():
                    fps = cap.get(cv2.CAP_PROP_FPS)
                    frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
                    video_duration = frame_count / fps if fps > 0 else 0
                    print(f"    Video FPS (metadata): {fps:.2f}")
                    print(f"    Video frame count (metadata): {frame_count}")
                    print(f"    Video duration (metadata): {video_duration:.2f}s")
                    cap.release()
            except Exception as e:
                print(f"    ⚠ Could not read video metadata: {e}")
    
    def print_summary(self, depth_duration, rgb_duration):
        """Print summary of test results"""
        print("\n" + "=" * 80)
        print("TEST SUMMARY")
        print("=" * 80)
        
        depth_fps = DepthFPS
        rgb_fps = RGBFPS
        
        print(f"\nTest Configuration:")
        print(f"  Segment duration: {self.test_duration}s")
        print(f"  Depth FPS: {depth_fps}")
        print(f"  RGB FPS: {rgb_fps}")
        print(f"  Expected depth frames: {depth_fps * self.test_duration}")
        print(f"  Expected RGB frames: {rgb_fps * self.test_duration}")
        
        print(f"\nActual Recording:")
        print(f"  Depth duration: {depth_duration:.2f}s (expected: {self.test_duration:.2f}s, diff: {depth_duration - self.test_duration:+.2f}s)")
        print(f"  RGB duration: {rgb_duration:.2f}s (expected: {self.test_duration:.2f}s, diff: {rgb_duration - self.test_duration:+.2f}s)")
        
        print(f"\nIssues Found:")
        depth_issue = abs(depth_duration - self.test_duration) > 1.0
        rgb_issue = abs(rgb_duration - self.test_duration) > 1.0
        
        if depth_issue:
            print(f"  ⚠ Depth recording duration mismatch: {depth_duration:.2f}s vs {self.test_duration:.2f}s")
        else:
            print(f"   Depth recording duration OK")
        
        if rgb_issue:
            print(f"  ⚠ RGB recording duration mismatch: {rgb_duration:.2f}s vs {self.test_duration:.2f}s")
        else:
            print(f"   RGB recording duration OK")
        
        if not depth_issue and not rgb_issue:
            print("\n   All tests passed! Recording durations match expected values.")
    
    def cleanup(self):
        """Clean up cameras"""
        print("\n" + "=" * 80)
        print("CLEANUP")
        print("=" * 80)
        
        if self.depth_camera:
            print("\n[1/2] Disconnecting depth camera...")
            self.depth_camera.disconnect()
            print("   Depth camera disconnected")
        
        if self.rgb_camera:
            print("\n[2/2] Disconnecting RGB camera...")
            self.rgb_camera.disconnect()
            print("   RGB camera disconnected")
    
    def run_test(self):
        """Run the complete test"""
        try:
            print("\n" + "=" * 80)
            print("RECORDING SEGMENT TEST")
            print("=" * 80)
            print(f"Test Duration: {self.test_duration} seconds")
            print(f"Start Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
            print("=" * 80)
            
            # Setup
            if not self.setup_cameras():
                print("\n❌ Failed to setup cameras. Aborting test.")
                return False
            
            # Start recording
            if not self.start_recording():
                print("\n❌ Failed to start recording. Aborting test.")
                self.cleanup()
                return False
            
            # Monitor recording
            self.monitor_recording()
            
            # Stop recording
            depth_duration, rgb_duration = self.stop_recording()
            
            # Analyze results
            self.analyze_depth_recording()
            self.analyze_rgb_recording()
            
            # Print summary
            self.print_summary(depth_duration, rgb_duration)
            
            # Cleanup
            self.cleanup()
            
            print("\n" + "=" * 80)
            print("TEST COMPLETED")
            print("=" * 80)
            
            return True
            
        except KeyboardInterrupt:
            print("\n\n⚠ Test interrupted by user")
            self.cleanup()
            return False
        except Exception as e:
            print(f"\n\n❌ Test failed with error: {e}")
            import traceback
            traceback.print_exc()
            self.cleanup()
            return False


def main():
    """Main entry point"""
    import argparse
    
    parser = argparse.ArgumentParser(description='Test recording segment duration')
    parser.add_argument('--duration', type=int, default=60, 
                       help='Test duration in seconds (default: 60)')
    
    args = parser.parse_args()
    
    tester = RecordingTester(test_duration=args.duration)
    success = tester.run_test()
    
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()

