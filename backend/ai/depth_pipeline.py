import os
import json
import re
import cv2
import numpy as np
from datetime import datetime, timedelta

# Optional (only needed if you later switch to ZSTD)
try:
    import zstandard as zstd
except ImportError:
    zstd = None

from .depth_detection import DepthDetector
from utils.ai_config import get_realsense_fps, get_ai_processing_fps
from utils.depth_frames import is_depth_frame, load_depth_frame
from utils.system_stats import log_system_stats
from utils.memory_utils import release_runtime_memory

def process_depth_folder(folder_path: str, output_dir: str = None, delete_source: bool = False):
    print(f"\n[Depth Pipeline] Starting depth processing for folder: {folder_path}")
    log_system_stats("Depth", "start")

    # Set output directory
    if output_dir is None:
        output_dir = os.path.dirname(folder_path)
    os.makedirs(output_dir, exist_ok=True)

    # Format folder name -> depth_analysis_...
    folder_name = os.path.basename(folder_path)
    if "_" in folder_name:
        parts = folder_name.split('_', 1)
        if len(parts) == 2:
            folder_name = f"{parts[0]}_{parts[1]}"

    output_data_path = os.path.join(output_dir, f"depth_analysis_{folder_name}.json")

    # Collect depth files
    depth_files = sorted([
        os.path.join(folder_path, f)
        for f in os.listdir(folder_path)
        if is_depth_frame(f)
    ])

    if not depth_files:
        print(f"[Depth Pipeline] No depth files found in {folder_path}")
        return {'output_data_file': None, 'frame_count': 0, 'folder_path': folder_path}

    print(f"[Depth Pipeline] Found {len(depth_files)} depth frames")

    # PNG frames store the rate they were recorded at; older .gz frames use the current setting
    _, _, stored_fps = load_depth_frame(depth_files[0])
    recording_fps = stored_fps or get_realsense_fps()
    ai_processing_fps = get_ai_processing_fps()
    
    # Calculate file skip interval based on recording FPS and AI processing FPS
    # If depth files were recorded at 30 FPS but we want to process at 1 FPS, skip every 30 files
    if ai_processing_fps >= recording_fps:
        # If AI processing FPS is >= recording FPS, process all files
        file_skip_interval = 1
        actual_processing_fps = recording_fps
    else:
        # Calculate how many files to skip
        file_skip_interval = max(1, int(recording_fps / ai_processing_fps))
        actual_processing_fps = recording_fps / file_skip_interval
    
    print(f"[Depth Pipeline] Recording FPS: {recording_fps}, AI Processing FPS: {ai_processing_fps}")
    print(f"[Depth Pipeline] File skip interval: {file_skip_interval}, Expected files to process: ~{int(len(depth_files) / file_skip_interval)}")
    
    # Use recording_fps for duration calculations
    fps = recording_fps

    # Extract video start time from folder path (format: YYYY-MM-DD_HH-MM-SS)
    video_start_time = None
    try:
        # Extract timestamp from folder name (format: YYYY-MM-DD_HH-MM-SS)
        folder_basename = os.path.basename(folder_path)
        # Pattern: YYYY-MM-DD_HH-MM-SS
        pattern = r'(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})'
        match = re.search(pattern, folder_basename)
        if match:
            video_start_time = datetime.strptime(match.group(1), "%Y-%m-%d_%H-%M-%S")
            print(f"[Depth Pipeline] Extracted video start time: {video_start_time}")
        else:
            print(f"[Depth Pipeline] Warning: Could not extract video start time from folder name '{folder_basename}'")
    except Exception as e:
        print(f"[Depth Pipeline] Warning: Could not parse video start time: {e}")

    # Load YOLO model
    try:
        detector = DepthDetector(os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            'models',
            'yolo_ob_det_weights_dynamic_v2.onnx'
        ))
        print("[Depth Pipeline] Depth detection model loaded successfully.")
    except Exception as e:
        print(f"[Depth Pipeline] Failed to load YOLO model. Stats only mode. Error: {e}")
        from utils.send_email import notify_error_alert

        notify_error_alert(
            error_title="Depth pipeline: YOLO ONNX load failed (stats-only mode)",
            error_details=str(e),
            action_hint="Depth JSON will omit detections until the YOLO ONNX model loads.",
            messages=[folder_path],
            component="depth_pipeline",
        )
        detector = None

    print("[Depth Pipeline] Loading frames sequentially...")
    
    # Load frames sequentially to avoid multiprocessing serialization and resource issues
    # Parallel loading with Pool causes "Insufficient system resources" errors with large numpy arrays
    loaded_frames = []
    for i, depth_file in enumerate(depth_files):
        if i % 200 == 0 and i > 0:
            print(f"[Depth Pipeline] Loading progress: {i}/{len(depth_files)} frames ({i/len(depth_files)*100:.1f}%)")
        image, stats, _ = load_depth_frame(depth_file)
        loaded_frames.append((image, stats))
    
    bad_paths = [
        depth_files[i] for i, (image, _) in enumerate(loaded_frames) if image is None
    ]
    if bad_paths:
        from utils.send_email import notify_error_alert

        sample = bad_paths[:15]
        extra = ["..."] if len(bad_paths) > 15 else []
        notify_error_alert(
            error_title="Depth pipeline: failed to load one or more depth frames",
            error_details=(
                f"{len(bad_paths)} of {len(depth_files)} depth files returned None "
                "(corrupt or truncated file, or read error)."
            ),
            action_hint="Inspect listed files on disk; re-zip or re-record the segment if needed.",
            messages=sample + extra,
            component="depth_pipeline",
            folder_path=folder_path,
        )

    print(f"[Depth Pipeline] All {len(depth_files)} frames loaded. Beginning analysis...")

    # -------- MAIN PROCESSING LOOP --------
    frame_data_list = []
    detections_count = 0
    total = len(depth_files)
    processed_file_count = 0
    oom_fallback_applied = False
    inference_methods_used = set()
    if detector and hasattr(detector, "get_inference_method"):
        inference_methods_used.add(detector.get_inference_method())
    elif detector is None:
        inference_methods_used.add("STATS_ONLY")

    for idx, (path, (depth_image, stats)) in enumerate(zip(depth_files, loaded_frames)):
        if depth_image is None:
            continue
        
        # Skip files based on AI processing FPS
        if (idx + 1) % file_skip_interval != 0:
            continue
        
        processed_file_count += 1

        # Statistics of the real depth in millimetres, stored with each frame at capture
        depth_min = stats['min_depth']
        depth_max = stats['max_depth']
        depth_mean = stats['mean_depth']
        depth_median = stats['median_depth']
        valid_pixels = stats['valid_pixels']

        # Calculate timestamp for this frame based on video start time and frame position
        if video_start_time:
            # Calculate timestamp: video_start_time + (frame_number - 1) / fps
            # Use idx + 1 as the frame number (original frame position in recording)
            frame_number = idx + 1
            frame_time_offset = (frame_number - 1) / fps if fps > 0 else 0
            frame_timestamp = video_start_time + timedelta(seconds=frame_time_offset)
            # Format timestamp with microseconds (6 decimal places) for consistency with RGB pipeline
            timestamp_str = frame_timestamp.strftime("%Y-%m-%dT%H:%M:%S") + f".{frame_timestamp.microsecond:06d}"
        else:
            # Fallback: use current processing time if video start time not available
            timestamp_str = datetime.now().isoformat()

        # Build frame record
        frame_info = {
            'frame_number': idx + 1,
            'filename': os.path.basename(path),
            'shape': list(depth_image.shape),
            'min_depth': depth_min,
            'max_depth': depth_max,
            'mean_depth': depth_mean,
            'median_depth': depth_median,
            'valid_pixels': valid_pixels,
            'timestamp': timestamp_str,
            'detections': []
        }

        # Run YOLO if available
        if detector:
            try:
                if hasattr(detector, "get_inference_method"):
                    inference_methods_used.add(detector.get_inference_method())
                # The frame is already the model's 8-bit grayscale image; copy it to 3 channels
                depth_3ch = cv2.cvtColor(depth_image, cv2.COLOR_GRAY2BGR)

                # YOLO inference
                boxes, confs, clss = detector(depth_3ch)[0]

                for i, (box, conf, cls) in enumerate(zip(boxes, confs, clss)):
                    frame_info['detections'].append({
                        'detection_id': i + 1,
                        'class': cls,
                        'confidence': float(conf),
                        'bounding_box': {
                            'x1': float(box[0]),
                            'y1': float(box[1]),
                            'x2': float(box[2]),
                            'y2': float(box[3])
                        }
                    })

                if len(boxes) > 0:
                    detections_count += 1

            except Exception as e:
                print(f"[Depth Pipeline] Detection error at frame {idx+1}: {e}")
                if (
                    not oom_fallback_applied
                    and hasattr(detector, "is_oom_error")
                    and detector.is_oom_error(e)
                ):
                    print(
                        "[Depth Pipeline] CUDA OOM detected. "
                        "Attempting fallback to CPU for subsequent frames..."
                    )
                    if hasattr(detector, "switch_to_cpu") and detector.switch_to_cpu():
                        oom_fallback_applied = True
                        if hasattr(detector, "get_inference_method"):
                            inference_methods_used.add(detector.get_inference_method())
                    else:
                        print(
                            "[Depth Pipeline] CPU fallback failed. "
                            "Continuing without detections for this frame."
                        )

        frame_data_list.append(frame_info)

        # Progress every 50 processed frames
        if processed_file_count % 50 == 0:
            pct = (idx + 1) / total * 100
            print(f"[Depth Pipeline] Progress: {processed_file_count} files processed ({idx+1}/{total} files read, {pct:.1f}%)")

    # SESSION TIME ESTIMATE
    duration = round(len(depth_files) / fps, 2) if fps > 0 else 0
    inference_methods = sorted(inference_methods_used) if inference_methods_used else ["UNKNOWN"]
    if len(inference_methods) == 1:
        inference_method = inference_methods[0]
    elif inference_methods == ["CPU", "GPU"] or inference_methods == ["GPU", "CPU"]:
        inference_method = "GPU->CPU"
    else:
        inference_method = "->".join(inference_methods)

    output_json = {
        'folder_path': folder_path,
        'processed_at': datetime.now().isoformat(),
        'total_frames': len(depth_files),
        'frames_analyzed': len(frame_data_list),
        'frames_with_detections': detections_count,
        'recording_fps': recording_fps,
        'ai_processing_fps': actual_processing_fps,
        'inference_method': inference_method,
        'inference_methods_used': inference_methods,
        'fps': fps,  # Keep for backward compatibility
        'duration_seconds': duration,
        'frames': frame_data_list
    }

    with open(output_data_path, "w") as f:
        json.dump(output_json, f, indent=2)

    frames_analyzed_count = len(frame_data_list)

    print("\n[OK] Depth processing complete!")
    print(f"  Total frames: {len(depth_files)}")
    print(f"  Frames analyzed: {frames_analyzed_count}")
    print(f"  Detections: {detections_count}")
    print(f"  Output JSON: {output_data_path}")
    log_system_stats("Depth", "end")

    # Optional MongoDB save (inference-only mode deletes the JSON only once this succeeded)
    mongodb_saved = False
    try:
        from utils.mongodb import save_depth_processed_output
        mongodb_saved = bool(save_depth_processed_output(output_data_path))
    except Exception as e:
        print(f"[Depth Pipeline] MongoDB save failed (non-critical): {e}")
    finally:
        # Release detection and large in-memory buffers after each task.
        try:
            if detector is not None:
                detector.close()
        except Exception:
            pass
        detector = None
        loaded_frames = None
        frame_data_list = None
        depth_image = None
        frame_info = None
        release_runtime_memory()

    # Remove the frame files in this folder now that processing is done (zip already contains them).
    # For ~20k files this typically takes ~10-40 seconds on Windows depending on disk/AV.
    folder_name = os.path.basename(folder_path)
    zip_path = os.path.join(folder_path, f"{folder_name}.zip")
    # The zip is usually already encrypted (.zip.gpg, issue #5) by the time processing ends
    if os.path.isfile(zip_path) or os.path.isfile(zip_path + ".gpg"):
        gz_files = [
            f for f in os.listdir(folder_path)
            if is_depth_frame(f) and os.path.isfile(os.path.join(folder_path, f))
        ]
        if gz_files:
            import time
            delete_start = time.time()
            removed = 0
            for gz_file in gz_files:
                try:
                    os.remove(os.path.join(folder_path, gz_file))
                    removed += 1
                except Exception as e:
                    print(f"[Depth Pipeline] Error removing {gz_file}: {e}")
            delete_sec = time.time() - delete_start
            print(f"[Depth Pipeline] Removed {removed} frame file(s) from {folder_path} in {delete_sec:.1f}s (~{delete_sec / max(removed, 1) * 1000:.1f} ms/file)")

    return {
        'output_data_file': output_data_path,
        'frame_count': len(depth_files),
        'frames_analyzed': frames_analyzed_count,
        'mongodb_saved': mongodb_saved,
        'folder_path': folder_path
    }