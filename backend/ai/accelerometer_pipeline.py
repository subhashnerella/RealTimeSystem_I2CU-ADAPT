"""
Accelerometer data processing pipeline for sleep/wake prediction
Processes accelerometer CSV files using ONNX models
"""

import os
import json
import logging
import pickle
import numpy as np
import pandas as pd
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple, Union
from pathlib import Path
import onnxruntime as ort
from scipy.fft import rfft, rfftfreq
from scipy import signal
import cv2
from utils.memory_utils import close_onnx_session, release_runtime_memory

# Set up logging
logger = logging.getLogger(__name__)


def create_spectrogram(accel_df: pd.DataFrame, fs=20, img_size=(224, 224)) -> np.ndarray:
    """
    Create spectrogram image from accelerometer data
    
    Args:
        accel_df: DataFrame with columns ['x', 'y', 'z']
        fs: Sampling frequency (default: 20 Hz)
        img_size: Output image size (default: 224x224)
    
    Returns:
        Spectrogram image as numpy array of shape (img_size[0], img_size[1], 3)
    """
    # Calculate vector magnitude
    signal_data = np.sqrt(accel_df['x']**2 + accel_df['y']**2 + accel_df['z']**2).values.astype(np.float32)
    
    if len(signal_data) < 64:
        # Pad if signal is too short
        signal_data = np.pad(signal_data, (0, max(0, 64 - len(signal_data))), mode='constant')
    
    # Generate spectrogram
    _, _, Sxx = signal.spectrogram(
        signal_data,
        fs=fs,
        nperseg=64,
        noverlap=32,
        scaling='spectrum'
    )
    
    # Log scale and normalize
    Sxx_log = 10 * np.log10(Sxx + 1e-10)
    normalized = cv2.normalize(Sxx_log, None, 0, 255, cv2.NORM_MINMAX, dtype=cv2.CV_8U)
    
    # Apply colormap
    color_mapped = cv2.applyColorMap(normalized, cv2.COLORMAP_VIRIDIS)
    
    # Resize to target size
    resized = cv2.resize(color_mapped, img_size, interpolation=cv2.INTER_LANCZOS4)
    
    return resized


def extract_features(accel_df: pd.DataFrame, window_size: int = 60, step_size: int = 30) -> np.ndarray:
    """
    Extract features from accelerometer data
    
    Args:
        accel_df: DataFrame with columns ['timestamp', 'x', 'y', 'z']
        window_size: Window size in seconds (default: 60)
        step_size: Step size in seconds (default: 30)
    
    Returns:
        Feature array of shape (n_windows, 5) with features: mean_vm, std_vm, mean_angle, std_angle, df
    """
    # Calculate vector magnitude
    accel_df = accel_df.copy()
    accel_df['VM'] = np.sqrt(accel_df['x']**2 + accel_df['y']**2 + accel_df['z']**2)
    
    # Calculate angle
    with np.errstate(invalid='ignore'):
        accel_df['angle'] = np.rad2deg(np.arcsin(accel_df['x'] / accel_df['VM']))
    
    accel_df = accel_df.set_index('timestamp')
    
    # Generate windows
    start_time = accel_df.index[0]
    end_time = accel_df.index[-1]
    window_ranges = pd.date_range(start=start_time, end=end_time, freq=f"{step_size}s")
    
    features = []
    
    for current_start in window_ranges:
        current_end = current_start + pd.Timedelta(seconds=window_size)
        window_data = accel_df.loc[current_start:current_end]
        
        if not window_data.empty:
            mean_vm = window_data['VM'].mean()
            std_vm = window_data['VM'].std()
            mean_angle = window_data['angle'].mean()
            std_angle = window_data['angle'].std()
            
            # Frequency domain features
            signal_data = window_data['VM'].values
            if len(signal_data) >= 2 and not np.all(signal_data == signal_data[0]):
                signal_data = signal_data - np.mean(signal_data)
                fs = 1.0 / 0.1  # 10 Hz sampling rate
                yf = rfft(signal_data)
                xf = rfftfreq(len(signal_data), 1 / fs)
                yf[0] = 0
                dominant_frequency_index = int(np.argmax(np.abs(yf)))
                df_value = float(xf[dominant_frequency_index])
            else:
                df_value = -1
            
            features.append([mean_vm, std_vm, mean_angle, std_angle, df_value])
        else:
            features.append([-1, -1, -1, -1, -1])
    
    return np.array(features, dtype=np.float32)


