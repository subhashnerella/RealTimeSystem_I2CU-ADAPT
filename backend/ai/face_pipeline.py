import numpy as np
import cv2
import os
import json
from datetime import datetime, timedelta
import mediapipe as mp
from .face_detection import FaceDetector
from .swin_inference import SwinInference
from utils.ai_utils import draw_detections, MediaPipeLandmarks
from utils.ai_config import get_ai_processing_fps
from utils.system_stats import log_system_stats
from utils.memory_utils import release_runtime_memory

# Suppress FFmpeg H.264 decoding warnings (these are harmless but noisy)
# These warnings occur when OpenCV/FFmpeg encounters corrupted or incomplete H.264 frames
os.environ['OPENCV_FFMPEG_LOGLEVEL'] = '-8'  # Suppress all FFmpeg log messages
cv2.setLogLevel(1)  # Set OpenCV log level to ERROR only (suppress warnings)


def extract_mesh_landmarks(frame):
    """
    Extract raw MediaPipe face mesh landmarks from a frame.
    
    Returns:
        list: List of landmark dictionaries with x, y, z coordinates
    """
    mp_face_mesh = mp.solutions.face_mesh
    face_mesh = mp_face_mesh.FaceMesh(static_image_mode=True)
    
    rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    results = face_mesh.process(rgb_frame)
    
    if results.multi_face_landmarks:
        landmarks = []
        for landmark in results.multi_face_landmarks[0].landmark:
            landmarks.append({
                'x': float(landmark.x),
                'y': float(landmark.y),
                'z': float(landmark.z)
            })
        face_mesh.close()
        return landmarks
    
    face_mesh.close()
    return None


