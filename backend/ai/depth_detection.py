import onnxruntime as ort
import time
from utils.ai_utils import LetterBox, nms, xywh2xyxy, draw_detections
from matplotlib import pyplot as plt
import numpy as np
import cv2
from utils.memory_utils import close_onnx_session


id_to_class_mapping = {
    0: "Lying in Bed",
    1: "Standing",
    2: "Sitting in Bed",
    3: "sitting in Chair",
    4: "Assisted Mobility",
}

class DepthDetector():
    def __init__(self, yolo_model_path ):
        self.yolo_model_path = yolo_model_path
        # Configure CUDA provider options for better runtime stability on constrained GPUs.
        cuda_provider_options = {
            'enable_cuda_graph': '0',
            'tunable_op_enable': '0',
        }
        providers = [
            ('CUDAExecutionProvider', cuda_provider_options),
            'CPUExecutionProvider',
        ]
        try:
            self.yolo_session = ort.InferenceSession(yolo_model_path, providers=providers)
        except Exception as e_gpu:
            try:
                self.yolo_session = ort.InferenceSession(
                    yolo_model_path, providers=['CPUExecutionProvider']
                )
            except Exception as e_cpu:
                from utils.send_email import notify_error_alert

                notify_error_alert(
                    error_title="ONNX Runtime error (depth YOLO)",
                    error_details=(
                        f"GPU load failed: {e_gpu}\nCPU load failed: {e_cpu}"
                    ),
                    action_hint=(
                        "Verify depth YOLO ONNX weights, ONNX Runtime, and CUDA."
                    ),
                    messages=[f"model_path={yolo_model_path}"],
                    component="depth_detection",
                )
                raise
        active_providers = self.yolo_session.get_providers()
        if 'CUDAExecutionProvider' in active_providers:
            print(f"[DepthDetector] Using GPU (CUDA) for depth detection")
        elif 'CPUExecutionProvider' in active_providers:
            print(f"[DepthDetector] Using CPU for depth detection")
        else:
            print(f"[DepthDetector] Using providers: {active_providers}")
        self.yolo_input_name = self.yolo_session.get_inputs()[0].name
        self.yolo_output_names = [output.name for output in self.yolo_session.get_outputs()]
        self.letterbox = LetterBox(new_shape=(640, 640), center=True, stride=32)
        self.nc = 1  # number of classes
        
        self.conf_threshold = 0.25
    
    @staticmethod
    def is_oom_error(error: Exception) -> bool:
        msg = str(error).lower()
        return (
            "out of memory" in msg
            or "cuda failure 2" in msg
            or "cudamalloc" in msg
        )
    
    def switch_to_cpu(self) -> bool:
        try:
            self.yolo_session = ort.InferenceSession(
                self.yolo_model_path, providers=['CPUExecutionProvider']
            )
            self.yolo_input_name = self.yolo_session.get_inputs()[0].name
            self.yolo_output_names = [output.name for output in self.yolo_session.get_outputs()]
            print("[DepthDetector] Switched to CPU provider after CUDA OOM.")
            return True
        except Exception as e:
            print(f"[DepthDetector] Failed to switch to CPU provider: {e}")
            return False
    
    def get_inference_method(self) -> str:
        try:
            active_providers = self.yolo_session.get_providers()
            if 'CUDAExecutionProvider' in active_providers:
                return "GPU"
            if 'CPUExecutionProvider' in active_providers:
                return "CPU"
            return ",".join(active_providers) if active_providers else "UNKNOWN"
        except Exception:
            return "UNKNOWN"

    def preprocess(self, frames):
        """
        Preprocess single frame or batch of frames.
        frames: single image (H, W, C) or list of images
        Returns: batched tensor (B, C, H, W)
        """
        # Handle single frame
        if not isinstance(frames, list):
            frames = [frames]
        
        batch = []
        for frame in frames:
            img = self.letterbox(frame)
            img = img.astype(np.float32) / img.max()
            # img = np.stack((img,)*3, axis=-1)
            img = img[:, :, ::-1].transpose(2, 0, 1)  # BGR to RGB, to 3x416x416
            img = np.ascontiguousarray(img, dtype=np.float32)
            batch.append(img)
        
        return np.stack(batch, axis=0)
        
    def postprocess(self, outputs):
        """
        Postprocess outputs for batch of images.
        Returns: list of (boxes, confidences, classes) for each image in batch
        """
        predictions = outputs[0]  # Shape: (B, N, 6) where B is batch size
        batch_results = []
        
        for prediction in predictions:  # Iterate over each image in batch
            # Filter by confidence threshold
            filtered = prediction[prediction[:, 4] > self.conf_threshold]
            
            boxes, confidences, classes = [], [], []
            if filtered.size > 0:
                class_ids = filtered[:, 5].astype(int)
                classes = [id_to_class_mapping[class_id] for class_id in class_ids]
                boxes = filtered[:, :4].tolist()
                confidences = filtered[:, 4].tolist()
            
            batch_results.append((boxes, confidences, classes))
        
        return batch_results

        
        
    def __call__(self, frames):
        """
        Process single frame or batch of frames.
        frames: single image (H, W, C) or list of images
        Returns: list of (boxes, confidences, classes) for each image
                 If single image passed, returns list with one element
        """
        input_tensor = self.preprocess(frames)
        outputs = self.yolo_session.run(self.yolo_output_names, {self.yolo_input_name: input_tensor})
        batch_results = self.postprocess(outputs)
        return batch_results

    def close(self):
        close_onnx_session(self, attr_name="yolo_session")
        self.yolo_input_name = None
        self.yolo_output_names = None
        self.letterbox = None