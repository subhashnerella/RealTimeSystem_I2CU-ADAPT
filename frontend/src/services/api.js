import axios from "axios";

// Match the exact port from camera_api.py (line 1173)
const API_BASE_URL = "http://localhost:8000";

const api = axios.create({
  baseURL: API_BASE_URL,
  timeout: 20000, // 20 seconds for most operations
  headers: {
    "Content-Type": "application/json",
  },
});

// Longer timeout for operations that may take more time (stop recording, AI processing)
const apiLongTimeout = axios.create({
  baseURL: API_BASE_URL,
  timeout: 60000, // 60 seconds for stop recording (AI processing can take time)
  headers: {
    "Content-Type": "application/json",
  },
});

// Camera APIs - Matching exact endpoints from camera_api.py
export const cameraAPI = {
  // Get all cameras status (GET /status)
  getCameras: async () => {
    const response = await api.get("/status");
    // Transform response from {cameras: {depth_camera: {...}, rgb_camera: {...}}}
    // to array format [{id: 'femtomega'/'realsense', ...}, {id: 'amcrest', ...}]
    const data = response.data;
    const cameras = [];

    if (data.cameras) {
      // Handle depth_camera (femtomega or realsense)
      if (data.cameras.depth_camera) {
        const camera = data.cameras.depth_camera;
        // Normalize status to handle enum serialization (convert to string and lowercase)
        const statusStr = String(camera.status || "").toLowerCase();
        const recordingStatusStr = String(
          camera.recording_status || ""
        ).toLowerCase();
        cameras.push({
          id: camera.camera_id, // This will be "femtomega" or "realsense"
          name: "Depth",
          type: "Depth Camera",
          serial: camera.camera_id,
          connected: statusStr === "connected",
          recording:
            recordingStatusStr === "recording" ||
            recordingStatusStr === "paused",
          status: statusStr,
          recording_status: recordingStatusStr,
          message: camera.message,
          recording_start_time: camera.recording_start_time,
          paused_at: camera.paused_at,
          total_paused_duration: camera.total_paused_duration,
        });
      }

      // Handle rgb_camera (amcrest)
      if (data.cameras.rgb_camera) {
        const camera = data.cameras.rgb_camera;
        // Normalize status to handle enum serialization (convert to string and lowercase)
        const statusStr = String(camera.status || "").toLowerCase();
        const recordingStatusStr = String(
          camera.recording_status || ""
        ).toLowerCase();
        cameras.push({
          id: camera.camera_id, // This will be "amcrest"
          name: "RGB",
          type: "RGB Camera",
          serial: camera.camera_id,
          connected: statusStr === "connected",
          recording:
            recordingStatusStr === "recording" ||
            recordingStatusStr === "paused",
          status: statusStr,
          recording_status: recordingStatusStr,
          message: camera.message,
          recording_start_time: camera.recording_start_time,
          paused_at: camera.paused_at,
          total_paused_duration: camera.total_paused_duration,
        });
      }
    }

    return { cameras };
  },

  // Get specific camera status (GET /status/{camera_id})
  getCameraStatus: async (cameraId) => {
    const response = await api.get(`/status/${cameraId}`);
    return response.data;
  },

  // Connect to camera (POST /connect/{camera_id})
  connect: async (cameraId) => {
    const response = await api.post(`/connect/${cameraId}`);
    return response.data;
  },

  // Disconnect from camera (POST /disconnect/{camera_id})
  disconnect: async (cameraId) => {
    const response = await api.post(`/disconnect/${cameraId}`);
    return response.data;
  },

  // Start preview (POST /preview/start/{camera_id})
  startPreview: async (cameraId) => {
    const response = await api.post(`/preview/start/${cameraId}`);
    return response.data;
  },

  // Stop preview (POST /preview/stop/{camera_id})
  stopPreview: async (cameraId) => {
    const response = await api.post(`/preview/stop/${cameraId}`);
    return response.data;
  },

  // Get preview stream URL (GET /preview/{camera_id})
  // Note: This is a streaming endpoint (multipart/x-mixed-replace)
  getPreviewUrl: (cameraId) => {
    return `${API_BASE_URL}/preview/${cameraId}`;
  },

  // Start recording (POST /start/{camera_id})
  startRecording: async (cameraId) => {
    const response = await api.post(`/start/${cameraId}`);
    return response.data;
  },

  // Pause recording (POST /pause/{camera_id})
  pauseRecording: async (cameraId) => {
    const response = await api.post(`/pause/${cameraId}`);
    return response.data;
  },

  // Resume recording (POST /resume/{camera_id})
  resumeRecording: async (cameraId) => {
    const response = await api.post(`/resume/${cameraId}`);
    return response.data;
  },

  // Stop recording (POST /stop/{camera_id})
  // Uses longer timeout because AI processing can take 30+ seconds
  stopRecording: async (cameraId) => {
    const response = await apiLongTimeout.post(`/stop/${cameraId}`);
    return response.data;
  },

  // Start all cameras (POST /start-all)
  startAll: async () => {
    const response = await api.post("/start-all");
    return response.data;
  },

  // Stop all cameras (POST /stop-all)
  // Uses longer timeout because stopping all cameras + AI processing can take time
  stopAll: async () => {
    const response = await apiLongTimeout.post("/stop-all");
    return response.data;
  },

  // Get Amcrest mode (GET /amcrest/mode)
  getAmcrestMode: async () => {
    const response = await api.get("/amcrest/mode");
    return response.data;
  },

  // PTZ Controls for Amcrest Camera
  ptzMove: async (direction, speed = 4, duration = 0.3) => {
    const response = await api.post("/amcrest/ptz/move", {
      direction,
      speed,
      duration,
    });
    return response.data;
  },

  ptzStop: async () => {
    const response = await api.post("/amcrest/ptz/stop");
    return response.data;
  },

  ptzZoom: async (direction, speed = 4, duration = 0.3) => {
    const response = await api.post("/amcrest/ptz/zoom", {
      direction,
      speed,
      duration,
    });
    return response.data;
  },

  ptzFocus: async (direction, speed = 4, duration = 0.3) => {
    const response = await api.post("/amcrest/ptz/focus", {
      direction,
      speed,
      duration,
    });
    return response.data;
  },

  ptzGotoPreset: async (presetNumber) => {
    const response = await api.post("/amcrest/ptz/preset/goto", {
      preset_number: presetNumber,
    });
    return response.data;
  },

  ptzSetPreset: async (presetNumber) => {
    const response = await api.post("/amcrest/ptz/preset/set", {
      preset_number: presetNumber,
    });
    return response.data;
  },

  ptzClearPreset: async (presetNumber) => {
    const response = await api.post("/amcrest/ptz/preset/clear", {
      preset_number: presetNumber,
    });
    return response.data;
  },
};