def process_video(video_file_path: str, output_dir: str = None, save_video: bool = False, delete_source: bool = True, 
                  include_mesh_landmarks: bool = True):
    """
    Process a video file with face detection, landmarks, and AU analysis.
    Always processes all frames in the video.
    log_system_stats("RGB", "start")

    Args:
        video_file_path: Path to input video file
        output_dir: Directory to save output files (default: same as input video)
        save_video: Whether to save the processed video (default: False)
        delete_source: Whether to delete the source video after processing (default: True)
        include_mesh_landmarks: Whether to include mesh landmarks in JSON output (default: True)
    
    Returns:
        dict: {
            'output_video': path to output video (if save_video=True),
            'output_data_file': path to comprehensive JSON data file,
            'frame_count': total frames processed,
            'faces_detected': number of frames with faces
        }
    """
    
    # Get absolute paths to models
    current_dir = os.path.dirname(os.path.abspath(__file__))
    yolo_model_path = os.path.join(current_dir, 'models', 'best_SN_dynamic_direct.onnx')
    swin_model_path = os.path.join(current_dir, 'models', 'swin_transformer.onnx')
    
    # Initialize models
    print("Loading models...")
    facedetector = FaceDetector(yolo_model_path=yolo_model_path)
    audetector = SwinInference(model_path=swin_model_path, input_size=224)
    media_pipe = MediaPipeLandmarks(factor=2.0)
    print("Models loaded successfully.")
    
    # Open input video
    cap = cv2.VideoCapture(video_file_path)
    if not cap.isOpened():
        raise ValueError(f"Error: Could not open video file: {video_file_path}")
    
    # Get video properties
    video_fps = int(cap.get(cv2.CAP_PROP_FPS))
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    
    # Validate video properties
    if video_fps <= 0 or video_fps > 120:
        print(f"Warning: Invalid FPS ({video_fps}), defaulting to 30")
        video_fps = 30
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid video dimensions: {width}x{height}")
    
    # Get AI processing FPS from config
    ai_processing_fps = get_ai_processing_fps()
    
    # Calculate frame skip interval based on video FPS and AI processing FPS
    # If video is recorded at 30 FPS but we want to process at 1 FPS, skip every 30 frames
    if ai_processing_fps >= video_fps:
        # If AI processing FPS is >= video FPS, process all frames
        frame_skip_interval = 1
        actual_processing_fps = video_fps
    else:
        # Calculate how many frames to skip
        frame_skip_interval = max(1, int(video_fps / ai_processing_fps))
        actual_processing_fps = video_fps / frame_skip_interval
    
    # Use video_fps for output video writer (to maintain original video timing)
    fps = video_fps
    
    print(f"Input video: {video_file_path}")
    print(f"Resolution: {width}x{height}, Video FPS: {video_fps}, Total frames: {total_frames}")
    print(f"AI Processing FPS: {ai_processing_fps}, Frame skip interval: {frame_skip_interval}")
    print(f"Expected frames to process: ~{int(total_frames / frame_skip_interval)}")
    print(f"Mesh landmarks: {'Enabled' if include_mesh_landmarks else 'Disabled'}")
    
    # Setup output paths
    if output_dir is None:
        output_dir = os.path.dirname(video_file_path)
    
    os.makedirs(output_dir, exist_ok=True)
    
    # Try to load frame timestamps from recording metadata file
    base_name = os.path.splitext(os.path.basename(video_file_path))[0]
    timestamp_file = video_file_path.replace('.flv', '_timestamps.json')
    frame_timestamps_map = None
    
    if os.path.exists(timestamp_file):
        try:
            with open(timestamp_file, 'r') as f:
                timestamp_data = json.load(f)
                frame_timestamps_list = timestamp_data.get('frame_timestamps', [])
                # Create a map from frame number to timestamp for quick lookup
                frame_timestamps_map = {item['frame']: item['timestamp'] for item in frame_timestamps_list}
                print(f"[RGB Analysis] Loaded {len(frame_timestamps_map)} frame timestamps from {timestamp_file}")
        except Exception as e:
            print(f"[RGB Analysis] Warning: Could not load timestamp file {timestamp_file}: {e}")
            frame_timestamps_map = None
    
    # Fallback: Extract video start time from filename if timestamp file not available
    video_start_time = None
    if frame_timestamps_map is None:
        try:
            # Parse timestamp from filename (format: YYYY-MM-DD_HH-MM-SS)
            video_start_time = datetime.strptime(base_name, "%Y-%m-%d_%H-%M-%S")
        except ValueError:
            # If filename doesn't match expected format, use file modification time as fallback
            print(f"Warning: Could not parse timestamp from filename '{base_name}', using file modification time")
            video_start_time = datetime.fromtimestamp(os.path.getmtime(video_file_path))
    
    # Create output filename with timestamp
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_video_path = os.path.join(output_dir, f"{base_name}_processed_{timestamp}.mp4")
    output_data_path = os.path.join(output_dir, f"rgb_analysis_{base_name}.json")
    
    # Initialize video writer (only if save_video is True)
    out = None
    if save_video:
        # Output will be twice the width if mesh is included
        output_width = width * 2  # Assuming mesh will be added
        
        # Try different codecs for better compatibility
        # Use H264 (x264) codec which is more widely supported
        fourcc = cv2.VideoWriter_fourcc(*'avc1')  # H.264 codec
        out = cv2.VideoWriter(output_video_path, fourcc, fps, (output_width, height))
        
        # Fallback to AVI if MP4 doesn't work
        if not out.isOpened():
            print("Warning: Could not create MP4, falling back to AVI format")
            output_video_path = output_video_path.replace('.mp4', '.avi')
            fourcc = cv2.VideoWriter_fourcc(*'XVID')
            out = cv2.VideoWriter(output_video_path, fourcc, fps, (output_width, height))
        
        if not out.isOpened():
            raise ValueError(f"Error: Could not create video writer for output: {output_video_path}")
        print(f"Video output: {output_video_path}")
    else:
        output_width = width * 2  # Keep for reference
        print("Video output: Disabled")
    
    # Storage for AU labels per frame
    au_labels_data = []
    frame_count = 0
    faces_detected = 0
    
    print(f"\nProcessing video...")
    print(f"Output data: {output_data_path}")
    
    frame_count = 0
    processed_frame_count = 0
    
    while True:
        ret, frame = cap.read()
        if not ret:
            break
        
        frame_count += 1
        
        # Skip frames based on AI processing FPS
        if frame_count % frame_skip_interval != 0:
            continue
        
        processed_frame_count += 1
        
        mesh_frame = None
        display_frame = frame.copy() if save_video else None
        au_labels = None
        mesh_landmarks = None
        
        # Try to get single face data
        face_data = facedetector.get_single_face_data(frame)
        
        if face_data is not None:
            faces_detected += 1
            box_coords, confidence, landmarks = face_data
            
            # Extract mesh landmarks only if enabled
            if include_mesh_landmarks:
                mesh_landmarks = extract_mesh_landmarks(frame)
            
            # Only do visual processing if saving video
            if save_video:
                # Draw detections
                draw_detections(display_frame, [box_coords], [confidence], [landmarks])
                mesh_frame = media_pipe(frame)
            
            # Perform AU detection
            try:
                au_labels = audetector(frame, landmarks)
            except Exception as e:
                print(f"Error in AU detection at frame {frame_count}: {e}")
        else:
            # Only create visual elements if saving video
            if save_video:
                cv2.putText(display_frame, 'No face detected or multiple faces', (10, 30), 
                           cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
                mesh_frame = np.zeros_like(frame)
        
        # Write frame to output video (only if save_video is True)
        if save_video and out is not None:
            # Ensure mesh frame has correct dimensions
            if mesh_frame is None or mesh_frame.shape != frame.shape:
                mesh_frame = np.zeros_like(frame)
            
            # Create output frame (combine with mesh)
            outputframe = np.hstack((display_frame, mesh_frame))
            
            # Verify output frame dimensions before writing
            expected_shape = (height, output_width, 3)
            if outputframe.shape != expected_shape:
                print(f"Warning: Frame {frame_count} has unexpected shape {outputframe.shape}, expected {expected_shape}")
                # Resize to expected dimensions if needed
                outputframe = cv2.resize(outputframe, (output_width, height))
            
            # Write frame to output video
            out.write(outputframe)
        
        # Get timestamp for this frame - use real timestamp from recording if available
        if frame_timestamps_map and frame_count in frame_timestamps_map:
            # Use real timestamp captured during recording
            timestamp_str = frame_timestamps_map[frame_count]
        else:
            # Fallback: Calculate timestamp from video start time and frame position
            if video_start_time:
                frame_time_offset = (frame_count - 1) / fps if fps > 0 else 0
                frame_timestamp = video_start_time + timedelta(seconds=frame_time_offset)
                # Format timestamp with microseconds (6 decimal places)
                timestamp_str = frame_timestamp.strftime("%Y-%m-%dT%H:%M:%S") + f".{frame_timestamp.microsecond:06d}"
            else:
                # Last resort: use current processing time
                timestamp_str = datetime.now().isoformat()
        
        # Store comprehensive frame data
        frame_data = {
            'frame': frame_count,
            'timestamp': timestamp_str,
            'face_detected': face_data is not None,
            'au_labels': au_labels if au_labels is not None else []
        }
        
        # Only include mesh_landmarks if enabled
        if include_mesh_landmarks:
            frame_data['mesh_landmarks'] = mesh_landmarks if mesh_landmarks is not None else []
        
        # Add face detection data if available
        if face_data is not None:
            box_coords, confidence, landmarks = face_data
            frame_data['face_detection'] = {
                'bounding_box': box_coords.tolist() if isinstance(box_coords, np.ndarray) else box_coords,
                'confidence': float(confidence),
                'landmarks': landmarks.tolist() if isinstance(landmarks, np.ndarray) else landmarks
            }
        
        au_labels_data.append(frame_data)
        
        # Progress update
        if processed_frame_count % 100 == 0:
            progress = (frame_count / total_frames) * 100
            print(f"[RGB Pipeline] Progress: {processed_frame_count} frames processed ({frame_count}/{total_frames} frames read, {progress:.1f}%)")
    
    # Release resources
    cap.release()
    if out is not None:
        out.release()
    
    # Calculate video duration
    duration_seconds = round(frame_count / fps, 2) if fps > 0 else 0
    
    # Save comprehensive data to JSON file
    output_data = {
        'video_file': video_file_path,
        'processed_at': datetime.now().isoformat(),
        'total_frames': frame_count,
        'frames_analyzed': len(au_labels_data),
        'faces_detected': faces_detected,
        'video_fps': video_fps,
        'ai_processing_fps': actual_processing_fps,
        'fps': fps,  # Keep for backward compatibility
        'duration_seconds': duration_seconds,
        'include_mesh_landmarks': include_mesh_landmarks,
        'resolution': {
            'width': width,
            'height': height
        },
        'frames': au_labels_data
    }
    
    with open(output_data_path, 'w') as f:
        json.dump(output_data, f, indent=2)
    
    print(f"\n[OK] Processing complete!")
    print(f"  Total frames in video: {frame_count}")
    print(f"  Frames analyzed: {len(au_labels_data)} (at {actual_processing_fps:.2f} FPS)")
    # Handle division by zero if no frames were analyzed
    if len(au_labels_data) == 0:
        percent_faces_detected = 0.0
    else:
        percent_faces_detected = faces_detected / len(au_labels_data) * 100
    print(f"  Faces detected: {faces_detected} ({percent_faces_detected:.1f}% of analyzed frames)")
    print(f"  Output data: {output_data_path}")
    if save_video:
        print(f"  Output video: {output_video_path}")
    
    # Delete source video file after processing (if requested)
    # Only delete if output file was successfully created. In inference-only mode the storage
    # cleanup deletes the video instead, once the inference is confirmed in MongoDB (issue #4)
    from config import is_inference_only
    if is_inference_only():
        delete_source = False
    if delete_source and os.path.exists(output_data_path) and os.path.exists(video_file_path):
        try:
            try:
                os.remove(video_file_path)
                print(f"  Deleted source video: {video_file_path}")
            except Exception as e:
                print(f"  Warning: Could not delete source video {video_file_path} on first attempt: {e}, retrying in 10 seconds...")
                import time
                time.sleep(10)
                try:
                    os.remove(video_file_path)
                    print(f"  Deleted source video after retry: {video_file_path}")
                except Exception as e2:
                    print(f"  Warning: Second attempt to delete source video {video_file_path} failed: {e2}")
        except Exception as e:
            print(f"  Warning: Could not delete source video {video_file_path}: {e}")
    
    # Delete generated timestamps file
    if os.path.exists(timestamp_file):
        try:
            os.remove(timestamp_file)
            print(f"  Deleted timestamps file: {timestamp_file}")
        except Exception as e:
            print(f"  Warning: Could not delete timestamps file {timestamp_file}: {e}")
    
    result = {
        'output_data_file': output_data_path,
        'frame_count': frame_count,
        'frames_analyzed': len(au_labels_data),
        'faces_detected': faces_detected,
        'mongodb_saved': False,  # Inference-only mode deletes the JSON only once this is True
    }
    
    if save_video:
        result['output_video'] = output_video_path
    
    # Save to MongoDB if enabled
    try:
        from utils.mongodb import save_rgb_processed_output
        result['mongodb_saved'] = bool(save_rgb_processed_output(output_data_path))
    except Exception as mongodb_error:
        print(f"[Face Pipeline] MongoDB save failed (non-critical): {mongodb_error}")
    finally:
        # Explicitly release model/runtime resources for long-running stability.
        try:
            facedetector.close()
        except Exception:
            pass
        try:
            audetector.close()
        except Exception:
            pass
        try:
            SwinInference.clear_session_cache()
        except Exception:
            pass
        try:
            media_pipe.close()
        except Exception:
            pass
        au_labels_data = None
        frame_data = None
        mesh_landmarks = None
        face_data = None
        display_frame = None
        mesh_frame = None
        release_runtime_memory()

    log_system_stats("RGB", "end")
    return result