class AccelerometerProcessor:
    """
    Processor for accelerometer data with ONNX model inference
    """
    
    def __init__(
        self, 
        model_path: Optional[str] = None,
        scaler_path: Optional[str] = None
    ):
        """
        Initialize accelerometer processor
        
        Args:
            model_path: Path to ONNX model file (e.g., melon.onnx)
            scaler_path: Path to pickled scaler file
        """
        self.scaler = None
        self.session = None
        
        # Default paths relative to this file
        if model_path is None:
            model_path = os.path.join(os.path.dirname(__file__), 'models', 'melon.onnx')
        
        if scaler_path is None:
            scaler_path = os.path.join(os.path.dirname(__file__), 'models', 'scaler.pkl')
        
        # Load scaler
        if os.path.exists(scaler_path):
            try:
                with open(scaler_path, 'rb') as f:
                    self.scaler = pickle.load(f)
                logger.info(f"Loaded scaler from {scaler_path}")
            except Exception as e:
                logger.warning(f"Could not load scaler from {scaler_path}: {e}")
        else:
            logger.warning(f"Scaler not found at {scaler_path}, will skip normalization")
        
        # Load ONNX model
        if os.path.exists(model_path):
            try:
                # Create inference session with CUDA provider if available
                providers = ['CUDAExecutionProvider', 'CPUExecutionProvider']
                self.session = ort.InferenceSession(model_path, providers=providers)
                
                # Log model info
                input_info = self.session.get_inputs()[0]
                output_info = self.session.get_outputs()[0]
                logger.info(f"Loaded ONNX model from {model_path}")
                logger.info(f"Model input: {input_info.name}, shape: {input_info.shape}")
                logger.info(f"Model output: {output_info.name}, shape: {output_info.shape}")
                logger.info(f"Using providers: {self.session.get_providers()}")
            except Exception as e:
                logger.error(f"Could not load ONNX model from {model_path}: {e}")
                from utils.send_email import notify_error_alert

                notify_error_alert(
                    error_title="ONNX Runtime error (accelerometer model)",
                    error_details=str(e),
                    action_hint=(
                        "Verify accelerometer ONNX model path, "
                        "onnxruntime-gpu/CPU install, and CUDA if using GPU."
                    ),
                    messages=[f"model_path={model_path}"],
                    component="accelerometer_pipeline",
                )
                raise
        else:
            logger.error(f"Model not found at {model_path}")
            raise FileNotFoundError(f"Model file not found: {model_path}")
    
    def predict(
        self, 
        features: np.ndarray, 
        spectrogram: np.ndarray
    ) -> Tuple[np.ndarray, np.ndarray]:
        """
        Run inference on preprocessed features and spectrogram
        
        Args:
            features: Sequential features array of shape (1440, 5)
            spectrogram: Spectrogram image array of shape (224, 224, 3)
        
        Returns:
            Tuple of (predictions, probabilities)
        """
        if self.session is None:
            raise RuntimeError("Model not loaded")
        
        # Get input names
        input_names = [inp.name for inp in self.session.get_inputs()]
        
        # Prepare time series features: (1, 1440, 5)
        features_input = np.expand_dims(features, axis=0).astype(np.float32)
        
        # Prepare spectrogram image: (1, 3, 224, 224)
        # Convert from BGR to RGB and normalize
        spec_rgb = cv2.cvtColor(spectrogram, cv2.COLOR_BGR2RGB)
        spec_normalized = spec_rgb.astype(np.float32) / 255.0
        
        # Apply ImageNet normalization (same as training)
        mean = np.array([0.485, 0.456, 0.406], dtype=np.float32).reshape(1, 1, 3)
        std = np.array([0.229, 0.224, 0.225], dtype=np.float32).reshape(1, 1, 3)
        spec_normalized = (spec_normalized - mean) / std
        
        # Convert to NCHW format and add batch dimension: (1, 3, 224, 224)
        spec_input = np.transpose(spec_normalized, (2, 0, 1))
        spec_input = np.expand_dims(spec_input, axis=0).astype(np.float32)
        
        # Create input dictionary
        input_dict = {
            input_names[0]: features_input,
            input_names[1]: spec_input
        }
        
        # Run inference
        outputs = self.session.run(None, input_dict)
        
        # Parse output
        output = outputs[0]
        
        # Apply softmax if needed (if output is logits)
        if output.max() > 1.0 or output.min() < 0.0:
            # Likely logits, apply softmax
            exp_output = np.exp(output - np.max(output, axis=-1, keepdims=True))
            probabilities = exp_output / np.sum(exp_output, axis=-1, keepdims=True)
        else:
            probabilities = output
        
        # Get predictions
        predictions = np.argmax(probabilities, axis=-1)
        
        return predictions, probabilities

    def close(self):
        close_onnx_session(self, attr_name="session")
        self.scaler = None


