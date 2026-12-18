
import cv2
import numpy as np
import mediapipe as mp

class LetterBox():
    """Resize image and padding for detection, instance segmentation, pose."""

    def __init__(self, new_shape=(640, 640), center=True, stride=32):
        """Initialize LetterBox object with specific parameters."""
        self.new_shape = new_shape
        self.stride = stride
        self.center = center  # Put the image in the middle or top-left

    def __call__(self, img: np.ndarray=None):
        """Return updated labels and image with added border."""
        shape = img.shape[:2]  # current shape [height, width]
        # Scale ratio (new / old)
        r = min(self.new_shape[0] / shape[0], self.new_shape[1] / shape[1])
        r = min(r, 1.0)
        # Compute padding
        ratio = r, r  # width, height ratios
        new_unpad = int(round(shape[1] * r)), int(round(shape[0] * r))
        dw, dh = self.new_shape[1] - new_unpad[0], self.new_shape[0] - new_unpad[1]  # wh padding
        dw, dh = np.mod(dw, self.stride), np.mod(dh, self.stride)  # wh padding

        if self.center:
            dw /= 2  # divide padding into 2 sides
            dh /= 2

        if shape[::-1] != new_unpad:  # resize
            img = cv2.resize(img, new_unpad, interpolation=cv2.INTER_LINEAR)
        top, bottom = int(round(dh - 0.1)) if self.center else 0, int(round(dh + 0.1))
        left, right = int(round(dw - 0.1)) if self.center else 0, int(round(dw + 0.1))
        img = cv2.copyMakeBorder(img, top, bottom, left, right, cv2.BORDER_CONSTANT,
                                 value=(114, 114, 114))  # add border

        return img


def nms(boxes, overlap_threshold=0.5, min_mode=False):
    x1 = boxes[:, 0]
    y1 = boxes[:, 1]
    x2 = boxes[:, 2]
    y2 = boxes[:, 3]
    scores = boxes[:, 4]

    areas = (x2 - x1 + 1) * (y2 - y1 + 1)
    index_array = scores.argsort()[::-1]
    keep = []
    while index_array.size > 0:
        keep.append(index_array[0])
        x1_ = np.maximum(x1[index_array[0]], x1[index_array[1:]])
        y1_ = np.maximum(y1[index_array[0]], y1[index_array[1:]])
        x2_ = np.minimum(x2[index_array[0]], x2[index_array[1:]])
        y2_ = np.minimum(y2[index_array[0]], y2[index_array[1:]])

        w = np.maximum(0.0, x2_ - x1_ + 1)
        h = np.maximum(0.0, y2_ - y1_ + 1)
        inter = w * h

        if min_mode:
            overlap = inter / np.minimum(areas[index_array[0]], areas[index_array[1:]])
        else:
            overlap = inter / (areas[index_array[0]] + areas[index_array[1:]] - inter)

        inds = np.where(overlap <= overlap_threshold)[0]
        index_array = index_array[inds + 1]
    return keep

def xywh2xyxy(x):
    """
    Convert bounding box coordinates from (x, y, width, height) format to (x1, y1, x2, y2) format where (x1, y1) is the
    top-left corner and (x2, y2) is the bottom-right corner.

    Args:
        x (np.ndarray): The input bounding box coordinates in (x, y, width, height) format.
    Returns:
        y (np.ndarray): The bounding box coordinates in (x1, y1, x2, y2) format.
    """
    y = x.copy() 
    y[..., 0] = x[..., 0] - x[..., 2] / 2  # top left x
    y[..., 1] = x[..., 1] - x[..., 3] / 2  # top left y
    y[..., 2] = x[..., 0] + x[..., 2] / 2  # bottom right x
    y[..., 3] = x[..., 1] + x[..., 3] / 2  # bottom right y
    return y

def draw_detections(frame, detections, confidences, landmarks):
    """
    Draw all detections (bounding boxes and keypoints) on the frame
    Args:
        frame: Input image
        detections: Array of bounding box coordinates
        confidences: Array of confidence scores
        landmarks: Array of landmark coordinates
    """
    if len(detections) == 0:
        return
        
    for i in range(len(detections)):
        # Draw bounding box
        box = detections[i]
        conf = confidences[i]
        
        label = f'{conf:.2f}'
        cv2.rectangle(frame, (int(box[0]), int(box[1])), 
                     (int(box[2]), int(box[3])), (0, 255, 0), 2)
        cv2.putText(frame, label, (int(box[0]), int(box[1]) - 10), 
                   cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 2)
        
        # Draw keypoints for this detection
        if len(landmarks) > i and len(landmarks[i]) > 0:
            draw_keypoints(frame, landmarks[i], color=(0, 255, 255), radius=3)

