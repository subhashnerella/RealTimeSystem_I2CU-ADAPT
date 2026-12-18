import numpy as np
import onnxruntime as ort
from utils.ai_utils import LetterBox, nms, xywh2xyxy
from utils.memory_utils import close_onnx_session


class FaceDetector():
    def __init__(self, yolo_model_path ):
        # Configure CUDA provider options to avoid stream capture issues
        cuda_provider_options = {
            'enable_cuda_graph': '0',  # Disable CUDA graph optimization to avoid stream capture errors
            'tunable_op_enable': '0',  # Disable tunable ops for stability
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
                    error_title="ONNX Runtime error (RGB face detection)",
                    error_details=(
                        f"GPU load failed: {e_gpu}\nCPU load failed: {e_cpu}"
                    ),
                    action_hint=(
                        "Verify YOLO ONNX weights, onnxruntime-gpu vs CPU, and CUDA."
                    ),
                    messages=[f"model_path={yolo_model_path}"],
                    component="face_detection",
                )
                raise
        active_providers = self.yolo_session.get_providers()
        if 'CUDAExecutionProvider' in active_providers:
            print(f"[FaceDetector] Using GPU (CUDA) for face detection")
        elif 'CPUExecutionProvider' in active_providers:
            print(f"[FaceDetector] Using CPU for face detection")
        else:
            print(f"[FaceDetector] Using providers: {active_providers}")
        self.yolo_input_name = self.yolo_session.get_inputs()[0].name
        self.yolo_output_names = [output.name for output in self.yolo_session.get_outputs()]
        self.letterbox = LetterBox(new_shape=(640, 640), center=True, stride=32)
        self.nc = 1  # number of classes
        
    def preprocess(self, frame):
        img = self.letterbox(frame)
        img = img[:, :, ::-1].transpose(2, 0, 1)  # BGR to RGB, to 3x416x416
        img = np.ascontiguousarray(img, dtype=np.float32)
        img /= 255.0  # 0 - 255 to 0.0 - 1.0
        img = np.expand_dims(img, axis=0)
        return img
    
    def postprocess(self, outputs, conf_thres=0.5, iou_threshold=0.4):
        predictions = outputs[0]
        bs = predictions.shape[0]  # batch size
        nl = predictions.shape[1]-self.nc-4 # 2*number of landmarks
        
        li = 4 + self.nc  #landmark start index
        # Find candidates with confidence above threshold
        xc = np.amax(predictions[:, 4:li], axis=1) > conf_thres  # candidates
        
        # Transpose predictions: shape(1,1029,15) to shape(1,15,1029)
        predictions = np.transpose(predictions, (0, 2, 1))
        
        # Convert bbox format from xywh to xyxy
        predictions[..., :4] = xywh2xyxy(predictions[..., :4])
        
        # Collect all detections
        all_boxes = []
        all_confidences = []
        all_landmarks = []
        
        for xi, x in enumerate(predictions):  # image index, image inference
            x = x[xc[xi]]  # filter by confidence candidates
            
            if x.shape[0] == 0:
                continue
                
            # Split into components: box, class scores, mask
            box = x[:, :4]
            cls = x[:, 4:4+self.nc] 
            landmarks = x[:, 4+self.nc:] if nl > 0 else np.zeros((x.shape[0], 0))
            # Get max confidence and class index for each detection
            conf = np.max(cls, axis=1, keepdims=True)
            j = np.argmax(cls, axis=1, keepdims=True).astype(np.float32)

            # Concatenate box, confidence, class, landmarks
            x = np.concatenate((box, conf, j, landmarks), axis=1)
            
            # Filter by confidence threshold again
            x = x[conf.flatten() > conf_thres]
            
            if x.shape[0] == 0:
                continue
                
            # Prepare for NMS: boxes + scores
            boxes = x[:, :4]
            scores = x[:, 4:5]
            boxes_scores = np.concatenate((boxes, scores), axis=1)

            keep_indices = nms(boxes_scores, overlap_threshold=0.5)
            filtered_detections = x[keep_indices]
            
            if len(filtered_detections) > 0:
                # Extract components and add to lists
                box_coords = filtered_detections[:, :4]  # bounding boxes
                confidence = filtered_detections[:, 4]   # confidence scores
                landmarks_coords = filtered_detections[:, 6:]   # landmarks (skip class at index 5)
                
                all_boxes.append(box_coords)
                all_confidences.append(confidence)
                all_landmarks.append(landmarks_coords)
        
        # Concatenate all detections from all batches
        if all_boxes:
            final_boxes = np.concatenate(all_boxes, axis=0)
            final_confidences = np.concatenate(all_confidences, axis=0)
            final_landmarks = np.concatenate(all_landmarks, axis=0)
            return final_boxes, final_confidences, final_landmarks
        else:
            # Return empty arrays if no detections
            return np.array([]), np.array([]), np.array([])

    def __call__(self,frame):
        input_tensor = self.preprocess(frame)
        outputs = self.yolo_session.run(self.yolo_output_names, {self.yolo_input_name: input_tensor})
        detections, confidences, landmarks = self.postprocess(outputs)
        return detections, confidences, landmarks
    
    def get_single_face_data(self, frame):
        """
        Extract box coordinates, confidence, and landmarks for single face detection.
        If more than one face is detected, ignore the frame and return None.
        
        Returns:
            tuple: (box_coords, confidence, landmarks) if single face detected, None otherwise
        """
        input_tensor = self.preprocess(frame)
        outputs = self.yolo_session.run(self.yolo_output_names, {self.yolo_input_name: input_tensor})
        detections, confidences, landmarks = self.postprocess(outputs)
        
        # Check if we have exactly one detection
        if len(detections) != 1 or len(confidences) != 1 or len(landmarks) != 1:
            return None  # Ignore frame if not exactly one face
        
        # Return the single detection data
        box_coords = detections[0]  # First (and only) detection coordinates
        confidence = confidences[0]  # First (and only) confidence
        landmark_coords = landmarks[0]  # First (and only) landmarks
        return box_coords, confidence, landmark_coords

    def close(self):
        close_onnx_session(self, attr_name="yolo_session")
        self.yolo_input_name = None
        self.yolo_output_names = None
        self.letterbox = None


    

    
    
