"""Amcrest camera controller and manager classes"""
import socket
import threading
import cv2
import os
import time
import subprocess
import traceback
from datetime import datetime, timedelta
from urllib.parse import urlparse
import requests
from requests.auth import HTTPDigestAuth

# Suppress FFmpeg H.264 decoding warnings (these are harmless but noisy)
# These warnings occur when OpenCV/FFmpeg encounters corrupted or incomplete H.264 frames
os.environ['OPENCV_FFMPEG_LOGLEVEL'] = '-8'  # Suppress all FFmpeg log messages
cv2.setLogLevel(1)  # Set OpenCV log level to ERROR only (suppress warnings)

from models import RecordingStatus, CameraStatus, CameraResponse
from config import (
    GPG_PASSWORD,
    AMCREST_CAMERA_URL,
    AMCREST_CAMERA_IP,
    AMCREST_CAMERA_USER,
    AMCREST_CAMERA_PASSWORD,
    SEGMENT_DURATION,
    RECONNECT_DELAY,
    get_recording_paths,
    is_inference_only,
)
from utils.ai_config import get_amcrest_fps


# RTSP: fail fast so connect/status do not block the API worker for minutes.
RTSP_SOCKET_PROBE_TIMEOUT_SEC = 2.0
RTSP_OPEN_TIMEOUT_MS = 3000
RTSP_READ_TIMEOUT_MS = 2000
_cv2_ffmpeg_env_lock = threading.Lock()


def _rtsp_host_port_from_url(url: str):
    """Return (hostname, port) from an RTSP URL, or (None, None) if invalid."""
    try:
        p = urlparse(url)
        if not p.hostname:
            return None, None
        return p.hostname, p.port or 554
    except Exception:
        return None, None


def rtsp_tcp_reachable(host: str, port: int, timeout_sec: float = RTSP_SOCKET_PROBE_TIMEOUT_SEC) -> bool:
    """Return True if TCP connect to host:port succeeds within timeout seconds."""
    if not host:
        return False
    try:
        port_i = int(port)
        with socket.create_connection((host, port_i), timeout=timeout_sec):
            return True
    except OSError:
        return False


