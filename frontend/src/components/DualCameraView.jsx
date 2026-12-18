import React, { useEffect, useState } from "react";
import { useCameraContext } from "../context/CameraContext";
import CameraPanel from "./CameraPanel";
import GlobalControls from "./GlobalControls";
import EnvironmentControls from "./EnvironmentControls";
import Sidebar from "./Sidebar";
import PatientPanel from "./PatientPanel";
import Toast from "./Toast";
import { patientAPI, cameraAPI } from "../services/api";
import { FiRefreshCw, FiAlertCircle } from "react-icons/fi";
import "./DualCameraView.css";

const DualCameraView = ({ currentView, setCurrentView }) => {
  const { cameras, loading, error, loadCameras } = useCameraContext();
  const [showRealsenseControls, setShowRealsenseControls] = useState(false);
  const [showAmcrestControls, setShowAmcrestControls] = useState(false);
  const [enrichedCameras, setEnrichedCameras] = useState([]);
  const [toast, setToast] = useState(null);
  const [hasLoadedOnce, setHasLoadedOnce] = useState(false);
  const [isPatientPanelOpen, setIsPatientPanelOpen] = useState(false);
  const [currentPatient, setCurrentPatient] = useState(null);

  // Track preview state for each camera
  const [previewStates, setPreviewStates] = useState({
    realsense: false,
    amcrest: false,
  });

  useEffect(() => {
    // Load cameras on mount (with loading indicator)
    loadCameras(false)
      .then(() => setHasLoadedOnce(true))
      .catch(() => setHasLoadedOnce(true));

    // Load current patient
    loadCurrentPatient();

    // Poll for updates every 3 seconds (silent mode - no loading indicator or error toasts)
    // This ensures status updates within 5 seconds when devices are unplugged
    const statusInterval = setInterval(() => {
      loadCameras(true).catch(() => {
        // Silent fail for polling - errors are logged in the context
      });
      loadCurrentPatient();
    }, 3000);

    return () => {
      clearInterval(statusInterval);
    };
  }, [loadCameras]);

  const loadCurrentPatient = async () => {
    try {
      const response = await patientAPI.getPatientInfo();
      setCurrentPatient(response.patient_id || null);
    } catch (error) {
      console.error("Failed to load current patient:", error);
      setCurrentPatient(null);
    }
  };

  // Show error toast when error occurs (but only after initial load)
  useEffect(() => {
    if (error && hasLoadedOnce) {
      setToast({
        message: error,
        type: "error",
        duration: 5000,
      });
    }
  }, [error, hasLoadedOnce]);

  // Enrich cameras with preview state (recordingDuration now comes from context)
  useEffect(() => {
    const enriched = cameras.map((camera) => {
      // Get preview state from local state
      const isPreviewing = previewStates[camera.id] || false;

      return {
        ...camera,
        isPreviewing,
      };
    });

    setEnrichedCameras(enriched);
  }, [cameras, previewStates]);

  // Stop all previews when all cameras are disconnected
  useEffect(() => {
    const allDisconnected = enrichedCameras.every(
      (cam) => !cam.connected || cam.status === "disconnected"
    );
    const anyPreviewing = enrichedCameras.some((cam) => cam.isPreviewing);

    if (allDisconnected && anyPreviewing && enrichedCameras.length > 0) {
      // Stop all previews when all cameras are disconnected
      const camerasToStop = enrichedCameras.filter((cam) => cam.isPreviewing);
      Promise.all(
        camerasToStop.map(async (cam) => {
          try {
            await cameraAPI.stopPreview(cam.id);
            handlePreviewChange(cam.id, false);
          } catch (err) {
            console.error(`Error stopping preview for ${cam.id}:`, err);
            // Still update state even if API call fails
            handlePreviewChange(cam.id, false);
          }
        })
      ).catch((err) => {
        console.error("Error stopping previews:", err);
      });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enrichedCameras]);

  // Find specific cameras
  const realsenseCamera = enrichedCameras.find(
    (cam) => cam.id === "realsense" || cam.id === "femtomega"
  );
  const amcrestCamera = enrichedCameras.find((cam) => cam.id === "amcrest");

  // Only show full-page loading on very first load
  if (loading && !hasLoadedOnce && cameras.length === 0) {
    return (
      <div className="dual-camera-view fade-in">
        <div className="loading-container">
          <div className="spinner"></div>
          <p>Initializing cameras...</p>
        </div>
      </div>
    );
  }

  // Handle preview state changes
  const handlePreviewChange = (cameraId, isActive) => {
    setPreviewStates((prev) => ({
      ...prev,
      [cameraId]: isActive,
    }));
  };

  // Handle toast close
  const handleCloseToast = () => {
    setToast(null);
  };

  // Show toast handler
  const showToast = (message, type = "info", duration = 5000) => {
    setToast({ message, type, duration });
  };

  // Handle opening patient panel
  const handleOpenPatientPanel = () => {
    setIsPatientPanelOpen(true);
  };

  // Handle closing patient panel
  const handleClosePatientPanel = () => {
    setIsPatientPanelOpen(false);
  };

  return (
    <div className="dual-camera-view fade-in">
      {/* Toast Notification */}
      {toast && (
        <Toast
          message={toast.message}
          type={toast.type}
          duration={toast.duration}
          onClose={handleCloseToast}
        />
      )}

      {/* Patient Panel */}
      <PatientPanel
        isOpen={isPatientPanelOpen}
        onClose={handleClosePatientPanel}
      />

      <div className="content-wrapper">
        {/* Sidebar */}
        <Sidebar
          currentView={currentView}
          setCurrentView={setCurrentView}
          onOpenPatientPanel={handleOpenPatientPanel}
          currentPatient={currentPatient}
        />

        {/* Main Content Area */}
        <div className="main-content-area">
          <div className="cameras-container">
            {/* Depth Camera Panel */}
            <CameraPanel
              camera={
                realsenseCamera || {
                  id: "realsense",
                  name: "Depth",
                  type: "Depth Camera",
                  connected: false,
                  recording: false,
                  isPreviewing: false,
                  recordingDuration: 0,
                }
              }
              showControls={showRealsenseControls}
              onToggleControls={() =>
                setShowRealsenseControls(!showRealsenseControls)
              }
              onPreviewChange={handlePreviewChange}
              onShowToast={showToast}
            />

            {/* RGB Camera Panel */}
            <CameraPanel
              camera={
                amcrestCamera || {
                  id: "amcrest",
                  name: "RGB",
                  type: "RGB Camera",
                  connected: false,
                  recording: false,
                  isPreviewing: false,
                  recordingDuration: 0,
                }
              }
              showControls={showAmcrestControls}
              onToggleControls={() =>
                setShowAmcrestControls(!showAmcrestControls)
              }
              onPreviewChange={handlePreviewChange}
              onShowToast={showToast}
            />
          </div>

          <div className="controls-top-row">
            <GlobalControls
              cameras={enrichedCameras}
              onUpdate={loadCameras}
              onPreviewChange={handlePreviewChange}
              onShowToast={showToast}
            />
            <EnvironmentControls
              cameras={enrichedCameras}
              onUpdate={loadCameras}
              onShowToast={showToast}
            />
          </div>
        </div>
      </div>
    </div>
  );
};

export default DualCameraView;