def draw_keypoints(frame, keypoints, color=(0, 255, 255), radius=3):
    """
    Draw keypoints on the frame
    Args:
        frame: Input image
        keypoints: Array of keypoint coordinates [x1, y1, x2, y2, ...]
        color: Color for keypoints (B, G, R)
        radius: Radius of keypoint circles
    """
    # Keypoints are stored as [x1, y1, x2, y2, ...] pairs
    for i in range(0, len(keypoints), 2):
        if i + 1 < len(keypoints):
            x, y = int(keypoints[i]), int(keypoints[i + 1])
            # Only draw if coordinates are valid
            if x > 0 and y > 0:
                cv2.circle(frame, (x, y), radius, color, -1)
                # Add small border for better visibility
                cv2.circle(frame, (x, y), radius + 1, (0, 0, 0), 1)
class FaceAlign():
    def __init__(self,img_size,enlarge = 2.9):
        self.size = img_size
        self._enlarge = enlarge
  
    def __call__(self, img, landmarks):

        if len(landmarks)>0:
            landmarks = landmarks.reshape((-1,2))
            dx = landmarks[1,0] - landmarks[0,0]
            dy = landmarks[1,1] - landmarks[0,1]
            l = np.sqrt(dx**2 + dy**2)
            sinVal = dy / l
            cosVal = dx / l
            mat1 = np.asmatrix([[cosVal, sinVal, 0], [-sinVal, cosVal, 0], [0, 0, 1]])
            mat2 = np.concatenate([landmarks, np.ones((landmarks.shape[0], 1))], axis=1)
        
            mat2 = (mat1 * mat2.T).T
            cx = float((max(mat2[:, 0]) + min(mat2[:, 0]))) * 0.5
            cy = float((max(mat2[:, 1]) + min(mat2[:, 1]))) * 0.5
            if (float(max(mat2[:, 0]) - min(mat2[:, 0])) > float(max(mat2[:, 1]) - min(mat2[:, 1]))):
                halfSize = 0.5 * self._enlarge * float((max(mat2[:, 0]) - min(mat2[:, 0])))
            else:
                halfSize = 0.5 * self._enlarge * float((max(mat2[:, 1]) - min(mat2[:, 1])))
            scale = (self.size - 1) / 2.0 / halfSize
            mat3 = np.asmatrix([[scale, 0, scale * (halfSize - cx)], [0, scale, scale * (halfSize - cy)], [0, 0, 1]])
            mat = mat3 * mat1
            img1=np.array(img)
            aligned_img = cv2.warpAffine(img1, mat[0:2, :], (self.size, self.size), cv2.INTER_LINEAR, borderValue=(128, 128, 128))
        else:
            aligned_img=[]
            print('No landmarks detected')
        return aligned_img

class MediaPipeLandmarks():
    def __init__(self, factor=1.5):
        mp_face_mesh = mp.solutions.face_mesh
        self.face_mesh = mp_face_mesh.FaceMesh()
        self.factor = factor

    def __call__(self, frame):
        rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        results = self.face_mesh.process(rgb_frame)
        mesh_frame = np.full(frame.shape, 255, dtype=np.uint8)
        if results.multi_face_landmarks:
            face_landmarks = results.multi_face_landmarks[0]
            for landmark in face_landmarks.landmark:
                height, width, _ = frame.shape
                center_y=height//2
                center_x=width//2
                x, y = int(landmark.x * width), int(landmark.y * height)
                xx=center_x + int((x - center_x) * self.factor)
                yy=center_y + int((y - center_y) * self.factor)
                cv2.circle(mesh_frame, (xx, yy), 2, (0, 0, 0), -1)
            return mesh_frame
        else:
            return None

    def close(self):
        try:
            if self.face_mesh is not None:
                self.face_mesh.close()
        except Exception:
            pass
        self.face_mesh = None