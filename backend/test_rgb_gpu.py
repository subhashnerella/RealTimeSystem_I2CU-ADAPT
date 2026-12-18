"""
Test script for RGB/face pipeline with GPU acceleration
Tests ONNX Runtime GPU execution provider for face detection and AU analysis

Configuration:
    Set VIDEO_FILE_PATH to your RGB video file path
    Set OUTPUT_DIR to where you want output files saved
    Set CREATE_TEST_DATA to True to generate test video, False to use existing file
"""
import os
import sys
import numpy as np
import cv2
import tempfile
import shutil
from datetime import datetime
import onnxruntime as ort

# ============================================================================
# CONFIGURATION - Modify these variables for manual testing
# ============================================================================

# Path to your RGB video file (.flv, .mp4, .avi, etc.)
# Example: r"C:\Users\Public\IhealApplications\localRecordings\01-15-2025\RGB\2025-01-15_10-30-45.flv"
VIDEO_FILE_PATH = r"C:\Users\Public\IhealApplications\localRecordings\2025_1112 I2CU_CART6\2025-11-25_16-06-38.flv"  # Set to your video file path, or None to use test data

# Output directory for processed results
# Example: r"C:\Users\Public\IhealApplications\localRecordings\01-15-2025\ProcessedOutputs"
OUTPUT_DIR = r"C:\Users\Public\IhealApplications\localRecordings\2025_1112 I2CU_CART6"  # Set to your output directory, or None to use default

# Whether to create test video if VIDEO_FILE_PATH is None
CREATE_TEST_DATA = False  # Set to False to skip test data creation

# ============================================================================

# Add backend to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ai.face_detection import FaceDetector
from ai.swin_inference import SwinInference
from ai.face_pipeline import process_video


def check_cuda_installation():
    """Check if CUDA toolkit and libraries are properly installed"""
    print("\n" + "="*60)
    print("CUDA Installation Check")
    print("="*60)
    
    # Check nvidia-smi
    print("\n1. Checking NVIDIA GPU...")
    try:
        import subprocess
        result = subprocess.run(['nvidia-smi'], capture_output=True, text=True, timeout=5)
        if result.returncode == 0:
            print("   ✅ nvidia-smi works - GPU is detected")
            # Extract CUDA version from nvidia-smi output
            lines = result.stdout.split('\n')
            for line in lines:
                if 'CUDA Version' in line:
                    print(f"   {line.strip()}")
        else:
            print("   ❌ nvidia-smi failed - GPU may not be available")
    except FileNotFoundError:
        print("   ❌ nvidia-smi not found - NVIDIA drivers may not be installed")
    except Exception as e:
        print(f"   ⚠️  Could not run nvidia-smi: {e}")
    
    # Check CUDA environment variables
    print("\n2. Checking CUDA Environment Variables...")
    cuda_path = os.environ.get('CUDA_PATH', None)
    cuda_path_v11 = os.environ.get('CUDA_PATH_V11_8', None)
    cuda_path_v12 = os.environ.get('CUDA_PATH_V12_0', None)
    
    if cuda_path:
        print(f"   ✅ CUDA_PATH: {cuda_path}")
        # Check if bin directory exists
        bin_path = os.path.join(cuda_path, 'bin')
        if os.path.exists(bin_path):
            print(f"   ✅ CUDA bin directory exists: {bin_path}")
            # Check for cudart DLL
            import glob
            cudart_dlls = glob.glob(os.path.join(bin_path, 'cudart64_*.dll'))
            if cudart_dlls:
                print(f"   ✅ Found CUDA runtime DLLs: {len(cudart_dlls)} file(s)")
                for dll in cudart_dlls[:3]:  # Show first 3
                    print(f"      - {os.path.basename(dll)}")
            else:
                print(f"   ⚠️  No cudart64_*.dll found in {bin_path}")
        else:
            print(f"   ⚠️  CUDA bin directory not found: {bin_path}")
    else:
        print("   ⚠️  CUDA_PATH not set")
    
    if cuda_path_v11:
        print(f"   CUDA_PATH_V11_8: {cuda_path_v11}")
    if cuda_path_v12:
        print(f"   CUDA_PATH_V12_0: {cuda_path_v12}")
    
    # Check system PATH for CUDA
    print("\n3. Checking System PATH for CUDA...")
    path_env = os.environ.get('PATH', '')
    cuda_in_path = False
    common_cuda_paths = [
        r'C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA',
        r'C:\Program Files (x86)\NVIDIA GPU Computing Toolkit\CUDA',
    ]
    
    for cuda_base in common_cuda_paths:
        if cuda_base in path_env:
            print(f"   ✅ Found CUDA in PATH: {cuda_base}")
            cuda_in_path = True
            # Try to find actual version
            if os.path.exists(cuda_base):
                versions = [d for d in os.listdir(cuda_base) if os.path.isdir(os.path.join(cuda_base, d)) and d.startswith('v')]
                if versions:
                    print(f"      Available versions: {', '.join(versions)}")
    
    if not cuda_in_path:
        print("   ⚠️  CUDA not found in system PATH")
        print("   💡 Tip: Add CUDA bin directory to PATH, e.g.:")
        print("      C:\\Program Files\\NVIDIA GPU Computing Toolkit\\CUDA\\v12.2\\bin")
    
    # Check for cuDNN
    print("\n4. Checking for cuDNN...")
    cudnn_found = False
    if cuda_path:
        cudnn_path = os.path.join(cuda_path, 'bin')
        if os.path.exists(cudnn_path):
            import glob
            cudnn_dlls = glob.glob(os.path.join(cudnn_path, 'cudnn64_*.dll'))
            if cudnn_dlls:
                print(f"   ✅ Found cuDNN DLLs: {len(cudnn_dlls)} file(s)")
                for dll in cudnn_dlls[:3]:
                    print(f"      - {os.path.basename(dll)}")
                cudnn_found = True
            else:
                print(f"   ⚠️  No cudnn64_*.dll found in {cudnn_path}")
    
    if not cudnn_found:
        print("   ⚠️  cuDNN not found")
        print("   💡 Tip: cuDNN is required for GPU acceleration")
        print("      Download from: https://developer.nvidia.com/cudnn")
        print("      Extract and copy DLLs to CUDA bin directory")
    
    return cuda_path is not None and cuda_in_path