# -----------------------------
# CV2 Controller for Amcrest (Direct RTSP)
# -----------------------------
class CV2AmcrestController:
    def __init__(
        self,
        camera_url=AMCREST_CAMERA_URL,
        output_dir=None,  # Will be set dynamically based on date
        segment_duration=SEGMENT_DURATION,
        fps=None,  # Will be set from ai_config if None
        reconnect_delay=RECONNECT_DELAY,
        on_segment_complete=None,  # Callback function when segment is completed
    ):
        self.camera_url = camera_url
        self.output_dir = None  # Will be set when recording starts
        self.segment_duration = segment_duration
        # Use fps parameter if provided, otherwise get from ai_config
        self.fps = fps if fps is not None else get_amcrest_fps()
        self.reconnect_delay = reconnect_delay
        self.on_segment_complete = on_segment_complete  # Callback for segment completion

        self.recording = False
        self.paused = False
        self.recording_thread = None
        self.cap = None
        self.out = None
        self.current_file = None
        self.segment_start_time = None
        self.last_error = None
        self.connection_lost = False  # Track connection status

        # Preview
        self.preview_active = False
        self.preview_thread = None
        self.latest_frame = None
        self.frame_lock = threading.Lock()
        
        # Track recorded files for AI processing
        self.recorded_files = []  # List of recorded file paths (unencrypted)
        self.pending_encryption = []  # Files waiting to be encrypted after AI processing
        
        # Frame timestamp tracking for RGB analysis
        self.frame_timestamps = []  # List of (frame_number, timestamp) tuples for current segment
        self.frame_counter = 0  # Frame counter for current segment

    def _notify_rgb_connection_lost(self, detail: str):
        try:
            from utils.send_email import notify_error_alert

            host, port = _rtsp_host_port_from_url(self.camera_url)
            target = f"{host}:{port}" if host else "unknown"
            notify_error_alert(
                throttle_key="rgb_amcrest_connection_lost",
                throttle_seconds=600.0,
                error_title="RGB (Amcrest) connection lost",
                error_details=detail,
                action_hint=(
                    "Check camera power, network, RTSP URL in settings, "
                    "and that nothing else holds the stream."
                ),
                messages=[f"rtsp_target={target}"],
                component="amcrest",
            )
        except Exception:
            pass

    def _encrypt_file(self, filepath):
        """Encrypt a file using GPG (keeps original .flv file - will be deleted after processing)"""
        if is_inference_only():
            # Inference-only recordings are deleted once their inference is in MongoDB (issue #4)
            print(f"[CV2] Inference-only mode, not encrypting: {filepath}")
            return True
        try:
            encrypted_filepath = f"{filepath}.gpg"

            # Run GPG encryption
            args = [
                "gpg",
                "--batch",
                "--yes",
                "--passphrase",
                GPG_PASSWORD,
                "--symmetric",
                "--cipher-algo",
                "AES256",
                "-o",
                encrypted_filepath,
                filepath,
            ]

            result = subprocess.run(args, capture_output=True, text=True, shell=True)

            if result.returncode == 0:
                try:
                    print(f"[CV2] Encrypted and saved: {encrypted_filepath}")
                    return True
                except Exception as e:
                    print(
                        f"[CV2] Warning: Failed to delete original file {filepath}: {e}"
                    )
                    return True  # Still return True as encryption succeeded
            else:
                print(f"[CV2] Failed to encrypt {filepath}: {result.stderr}")
                return False

        except Exception as e:
            print(f"[CV2] Encryption error for {filepath}: {e}")
            traceback.print_exc()
            return False

    def _get_new_filename(self):
        # Check current date and update output directory if date has changed
        recording_paths = get_recording_paths()
        current_output_dir = recording_paths['rgb']
        
        # Update output_dir if date has changed (e.g., overnight recording)
        if current_output_dir != self.output_dir:
            print(f"[CV2] Date changed during recording: updating output directory from {self.output_dir} to {current_output_dir}")
            self.output_dir = current_output_dir
        
        timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        return os.path.join(self.output_dir, f"{timestamp}.flv")

    def _open_capture(self):
        """Open RTSP stream with bounded waits.

        OpenCV must apply OPEN_TIMEOUT *before* open(); setting it after
        VideoCapture(url) blocks for a long time with no camera on the network.
        """
        with _cv2_ffmpeg_env_lock:
            prev_opts = os.environ.get("OPENCV_FFMPEG_CAPTURE_OPTIONS")
            try:
                # FFmpeg socket I/O timeout (microseconds) — backup if OpenCV prop is ignored
                os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp|stimeout;3000000"
                cap = cv2.VideoCapture()
                cap.set(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, int(RTSP_OPEN_TIMEOUT_MS))
                if hasattr(cv2, "CAP_FFMPEG"):
                    opened = cap.open(self.camera_url, cv2.CAP_FFMPEG)
                else:
                    opened = cap.open(self.camera_url)
                if not opened:
                    cap.release()
                    print("CV2 open capture failed")
                    return None
                if hasattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC"):
                    cap.set(cv2.CAP_PROP_READ_TIMEOUT_MSEC, int(RTSP_READ_TIMEOUT_MS))
                print("CV2 open capture success")
                return cap
            finally:
                if prev_opts is not None:
                    os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = prev_opts
                else:
                    os.environ.pop("OPENCV_FFMPEG_CAPTURE_OPTIONS", None)

    def _read_frame_with_guard(self, cap, context: str = "capture"):
        """Read frame safely from OpenCV capture, converting binding exceptions to soft failures."""
        if cap is None:
            return False, None, "capture handle is None"

        try:
            ret, frame = cap.read()
        except Exception as e:
            # OpenCV may occasionally raise Python binding-level exceptions from read().
            # Treat them like transient stream read failures so workers can reconnect.
            return False, None, f"{type(e).__name__}: {e}"

        if not ret or frame is None:
            return False, None, "empty frame from stream"

        return True, frame, None

    def is_connected(self):
        """Check if currently connected (no connection loss)"""
        return not self.connection_lost

    def start_recording(self):
        """Start CV2 recording"""
        if self.recording:
            return True, "Already recording"

        try:
            # Test connection first
            test_cap = self._open_capture()
            if test_cap is None:
                self.connection_lost = True
                return False, "Failed to connect to RTSP stream"
            test_cap.release()

            # Set output directory based on current date
            recording_paths = get_recording_paths()
            self.output_dir = recording_paths['rgb']
            print(f"[CV2] Recording to date-based folder: {self.output_dir}")

            # Clear recorded files list for new recording session
            self.recorded_files = []
            self.pending_encryption = []
            
            self.recording = True
            self.paused = False
            self.connection_lost = False  # Reset connection status
            self.recording_thread = threading.Thread(
                target=self._recording_worker, daemon=True
            )
            self.recording_thread.start()
            return True, "CV2 recording started successfully"
        except Exception as e:
            self.last_error = str(e)
            self.connection_lost = True
            return False, f"CV2 start error: {e}"

    def pause_recording(self):
        """Pause CV2 recording"""
        if not self.recording:
            return False, "Not recording"
        if self.paused:
            return True, "Already paused"

        self.paused = True
        return True, "CV2 recording paused successfully"

    def resume_recording(self):
        """Resume CV2 recording"""
        if not self.recording:
            return False, "Not recording"
        if not self.paused:
            return True, "Not paused"

        self.paused = False
        return True, "CV2 recording resumed successfully"

    def stop_recording(self):
        """Stop CV2 recording and return list of recorded files"""
        if not self.recording:
            return True, "Not recording", []

        self.recording = False
        self.paused = False

        if self.recording_thread:
            self.recording_thread.join(timeout=3)
            self.recording_thread = None
        
        # Save frame timestamps for the current segment if recording was stopped mid-segment
        if self.current_file and self.frame_timestamps:
            try:
                import json
                timestamp_file = self.current_file.replace('.flv', '_timestamps.json')
                with open(timestamp_file, 'w') as f:
                    json.dump({
                        'video_file': self.current_file,
                        'total_frames': len(self.frame_timestamps),
                        'frame_timestamps': self.frame_timestamps
                    }, f, indent=2)
                print(f"[CV2] Saved frame timestamps: {timestamp_file} ({len(self.frame_timestamps)} frames)")
            except Exception as e:
                print(f"[CV2] Warning: Failed to save frame timestamps: {e}")

        # Restart preview if it was active (to prevent freeze)
        if self.preview_active and not self.preview_thread:
            print("[CV2] Restarting preview after recording stopped...")
            self.preview_thread = threading.Thread(
                target=self._preview_worker, daemon=True
            )
            self.preview_thread.start()

        # Return the list of recorded files (before encryption)
        recorded_files = self.recorded_files.copy()
        return True, "CV2 recording stopped successfully", recorded_files
    
    def get_recorded_files(self):
        """Get list of recorded files from current recording session"""
        return self.recorded_files.copy()
    
    def encrypt_pending_files(self):
        """Encrypt all files that are pending encryption (call this after AI processing starts)"""
        encrypted_count = 0
        for filepath in self.pending_encryption:
            if os.path.exists(filepath):
                self._encrypt_file(filepath)
                encrypted_count += 1
        
        self.pending_encryption = []
        return encrypted_count
    
    def _log_stream_failure_details(self, read_failures=1):
        try:
            now = datetime.now().isoformat()
        except Exception:
            now = "unknown_time"

        print(f"[CV2][DEBUG] Stream read failure #{read_failures} at {now}")

        try:
            is_opened = self.cap.isOpened() if self.cap else False
            print(f"[CV2][DEBUG] cap.isOpened()={is_opened}")
        except Exception as e:
            print(f"[CV2][DEBUG] cap.isOpened() check failed: {e}")

        try:
            if self.cap:
                print(
                    f"[CV2][DEBUG] width={self.cap.get(cv2.CAP_PROP_FRAME_WIDTH)}, "
                    f"height={self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT)}, "
                    f"fps={self.cap.get(cv2.CAP_PROP_FPS)}, "
                    f"pos_frames={self.cap.get(cv2.CAP_PROP_POS_FRAMES)}"
                )
        except Exception as e:
            print(f"[CV2][DEBUG] CAP_PROP read failed: {e}")

        try:
            backend = self.cap.getBackendName() if self.cap else "no_cap"
            print(f"[CV2][DEBUG] backend={backend}")
        except Exception as e:
            print(f"[CV2][DEBUG] backend read failed: {e}")

        try:
            import socket
            with socket.create_connection((self.camera_url, 554), timeout=3):
                print(f"[CV2][DEBUG] RTSP port 554 reachable on {self.camera_url}")
        except Exception as e:
            print(f"[CV2][DEBUG] RTSP port 554 check failed: {e}")

        try:
            import subprocess, platform
            if platform.system().lower() == "windows":
                cmd = ["ping", "-n", "2", self.camera_url]
            else:
                cmd = ["ping", "-c", "2", self.camera_url]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            print(f"[CV2][DEBUG] ping returncode={result.returncode}")
            print(result.stdout.strip())
        except Exception as e:
            print(f"[CV2][DEBUG] ping failed: {e}")

        try:
            import psutil
            print(
                f"[CV2][DEBUG] CPU={psutil.cpu_percent(interval=0.2)}%, "
                f"MEM={psutil.virtual_memory().percent}%"
            )
        except Exception as e:
            print(f"[CV2][DEBUG] psutil logging failed: {e}")
        
        try:
            import psutil, os
            vm = psutil.virtual_memory()
            proc = psutil.Process(os.getpid())
            mem_info = proc.memory_info()

            print(
                f"[CV2][DEBUG] System memory: total={vm.total / (1024**3):.2f} GB, "
                f"available={vm.available / (1024**3):.2f} GB, used={vm.percent}%"
            )
            print(
                f"[CV2][DEBUG] Process memory: RSS={mem_info.rss / (1024**2):.1f} MB, "
                f"VMS={mem_info.vms / (1024**2):.1f} MB"
            )
        except Exception as e:
            print(f"[CV2][DEBUG] Failed to log process memory: {e}")

    def _recording_worker(self):
        """Recording worker thread"""
        consecutive_failures = 0
        max_consecutive_failures = (
            3  # Mark as disconnected after 3 consecutive failures
        )

        try:
            while self.recording:
                # Connect to camera
                self.cap = self._open_capture()
                if self.cap is None:
                    consecutive_failures += 1
                    print(
                        f"[CV2] Failed to open RTSP stream (attempt {consecutive_failures}), retrying in {self.reconnect_delay}s..."
                    )

                    if consecutive_failures >= max_consecutive_failures:
                        print(
                            f"[CV2] Connection lost after {consecutive_failures} attempts"
                        )
                        self.last_error = "Connection lost"
                        self.connection_lost = True
                        self._notify_rgb_connection_lost(
                            f"Recording: failed to open RTSP after "
                            f"{consecutive_failures} attempts"
                        )
                        self.recording = False
                        break

                    time.sleep(self.reconnect_delay)
                    continue

                # Successfully connected - reset failure counter
                consecutive_failures = 0

                # Get frame dimensions
                frame_width = int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                frame_height = int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

                # Initialize video writer for new segment
                self.segment_start_time = datetime.now()
                self.current_file = self._get_new_filename()
                
                # Track this file for AI processing (before encryption)
                self.recorded_files.append(self.current_file)
                
                fourcc = cv2.VideoWriter_fourcc(*"FLV1")  # FLV1 codec for .flv files
                self.out = cv2.VideoWriter(
                    self.current_file, fourcc, self.fps, (frame_width, frame_height)
                )
                print(f"[CV2] Recording started: {self.current_file} at {self.fps} FPS")

                # Frame timing for FPS control
                # ALWAYS use timing to ensure we write frames at exactly the configured FPS
                # This prevents writing frames at the camera's native rate (which may be higher)
                frame_interval = 1.0 / self.fps
                # Use target time approach to ensure consistent frame rate
                # This ensures frames are written at exactly the right intervals
                next_frame_target_time = time.time()
                frames_written = 0
                
                # Initialize frame timestamp tracking for this segment
                self.frame_counter = 0
                self.frame_timestamps = []
                read_failures = 0

                # Recording loop
                while self.recording:
                    ret, frame, read_error = self._read_frame_with_guard(
                        self.cap, context="recording"
                    )

                    if not ret:
                        read_failures += 1
                        if read_error:
                            print(
                                f"[CV2] Stream read failure details (attempt {read_failures}): {read_error}"
                            )
                        self._log_stream_failure_details(read_failures)
                        print("[CV2] Stream lost. Reconnecting...")
                        self.cap.release()
                        if self.out:
                            self.out.release()
                        time.sleep(self.reconnect_delay)
                        break  # Break inner loop to reconnect
                    else:
                        read_failures = 0

                    # Update preview frame (always, for smooth preview)
                    with self.frame_lock:
                        self.latest_frame = cv2.resize(frame, (640, 480))

                    # Write frame if not paused
                    if not self.paused and self.out:
                        # Always use timing to ensure we write frames at exactly the configured FPS
                        # Use target time approach to ensure consistent frame rate
                        current_time = time.time()
                        should_write = current_time >= next_frame_target_time
                        
                        if should_write:
                            # Check if we need to switch segments BEFORE writing
                            # Only switch if we're past the duration to ensure we capture all frames
                            if self.segment_start_time:
                                segment_elapsed = (
                                    datetime.now() - self.segment_start_time
                                ).total_seconds()
                                if segment_elapsed > self.segment_duration:
                                    # Generate new filename timestamp aligned to the 15-minute boundary
                                    # This ensures alignment with depth folder timestamps (e.g., 13-25-13, 13-40-13)
                                    # Calculate the next segment start time as exactly 15 minutes after the previous segment started
                                    next_segment_start = self.segment_start_time + timedelta(seconds=self.segment_duration)
                                    
                                    # Close current segment file
                                    completed_file = self.current_file
                                    if self.out:
                                        self.out.release()
                                        
                                        # Save frame timestamps to JSON file for RGB analysis
                                        if completed_file and self.frame_timestamps:
                                            try:
                                                import json
                                                timestamp_file = completed_file.replace('.flv', '_timestamps.json')
                                                with open(timestamp_file, 'w') as f:
                                                    json.dump({
                                                        'video_file': completed_file,
                                                        'total_frames': len(self.frame_timestamps),
                                                        'frame_timestamps': self.frame_timestamps
                                                    }, f, indent=2)
                                                print(f"[CV2] Saved frame timestamps: {timestamp_file} ({len(self.frame_timestamps)} frames)")
                                            except Exception as e:
                                                print(f"[CV2] Warning: Failed to save frame timestamps: {e}")
                                        
                                        # Trigger AI processing callback for the completed segment
                                        if completed_file and os.path.exists(completed_file) and self.on_segment_complete:
                                            try:
                                                print(f"[CV2] Segment completed: {completed_file}, triggering AI processing...")
                                                self.on_segment_complete(completed_file)
                                            except Exception as e:
                                                print(f"[CV2] Error in segment complete callback: {e}")
                                                traceback.print_exc()
                                        # If no callback, add to pending encryption list
                                        elif completed_file and os.path.exists(completed_file):
                                            self.pending_encryption.append(completed_file)

                                    # Set segment start time to the calculated aligned time
                                    self.segment_start_time = next_segment_start
                                    # Generate filename using the aligned timestamp
                                    timestamp = next_segment_start.strftime("%Y-%m-%d_%H-%M-%S")
                                    recording_paths = get_recording_paths()
                                    current_output_dir = recording_paths['rgb']
                                    if current_output_dir != self.output_dir:
                                        print(f"[CV2] Date changed during recording: updating output directory from {self.output_dir} to {current_output_dir}")
                                        self.output_dir = current_output_dir
                                    self.current_file = os.path.join(self.output_dir, f"{timestamp}.flv")
                                    
                                    # Track this new segment file for AI processing
                                    self.recorded_files.append(self.current_file)
                                    
                                    # Reset frame timestamp tracking for new segment
                                    self.frame_counter = 0
                                    self.frame_timestamps = []
                                    
                                    fourcc = cv2.VideoWriter_fourcc(
                                        *"FLV1"
                                    )  # FLV1 codec for .flv files
                                    self.out = cv2.VideoWriter(
                                        self.current_file,
                                        fourcc,
                                        self.fps,
                                        (frame_width, frame_height),
                                    )
                                    # Reset frame timing and counter for new segment
                                    next_frame_target_time = time.time()
                                    frames_written = 0
                                    print(f"[CV2] New segment started: {self.current_file} at {self.fps} FPS")
                            
                            # Write the frame (to current segment, which may have just been switched)
                            self.out.write(frame)
                            frames_written += 1
                            
                            # Update target time for next frame
                            # Always advance by one frame interval from the target time (not current time)
                            # This ensures we maintain the correct frame rate
                            # If we're behind, we'll catch up by writing frames as fast as possible
                            # until we're back on schedule
                            next_frame_target_time += frame_interval
                            
                            # If we're significantly behind (more than 2 frame intervals), 
                            # jump ahead to prevent writing too many frames at once
                            if current_time > next_frame_target_time + (2 * frame_interval):
                                next_frame_target_time = current_time
                            
                            # Track frame timestamp for RGB analysis
                            self.frame_counter += 1
                            # Format timestamp with microseconds (6 decimal places): 2025-11-11T18:49:34.619328
                            frame_timestamp_dt = datetime.now()
                            frame_timestamp = frame_timestamp_dt.strftime("%Y-%m-%dT%H:%M:%S") + f".{frame_timestamp_dt.microsecond:06d}"
                            self.frame_timestamps.append({
                                'frame': self.frame_counter,
                                'timestamp': frame_timestamp
                            })

                    time.sleep(0.001)  # Small sleep to prevent CPU overload

                # Cleanup - Process the final segment
                if self.cap:
                    self.cap.release()
                if self.out:
                    self.out.release()
                    # Trigger AI processing callback for the final segment
                    # Save frame timestamps for final segment if recording was stopped
                    if self.current_file and self.frame_timestamps:
                        try:
                            import json
                            timestamp_file = self.current_file.replace('.flv', '_timestamps.json')
                            with open(timestamp_file, 'w') as f:
                                json.dump({
                                    'video_file': self.current_file,
                                    'total_frames': len(self.frame_timestamps),
                                    'frame_timestamps': self.frame_timestamps
                                }, f, indent=2)
                            print(f"[CV2] Saved frame timestamps: {timestamp_file} ({len(self.frame_timestamps)} frames)")
                        except Exception as e:
                            print(f"[CV2] Warning: Failed to save frame timestamps: {e}")
                    
                    if self.current_file and os.path.exists(self.current_file):
                        if self.on_segment_complete:
                            try:
                                print(f"[CV2] Final segment completed: {self.current_file}, triggering AI processing...")
                                self.on_segment_complete(self.current_file)
                            except Exception as e:
                                print(f"[CV2] Error in final segment callback: {e}")
                                traceback.print_exc()
                        else:
                            # If no callback, add to pending encryption
                            self.pending_encryption.append(self.current_file)
                    print(f"[CV2] Recording stopped: {frames_written} frames written at {self.fps} FPS")

        except Exception as e:
            self.last_error = str(e)
            self.connection_lost = True
            print(f"[CV2] Recording error: {e}")
            traceback.print_exc()
            self._notify_rgb_connection_lost(f"Recording worker exception: {e}")
        finally:
            if self.cap:
                self.cap.release()
            if self.out:
                self.out.release()
                # Trigger callback for any remaining file (in case of error during recording)
                if self.current_file and os.path.exists(self.current_file):
                    if self.on_segment_complete:
                        try:
                            print(f"[CV2] Cleanup: Processing final segment: {self.current_file}")
                            self.on_segment_complete(self.current_file)
                        except Exception as e:
                            print(f"[CV2] Error in cleanup segment callback: {e}")
                            traceback.print_exc()
                    else:
                        # If no callback, add to pending encryption
                        self.pending_encryption.append(self.current_file)
                try:
                    print(f"[CV2] Recording cleanup: {frames_written} frames written at {self.fps} FPS")
                except NameError:
                    # frames_written might not be defined if error occurred early
                    print(f"[CV2] Recording cleanup complete")

    def get_recording_status(self):
        """Get recording status"""
        if self.recording and self.paused:
            return RecordingStatus.PAUSED
        elif self.recording:
            return RecordingStatus.RECORDING
        else:
            return RecordingStatus.STOPPED

    def start_preview(self):
        """Start preview (uses same stream as recording)"""
        if self.preview_active:
            return True, "Preview already active"

        self.preview_active = True
        self.connection_lost = False  # Reset connection status
        if not self.recording:
            # Start separate preview thread if not recording
            self.preview_thread = threading.Thread(
                target=self._preview_worker, daemon=True
            )
            self.preview_thread.start()
        return True, "Preview started"

    def stop_preview(self):
        """Stop preview"""
        self.preview_active = False
        if self.preview_thread:
            self.preview_thread.join(timeout=2)
            self.preview_thread = None

    def _preview_worker(self):
        """Preview worker (only runs when not recording)"""
        consecutive_failures = 0
        max_consecutive_failures = (
            3  # Mark as disconnected after 3 consecutive failures
        )

        try:
            cap = self._open_capture()
            if cap is None:
                print(f"[CV2] Failed to open RTSP stream for preview")
                self.last_error = "Connection lost"
                self.connection_lost = True
                self._notify_rgb_connection_lost(
                    "Preview: failed to open RTSP stream on first connect"
                )
                self.preview_active = False
                return

            while self.preview_active and not self.recording:
                ret, frame, read_error = self._read_frame_with_guard(
                    cap, context="preview"
                )
                if ret:
                    consecutive_failures = 0  # Reset on successful read
                    with self.frame_lock:
                        self.latest_frame = cv2.resize(frame, (640, 480))
                else:
                    consecutive_failures += 1
                    if read_error:
                        print(
                            f"[CV2] Preview stream read failure details (attempt {consecutive_failures}): {read_error}"
                        )
                    print(
                        f"[CV2] Preview stream read failed (attempt {consecutive_failures})"
                    )

                    if consecutive_failures >= max_consecutive_failures:
                        print(
                            f"[CV2] Preview connection lost after {consecutive_failures} attempts"
                        )
                        self.last_error = "Connection lost"
                        self.connection_lost = True
                        self._notify_rgb_connection_lost(
                            f"Preview: stream read failed after "
                            f"{consecutive_failures} attempts"
                        )
                        self.preview_active = False
                        break

                time.sleep(0.033)  # ~30 FPS

            cap.release()
        except Exception as e:
            print(f"[CV2] Preview error: {e}")
            self.connection_lost = True
            self.last_error = str(e)
            self._notify_rgb_connection_lost(f"Preview worker exception: {e}")

    def get_frame(self):
        """Get latest frame for preview"""
        with self.frame_lock:
            return self.latest_frame.copy() if self.latest_frame is not None else None