// Thunderboard APIs
export const thunderboardAPI = {
  // Get Thunderboard status (GET /thunderboard/status)
  getStatus: async () => {
    const response = await api.get("/thunderboard/status");
    return response.data;
  },

  // Connect to Thunderboard (POST /thunderboard/connect)
  connect: async () => {
    const response = await apiLongTimeout.post("/thunderboard/connect");
    return response.data;
  },

  // Disconnect from Thunderboard (POST /thunderboard/disconnect)
  disconnect: async () => {
    const response = await api.post("/thunderboard/disconnect");
    return response.data;
  },

  // Read sensor data once (GET /thunderboard/read)
  read: async () => {
    const response = await api.get("/thunderboard/read");
    return response.data;
  },

  // Start streaming (POST /thunderboard/start-streaming)
  startStreaming: async (saveToCsv = true) => {
    const response = await api.post(
      `/thunderboard/start-streaming?save_to_csv=${saveToCsv}`
    );
    return response.data;
  },

  // Stop streaming (POST /thunderboard/stop-streaming)
  stopStreaming: async () => {
    const response = await api.post("/thunderboard/stop-streaming");
    return response.data;
  },

  // Get latest data (GET /thunderboard/latest)
  getLatest: async () => {
    const response = await api.get("/thunderboard/latest");
    return response.data;
  },
};