def check_gpu_availability():
    """Check if GPU is available for ONNX Runtime"""
    print("\n" + "="*60)
    print("GPU Availability Check")
    print("="*60)
    
    # First check CUDA installation
    cuda_installed = check_cuda_installation()
    
    # Check which onnxruntime package is installed
    print("\n" + "="*60)
    print("ONNX Runtime Check")
    print("="*60)
    try:
        import onnxruntime
        print(f"ONNX Runtime version: {onnxruntime.__version__}")
        try:
            build_info = onnxruntime.get_build_info()
            print(f"Build info: {build_info}")
        except:
            pass
    except Exception as e:
        print(f"Could not get ONNX Runtime info: {e}")
    
    # Check which package is installed
    try:
        import subprocess
        result = subprocess.run(['pip', 'show', 'onnxruntime-gpu'], capture_output=True, text=True, timeout=5)
        if result.returncode == 0:
            print("✅ onnxruntime-gpu is installed")
        else:
            result = subprocess.run(['pip', 'show', 'onnxruntime'], capture_output=True, text=True, timeout=5)
            if result.returncode == 0:
                print("⚠️  onnxruntime (CPU) is installed, not onnxruntime-gpu")
                print("   💡 Install GPU version: pip uninstall onnxruntime && pip install onnxruntime-gpu")
    except:
        pass
    
    # Get available providers
    available_providers = ort.get_available_providers()
    print(f"\nAvailable ONNX Runtime providers: {available_providers}")
    
    # Check for CUDA
    has_cuda = 'CUDAExecutionProvider' in available_providers
    has_cpu = 'CPUExecutionProvider' in available_providers
    
    print(f"\nCUDA Execution Provider: {'✅ Available' if has_cuda else '❌ Not Available'}")
    print(f"CPU Execution Provider: {'✅ Available' if has_cpu else '❌ Not Available'}")
    
    if has_cuda and not cuda_installed:
        print("\n⚠️  CUDA provider is available but CUDA toolkit may not be properly configured")
        print("   This can cause fallback to CPU even though CUDA is listed")
    
    if has_cuda:
        print("\n✅ GPU acceleration is available!")
        try:
            # Try to create a simple session with CUDA
            current_dir = os.path.dirname(os.path.abspath(__file__))
            face_model_path = os.path.join(current_dir, 'ai', 'models', 'best_SN_dynamic_direct.onnx')
            swin_model_path = os.path.join(current_dir, 'ai', 'models', 'swin_transformer.onnx')
            
            # Test face detection model
            if os.path.exists(face_model_path):
                try:
                    test_session = ort.InferenceSession(
                        face_model_path,
                        providers=['CUDAExecutionProvider', 'CPUExecutionProvider']
                    )
                    active_providers = test_session.get_providers()
                    print(f"✅ Face detection model session created successfully")
                    print(f"   Active providers: {active_providers}")
                    
                    if 'CUDAExecutionProvider' in active_providers:
                        print("   ✅ GPU is being used for face detection!")
                    else:
                        print("   ⚠️  CUDA available but CPU is being used (fallback)")
                except Exception as e:
                    print(f"   ⚠️  Face detection model test failed: {e}")
            
            # Test Swin model
            if os.path.exists(swin_model_path):
                try:
                    test_session = ort.InferenceSession(
                        swin_model_path,
                        providers=['CUDAExecutionProvider', 'CPUExecutionProvider']
                    )
                    active_providers = test_session.get_providers()
                    print(f"✅ Swin AU detection model session created successfully")
                    print(f"   Active providers: {active_providers}")
                    
                    if 'CUDAExecutionProvider' in active_providers:
                        print("   ✅ GPU is being used for AU detection!")
                    else:
                        print("   ⚠️  CUDA available but CPU is being used (fallback)")
                except Exception as e:
                    print(f"   ⚠️  Swin model test failed: {e}")
            
            return True
        except Exception as e:
            print(f"❌ CUDA available but failed to create session: {e}")
            import traceback
            traceback.print_exc()
            return False
    else:
        print("\n❌ GPU acceleration is NOT available")
        print("\n   Troubleshooting steps:")
        print("   1. Check if you have onnxruntime-gpu installed:")
        print("      pip show onnxruntime-gpu")
        print("   2. If you have onnxruntime (CPU) installed, uninstall it first:")
        print("      pip uninstall onnxruntime")
        print("   3. Install onnxruntime-gpu:")
        print("      pip install onnxruntime-gpu")
        print("   4. Verify CUDA toolkit is installed:")
        print("      nvidia-smi  (should show GPU info)")
        print("   5. Check CUDA version compatibility:")
        print("      onnxruntime-gpu requires compatible CUDA/cuDNN versions")
        print("\n   Note: You may need to restart Python after installing onnxruntime-gpu")
        return False