class AmcrestCamera:
    """Amcrest camera using CV2 for recording (OBS code commented out for service compatibility)"""

    def __init__(self, camera_id: str = "amcrest", on_segment_complete=None):
        self.camera_id = camera_id
        self.use_obs = False  # Always use CV2 - OBS code is commented out

        # Initialize CV2 controller with FPS from config
        amcrest_fps = get_amcrest_fps()
        print(f"[AmcrestCamera] Initializing with FPS: {amcrest_fps}")
        self.controller = CV2AmcrestController(
            fps=amcrest_fps,
            on_segment_complete=self._handle_segment_complete
        )

        self.status = CameraStatus.DISCONNECTED  # Start disconnected, connect via API
        self.recording_status = RecordingStatus.STOPPED
        self.last_error = None
        self.preview_active = False
        self.preview_thread = None
        
        # Health check caching to avoid blocking API calls
        self._last_health_check = 0
        self._health_check_interval = 3.0  # Check every 3 seconds max (matches frontend polling)

        # Recording time tracking
        self.recording_start_time = None  # Unix timestamp when recording started
        self.paused_at = None  # Unix timestamp when paused
        self.total_paused_duration = 0  # Total seconds spent paused

        # PTZ control settings
        self.camera_ip = AMCREST_CAMERA_IP
        self.camera_user = AMCREST_CAMERA_USER
        self.camera_password = AMCREST_CAMERA_PASSWORD
        self.ptz_base_url = f"http://{self.camera_ip}/cgi-bin/ptz.cgi"
        
        # Callback for segment completion (set externally)
        self.on_segment_complete_callback = on_segment_complete
    
    def update_fps(self, fps: int):
        """Update the recording FPS for the camera controller"""
        if 1 <= fps <= 30:
            self.controller.fps = fps
            print(f"[AmcrestCamera] FPS updated to: {fps}")
            return True
        return False
    
    def set_segment_complete_callback(self, callback):
        """Set callback function for when a segment is completed"""
        self.on_segment_complete_callback = callback
        print(f"[AmcrestCamera] Segment complete callback registered")
    
    def _handle_segment_complete(self, file_path):
        """Internal handler for segment completion - calls external callback if set"""
        print(f"[AmcrestCamera] Segment completed: {file_path}")
        if self.on_segment_complete_callback:
            try:
                self.on_segment_complete_callback(file_path)
            except Exception as e:
                print(f"[AmcrestCamera] Error in segment complete callback: {e}")
                traceback.print_exc()
        else:
            print(f"[AmcrestCamera] No callback registered, adding to pending encryption")
            # Add to pending encryption if no callback
            self.controller.pending_encryption.append(file_path)

    def connect(self) -> bool:
        """Connect to camera using CV2"""
        # If already connected, report success immediately
        try:
            if getattr(self, 'status', None) == CameraStatus.CONNECTED:
                print(f"[Amcrest] connect() called but camera already connected")
                return True
        except Exception:
            pass
        try:
            print("[Amcrest] Checking RGB camera connection...")
            print(f"[Amcrest] Camera URL: {self.controller.camera_url}")

            host, port = _rtsp_host_port_from_url(self.controller.camera_url)
            if host is None:
                host = AMCREST_CAMERA_IP
                port = 554
            if not rtsp_tcp_reachable(host, port, RTSP_SOCKET_PROBE_TIMEOUT_SEC):
                self.controller.connection_lost = True
                self.last_error = "No device detected"
                self.status = CameraStatus.ERROR
                print(
                    f"[Amcrest] RGB camera not reachable at {host}:{port} (TCP probe failed)"
                )
                return False

            # Test RTSP open (timeouts applied inside _open_capture before open())
            print("[Amcrest] Attempting to open RTSP stream...")
            test_cap = self.controller._open_capture()

            if test_cap is None:
                self.controller.connection_lost = True
                self.last_error = "No device detected"
                self.status = CameraStatus.ERROR
                print("[Amcrest] RGB Camera connection failed: Could not open RTSP stream")
                print("[Amcrest] Please check:")
                print("  - Camera is powered on and connected to network")
                print("  - Camera IP address is correct")
                print("  - Network connection is active")
                print("  - RTSP URL and credentials are correct")
                return False
            
            # Get camera information
            try:
                width = int(test_cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                height = int(test_cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                fps = test_cap.get(cv2.CAP_PROP_FPS)
                print(f"[Amcrest] RTSP stream opened successfully")
                
                # Try to read a test frame to verify stream is working
                print("[Amcrest] Verifying stream is receiving frames...")
                ret, frame, read_error = self.controller._read_frame_with_guard(
                    test_cap, context="connect_test"
                )
                if ret and frame is not None:
                    print(f"[Amcrest] Stream verified: receiving {frame.shape[1]}x{frame.shape[0]} frames")
                else:
                    print(f"[Amcrest] Warning: Stream opened but could not read frame ({read_error})")
            except Exception as info_error:
                print(f"[Amcrest] Could not get camera information: {info_error}")
            
            test_cap.release()
            
            # Reset connection status
            self.controller.connection_lost = False
            self.status = CameraStatus.CONNECTED
            self.last_error = None
            print(f"[Amcrest] RGB Camera connected successfully")
            print(f"[Amcrest] Camera URL: {self.controller.camera_url}")
            return True
        except Exception as e:
            self.last_error = str(e)
            self.status = CameraStatus.ERROR
            print(f"[Amcrest] RGB Camera connection failed: {str(e)}")
            traceback.print_exc()
            return False

    def disconnect(self):
        """Disconnect from camera"""
        print("[Amcrest] Disconnecting RGB camera...")
        self.stop_recording()
        self.stop_preview()
        # OBS code commented out - no disconnect needed for CV2
        self.status = CameraStatus.DISCONNECTED
        print(f"[Amcrest] RGB Camera disconnected")

    def start_recording(self) -> bool:
        """Start recording via CV2"""
        try:
            success, msg = self.controller.start_recording()
            if success:
                self.recording_status = RecordingStatus.RECORDING
                # Set recording start time
                self.recording_start_time = time.time()
                self.paused_at = None
                self.total_paused_duration = 0
                return True
            else:
                self.last_error = msg
                self.recording_status = RecordingStatus.ERROR
                return False
        except Exception as e:
            self.last_error = str(e)
            self.recording_status = RecordingStatus.ERROR
            return False

    def pause_recording(self):
        """Pause recording"""
        try:
            success, msg = self.controller.pause_recording()
            if success:
                self.paused_at = time.time()
                self.recording_status = RecordingStatus.PAUSED
            else:
                self.last_error = msg
                if "not recording" in msg.lower():
                    self.recording_status = RecordingStatus.STOPPED
        except Exception as e:
            self.last_error = str(e)

    def resume_recording(self):
        """Resume recording"""
        try:
            success, msg = self.controller.resume_recording()
            if success:
                # Add the paused duration to total
                if self.paused_at:
                    self.total_paused_duration += time.time() - self.paused_at
                    self.paused_at = None
                self.recording_status = RecordingStatus.RECORDING
            else:
                self.last_error = msg
                if "not recording" in msg.lower():
                    self.recording_status = RecordingStatus.STOPPED
        except Exception as e:
            self.last_error = str(e)

    def stop_recording(self):
        """Stop recording and return list of recorded files"""
        try:
            success, msg, recorded_files = self.controller.stop_recording()
            if success:
                self.recording_status = RecordingStatus.STOPPED
                # Reset recording time tracking
                self.recording_start_time = None
                self.paused_at = None
                self.total_paused_duration = 0
                return recorded_files  # Return list of recorded files
            else:
                self.last_error = msg
                self.recording_status = RecordingStatus.ERROR
                return []
        except Exception as e:
            self.last_error = str(e)
            self.recording_status = RecordingStatus.ERROR
            return []
    
    def encrypt_pending_files(self):
        """Encrypt all files that are pending encryption (call after AI processing starts)"""
        return self.controller.encrypt_pending_files()
    
    def check_status(self, ip):
        url = f"http://{ip}"
        try:
            r = requests.get(url, timeout=3)
            return r.status_code == 200
        except:
            return False

    def get_status(self) -> CameraResponse:
        """Get camera status"""
        # First check if connection_lost flag is set (set by recording/preview workers)
        # This is the fastest way to detect disconnection without blocking
        # if self.controller.connection_lost:
        #     self.status = CameraStatus.DISCONNECTED
        #     self.last_error = self.controller.last_error or "Connection lost"

        if self.check_status(self.camera_ip):
            self.controller.connection_lost = False
            self.status = CameraStatus.CONNECTED
        
        # If marked as connected and not recording/previewing, do a lightweight check
        # Only check if we're not actively using the camera (recording/preview workers handle it)
        if self.status == CameraStatus.CONNECTED:
            # If recording or preview is active, the workers will detect disconnection
            # Only do health check if camera is idle and enough time has passed
            if not self.controller.recording and not self.controller.preview_active:
                current_time = time.time()
                # Only check if enough time has passed since last check (avoid blocking on every status call)
                if current_time - self._last_health_check >= self._health_check_interval:
                    self._last_health_check = current_time
                    # TCP probe only — opening RTSP via FFmpeg blocks for a long time when offline
                    # and was freezing status polling / the API worker.
                    try:
                        host, port = _rtsp_host_port_from_url(self.controller.camera_url)
                        if host is None:
                            host = self.camera_ip
                            port = 554
                        if not rtsp_tcp_reachable(host, port, RTSP_SOCKET_PROBE_TIMEOUT_SEC):
                            self.controller.connection_lost = True
                            self.controller.last_error = "Connection lost - camera unreachable"
                            self.status = CameraStatus.DISCONNECTED
                        else:
                            self.controller.connection_lost = False
                            self.status = CameraStatus.CONNECTED
                    except Exception as e:
                        print(f"[Amcrest] Health check exception: {e}")
                        self.controller.connection_lost = True
                        self.controller.last_error = f"Connection lost - {str(e)}"
                        self.status = CameraStatus.DISCONNECTED
        
        # Update status based on controller connection state
        if not self.controller.is_connected():
            self.status = CameraStatus.DISCONNECTED
            self.last_error = self.controller.last_error or "Connection lost"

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
            recording_status=self.controller.get_recording_status(),
            message=self.last_error or "OK",
            recording_start_time=recording_start_time_str,
            paused_at=paused_at_str,
            total_paused_duration=self.total_paused_duration,
        )

    def start_preview(self) -> bool:
        """Start preview stream using CV2"""
        if self.preview_active:
            return True

        try:
            # CV2 preview only - OBS code commented out
            success, msg = self.controller.start_preview()
            if not success:
                self.last_error = msg
                return False
            self.preview_active = True

            return True
        except Exception as e:
            self.last_error = str(e)
            return False

    def stop_preview(self):
        """Stop preview stream"""
        self.preview_active = False
        self.controller.stop_preview()

    def get_frame(self):
        """Get the latest frame from preview"""
        return self.controller.get_frame()

    def _send_ptz_command(
        self,
        action: str,
        code,
        channel: int = 0,
        arg1: int = 0,
        arg2: int = 1,
        arg3: int = 0,
    ):
        """
        Send PTZ command to Amcrest camera

        Args:
            action: PTZ action command ('start' or 'stop')
            code: Direction/action code (can be string or int)
            channel: Camera channel (default 0 for Amcrest)
            arg1: First argument (usually 0)
            arg2: Second argument (usually speed, 1-8)
            arg3: Third argument (usually 0)
        """
        try:
            params = {
                "action": action,
                "channel": channel,
                "code": code,
                "arg1": arg1,
                "arg2": arg2,
                "arg3": arg3,
            }

            # Construct full URL for debugging
            url_with_params = f"{self.ptz_base_url}?action={action}&channel={channel}&code={code}&arg1={arg1}&arg2={arg2}&arg3={arg3}"
            print(f"[PTZ] Sending command: {url_with_params}")

            response = requests.get(
                self.ptz_base_url,
                params=params,
                auth=HTTPDigestAuth(self.camera_user, self.camera_password),
                timeout=5,
            )

            print(f"[PTZ] Response status: {response.status_code}")
            print(f"[PTZ] Response text: {response.text}")

            if response.status_code == 200:
                return True, f"PTZ command sent successfully: {response.text.strip()}"
            else:
                return (
                    False,
                    f"PTZ command failed with status {response.status_code}: {response.text}",
                )

        except Exception as e:
            traceback.print_exc()
            return False, f"PTZ command error: {str(e)}"

    def ptz_move(self, direction: str, speed: int = 4, duration: float = 0.3):
        """
        Move camera in specified direction for a short duration (single step)

        Args:
            direction: One of 'up', 'down', 'left', 'right', 'upleft', 'upright', 'downleft', 'downright'
            speed: Movement speed (1-8, default 4)
            duration: How long to move in seconds (default 0.3 for a short step)

        Returns:
            Tuple of (success, message)
        """
        # PTZ direction codes for Amcrest/Dahua cameras (using string names)
        direction_names = {
            "up": "Up",
            "down": "Down",
            "left": "Left",
            "right": "Right",
            "upleft": "LeftUp",
            "upright": "RightUp",
            "downleft": "LeftDown",
            "downright": "RightDown",
        }

        if direction.lower() not in direction_names:
            return (
                False,
                f"Invalid direction: {direction}. Valid directions: {list(direction_names.keys())}",
            )

        # Clamp speed between 1 and 8
        speed = max(1, min(8, speed))

        code = direction_names[direction.lower()]

        # Start movement
        success, msg = self._send_ptz_command(
            "start", code=code, arg1=0, arg2=speed, arg3=0
        )
        if not success:
            return success, msg

        # Wait for specified duration
        time.sleep(duration)

        # Stop movement
        stop_success, stop_msg = self._send_ptz_command(
            "stop", code=code, arg1=0, arg2=speed, arg3=0
        )

        return True, f"Moved {direction} for {duration}s (speed {speed})"

    def ptz_stop(self):
        """Stop all PTZ movement"""
        # Send stop command (code can be Up for Amcrest)
        return self._send_ptz_command("stop", code="Up", arg1=0, arg2=1, arg3=0)

    def ptz_zoom(self, direction: str, speed: int = 4, duration: float = 0.3):
        """
        Zoom in or out for a short duration (single step)

        Args:
            direction: 'in' or 'out'
            speed: Zoom speed (1-8, default 4)
            duration: How long to zoom in seconds (default 0.3 for a short step)

        Returns:
            Tuple of (success, message)
        """
        zoom_names = {
            "in": "ZoomTele",  # Zoom in (telephoto)
            "out": "ZoomWide",  # Zoom out (wide)
        }

        if direction.lower() not in zoom_names:
            return False, f"Invalid zoom direction: {direction}. Use 'in' or 'out'"

        # Clamp speed between 1 and 8
        speed = max(1, min(8, speed))

        code = zoom_names[direction.lower()]

        # Start zoom
        success, msg = self._send_ptz_command(
            "start", code=code, arg1=0, arg2=speed, arg3=0
        )
        if not success:
            return success, msg

        # Wait for specified duration
        time.sleep(duration)

        # Stop zoom
        stop_success, stop_msg = self._send_ptz_command(
            "stop", code=code, arg1=0, arg2=speed, arg3=0
        )

        return True, f"Zoomed {direction} for {duration}s (speed {speed})"

    def ptz_focus(self, direction: str, speed: int = 4, duration: float = 0.3):
        """
        Adjust focus for a short duration (single step)

        Args:
            direction: 'near' or 'far'
            speed: Focus speed (1-8, default 4)
            duration: How long to adjust focus in seconds (default 0.3 for a short step)

        Returns:
            Tuple of (success, message)
        """
        focus_names = {
            "near": "FocusNear",  # Focus near
            "far": "FocusFar",  # Focus far
        }

        if direction.lower() not in focus_names:
            return False, f"Invalid focus direction: {direction}. Use 'near' or 'far'"

        # Clamp speed between 1 and 8
        speed = max(1, min(8, speed))

        code = focus_names[direction.lower()]

        # Start focus adjustment
        success, msg = self._send_ptz_command(
            "start", code=code, arg1=0, arg2=speed, arg3=0
        )
        if not success:
            return success, msg

        # Wait for specified duration
        time.sleep(duration)

        # Stop focus adjustment
        stop_success, stop_msg = self._send_ptz_command(
            "stop", code=code, arg1=0, arg2=speed, arg3=0
        )

        return True, f"Focused {direction} for {duration}s (speed {speed})"

    def ptz_goto_preset(self, preset_number: int):
        """
        Go to a preset position

        Args:
            preset_number: Preset position number (1-255)

        Returns:
            Tuple of (success, message)
        """
        if not 1 <= preset_number <= 255:
            return False, "Preset number must be between 1 and 255"

        # Use GotoPreset command with preset number as arg2
        return self._send_ptz_command(
            "start", code="GotoPreset", arg1=0, arg2=preset_number, arg3=0
        )

    def ptz_set_preset(self, preset_number: int):
        """
        Set current position as a preset

        Args:
            preset_number: Preset position number to save (1-255)

        Returns:
            Tuple of (success, message)
        """
        if not 1 <= preset_number <= 255:
            return False, "Preset number must be between 1 and 255"

        # Use SetPreset command with preset number as arg2
        return self._send_ptz_command(
            "start", code="SetPreset", arg1=0, arg2=preset_number, arg3=0
        )

    def ptz_clear_preset(self, preset_number: int):
        """
        Clear a preset position

        Args:
            preset_number: Preset position number to clear (1-255)

        Returns:
            Tuple of (success, message)
        """
        if not 1 <= preset_number <= 255:
            return False, "Preset number must be between 1 and 255"

        # Use ClearPreset command with preset number as arg2
        return self._send_ptz_command(
            "start", code="ClearPreset", arg1=0, arg2=preset_number, arg3=0
        )

