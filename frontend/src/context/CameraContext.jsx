import React, {
  createContext,
  useContext,
  useState,
  useEffect,
  useCallback,
} from "react";
import { cameraAPI, systemAPI, thunderboardAPI } from "../services/api";

const CameraContext = createContext();

export const useCameraContext = () => {
  const context = useContext(CameraContext);
  if (!context) {
    throw new Error("useCameraContext must be used within a CameraProvider");
  }
  return context;
};

export const CameraProvider = ({ children }) => {
  const [cameras, setCameras] = useState([]);
  const [enrichedCameras, setEnrichedCameras] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [apiStatus, setApiStatus] = useState("checking");
  const [timerTick, setTimerTick] = useState(0);

  // Check API health
  const checkAPIHealth = useCallback(async () => {
    try {
      const health = await systemAPI.healthCheck();
      setApiStatus(health.status === "ok" ? "connected" : "error");
      return health.status === "ok";
    } catch (err) {
      setApiStatus("disconnected");
      return false;
    }
  }, []);

  // Load cameras
  const loadCameras = useCallback(async (silent = false) => {
    if (!silent) {
      setLoading(true);
    }

    try {
      const data = await cameraAPI.getCameras();
      let camerasList = data.cameras || [];

      // Also fetch Thunderboard status and add it to cameras list
      try {
        const thunderboardStatus = await thunderboardAPI.getStatus();
        // Check if Thunderboard already exists in cameras list
        const thunderboardIndex = camerasList.findIndex(
          (cam) => cam.id === "thunderboard"
        );

        const thunderboardCamera = {
          id: "thunderboard",
          name: "Thunderboard",
          type: "Environmental Sensor",
          serial: "thunderboard",
          connected: thunderboardStatus.connected,
          recording: thunderboardStatus.streaming,
          status: thunderboardStatus.connected ? "connected" : "disconnected",
          recording_status: thunderboardStatus.streaming
            ? "recording"
            : "stopped",
          message: thunderboardStatus.message,
          recording_start_time: null,
          paused_at: null,
          total_paused_duration: 0,
        };

        if (thunderboardIndex >= 0) {
          // Update existing Thunderboard entry
          camerasList[thunderboardIndex] = thunderboardCamera;
        } else {
          // Add Thunderboard to cameras list
          camerasList.push(thunderboardCamera);
        }
      } catch (thunderboardErr) {
        // If Thunderboard API fails, just log it and continue
        console.warn("Failed to load Thunderboard status:", thunderboardErr);
      }

      setCameras(camerasList);
      setError(null); // Clear error on success
      return { cameras: camerasList };
    } catch (err) {
      const errorMessage = err.message || "Failed to load cameras";
      if (!silent) {
        setError(errorMessage);
      }
      console.error("Error loading cameras:", err);
      throw err;
    } finally {
      if (!silent) {
        setLoading(false);
      }
    }
  }, []);

  // Connect to camera
  const connectCamera = useCallback(
    async (cameraId) => {
      try {
        const result = await cameraAPI.connect(cameraId);
        await loadCameras(); // Reload to get updated status
        return result;
      } catch (err) {
        throw new Error(
          err.response?.data?.error || "Failed to connect to camera"
        );
      }
    },
    [loadCameras]
  );

  // Disconnect from camera
  const disconnectCamera = useCallback(
    async (cameraId) => {
      try {
        const result = await cameraAPI.disconnect(cameraId);
        await loadCameras(); // Reload to get updated status
        return result;
      } catch (err) {
        throw new Error(
          err.response?.data?.error || "Failed to disconnect from camera"
        );
      }
    },
    [loadCameras]
  );

  // Enrich cameras with recording duration (updates every second)
  // Uses backend's recording_start_time for accurate timing across app restarts
  useEffect(() => {
    const enriched = cameras.map((camera) => {
      // Calculate recording duration based on backend timestamps
      let recordingDuration = 0;

      if (camera.recording_start_time) {
        const now = Date.now() / 1000; // Convert to seconds (Unix timestamp)
        // Parse ISO datetime string to Unix timestamp
        const startTime =
          new Date(camera.recording_start_time).getTime() / 1000;
        const totalPausedDuration = camera.total_paused_duration || 0;

        if (camera.recording_status === "recording") {
          // Currently recording - calculate elapsed time minus paused duration
          recordingDuration = Math.max(
            0,
            Math.floor(now - startTime - totalPausedDuration)
          );
        } else if (camera.recording_status === "paused") {
          // Currently paused - calculate time up to pause moment
          const pausedAt = camera.paused_at;
          if (pausedAt) {
            const pausedAtUnix = new Date(pausedAt).getTime() / 1000;
            recordingDuration = Math.max(
              0,
              Math.floor(pausedAtUnix - startTime - totalPausedDuration)
            );
          }
        }
      }

      return {
        ...camera,
        recordingDuration,
      };
    });

    setEnrichedCameras(enriched);
  }, [cameras, timerTick]);

  // Initialize
  useEffect(() => {
    const initialize = async () => {
      const isHealthy = await checkAPIHealth();
      if (isHealthy) {
        await loadCameras();
      }
    };

    initialize();

    // Poll API status every 5 seconds
    const statusInterval = setInterval(checkAPIHealth, 5000);

    // Update timer display every 1 second for recording duration
    const timerInterval = setInterval(() => {
      setTimerTick((prev) => prev + 1);
    }, 1000);

    return () => {
      clearInterval(statusInterval);
      clearInterval(timerInterval);
    };
  }, [checkAPIHealth, loadCameras]);

  const value = {
    cameras: enrichedCameras, // Export enriched cameras with recording duration
    loading,
    error,
    apiStatus,
    loadCameras,
    connectCamera,
    disconnectCamera,
    checkAPIHealth,
  };

  return (
    <CameraContext.Provider value={value}>{children}</CameraContext.Provider>
  );
};