def create_test_video(output_dir):
    """Create a test RGB video with a synthetic face"""
    print("\n" + "="*60)
    print("Creating Test RGB Video")
    print("="*60)
    
    # Create test video with timestamp
    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    test_video = os.path.join(output_dir, f"test_rgb_{timestamp}.mp4")
    os.makedirs(output_dir, exist_ok=True)
    
    print(f"Test video: {test_video}")
    
    # Video properties
    width, height = 640, 480
    fps = 10
    num_frames = 30  # 3 seconds at 10 fps
    
    # Create video writer
    fourcc = cv2.VideoWriter_fourcc(*'mp4v')
    out = cv2.VideoWriter(test_video, fourcc, fps, (width, height))
    
    for i in range(num_frames):
        # Create synthetic frame with a "face" (simple colored rectangle)
        frame = np.zeros((height, width, 3), dtype=np.uint8)
        frame.fill(128)  # Gray background
        
        # Draw a simple "face" in the center
        center_x, center_y = width // 2, height // 2
        face_size = 150
        
        # Face rectangle
        cv2.rectangle(frame, 
                     (center_x - face_size//2, center_y - face_size//2),
                     (center_x + face_size//2, center_y + face_size//2),
                     (200, 180, 150), -1)  # Skin color
        
        # Eyes
        eye_y = center_y - 30
        cv2.circle(frame, (center_x - 30, eye_y), 10, (0, 0, 0), -1)
        cv2.circle(frame, (center_x + 30, eye_y), 10, (0, 0, 0), -1)
        
        # Mouth
        cv2.ellipse(frame, (center_x, center_y + 30), (20, 10), 0, 0, 180, (0, 0, 0), 2)
        
        # Add some variation
        noise = np.random.randint(-10, 10, (height, width, 3), dtype=np.int16)
        frame = np.clip(frame.astype(np.int16) + noise, 0, 255).astype(np.uint8)
        
        out.write(frame)
    
    out.release()
    
    print(f"\n✅ Created test video: {test_video}")
    print(f"   Resolution: {width}x{height}, FPS: {fps}, Frames: {num_frames}")
    return test_video


def test_face_detector_gpu():
    """Test face detector with GPU"""
    print("\n" + "="*60)
    print("Testing Face Detector with GPU")
    print("="*60)
    
    # Get model path
    current_dir = os.path.dirname(os.path.abspath(__file__))
    model_path = os.path.join(current_dir, 'ai', 'models', 'best_SN_dynamic_direct.onnx')
    
    if not os.path.exists(model_path):
        print(f"❌ Model not found: {model_path}")
        return False
    
    try:
        # Initialize detector
        print(f"Loading model: {model_path}")
        detector = FaceDetector(yolo_model_path=model_path)
        
        # Check which provider is being used
        providers = detector.yolo_session.get_providers()
        print(f"\nActive execution providers: {providers}")
        
        if 'CUDAExecutionProvider' in providers:
            print("✅ GPU (CUDA) is being used!")
        elif 'CPUExecutionProvider' in providers:
            print("⚠️  CPU is being used (GPU not available or failed)")
        else:
            print(f"⚠️  Unknown provider: {providers}")
        
        # Create a test image with a face-like pattern
        print("\nCreating test image...")
        test_image = np.zeros((480, 640, 3), dtype=np.uint8)
        test_image.fill(128)  # Gray background
        
        # Draw a simple face pattern
        center_x, center_y = 320, 240
        cv2.rectangle(test_image, 
                     (center_x - 100, center_y - 100),
                     (center_x + 100, center_y + 100),
                     (200, 180, 150), -1)  # Face area
        
        # Test inference
        print("Running inference...")
        import time
        start_time = time.time()
        
        detections, confidences, landmarks = detector(test_image)
        
        inference_time = time.time() - start_time
        
        print(f"✅ Inference completed in {inference_time*1000:.2f}ms")
        print(f"   Detections: {len(detections)}")
        print(f"   Confidences: {len(confidences)}")
        print(f"   Landmarks: {len(landmarks)}")
        
        if len(detections) > 0:
            print(f"   First detection confidence: {confidences[0]:.2f}")
        
        return True
        
    except Exception as e:
        print(f"❌ Error testing face detector: {e}")
        import traceback
        traceback.print_exc()
        return False


def test_swin_inference_gpu():
    """Test Swin inference with GPU"""
    print("\n" + "="*60)
    print("Testing Swin AU Detection with GPU")
    print("="*60)
    
    # Get model path
    current_dir = os.path.dirname(os.path.abspath(__file__))
    model_path = os.path.join(current_dir, 'ai', 'models', 'swin_transformer.onnx')
    
    if not os.path.exists(model_path):
        print(f"❌ Model not found: {model_path}")
        return False
    
    try:
        # Initialize detector
        print(f"Loading model: {model_path}")
        detector = SwinInference(model_path=model_path, input_size=224)
        
        # Check which provider is being used
        providers = detector.session.get_providers()
        print(f"\nActive execution providers: {providers}")
        
        if 'CUDAExecutionProvider' in providers:
            print("✅ GPU (CUDA) is being used!")
        elif 'CPUExecutionProvider' in providers:
            print("⚠️  CPU is being used (GPU not available or failed)")
        else:
            print(f"⚠️  Unknown provider: {providers}")
        
        # Create a test image and landmarks
        print("\nCreating test image and landmarks...")
        test_image = np.random.randint(0, 255, (480, 640, 3), dtype=np.uint8)
        
        # Create dummy landmarks (5 points: left_eye, right_eye, nose, left_mouth, right_mouth)
        landmarks = np.array([
            [0.3, 0.4],  # left eye
            [0.7, 0.4],  # right eye
            [0.5, 0.5],  # nose
            [0.4, 0.6],  # left mouth
            [0.6, 0.6]  # right mouth
        ], dtype=np.float32)
        
        # Test inference
        print("Running inference...")
        import time
        start_time = time.time()
        
        au_labels = detector(test_image, landmarks)
        
        inference_time = time.time() - start_time
        
        print(f"✅ Inference completed in {inference_time*1000:.2f}ms")
        print(f"   AU labels: {len(au_labels)}")
        if len(au_labels) > 0:
            print(f"   First few AU values: {au_labels[:5]}")
        
        return True
        
    except Exception as e:
        print(f"❌ Error testing Swin inference: {e}")
        import traceback
        traceback.print_exc()
        return False


def test_rgb_pipeline_gpu():
    """Test full RGB pipeline with GPU"""
    print("\n" + "="*60)
    print("Testing Full RGB Pipeline with GPU")
    print("="*60)
    
    # Determine input video
    if VIDEO_FILE_PATH and os.path.exists(VIDEO_FILE_PATH):
        # Use provided video
        test_video = VIDEO_FILE_PATH
        print(f"Using provided video: {test_video}")
    elif CREATE_TEST_DATA:
        # Create test data
        print("Creating test video...")
        temp_dir = tempfile.mkdtemp()
        test_video = create_test_video(temp_dir)
        print(f"Created test video: {test_video}")
    else:
        print("❌ No video file provided and CREATE_TEST_DATA is False")
        print("   Please set VIDEO_FILE_PATH or set CREATE_TEST_DATA=True")
        return False
    
    # Determine output directory
    if OUTPUT_DIR:
        output_dir = OUTPUT_DIR
        os.makedirs(output_dir, exist_ok=True)
        print(f"Using provided output directory: {output_dir}")
    else:
        # Use default: same directory as video
        output_dir = os.path.dirname(os.path.abspath(test_video))
        print(f"Using default output directory: {output_dir}")
    
    try:
        # Verify input video exists
        if not os.path.exists(test_video):
            print(f"❌ Video file does not exist: {test_video}")
            return False
        
        # Check video can be opened
        cap = cv2.VideoCapture(test_video)
        if not cap.isOpened():
            print(f"❌ Cannot open video file: {test_video}")
            return False
        
        fps = int(cap.get(cv2.CAP_PROP_FPS))
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        cap.release()
        
        print(f"Video properties: {width}x{height}, {fps} FPS, {total_frames} frames")
        
        # Run pipeline
        print(f"\nRunning RGB pipeline...")
        print(f"Input video: {test_video}")
        print(f"Output directory: {output_dir}")
        
        import time
        start_time = time.time()
        
        result = process_video(
            video_file_path=test_video,
            output_dir=output_dir,
            save_video=False,
            delete_source=False,
            include_mesh_landmarks=True
        )
        
        processing_time = time.time() - start_time
        
        print(f"\n✅ Pipeline completed in {processing_time:.2f} seconds")
        print(f"   Output file: {result.get('output_data_file')}")
        print(f"   Frames processed: {result.get('frame_count', 0)}")
        print(f"   Faces detected: {result.get('faces_detected', 0)}")
        
        # Check output file
        output_file = result.get('output_data_file')
        if output_file and os.path.exists(output_file):
            file_size = os.path.getsize(output_file)
            print(f"   Output file size: {file_size / 1024:.2f} KB")
            
            # Read and display summary
            import json
            with open(output_file, 'r') as f:
                data = json.load(f)
                print(f"   Total frames: {data.get('total_frames', 0)}")
                print(f"   Frames analyzed: {data.get('frames_analyzed', 0)}")
                print(f"   Faces detected: {data.get('faces_detected', 0)}")
                if data.get('faces_detected', 0) > 0:
                    detection_rate = (data.get('faces_detected', 0) / data.get('total_frames', 1)) * 100
                    print(f"   Face detection rate: {detection_rate:.1f}%")
        
        return True
        
    except Exception as e:
        print(f"❌ Error testing RGB pipeline: {e}")
        import traceback
        traceback.print_exc()
        return False


def benchmark_gpu_vs_cpu():
    """Benchmark GPU vs CPU performance (if both available)"""
    print("\n" + "="*60)
    print("GPU vs CPU Performance Benchmark")
    print("="*60)
    
    current_dir = os.path.dirname(os.path.abspath(__file__))
    face_model_path = os.path.join(current_dir, 'ai', 'models', 'best_SN_dynamic_direct.onnx')
    swin_model_path = os.path.join(current_dir, 'ai', 'models', 'swin_transformer.onnx')
    
    if not os.path.exists(face_model_path):
        print(f"❌ Face model not found: {face_model_path}")
        return
    
    # Create test image
    test_image = np.random.randint(0, 255, (480, 640, 3), dtype=np.uint8)
    num_iterations = 10
    
    # Test CPU for face detection
    print("\nTesting CPU performance (Face Detection)...")
    try:
        cpu_session = ort.InferenceSession(face_model_path, providers=['CPUExecutionProvider'])
        cpu_detector = FaceDetector(yolo_model_path=face_model_path)
        cpu_detector.yolo_session = cpu_session
        
        import time
        start_time = time.time()
        for _ in range(num_iterations):
            cpu_detector(test_image)
        cpu_time_face = (time.time() - start_time) / num_iterations
        
        print(f"✅ CPU average inference time (face): {cpu_time_face*1000:.2f}ms")
    except Exception as e:
        print(f"❌ CPU test failed: {e}")
        cpu_time_face = None
    
    # Test GPU for face detection
    print("\nTesting GPU performance (Face Detection)...")
    try:
        gpu_session = ort.InferenceSession(
            face_model_path,
            providers=['CUDAExecutionProvider', 'CPUExecutionProvider']
        )
        gpu_detector = FaceDetector(yolo_model_path=face_model_path)
        gpu_detector.yolo_session = gpu_session
        
        # Warm up
        for _ in range(3):
            gpu_detector(test_image)
        
        import time
        start_time = time.time()
        for _ in range(num_iterations):
            gpu_detector(test_image)
        gpu_time_face = (time.time() - start_time) / num_iterations
        
        print(f"✅ GPU average inference time (face): {gpu_time_face*1000:.2f}ms")
        
        if cpu_time_face:
            speedup = cpu_time_face / gpu_time_face
            print(f"\n🚀 GPU Speedup (Face Detection): {speedup:.2f}x faster than CPU")
        
    except Exception as e:
        print(f"❌ GPU test failed: {e}")
        import traceback
        traceback.print_exc()
    
    # Test Swin model if available
    if os.path.exists(swin_model_path):
        print("\nTesting CPU performance (AU Detection)...")
        try:
            cpu_session = ort.InferenceSession(swin_model_path, providers=['CPUExecutionProvider'])
            cpu_detector = SwinInference(model_path=swin_model_path, input_size=224)
            cpu_detector.session = cpu_session
            
            # Create dummy landmarks
            landmarks = np.array([[0.3, 0.4], [0.7, 0.4], [0.5, 0.5], [0.4, 0.6], [0.6, 0.6]], dtype=np.float32)
            
            import time
            start_time = time.time()
            for _ in range(num_iterations):
                cpu_detector(test_image, landmarks)
            cpu_time_au = (time.time() - start_time) / num_iterations
            
            print(f"✅ CPU average inference time (AU): {cpu_time_au*1000:.2f}ms")
        except Exception as e:
            print(f"❌ CPU AU test failed: {e}")
            cpu_time_au = None
        
        print("\nTesting GPU performance (AU Detection)...")
        try:
            gpu_session = ort.InferenceSession(
                swin_model_path,
                providers=['CUDAExecutionProvider', 'CPUExecutionProvider']
            )
            gpu_detector = SwinInference(model_path=swin_model_path, input_size=224)
            gpu_detector.session = gpu_session
            
            # Warm up
            for _ in range(3):
                gpu_detector(test_image, landmarks)
            
            import time
            start_time = time.time()
            for _ in range(num_iterations):
                gpu_detector(test_image, landmarks)
            gpu_time_au = (time.time() - start_time) / num_iterations
            
            print(f"✅ GPU average inference time (AU): {gpu_time_au*1000:.2f}ms")
            
            if cpu_time_au:
                speedup = cpu_time_au / gpu_time_au
                print(f"\n🚀 GPU Speedup (AU Detection): {speedup:.2f}x faster than CPU")
            
        except Exception as e:
            print(f"❌ GPU AU test failed: {e}")
            import traceback
            traceback.print_exc()


def main():
    """Run all GPU tests"""
    print("\n" + "="*60)
    print("RGB Pipeline GPU Test Suite")
    print("="*60)
    print(f"Test started at: {datetime.now().isoformat()}")
    
    # Display configuration
    print("\n" + "="*60)
    print("CONFIGURATION")
    print("="*60)
    if VIDEO_FILE_PATH:
        print(f"Video File: {VIDEO_FILE_PATH}")
        print(f"  Exists: {'✅ Yes' if os.path.exists(VIDEO_FILE_PATH) else '❌ No'}")
    else:
        print(f"Video File: Not set (will use test data if CREATE_TEST_DATA=True)")
    if OUTPUT_DIR:
        print(f"Output Directory: {OUTPUT_DIR}")
    else:
        print(f"Output Directory: Not set (will use default)")
    print(f"Create Test Data: {CREATE_TEST_DATA}")
    print("="*60)
    
    results = {}
    
    # Test 1: Check GPU availability
    results['gpu_available'] = check_gpu_availability()
    
    if not results['gpu_available']:
        print("\n⚠️  GPU not available. Some tests will be skipped.")
        print("   Continuing with CPU tests...")
    
    # Test 2: Test face detector
    results['face_detector_test'] = test_face_detector_gpu()
    
    # Test 3: Test Swin inference
    results['swin_test'] = test_swin_inference_gpu()
    
    # Test 4: Test full pipeline
    results['pipeline_test'] = test_rgb_pipeline_gpu()
    
    # Test 5: Benchmark (if GPU available)
    if results['gpu_available']:
        try:
            benchmark_gpu_vs_cpu()
            results['benchmark'] = True
        except Exception as e:
            print(f"\n⚠️  Benchmark failed: {e}")
            results['benchmark'] = False
    
    # Summary
    print("\n" + "="*60)
    print("TEST SUMMARY")
    print("="*60)
    print(f"GPU Available:        {'✅ YES' if results.get('gpu_available') else '❌ NO'}")
    print(f"Face Detector Test:    {'✅ PASS' if results.get('face_detector_test') else '❌ FAIL'}")
    print(f"Swin Inference Test:  {'✅ PASS' if results.get('swin_test') else '❌ FAIL'}")
    print(f"Pipeline Test:         {'✅ PASS' if results.get('pipeline_test') else '❌ FAIL'}")
    if 'benchmark' in results:
        print(f"Benchmark:             {'✅ PASS' if results.get('benchmark') else '❌ FAIL'}")
    
    print("\n" + "="*60)
    if all(v for k, v in results.items() if k != 'benchmark'):
        print("✅ ALL TESTS PASSED!")
    else:
        print("⚠️  SOME TESTS FAILED OR WARNINGS")
    print("="*60)
    print(f"Test completed at: {datetime.now().isoformat()}\n")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\n⚠️  Test interrupted by user")
    except Exception as e:
        print(f"\n\n❌ Unexpected error: {e}")
        import traceback
        traceback.print_exc()

