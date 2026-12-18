import cv2
import numpy as np
import os
import onnxruntime as ort
import threading
from utils.ai_utils import FaceAlign
from utils.memory_utils import release_runtime_memory

labels = np.array([1,2,4,5,6,7,9,10,12,14,15,17,20,23,24,25,26])
AU_DESCRIPTION = {
                    'AU1' : 'Inner Brow Raiser',
                    'AU2' : 'Outer Brow Raiser',
                    'AU4' : 'Brow Lowerer',
                    'AU5' : 'Upper Lid Raiser',
                    'AU6' : 'Cheek Raiser',
                    'AU7' : 'Lid Tightener',
                    'AU9' : 'Nose Wrinkler',
                    'AU10' : 'Upper Lip Raiser',
                    'AU12' : 'Lip Corner Puller',
                    'AU14' : 'Dimpler',
                    'AU15' : 'Lip Corner Depressor',
                    'AU17' : 'Chin Raiser',
                    'AU20' : 'Lip Stretcher',
                    'AU23' : 'Lip Tightener',
                    'AU24' : 'Lip Pressor',
                    'AU25' : 'Lips Part',
                    'AU26' : 'Jaw Drop',
                    'AU27' : 'Mouth Stretch',
                    'AU43' : 'Eyes Closed'
                 }

class SwinInference():
    _session_cache = {}
    _cache_lock = threading.Lock()

    def __init__(self, model_path, input_size=224):

        self.input_size = input_size
        # Configure CUDA provider options to avoid stream capture issues
        cuda_provider_options = {
            'enable_cuda_graph': '0',  # Disable CUDA graph optimization to avoid stream capture errors
            'tunable_op_enable': '0',  # Disable tunable ops for stability
        }
        # Try GPU first, fall back to CPU
        providers = [
            ('CUDAExecutionProvider', cuda_provider_options),
            'CPUExecutionProvider'
        ]
        cpu_only_providers = ['CPUExecutionProvider']

        # Reuse sessions across tasks to reduce memory churn and model reload overhead.
        with self._cache_lock:
            cached_gpu = self._session_cache.get((model_path, "gpu_fallback"))
            cached_cpu = self._session_cache.get((model_path, "cpu"))

        if cached_gpu is not None:
            self.session = cached_gpu
        else:
            gpu_err = None
            try:
                self.session = ort.InferenceSession(model_path, providers=providers)
                with self._cache_lock:
                    self._session_cache[(model_path, "gpu_fallback")] = self.session
            except Exception as e:
                # Handle GPU/allocator failures gracefully by falling back to CPU.
                # Typical message: "[ONNXRuntimeError] ... Load model ... failed:bad allocation"
                gpu_err = e
                print(f"[SwinInference] GPU model load failed, retrying on CPU: {e}")
                try:
                    if cached_cpu is not None:
                        self.session = cached_cpu
                    else:
                        self.session = ort.InferenceSession(
                            model_path, providers=cpu_only_providers
                        )
                        with self._cache_lock:
                            self._session_cache[(model_path, "cpu")] = self.session
                except Exception as e_cpu:
                    from utils.send_email import notify_error_alert

                    notify_error_alert(
                        error_title="ONNX Runtime error (Swin AU model)",
                        error_details=(
                            f"GPU load failed: {gpu_err}\nCPU load failed: {e_cpu}"
                        ),
                        action_hint=(
                            "Verify the .onnx file, ONNX Runtime / CUDA build, "
                            "and available RAM/VRAM."
                        ),
                        messages=[f"model_path={model_path}"],
                        component="swin_inference",
                    )
                    raise
        
        active_providers = self.session.get_providers()
        if 'CUDAExecutionProvider' in active_providers:
            print(f"[SwinInference] Using GPU (CUDA) for AU detection")
        elif 'CPUExecutionProvider' in active_providers:
            print(f"[SwinInference] Using CPU for AU detection")
        else:
            print(f"[SwinInference] Using providers: {active_providers}")
        self.input_name = self.session.get_inputs()[0].name
        self.output_name = self.session.get_outputs()[0].name
        self.aligner = FaceAlign(img_size=input_size,enlarge=2.9)

    def preprocess(self, frame,landmarks):
        crop_aligned_face = self.aligner(frame, landmarks)
        crop_aligned_face = (crop_aligned_face/127.5 - 1.0).astype(np.float32)  # Normalize to [-1, 1]
        crop_aligned_face = np.transpose(crop_aligned_face, [2, 0, 1])
        crop_aligned_face = np.expand_dims(crop_aligned_face, axis=0)
        crop_aligned_face = crop_aligned_face.astype(np.float32)
        return crop_aligned_face
    
    def inference(self,face_img):
        logits = self.session.run([self.output_name], {self.input_name: face_img})
        logits = np.array(logits[0]).squeeze()
        logits = 1/(1+np.exp(-logits))  # Sigmoid activation
        val=[float(value) for value in logits]
        # AU labels are now in range [0, 1] instead of [0, 100]
        return val

    def __call__(self, img, landmarks):
        input_tensor = self.preprocess(img, landmarks)
        preds = self.inference(input_tensor)
        return preds  # Return the predictions for the single input image

    def close(self):
        # Session may be shared via cache, so only release local references here.
        self.session = None
        self.input_name = None
        self.output_name = None
        self.aligner = None
        release_runtime_memory()

    @classmethod
    def clear_session_cache(cls):
        with cls._cache_lock:
            cached_sessions = list(cls._session_cache.values())
            cls._session_cache.clear()

        for session in cached_sessions:
            try:
                del session
            except Exception:
                pass

        release_runtime_memory()