def process_accelerometer_file(
    accel_file_path: str,
    output_dir: Optional[str] = None
) -> Dict[str, any]:
    """
    Process accelerometer CSV file and generate predictions
    
    Args:
        accel_file_path: Path to accelerometer CSV file
        output_dir: Output directory for results (defaults to same as input file)
    
    Returns:
        Dictionary with processing results including predictions and output paths
    """
    # Fixed parameters
    model_path = None  # Use default
    scaler_path = None  # Use default
    window_duration_hours = 12
    logger.info(f"Processing accelerometer file: {accel_file_path}")
    
    # Validate input file
    if not os.path.exists(accel_file_path):
        raise FileNotFoundError(f"Accelerometer file not found: {accel_file_path}")
    
    # Setup output directory
    if output_dir is None:
        output_dir = os.path.dirname(accel_file_path)
    os.makedirs(output_dir, exist_ok=True)
    
    processor = None
    accel_df = None
    all_predictions = []
    all_probabilities = []
    window_info = []

    try:
        # Initialize processor
        processor = AccelerometerProcessor(
            model_path=model_path,
            scaler_path=scaler_path
        )
        
        # Read accelerometer data
        logger.info("Reading accelerometer data...")
        accel_df = pd.read_csv(accel_file_path)
    
        # Filter for ankle location if available
        if 'location' in accel_df.columns:
            ankle_data = accel_df[accel_df['location'] == 'ankle']
            if not ankle_data.empty:
                accel_df = ankle_data
                logger.info("Filtered data for ankle location")
    
        # Parse timestamps
        accel_df['timestamp'] = pd.to_datetime(accel_df['timestamp'])
    
        # Get time range
        start_time = accel_df['timestamp'].min()
        end_time = accel_df['timestamp'].max()
        total_duration = (end_time - start_time).total_seconds() / 3600  # hours
    
        logger.info(f"Data range: {start_time} to {end_time} ({total_duration:.2f} hours)")
    
        # Split into windows
        window_duration = timedelta(hours=window_duration_hours)
        windows = []
        current_start = start_time
    
        while current_start < end_time:
            current_end = min(current_start + window_duration, end_time)
            windows.append((current_start, current_end))
            current_start = current_end
    
        logger.info(f"Processing {len(windows)} windows of {window_duration_hours}h each")
    
        # Process each window
        for i, (window_start, window_end) in enumerate(windows):
            logger.info(f"Processing window {i+1}/{len(windows)}: {window_start} to {window_end}")
        
            # Extract data for this window
            mask = (accel_df['timestamp'] >= window_start) & (accel_df['timestamp'] <= window_end)
            window_df = accel_df[mask][['timestamp', 'x', 'y', 'z']].copy()
        
            # Extract features
            if not window_df.empty:
                features = extract_features(window_df)
            
                # Pad or truncate to 1440 windows (12 hours at 30-second step)
                num_features = features.shape[0]
                if num_features >= 1440:
                    features = features[:1440]
                else:
                    pad_rows = 1440 - num_features
                    features = np.vstack([features, np.zeros((pad_rows, 5), dtype=np.float32)])
            
                # Normalize with scaler if available
                if processor.scaler is not None:
                    try:
                        features = features.reshape(-1, 5)
                        features = processor.scaler.transform(features)
                        features = features.reshape(1440, 5)
                    except:
                        pass  # Skip normalization if it fails
            
                # Generate spectrogram
                spectrogram = create_spectrogram(window_df[['x', 'y', 'z']])
            else:
                # Empty window - use zeros
                features = np.zeros((1440, 5), dtype=np.float32)
                spectrogram = np.zeros((224, 224, 3), dtype=np.uint8)
        
            # Run inference (requires both features and spectrogram)
            predictions, probabilities = processor.predict(features, spectrogram)
        
            # Store results
            all_predictions.append(predictions[0])  # Remove batch dimension
            all_probabilities.append(probabilities[0])
        
            window_info.append({
                'window_index': i,
                'start_time': window_start.isoformat(),
                'end_time': window_end.isoformat(),
                'prediction': int(predictions[0]),
                'probabilities': probabilities[0].tolist(),
                'confidence': float(probabilities[0].max())
            })
        
        # Save results
        base_name = os.path.splitext(os.path.basename(accel_file_path))[0]
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        
        # Save predictions JSON
        output_json_path = os.path.join(output_dir, f"{base_name}_predictions_{timestamp}.json")
        results = {
            'input_file': accel_file_path,
            'processed_at': datetime.now().isoformat(),
            'total_duration_hours': total_duration,
            'window_duration_hours': window_duration_hours,
            'num_windows': len(windows),
            'windows': window_info,
            'model_info': {
                'model_path': model_path
            }
        }
        
        with open(output_json_path, 'w') as f:
            json.dump(results, f, indent=2)
        
        logger.info(f"Saved predictions to {output_json_path}")
        
        # Save predictions array
        predictions_npy_path = os.path.join(output_dir, f"{base_name}_predictions_{timestamp}.npy")
        np.save(predictions_npy_path, np.array(all_predictions))
        
        # Save probabilities array
        probabilities_npy_path = os.path.join(output_dir, f"{base_name}_probabilities_{timestamp}.npy")
        np.save(probabilities_npy_path, np.array(all_probabilities))
        
        logger.info("Processing complete!")
        
        # Upload predictions to MongoDB (inference-only mode deletes the JSON only once this succeeded)
        mongodb_saved = False
        try:
            from utils.mongodb import save_accelerometer_predictions, get_mongodb_config
            
            config = get_mongodb_config()
            if config.get('enabled', False):
                logger.info("Uploading accelerometer predictions to MongoDB...")
                success = save_accelerometer_predictions(output_json_path)
                mongodb_saved = bool(success)
                if success:
                    logger.info("Successfully uploaded predictions to MongoDB")
                else:
                    logger.warning("Failed to upload predictions to MongoDB")
            else:
                logger.info("MongoDB is disabled, skipping upload")
        except Exception as e:
            logger.error(f"Error uploading to MongoDB: {e}")
        
        return {
            'success': True,
            'output_data_file': output_json_path,
            'predictions_array': predictions_npy_path,
            'probabilities_array': probabilities_npy_path,
            'num_windows': len(windows),
            'mongodb_saved': mongodb_saved,
        }
    finally:
        if processor is not None:
            try:
                processor.close()
            except Exception:
                pass
        processor = None
        accel_df = None
        all_predictions = None
        all_probabilities = None
        window_info = None
        release_runtime_memory()





