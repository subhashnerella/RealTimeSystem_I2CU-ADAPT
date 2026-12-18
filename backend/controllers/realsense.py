"""RealSense camera controller and manager class"""
import threading
import cv2
import os
import time
import numpy as np
import traceback
from datetime import datetime
import pyrealsense2 as rs
from concurrent.futures import ThreadPoolExecutor
from queue import Queue

from models import RecordingStatus, CameraStatus, CameraResponse
from config import (
    SEGMENT_DURATION,
    REALSENSE_WIDTH,
    REALSENSE_HEIGHT,
    get_recording_paths,
)
from utils.ai_config import get_realsense_fps
from utils.depth_frames import FRAME_EXTENSION, save_depth_frame


class RealSenseCamera:
    def __init__(self, camera_id: str = "realsense", on_segment_complete=None):
        self.camera_id = camera_id
        self.pipeline = None
        self.config = None
        self.recording = False
        self.paused = False
        self.recording_thread = None
        self.output_dir = None
        self.status = CameraStatus.DISCONNECTED
        self.recording_status = RecordingStatus.STOPPED
        self.last_error = None
        self.width = REALSENSE_WIDTH
        self.height = REALSENSE_HEIGHT
        self.latest_frame = None
        self.frame_lock = threading.Lock()
        self.preview_active = False
        self.preview_thread = None

        # Folder segmentation settings
        self.folder_duration = SEGMENT_DURATION
        # Get FPS from config and calculate frame interval
        realsense_fps = get_realsense_fps()
        self.fps = realsense_fps
        self.frame_interval = 1.0 / realsense_fps  # Convert FPS to interval in seconds
        print(f"[RealSenseCamera] Initializing with FPS: {realsense_fps} (interval: {self.frame_interval:.3f}s)")
        print(f"[RealSenseCamera] Expected frames per 15 min: {15 * 60 * realsense_fps}")
        self.current_folder = None
        self.frame_counter = 0

        # Recording time tracking
        self.recording_start_time = None  # Unix timestamp when recording started
        self.paused_at = None  # Unix timestamp when paused
        self.total_paused_duration = 0  # Total seconds spent paused
        self.folder_start_time = None
        self.segment_number = 0  # Track which 15-min segment we're on (0, 1, 2, ...)
        self.base_recording_time = None  # Datetime when first segment started (for aligned timestamps)
        
        # Callback for segment completion (set externally)
        self.on_segment_complete_callback = on_segment_complete
        
        # Track recorded folders for processing
        self.recorded_folders = []
        
        # Thread pool for async file saving (to not block frame capture)
        self.save_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="DepthSaver")
        self.pending_saves = 0
        self.pending_saves_lock = threading.Lock()
        self.max_pending_saves = 2000
    
    def update_fps(self, fps: int):
        """Update the recording FPS for the camera"""
        if 1 <= fps <= 30:
            old_fps = self.fps
            old_interval = self.frame_interval
            self.fps = fps
            self.frame_interval = 1.0 / fps
            print(f"[RealSenseCamera] FPS updated: {old_fps} -> {fps} (interval: {old_interval:.3f}s -> {self.frame_interval:.3f}s)")
            print(f"[RealSenseCamera] Expected frames per 15 min: {15 * 60 * fps}")
            print(f"[RealSenseCamera] Currently recording: {self.recording}")
            return True
        return False
    
    def set_segment_complete_callback(self, callback):
        """Set callback function for when a segment (folder) is completed"""
        self.on_segment_complete_callback = callback
        print(f"[RealSenseCamera] Segment complete callback registered")
    
    def _handle_segment_complete(self, folder_path):
        """Internal handler for segment completion - calls external callback if set"""
        print(f"[RealSenseCamera] Segment completed: {folder_path}")
        if self.on_segment_complete_callback:
            try:
                self.on_segment_complete_callback(folder_path)
            except Exception as e:
                print(f"[RealSenseCamera] Error in segment complete callback: {e}")
                traceback.print_exc()
        else:
            print(f"[RealSenseCamera] No callback registered for segment completion")

    def _wait_for_save_backlog(self, max_pending: int, timeout_sec: float, context: str):
        """
        Wait until async depth-save backlog drops below max_pending, or timeout.
        """
        start = time.time()
        last_log = 0.0
        while True:
            with self.pending_saves_lock:
                pending = self.pending_saves
            if pending <= max_pending:
                return pending

            elapsed = time.time() - start
            if elapsed >= timeout_sec:
                print(f"[RealSense] Timeout waiting for save backlog during {context}: pending={pending}")
                return pending

            if elapsed - last_log >= 2.0:
                print(f"[RealSense] Waiting for save backlog during {context}: pending={pending}")
                last_log = elapsed
            time.sleep(0.1)

    def connect(self) -> bool:
        """Initialize and connect to RealSense camera"""
        try:
            print("[RealSense] Checking for RealSense devices...")
            # Check for available devices
            ctx = rs.context()
            devices = ctx.query_devices()

            if len(devices) == 0:
                self.last_error = "No RealSense device found"
                self.status = CameraStatus.ERROR
                print("[RealSense] Depth Camera connection failed: No RealSense device found")
                print("[RealSense] Please ensure the camera is connected via USB")
                return False

            print(f"[RealSense] Found {len(devices)} RealSense device(s)")
            for i, device in enumerate(devices):
                try:
                    device_name = device.get_info(rs.camera_info.name)
                    device_serial = device.get_info(rs.camera_info.serial_number)
                    print(f"[RealSense] Device {i}: {device_name} (Serial: {device_serial})")
                except:
                    print(f"[RealSense] Device {i}: (info unavailable)")

            # Initialize pipeline and config
            print("[RealSense] Creating pipeline...")
            self.pipeline = rs.pipeline()
            self.config = rs.config()

            # Enable depth stream (updated to USB3.2 cable resolution)
            print(f"[RealSense] Configuring depth stream: {self.width}x{self.height} @ 30fps")
            try:
                self.config.enable_stream(
                    rs.stream.depth, self.width, self.height, rs.format.z16, 30
                )
            except Exception as stream_error:
                print(f"[RealSense] Could not enable stream with requested resolution: {stream_error}")
                print("[RealSense] Attempting to enable default depth stream...")
                # Try to enable default depth stream
                try:
                    self.config.enable_stream(rs.stream.depth)
                except Exception as default_error:
                    print(f"[RealSense] Could not enable default depth stream: {default_error}")
                    self.last_error = f"Failed to enable depth stream: {str(stream_error)}"
                    self.status = CameraStatus.ERROR
                    return False

            # Start the pipeline
            print("[RealSense] Starting pipeline...")
            try:
                profile = self.pipeline.start(self.config)
                print("[RealSense] Pipeline started")
                time.sleep(0.5)  # Give pipeline time to initialize
                
                # Verify pipeline is receiving frames
                if not self._verify_pipeline():
                    self.last_error = "Pipeline started but not receiving frames"
                    self.status = CameraStatus.ERROR
                    print("[RealSense] Depth Camera connection failed: Pipeline started but not receiving frames")
                    return False
                
                # Get actual stream profile from started pipeline
                try:
                    active_profile = profile.get_stream(rs.stream.depth)
                    if active_profile:
                        video_profile = active_profile.as_video_stream_profile()
                        actual_width = video_profile.width()
                        actual_height = video_profile.height()
                        actual_fps = video_profile.fps()
                        print(f"[RealSense] Active depth stream: {actual_width}x{actual_height} @ {actual_fps}fps")
                        # Update stored dimensions to match actual stream
                        self.width = actual_width
                        self.height = actual_height
                except Exception as profile_error:
                    print(f"[RealSense] Could not get stream profile info: {profile_error}")
                
                self.status = CameraStatus.CONNECTED
                self.last_error = None
                print(f"[RealSense] Depth Camera connected successfully")
                print(f"[RealSense] Resolution: {self.width}x{self.height} @ 30fps")
                return True
            except RuntimeError as start_error:
                self.last_error = f"Failed to start pipeline: {str(start_error)}"
                self.status = CameraStatus.ERROR
                print(f"[RealSense] Depth Camera connection failed: {str(start_error)}")
                print("[RealSense] Common issues:")
                print("  - Camera may be in use by another application")
                print("  - USB connection may be unstable")
                print("  - Requested resolution/fps may not be supported")
                traceback.print_exc()
                return False

        except Exception as e:
            self.last_error = "RealSense Connect Exception: " + str(e)
            self.status = CameraStatus.ERROR
            print(f"[RealSense] Depth Camera connection failed: {str(e)}")
            traceback.print_exc()
            return False

    def _verify_pipeline(self) -> bool:
        """Verify pipeline is receiving frames"""
        try:
            print("[RealSense] Verifying pipeline is receiving frames...")
            frames = self.pipeline.wait_for_frames(2000)  # 2 second timeout
            if frames:
                depth_frame = frames.get_depth_frame()
                if depth_frame:
                    print(f"[RealSense] Pipeline verified: receiving {depth_frame.get_width()}x{depth_frame.get_height()} depth frames")
                    return True
                else:
                    print("[RealSense] Warning: Pipeline running but no depth frame in test")
                    return False
            else:
                print("[RealSense] Warning: Pipeline started but no frames received in 2 seconds")
                return False
        except Exception as e:
            print(f"[RealSense] Could not verify pipeline: {e}")
            traceback.print_exc()
            return False
    
    def disconnect(self):
        """Disconnect from RealSense camera"""
        self.stop_recording()
        self.stop_preview()
        if self.pipeline:
            try:
                self.pipeline.stop()
                print("[RealSense] Pipeline stopped")
            except Exception as e:
                print(f"[RealSense] Error stopping pipeline: {e}")
            self.pipeline = None
        self.status = CameraStatus.DISCONNECTED
        print(f"[RealSense] Depth Camera disconnected")
    
    def _save_depth_frame_async(self, filepath: str, depth_array: np.ndarray):
        """Save depth frame to file (runs in background thread)"""
        try:
            # Saved as the 8-bit image the YOLO model reads, with millimetre statistics (issue #1)
            save_depth_frame(filepath, depth_array, fps=self.fps)
        except Exception as e:
            print(f"[RealSense] Error saving {filepath}: {e}")
        finally:
            with self.pending_saves_lock:
                self.pending_saves -= 1

    def start_recording(self) -> bool:
        """Start recording from RealSense camera"""
        if self.recording:
            return True

        if not self.pipeline:
            if not self.connect():
                return False

        try:
            # Create output directory for depth numpy arrays using date-based structure
            recording_paths = get_recording_paths()
            self.output_dir = recording_paths['depth']
            print(f"[RealSense] Recording to date-based folder: {self.output_dir}")

            self.recording = True
            self.paused = False
            self.recording_status = RecordingStatus.RECORDING

            # Set recording start time
            self.recording_start_time = time.time()
            self.paused_at = None
            self.total_paused_duration = 0

            # Start recording thread
            self.recording_thread = threading.Thread(
                target=self._recording_worker, daemon=True
            )
            self.recording_thread.start()

            return True

        except Exception as e:
            self.last_error = str(e)
            self.recording_status = RecordingStatus.ERROR
            return False

    def pause_recording(self):
        """Pause recording"""
        if self.recording and not self.paused:
            self.paused = True
            self.paused_at = time.time()
            self.recording_status = RecordingStatus.PAUSED

    def resume_recording(self):
        """Resume recording"""
        if self.recording and self.paused:
            self.paused = False
            # Add the paused duration to total
            if self.paused_at:
                self.total_paused_duration += time.time() - self.paused_at
                self.paused_at = None
            self.recording_status = RecordingStatus.RECORDING

    def stop_recording(self):
        """Stop recording and return list of recorded folders"""
        self.recording = False
        self.paused = False
        self.recording_status = RecordingStatus.STOPPED

        if self.recording_thread:
            self.recording_thread.join(timeout=2)
            self.recording_thread = None
        
        # Wait for all pending file saves to complete
        with self.pending_saves_lock:
            pending = self.pending_saves
        if pending > 0:
            print(f"[RealSense] Waiting for {pending} pending file saves to complete...")
            self.save_executor.shutdown(wait=True)
            self.save_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="DepthSaver")
            print(f"[RealSense] All files saved successfully")
        
        # Log final recording statistics
        if self.recording_start_time and self.frame_counter > 0:
            elapsed = time.time() - self.recording_start_time - self.total_paused_duration
            actual_fps = self.frame_counter / elapsed if elapsed > 0 else 0
            print(f"\n[RealSense] Recording stopped:")
            print(f"  Total frames: {self.frame_counter}")
            print(f"  Duration: {elapsed:.1f}s")
            print(f"  Target FPS: {self.fps}")
            print(f"  Actual FPS: {actual_fps:.1f}")
            print(f"  Frame efficiency: {(actual_fps/self.fps*100):.1f}%\n")
        
        # Trigger processing callback for the final folder in background thread
        # This prevents zipping from blocking the stop_recording response
        if self.current_folder and os.path.exists(self.current_folder):
            final_folder = self.current_folder
            processing_thread = threading.Thread(
                target=self._handle_segment_complete,
                args=(final_folder,),
                daemon=True,
                name=f"SegmentComplete-{os.path.basename(final_folder)}"
            )
            processing_thread.start()
            print(f"[RealSense] Final segment processing started in background: {final_folder}")

        # Get list of recorded folders
        recorded_folders = self.recorded_folders.copy()
        
        # Reset folder-related variables
        self.output_dir = None
        self.current_folder = None
        self.frame_counter = 0
        self.folder_start_time = None
        self.recorded_folders = []
        self.segment_number = 0
        self.base_recording_time = None

        # Reset recording time tracking
        self.recording_start_time = None
        self.paused_at = None
        self.total_paused_duration = 0
        
        return recorded_folders

    def _create_new_folder(self):
        """Create a new folder for the current 15-minute segment"""
        # Check current date and update output directory if date has changed
        recording_paths = get_recording_paths()
        current_output_dir = recording_paths['depth']
        
        # Update output_dir if date has changed (e.g., overnight recording)
        if current_output_dir != self.output_dir:
            print(f"[RealSense] Date changed during recording: updating output directory from {self.output_dir} to {current_output_dir}")
            self.output_dir = current_output_dir
        
        # If there's a previous folder, trigger processing callback in background thread
        # This prevents zipping from blocking 15-minute segment transitions
        if self.current_folder and os.path.exists(self.current_folder):
            prev_folder = self.current_folder
            # Ensure most async writes for the previous folder are flushed before zipping starts.
            self._wait_for_save_backlog(max_pending=5, timeout_sec=120.0, context=f"segment rollover for {os.path.basename(prev_folder)}")
            processing_thread = threading.Thread(
                target=self._handle_segment_complete,
                args=(prev_folder,),
                daemon=True,
                name=f"SegmentComplete-{os.path.basename(prev_folder)}"
            )
            processing_thread.start()
            print(f"[RealSense] Previous segment processing started in background: {prev_folder}")
        
        # Calculate aligned timestamp based on segment number and base time
        # This ensures folder names are exactly 15 minutes apart
        if self.base_recording_time is None:
            # First segment - use current time as base
            self.base_recording_time = datetime.now()
            folder_timestamp = self.base_recording_time
            self.segment_number = 0
        else:
            # Subsequent segments - calculate exact time based on 15-minute intervals
            from datetime import timedelta
            self.segment_number += 1
            folder_timestamp = self.base_recording_time + timedelta(seconds=self.segment_number * self.folder_duration)
        
        timestamp = folder_timestamp.strftime("%Y-%m-%d_%H-%M-%S")
        folder_path = os.path.join(self.output_dir, timestamp)
        os.makedirs(folder_path, exist_ok=True)
        self.current_folder = folder_path
        self.frame_counter = 0
        self.folder_start_time = time.time()
        
        # Track this folder for processing
        self.recorded_folders.append(folder_path)
        
        print(f"[RealSense] Created new folder: {folder_path} (segment {self.segment_number})")
        return folder_path

    def _recording_worker(self):
        """Recording worker thread - saves depth frames as numpy array files"""
        consecutive_failures = 0
        max_consecutive_failures = (
            3  # Mark as disconnected after 3 consecutive failures
        )
        frame_timeout_ms = 1000  # 1 second timeout per frame attempt

        try:
            # Use target time approach to ensure consistent frame rate
            # This ensures frames are captured at exactly the right intervals
            next_frame_target_time = time.time()

            # Create initial folder
            self._create_new_folder()
            
            print(f"[RealSense Recording] Starting with frame_interval: {self.frame_interval:.3f}s (FPS: {self.fps})")

            while self.recording:
                if not self.paused:
                    # Save depth frames at configured FPS interval
                    current_time = time.time()
                    
                    # Check if it's time to capture a frame using target time approach
                    if current_time >= next_frame_target_time:
                        # Check segment duration - only switch if we're past the duration
                        # This ensures we capture all frames up to the full duration
                        segment_elapsed = current_time - self.folder_start_time
                        if segment_elapsed > self.folder_duration:
                            # We're past the duration, switch to new folder
                            self._create_new_folder()
                        
                        try:
                            # Use timeout to detect disconnection faster
                            frames = self.pipeline.wait_for_frames(
                                timeout_ms=frame_timeout_ms
                            )
                            depth_frame = frames.get_depth_frame()

                            if depth_frame:
                                # Successfully got frame - reset failure counter
                                consecutive_failures = 0
                                
                                # Update target time for next frame
                                # Always advance by one frame interval from the target time (not current time)
                                # This ensures we maintain the correct frame rate
                                # If we're behind, we'll catch up by capturing frames as fast as possible
                                # until we're back on schedule
                                next_frame_target_time += self.frame_interval
                                
                                # If we're significantly behind (more than 2 frame intervals), 
                                # jump ahead to prevent capturing too many frames at once
                                if current_time > next_frame_target_time + (2 * self.frame_interval):
                                    next_frame_target_time = current_time

                                # Convert depth frame to numpy array (make a copy for thread safety)
                                depth_image = np.asanyarray(depth_frame.get_data()).copy()

                                # Increment frame counter
                                self.frame_counter += 1

                                # Save the depth frame with sequential naming (in background thread)
                                # Use folder name (date-time) as prefix: YYYY-MM-DD_HH-MM-SS_000001.png
                                folder_name = os.path.basename(self.current_folder)
                                filename = f"{folder_name}_{self.frame_counter:06d}{FRAME_EXTENSION}"
                                filepath = os.path.join(self.current_folder, filename)
                                
                                # Submit save task to thread pool
                                # Prevent unbounded queue growth when disk I/O falls behind.
                                self._wait_for_save_backlog(
                                    max_pending=self.max_pending_saves,
                                    timeout_sec=30.0,
                                    context="live recording backpressure"
                                )
                                with self.pending_saves_lock:
                                    self.pending_saves += 1
                                self.save_executor.submit(self._save_depth_frame_async, filepath, depth_image)
                                
                                # Log progress every 100 frames
                                if self.frame_counter % 100 == 0:
                                    # Calculate elapsed time for current segment (not entire recording)
                                    elapsed = time.time() - self.folder_start_time
                                    actual_fps = self.frame_counter / elapsed if elapsed > 0 else 0
                                    with self.pending_saves_lock:
                                        pending = self.pending_saves
                                    print(f"[RealSense] Captured {self.frame_counter} frames in {elapsed:.1f}s (actual FPS: {actual_fps:.1f}, pending saves: {pending})")
                            else:
                                # No depth frame received
                                consecutive_failures += 1
                                print(
                                    f"[RealSense] No depth frame received (attempt {consecutive_failures})"
                                )

                                if consecutive_failures >= max_consecutive_failures:
                                    print(
                                        f"[RealSense] Connection lost after {consecutive_failures} attempts"
                                    )
                                    self.last_error = "Connection lost"
                                    self.status = CameraStatus.DISCONNECTED
                                    self.recording_status = RecordingStatus.ERROR
                                    try:
                                        from utils.send_email import notify_error_alert

                                        notify_error_alert(
                                            throttle_key="depth_camera_connection_lost",
                                            throttle_seconds=600.0,
                                            error_title="Depth (RealSense) connection lost",
                                            error_details=(
                                                f"No depth frame after "
                                                f"{consecutive_failures} attempts"
                                            ),
                                            action_hint=(
                                                "Check USB cable, hub power, "
                                                "and that the RealSense is not in use elsewhere."
                                            ),
                                            component="realsense",
                                        )
                                    except Exception:
                                        pass
                                    self.recording = False
                                    break
                        except RuntimeError as e:
                            # Connection lost or timeout
                            consecutive_failures += 1
                            print(
                                f"[RealSense] Frame capture error (attempt {consecutive_failures}): {e}"
                            )

                            if consecutive_failures >= max_consecutive_failures:
                                print(
                                    f"[RealSense] Connection lost after {consecutive_failures} attempts"
                                )
                                self.last_error = "Connection lost"
                                self.status = CameraStatus.DISCONNECTED
                                self.recording_status = RecordingStatus.ERROR
                                try:
                                    from utils.send_email import notify_error_alert

                                    notify_error_alert(
                                        throttle_key="depth_camera_connection_lost",
                                        throttle_seconds=600.0,
                                        error_title="Depth (RealSense) connection lost",
                                        error_details=(
                                            f"Frame capture error after "
                                            f"{consecutive_failures} attempts: {e}"
                                        ),
                                        action_hint=(
                                            "Check USB connection and driver; "
                                            "see api_output.log for full traceback."
                                        ),
                                        component="realsense",
                                    )
                                except Exception:
                                    pass
                                self.recording = False
                                break

                time.sleep(0.01)  # Small sleep to prevent busy waiting

        except Exception as e:
            self.last_error = str(e)
            self.status = CameraStatus.DISCONNECTED
            self.recording_status = RecordingStatus.ERROR
            print(f"[RealSense] Recording error: {e}")
            traceback.print_exc()
            try:
                from utils.send_email import notify_error_alert

                notify_error_alert(
                    throttle_key="depth_camera_connection_lost",
                    throttle_seconds=600.0,
                    error_title="Depth (RealSense) recording error",
                    error_details=str(e),
                    action_hint="Inspect api_output.log for traceback.",
                    component="realsense",
                )
            except Exception:
                pass

    def get_status(self) -> CameraResponse:
        """Get camera status"""
        # If marked as connected, verify the camera is still physically connected
        if self.status == CameraStatus.CONNECTED:
            try:
                # Quick health check: query for available devices
                ctx = rs.context()
                devices = ctx.query_devices()
                
                if len(devices) == 0:
                    # No devices found - camera was unplugged
                    self.status = CameraStatus.DISCONNECTED
                    self.last_error = "Connection lost - no RealSense device found"
                    # Stop pipeline if it exists
                    if self.pipeline:
                        try:
                            self.pipeline.stop()
                        except:
                            pass
                        self.pipeline = None
                elif self.pipeline:
                    # Pipeline exists, try to verify it's still working
                    try:
                        # Quick check: try to wait for frames with short timeout
                        frames = self.pipeline.wait_for_frames(500)  # 500ms timeout
                        if not frames:
                            # Pipeline exists but not receiving frames
                            self.status = CameraStatus.DISCONNECTED
                            self.last_error = "Connection lost - pipeline not receiving frames"
                    except RuntimeError:
                        # Pipeline error - camera disconnected
                        self.status = CameraStatus.DISCONNECTED
                        self.last_error = "Connection lost - pipeline error"
                        try:
                            self.pipeline.stop()
                        except:
                            pass
                        self.pipeline = None
            except Exception as e:
                # Error during health check - assume disconnected
                self.status = CameraStatus.DISCONNECTED
                self.last_error = f"Connection lost - {str(e)}"
                if self.pipeline:
                    try:
                        self.pipeline.stop()
                    except:
                        pass
                    self.pipeline = None
        
        # Convert Unix timestamps to ISO datetime strings
        recording_start_time_str = None
        paused_at_str = None
        if self.recording_start_time:
            recording_start_time_str = datetime.fromtimestamp(self.recording_start_time).isoformat()
        if self.paused_at:
            paused_at_str = datetime.fromtimestamp(self.paused_at).isoformat()
        
        return CameraResponse(
            camera_id=self.camera_id,
            status=self.status,
            recording_status=self.recording_status,
            message=self.last_error or "OK",
            recording_start_time=recording_start_time_str,
            paused_at=paused_at_str,
            total_paused_duration=self.total_paused_duration,
        )

    def start_preview(self) -> bool:
        """Start preview stream"""
        if self.preview_active:
            return True

        if not self.pipeline:
            if not self.connect():
                return False

        try:
            self.preview_active = True
            self.preview_thread = threading.Thread(
                target=self._preview_worker, daemon=True
            )
            self.preview_thread.start()
            return True
        except Exception as e:
            self.last_error = str(e)
            return False

    def stop_preview(self):
        """Stop preview stream"""
        self.preview_active = False
        if self.preview_thread:
            self.preview_thread.join(timeout=2)
            self.preview_thread = None

    def _preview_worker(self):
        """Preview worker thread - captures frames for preview"""
        consecutive_failures = 0
        max_consecutive_failures = (
            3  # Mark as disconnected after 3 consecutive failures
        )
        frame_timeout_ms = 1000  # 1 second timeout per frame attempt

        try:
            while self.preview_active:
                try:
                    # Use timeout to detect disconnection faster
                    frames = self.pipeline.wait_for_frames(timeout_ms=frame_timeout_ms)
                    depth_frame = frames.get_depth_frame()

                    if depth_frame:
                        # Successfully got frame - reset failure counter
                        consecutive_failures = 0

                        # Convert depth frame to numpy array
                        depth_image = np.asanyarray(depth_frame.get_data())

                        # Convert depth to colormap for visualization
                        depth_colormap = cv2.applyColorMap(
                            cv2.convertScaleAbs(depth_image, alpha=0.03),
                            cv2.COLORMAP_JET,
                        )

                        # Resize to a more reasonable size for streaming
                        preview_frame = cv2.resize(depth_colormap, (640, 480))

                        with self.frame_lock:
                            self.latest_frame = preview_frame
                    else:
                        # No depth frame received
                        consecutive_failures += 1
                        print(
                            f"[RealSense] Preview: No depth frame received (attempt {consecutive_failures})"
                        )

                        if consecutive_failures >= max_consecutive_failures:
                            print(
                                f"[RealSense] Preview: Connection lost after {consecutive_failures} attempts"
                            )
                            self.last_error = "Connection lost"
                            self.status = CameraStatus.DISCONNECTED
                            self.preview_active = False
                            break
                except RuntimeError as e:
                    # Connection lost or timeout
                    consecutive_failures += 1
                    print(
                        f"[RealSense] Preview: Frame capture error (attempt {consecutive_failures}): {e}"
                    )

                    if consecutive_failures >= max_consecutive_failures:
                        print(
                            f"[RealSense] Preview: Connection lost after {consecutive_failures} attempts"
                        )
                        self.last_error = "Connection lost"
                        self.status = CameraStatus.DISCONNECTED
                        self.preview_active = False
                        break

                time.sleep(0.033)  # ~30 FPS

        except Exception as e:
            self.last_error = str(e)
            self.status = CameraStatus.DISCONNECTED
            print(f"[RealSense] Preview error: {e}")

    def get_frame(self):
        """Get the latest frame for preview"""
        with self.frame_lock:
            return self.latest_frame.copy() if self.latest_frame is not None else None