// Settings APIs
export const settingsAPI = {
  // General settings (mock for now)
  getSettings: async () => {
    const response = await api.get("/monitoring/status");
    return response.data;
  },

  updateSettings: async (settings) => {
    // Mock update - would need to add endpoint to camera_api.py
    console.warn("Settings update not implemented in camera_api.py");
    return { success: true, message: "Settings API not available" };
  },

  // AI Processing Settings (real endpoints)
  getAIProcessingSettings: async () => {
    const response = await api.get("/settings/ai-processing");
    return response.data;
  },

  updateAIProcessingSettings: async (settings) => {
    const response = await api.put("/settings/ai-processing", settings);
    return response.data;
  },

  resetAIProcessingSettings: async () => {
    const response = await api.post("/settings/ai-processing/reset");
    return response.data;
  },

  // Storage mode: "local_transfer" or "inference_only" (issue #4)
  getStorageMode: async () => {
    const response = await api.get("/settings/storage-mode");
    return response.data;
  },

  updateStorageMode: async (mode) => {
    const response = await api.put("/settings/storage-mode", { mode });
    return response.data;
  },
};

// System APIs
export const systemAPI = {
  // Get system status (GET /status)
  getStatus: async () => {
    const response = await api.get("/status");
    return response.data;
  },

  // Git tag/commit of the running backend (GET /version)
  getVersion: async () => {
    const response = await api.get("/version");
    return response.data;
  },

  // Health check (GET /)
  healthCheck: async () => {
    try {
      const response = await api.get("/");
      return { status: "ok", ...response.data };
    } catch (error) {
      return { status: "error", message: error.message };
    }
  },
};

// Auth APIs
export const authAPI = {
  // Get username (GET /username)
  getUsername: async () => {
    const response = await api.get("/username");
    return response.data;
  },
};

// User APIs
export const userAPI = {
  // Get allowed users from MongoDB (GET /users/allowed)
  getAllowedUsers: async () => {
    const response = await api.get("/users/allowed");
    return response.data;
  },
};

// Patient APIs
export const patientAPI = {
  // Get current patient name (GET /patient/name)
  getPatientName: async () => {
    const response = await api.get("/patient/name");
    return response.data;
  },

  // Update patient name (PUT /patient/name)
  updatePatientName: async (patientName) => {
    const response = await api.put("/patient/name", {
      patient_name: patientName,
    });
    return response.data;
  },

  // Reset patient name to default (POST /patient/name/reset)
  resetPatientName: async () => {
    const response = await api.post("/patient/name/reset");
    return response.data;
  },

  // Get current patient info (GET /patient/info)
  getPatientInfo: async () => {
    const response = await api.get("/patient/info");
    return response.data;
  },

  // Update patient info (PUT /patient/info)
  updatePatientInfo: async (patientInfo) => {
    const response = await api.put("/patient/info", patientInfo);
    return response.data;
  },

  // Get patient history (GET /patient/history)
  getPatientHistory: async () => {
    const response = await api.get("/patient/history");
    return response.data;
  },

  // Add new patient (POST /patient/add)
  addNewPatient: async (patientInfo) => {
    const response = await api.post("/patient/add", patientInfo);
    return response.data;
  },

  // Update patient history item (PUT /patient/history/{index})
  updateHistoryItem: async (index, patientInfo) => {
    const response = await api.put(`/patient/history/${index}`, patientInfo);
    return response.data;
  },

  // Delete patient history item (DELETE /patient/history/{index})
  deleteHistoryItem: async (index) => {
    const response = await api.delete(`/patient/history/${index}`);
    return response.data;
  },
};

export default api;
