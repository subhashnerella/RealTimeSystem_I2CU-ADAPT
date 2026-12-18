"""Femto Mega camera controller and manager class"""
import threading
import cv2
import os
import time
import numpy as np
import traceback
from datetime import datetime
from typing import Optional
import pyorbbecsdk as ob
from concurrent.futures import ThreadPoolExecutor

from models import RecordingStatus, CameraStatus, CameraResponse
from config import (
    SEGMENT_DURATION,
    REALSENSE_WIDTH,
    REALSENSE_HEIGHT,
    get_recording_paths,
)
from utils.ai_config import get_realsense_fps
from utils.depth_frames import FRAME_EXTENSION, save_depth_frame


class FemtoMegaCamera:
    def __init__(self, camera_id: str = "femtomega", on_segment_complete=None):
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
        print(f"[FemtoMegaCamera] Initializing with FPS: {realsense_fps} (interval: {self.frame_interval:.3f}s)")
        print(f"[FemtoMegaCamera] Expected frames per 15 min: {15 * 60 * realsense_fps}")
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
        self.save_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="FemtoMegaSaver")
        self.pending_saves = 0
        self.pending_saves_lock = threading.Lock()
        self.max_pending_saves = 2000
        
        # Pipeline access lock to prevent concurrent access from recording and preview threads
        self.pipeline_lock = threading.Lock()
    
    def update_fps(self, fps: int):
        """Update the recording FPS for the camera"""
        if 1 <= fps <= 30:
            old_fps = self.fps
            old_interval = self.frame_interval
            self.fps = fps
            self.frame_interval = 1.0 / fps
            print(f"[FemtoMegaCamera] FPS updated: {old_fps} -> {fps} (interval: {old_interval:.3f}s -> {self.frame_interval:.3f}s)")
            print(f"[FemtoMegaCamera] Expected frames per 15 min: {15 * 60 * fps}")
            print(f"[FemtoMegaCamera] Currently recording: {self.recording}")
            return True
        return False
    
    def set_segment_complete_callback(self, callback):
        """Set callback function for when a segment (folder) is completed"""
        self.on_segment_complete_callback = callback
        print(f"[FemtoMegaCamera] Segment complete callback registered")
    
    def _handle_segment_complete(self, folder_path):
        """Internal handler for segment completion - calls external callback if set"""
        print(f"[FemtoMegaCamera] Segment completed: {folder_path}")
        if self.on_segment_complete_callback:
            try:
                self.on_segment_complete_callback(folder_path)
            except Exception as e:
                print(f"[FemtoMegaCamera] Error in segment complete callback: {e}")
                traceback.print_exc()
        else:
            print(f"[FemtoMegaCamera] No callback registered for segment completion")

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
                print(f"[FemtoMega] Timeout waiting for save backlog during {context}: pending={pending}")
                return pending

            if elapsed - last_log >= 2.0:
                print(f"[FemtoMega] Waiting for save backlog during {context}: pending={pending}")
                last_log = elapsed
            time.sleep(0.1)

    def connect(self) -> bool:
        """Initialize and connect to Femto Mega camera"""
        # If already connected, report success immediately
        try:
            if getattr(self, 'status', None) == CameraStatus.CONNECTED:
                print(f"[FemtoMega] connect() called but camera already connected")
                return True
        except Exception:
            pass
        try:
            # Enumerate devices before Pipeline(): creating Pipeline / starting with no device
            # can abort the native SDK and terminate the API process.
            try:
                ctx = ob.Context()
                device_list = ctx.query_devices()
            except Exception as enum_err:
                self.last_error = "No device detected"
                self.status = CameraStatus.ERROR
                print(f"[FemtoMega] Device enumeration failed: {enum_err}")
                traceback.print_exc()
                return False

            if device_list is None or device_list.get_count() < 1:
                self.last_error = "No device detected"
                self.status = CameraStatus.ERROR
                print("[FemtoMega] No depth camera device found")
                return False

            # Create pipeline (same as test.py)
            self.pipeline = ob.Pipeline()
            self.config = ob.Config()
            print("[FemtoMega] Pipeline created")
            
            # Configure depth stream using profile-based approach (same as test.py)
            streams_configured = False
            try:
                profile_list = self.pipeline.get_stream_profile_list(ob.OBSensorType.DEPTH_SENSOR)
                if profile_list is not None and profile_list.get_count() > 0:
                    # Get default depth profile (same as test.py)
                    depth_profile = profile_list.get_default_video_stream_profile()
                    self.config.enable_stream(depth_profile)
                    
                    # Update width and height from profile
                    self.width = depth_profile.get_width()
                    self.height = depth_profile.get_height()
                    
                    print(f"[FemtoMega] Depth stream configured: {self.width}x{self.height} @ {depth_profile.get_fps()}fps")
                    streams_configured = True
                else:
                    print("[FemtoMega] No depth stream profiles available")
            except Exception as e:
                print(f"[FemtoMega] Could not configure depth stream: {e}")
                traceback.print_exc()
            
            if not streams_configured:
                print("[FemtoMega] No streams configured, attempting default config...")
                # Try default config (enables all available streams) - same as test.py
                try:
                    self.pipeline.start()
                    print("[FemtoMega] Pipeline started with default config")
                    time.sleep(0.5)
                    # Verify pipeline is working
                    self._verify_pipeline()
                    self.status = CameraStatus.CONNECTED
                    self.last_error = None
                    return True
                except Exception as e:
                    self.last_error = f"Failed to start pipeline with default config: {str(e)}"
                    self.status = CameraStatus.ERROR
                    traceback.print_exc()
                    return False

            # Start pipeline with config (same as test.py)
            try:
                self.pipeline.start(self.config)
                print("[FemtoMega] Pipeline started")
                time.sleep(0.5)
                
                # Verify pipeline is running (same as test.py)
                if not self._verify_pipeline():
                    self.last_error = "Pipeline started but not receiving frames"
                    self.status = CameraStatus.ERROR
                    return False
                
                self.status = CameraStatus.CONNECTED
                self.last_error = None
                return True
            except Exception as e:
                self.last_error = f"Failed to start pipeline: {str(e)}"
                self.status = CameraStatus.ERROR
                traceback.print_exc()
                return False

        except Exception as e:
            self.last_error = "FemtoMega Connect Exception: " + str(e)
            self.status = CameraStatus.ERROR
            traceback.print_exc()
            return False
    
    def _verify_pipeline(self) -> bool:
        """Verify pipeline is receiving frames (same as test.py)"""
        try:
            test_frames = self.pipeline.wait_for_frames(2000)
            if test_frames:
                print("[FemtoMega] Pipeline is receiving frames")
                test_depth = test_frames.get_depth_frame()
                if test_depth:
                    print(f"[FemtoMega] Depth stream active: {test_depth.get_width()}x{test_depth.get_height()}")
                    return True
                else:
                    print("[FemtoMega] Warning: Pipeline running but no depth frame in test")
                    return False
            else:
                print("[FemtoMega] Warning: Pipeline started but no frames received in 2 seconds")
                return False
        except Exception as e:
            print(f"[FemtoMega] Could not verify pipeline: {e}")
            traceback.print_exc()
            return False

    def disconnect(self):
        """Disconnect from Femto Mega camera"""
        self.stop_recording()
        self.stop_preview()
        if self.pipeline:
            try:
                self.pipeline.stop()
            except:
                pass
            self.pipeline = None
        self.status = CameraStatus.DISCONNECTED
    
    def _save_depth_frame_async(self, filepath: str, depth_array: np.ndarray):
        """Save depth frame to file (runs in background thread)"""
        try:
            # Saved as the 8-bit image the YOLO model reads, with millimetre statistics (issue #1)
            save_depth_frame(filepath, depth_array, fps=self.fps)
        except Exception as e:
            print(f"[FemtoMega] Error saving {filepath}: {e}")
        finally:
            with self.pending_saves_lock:
                self.pending_saves -= 1

    def start_recording(self) -> bool:
        """Start recording from Femto Mega camera"""
        if self.recording:
            return True

        if not self.pipeline:
            if not self.connect():
                return False

        try:
            # Create output directory for depth numpy arrays using date-based structure
            recording_paths = get_recording_paths()
            self.output_dir = recording_paths['depth']
            print(f"[FemtoMega] Recording to date-based folder: {self.output_dir}")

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
        # Check pending saves and wait for them
        max_wait_time = 30  # Maximum 30 seconds to wait for saves
        wait_start = time.time()
        
        while True:
            with self.pending_saves_lock:
                pending = self.pending_saves
            
            if pending == 0:
                break
            
            elapsed = time.time() - wait_start
            if elapsed > max_wait_time:
                print(f"[FemtoMega] Warning: {pending} file saves still pending after {max_wait_time}s timeout")
                break
            
            if elapsed % 2 < 0.1:  # Print every ~2 seconds
                print(f"[FemtoMega] Waiting for {pending} pending file saves... ({elapsed:.1f}s)")
            
            time.sleep(0.1)
        
        # Shutdown executor and create new one for next recording
        try:
            self.save_executor.shutdown(wait=True)
        except:
            pass
        self.save_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="FemtoMegaSaver")
        
        if pending == 0:
            print(f"[FemtoMega] All files saved successfully")
        
        # Log final recording statistics
        if self.recording_start_time and self.frame_counter > 0:
            elapsed = time.time() - self.recording_start_time - self.total_paused_duration
            actual_fps = self.frame_counter / elapsed if elapsed > 0 else 0
            print(f"\n[FemtoMega] Recording stopped:")
            print(f"  Total frames: {self.frame_counter}")
            print(f"  Duration: {elapsed:.1f}s")
            print(f"  Target FPS: {self.fps}")
            print(f"  Actual FPS: {actual_fps:.1f}")
            print(f"  Frame efficiency: {(actual_fps/self.fps*100):.1f}%\n")
        
        # Trigger processing callback for the final folder in background thread
        # This prevents zipping from blocking the stop_recording response
        # Add a delay to ensure camera pipeline has released CUDA resources before AI processing starts
        if self.current_folder and os.path.exists(self.current_folder):
            final_folder = self.current_folder
            def delayed_segment_complete():
                # Wait a bit to ensure camera pipeline has fully released CUDA resources
                # This prevents CUDA conflicts when AI processing starts
                time.sleep(1.0)  # 1 second delay to allow CUDA resources to be released
                self._handle_segment_complete(final_folder)
            
            processing_thread = threading.Thread(
                target=delayed_segment_complete,
                daemon=True,
                name=f"SegmentComplete-{os.path.basename(final_folder)}"
            )
            processing_thread.start()
            print(f"[FemtoMega] Final segment processing will start in 1 second (allowing CUDA resource release): {final_folder}")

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
            print(f"[FemtoMega] Date changed during recording: updating output directory from {self.output_dir} to {current_output_dir}")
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
            print(f"[FemtoMega] Previous segment processing started in background: {prev_folder}")
        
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
        
        print(f"[FemtoMega] Created new folder: {folder_path} (segment {self.segment_number})")
        return folder_path

    def _recording_worker(self):
        """Recording worker thread - saves depth frames as numpy array files"""
        consecutive_failures = 0
        max_consecutive_failures = 3  # Mark as disconnected after 3 consecutive failures
        frame_timeout_ms = 1000  # 1 second timeout per frame attempt

        try:
            # Use target time approach to ensure consistent frame rate
            # This ensures frames are captured at exactly the right intervals
            next_frame_target_time = time.time()

            # Create initial folder
            self._create_new_folder()
            
            print(f"[FemtoMega Recording] Starting with frame_interval: {self.frame_interval:.3f}s (FPS: {self.fps})")
            
            # Verify pipeline is working by getting a test frame
            try:
                test_frames = self.pipeline.wait_for_frames(2000)
                if test_frames:
                    test_depth = test_frames.get_depth_frame()
                    if test_depth:
                        print(f"[FemtoMega Recording] Pipeline verified: {test_depth.get_width()}x{test_depth.get_height()}")
                    else:
                        print(f"[FemtoMega Recording] Warning: Pipeline running but no depth frame in test")
                else:
                    print(f"[FemtoMega Recording] Warning: No test frames received")
            except Exception as test_error:
                print(f"[FemtoMega Recording] Warning: Could not verify pipeline: {test_error}")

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
                            # Use lock to ensure exclusive pipeline access
                            with self.pipeline_lock:
                                if not self.pipeline:
                                    consecutive_failures += 1
                                    if consecutive_failures >= max_consecutive_failures:
                                        print(f"[FemtoMega] Connection lost - pipeline is None")
                                        self.last_error = "Connection lost - pipeline is None"
                                        self.status = CameraStatus.DISCONNECTED
                                        self.recording_status = RecordingStatus.ERROR
                                        try:
                                            from utils.send_email import notify_error_alert

                                            notify_error_alert(
                                                throttle_key="depth_camera_connection_lost",
                                                throttle_seconds=600.0,
                                                error_title="Depth (Femto Mega) connection lost",
                                                error_details=(
                                                    "Pipeline was None during recording "
                                                    f"after {consecutive_failures} failures"
                                                ),
                                                action_hint=(
                                                    "Check camera USB/network, power cycle, "
                                                    "and Orbbec SDK / device manager."
                                                ),
                                                component="femto_mega",
                                            )
                                        except Exception:
                                            pass
                                        self.recording = False
                                        break
                                    continue
                                
                                # Wait for frames (same as test.py - shorter timeout, just continue if None)
                                frames = self.pipeline.wait_for_frames(100)  # 100ms timeout like test.py
                            
                            if frames is None:
                                continue  # Just continue, don't count as failure (like test.py)

                            # Get depth frame (same as test.py)
                            depth_frame = frames.get_depth_frame()
                            
                            if depth_frame is None:
                                continue  # Just continue (like test.py)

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

                            # Exactly like test.py lines 584-590
                            # Get dimensions and scale
                            width = depth_frame.get_width()
                            height = depth_frame.get_height()
                            scale = depth_frame.get_depth_scale()
                            
                            # Convert to numpy array (exactly like test.py line 588)
                            try:
                                depth_array = np.frombuffer(depth_frame.get_data(), dtype=np.uint16)
                                
                                # Calculate actual dimensions from data size if reshape fails
                                total_pixels = depth_array.size
                                reported_pixels = width * height
                                if total_pixels != reported_pixels:
                                    # Recalculate dimensions from actual data size
                                    if total_pixels == 1024 * 720:  # 1024x720
                                        height, width = 720, 1024
                                    elif total_pixels == 640 * 480:  # 640x480
                                        height, width = 480, 640
                                    elif total_pixels == 1280 * 720:  # 1280x720
                                        height, width = 720, 1280
                                    elif total_pixels == 768 * 1024:  # 768x1024 (portrait)
                                        height, width = 1024, 768
                                    else:
                                        # Calculate from square root approximation (16:9 aspect ratio)
                                        height = int(np.sqrt(total_pixels * 9 / 16))
                                        width = total_pixels // height
                                    
                                    # Update stored dimensions
                                    self.width = width
                                    self.height = height
                                    if self.frame_counter == 1:
                                        print(f"[FemtoMega] Recording: Corrected dimensions from {depth_frame.get_width()}x{depth_frame.get_height()} to {width}x{height} (data size: {total_pixels} pixels)")
                                
                                # Reshape exactly like test.py line 588
                                depth_data = depth_array.reshape((height, width))
                                
                                # Apply scale without creating a float32 temporary buffer.
                                # The previous astype(float32) path could fail under memory pressure.
                                if abs(float(scale) - 1.0) > 1e-6:
                                    try:
                                        np.multiply(
                                            depth_data,
                                            scale,
                                            out=depth_data,
                                            casting='unsafe'
                                        )
                                    except Exception as scale_error:
                                        # Keep raw uint16 depth values instead of dropping the frame.
                                        print(
                                            f"[FemtoMega] Warning: scale conversion failed "
                                            f"(using raw uint16): {scale_error}"
                                        )
                                    
                            except Exception as conv_error:
                                print(f"[FemtoMega] Recording: Error converting depth data: {conv_error}")
                                import traceback
                                traceback.print_exc()
                                continue
                            
                            # depth_data is now the scaled depth in millimeters (uint16)
                            depth_image = depth_data

                            # Increment frame counter
                            self.frame_counter += 1

                            # If preview is active, also update preview frame from the same depth data
                            # This avoids concurrent pipeline access issues
                            if self.preview_active:
                                try:
                                    preview_frame = self._process_depth_for_preview(depth_data)
                                    if preview_frame is not None:
                                        with self.frame_lock:
                                            self.latest_frame = preview_frame
                                except Exception as preview_error:
                                    # Don't fail recording if preview processing fails
                                    pass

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
                            
                            # Log first frame to verify it's working
                            if self.frame_counter == 1:
                                print(f"[FemtoMega] First frame captured: {depth_image.shape}, saving to {filepath}")
                            
                            # Log progress every 100 frames
                            if self.frame_counter % 100 == 0:
                                # Calculate elapsed time for current segment (not entire recording)
                                elapsed = time.time() - self.folder_start_time
                                actual_fps = self.frame_counter / elapsed if elapsed > 0 else 0
                                with self.pending_saves_lock:
                                    pending = self.pending_saves
                                print(f"[FemtoMega] Captured {self.frame_counter} frames in {elapsed:.1f}s (actual FPS: {actual_fps:.1f}, pending saves: {pending})")
                                
                        except Exception as e:
                            # Connection lost or timeout
                            consecutive_failures += 1
                            print(f"[FemtoMega] Frame capture error (attempt {consecutive_failures}): {e}")

                            if consecutive_failures >= max_consecutive_failures:
                                print(f"[FemtoMega] Connection lost after {consecutive_failures} attempts")
                                self.last_error = "Connection lost"
                                self.status = CameraStatus.DISCONNECTED
                                self.recording_status = RecordingStatus.ERROR
                                try:
                                    from utils.send_email import notify_error_alert

                                    notify_error_alert(
                                        throttle_key="depth_camera_connection_lost",
                                        throttle_seconds=600.0,
                                        error_title="Depth (Femto Mega) connection lost",
                                        error_details=(
                                            f"Frame capture error after "
                                            f"{consecutive_failures} attempts: {e}"
                                        ),
                                        action_hint=(
                                            "Check device connection and api_output.log "
                                            "for stack traces."
                                        ),
                                        component="femto_mega",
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
            print(f"[FemtoMega] Recording error: {e}")
            traceback.print_exc()
            try:
                from utils.send_email import notify_error_alert

                notify_error_alert(
                    throttle_key="depth_camera_connection_lost",
                    throttle_seconds=600.0,
                    error_title="Depth (Femto Mega) recording error",
                    error_details=str(e),
                    action_hint="Inspect api_output.log for traceback.",
                    component="femto_mega",
                )
            except Exception:
                pass

    def get_status(self) -> CameraResponse:
        """Get camera status"""
        # If marked as connected, verify the camera is still physically connected
        if self.status == CameraStatus.CONNECTED:
            try:
                if self.pipeline:
                    # Pipeline exists, try to verify it's still working
                    try:
                        # Quick check: try to wait for frames with short timeout
                        frames = self.pipeline.wait_for_frames(500)  # 500ms timeout
                        if not frames:
                            # Pipeline exists but not receiving frames
                            self.status = CameraStatus.DISCONNECTED
                            self.last_error = "Connection lost - pipeline not receiving frames"
                            try:
                                self.pipeline.stop()
                            except:
                                pass
                            self.pipeline = None
                    except Exception as e:
                        # Pipeline error - camera disconnected
                        self.status = CameraStatus.DISCONNECTED
                        self.last_error = f"Connection lost - pipeline error: {str(e)}"
                        try:
                            self.pipeline.stop()
                        except:
                            pass
                        self.pipeline = None
                else:
                    # Pipeline doesn't exist but status says connected - this shouldn't happen, but mark as disconnected
                    self.status = CameraStatus.DISCONNECTED
                    self.last_error = "Connection lost - pipeline not initialized"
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

    def _process_depth_for_preview(self, depth_data: np.ndarray) -> Optional[np.ndarray]:
        """Process depth data into a preview frame (BGR format)"""
        MIN_DEPTH = 20  # 20mm
        MAX_DEPTH = 10000  # 10000mm
        
        try:
            # Apply depth range filtering
            depth_data = np.where((depth_data > MIN_DEPTH) & (depth_data < MAX_DEPTH), depth_data, 0).astype(np.uint16)
            
            # Normalize and apply colormap
            depth_image = cv2.normalize(depth_data, None, 0, 255, cv2.NORM_MINMAX, dtype=cv2.CV_8U)
            depth_image = cv2.applyColorMap(depth_image, cv2.COLORMAP_JET)
            
            # Resize to a more reasonable size for streaming
            preview_frame = cv2.resize(depth_image, (640, 480))
            
            # Ensure frame is valid BGR format (3 channels, uint8)
            if preview_frame.ndim == 3 and preview_frame.shape[2] == 3 and preview_frame.dtype == np.uint8:
                return preview_frame
            return None
        except Exception as e:
            return None

    def _preview_worker(self):
        """Preview worker thread - captures frames for preview"""
        MIN_DEPTH = 20  # 20mm (from test.py)
        MAX_DEPTH = 10000  # 10000mm (from test.py)

        try:
            while self.preview_active:
                try:
                    # If recording is active, don't access pipeline - recording thread will update preview frames
                    # This prevents concurrent pipeline access which causes disconnection
                    if self.recording:
                        # Just wait a bit and check if recording thread has updated the frame
                        time.sleep(0.033)  # ~30 FPS check rate
                        continue
                    
                    # Only access pipeline when recording is NOT active
                    # Use lock to ensure exclusive access
                    with self.pipeline_lock:
                        if not self.pipeline:
                            time.sleep(0.1)
                            continue
                        
                        # Wait for frames (same as test.py - shorter timeout)
                        frames = self.pipeline.wait_for_frames(100)
                        if frames is None:
                            continue
                        
                        # Get depth frame
                        depth_frame = frames.get_depth_frame()
                        if depth_frame is None:
                            continue
                        
                        # Check format
                        if depth_frame.get_format() != ob.OBFormat.Y16:
                            continue
                        
                        # Get dimensions and scale
                        width = depth_frame.get_width()
                        height = depth_frame.get_height()
                        scale = depth_frame.get_depth_scale()
                        
                        # Convert to numpy array
                        depth_array = np.frombuffer(depth_frame.get_data(), dtype=np.uint16)
                        
                        # Calculate actual dimensions from data size if reshape fails
                        total_pixels = depth_array.size
                        reported_pixels = width * height
                        if total_pixels != reported_pixels:
                            # Recalculate dimensions from actual data size
                            if total_pixels == 1024 * 720:  # 1024x720
                                height, width = 720, 1024
                            elif total_pixels == 640 * 480:  # 640x480
                                height, width = 480, 640
                            elif total_pixels == 1280 * 720:  # 1280x720
                                height, width = 720, 1280
                            elif total_pixels == 768 * 1024:  # 768x1024 (portrait)
                                height, width = 1024, 768
                            else:
                                # Calculate from square root approximation (16:9 aspect ratio)
                                height = int(np.sqrt(total_pixels * 9 / 16))
                                width = total_pixels // height
                            
                            # Update stored dimensions
                            self.width = width
                            self.height = height
                        
                        # Reshape
                        depth_data = depth_array.reshape((height, width))
                        
                        # Apply scale in-place to avoid float32 temporary allocation spikes.
                        if abs(float(scale) - 1.0) > 1e-6:
                            try:
                                np.multiply(
                                    depth_data,
                                    scale,
                                    out=depth_data,
                                    casting='unsafe'
                                )
                            except Exception as scale_error:
                                print(
                                    f"[FemtoMega] Preview scale conversion failed "
                                    f"(using raw uint16): {scale_error}"
                                )
                        
                        # Process for preview
                        preview_frame = self._process_depth_for_preview(depth_data.astype(np.uint16))
                        if preview_frame is not None:
                            with self.frame_lock:
                                self.latest_frame = preview_frame
                        
                except Exception as e:
                    # Continue on error, but log it
                    if not self.recording:  # Only log if not recording (to avoid spam)
                        print(f"[FemtoMega] Preview worker error: {e}")
                    time.sleep(0.033)  # Small delay before retry
                    continue

        except Exception as e:
            self.last_error = str(e)
            self.status = CameraStatus.DISCONNECTED
            print(f"[FemtoMega] Preview error: {e}")

    def get_frame(self):
        """Get the latest frame for preview"""
        with self.frame_lock:
            if self.latest_frame is not None:
                # Ensure frame is valid before returning
                try:
                    frame = self.latest_frame.copy()
                    # Validate frame format
                    if frame.ndim == 3 and frame.shape[2] == 3 and frame.dtype == np.uint8:
                        return frame
                    else:
                        print(f"[FemtoMega] Invalid frame format in get_frame: shape={frame.shape}, dtype={frame.dtype}")
                        return None
                except Exception as e:
                    print(f"[FemtoMega] Error copying frame: {e}")
                    return None
            return None

