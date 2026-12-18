import React, { useState, useEffect, useRef } from "react";
import {
  FiPower,
  FiEye,
  FiEyeOff,
  FiPlay,
  FiSquare,
  FiPause,
} from "react-icons/fi";
import { cameraAPI, thunderboardAPI } from "../services/api";
import ConfirmationModal from "./ConfirmationModal";
import "./GlobalControls.css";
import Toast from "./Toast";

const GlobalControls = ({
  cameras,
  onUpdate,
  onPreviewChange,
  onShowToast,
}) => {
  const [loading, setLoading] = useState(false);
  const [showThunderboardWarning, setShowThunderboardWarning] = useState(false);

  // Filter unique cameras (realsense and femtomega are the same depth camera)
  const getUniqueCameras = (camList) => {
    return camList.filter((cam, index, self) => {
      if (cam.id === "realsense" || cam.id === "femtomega") {
        const otherDepthId = cam.id === "realsense" ? "femtomega" : "realsense";
        const otherExists = self.some((c) => c.id === otherDepthId);
        if (otherExists) {
          return cam.id === "realsense"; // Prefer realsense for API compatibility
        }
      }
      return true;
    });
  };

  const uniqueCameras = getUniqueCameras(cameras);

  // Check states across unique cameras only
  const allConnected = uniqueCameras.every((cam) => cam.connected);
  const anyConnected = uniqueCameras.some((cam) => cam.connected);
  const allPreviewing = uniqueCameras.every((cam) => cam.isPreviewing);
  const anyPreviewing = uniqueCameras.some((cam) => cam.isPreviewing);
  const allRecording = uniqueCameras.every((cam) => cam.recording);
  const anyRecording = uniqueCameras.some((cam) => cam.recording);
  const anyPaused = uniqueCameras.some(
    (cam) => cam.recording && cam.recording_status === "paused",
  );
  const anyActiveRecording = uniqueCameras.some(
    (cam) => cam.recording && cam.recording_status === "recording",
  );

  // Check if required cameras (depth and RGB) are connected (thunderboard is optional)
  // Find depth camera (realsense or femtomega)
  const depthCamera = uniqueCameras.find(
    (cam) => cam.id === "realsense" || cam.id === "femtomega",
  );
  // Find RGB camera (amcrest)
  const rgbCamera = uniqueCameras.find((cam) => cam.id === "amcrest");
  // Enable recording when both required cameras are connected (thunderboard not required)
  const requiredCamerasConnected =
    depthCamera && depthCamera.connected && rgbCamera && rgbCamera.connected;

  // Track previous thunderboard connection state to detect changes
  const prevThunderboardConnected = useRef(false);

  // Monitor thunderboard connection and auto-start streaming if recording is active
  useEffect(() => {
    const thunderboard = uniqueCameras.find((cam) => cam.id === "thunderboard");
    const isThunderboardConnected = thunderboard?.connected === true;
    const wasThunderboardConnected = prevThunderboardConnected.current;

    // If thunderboard just connected (was disconnected, now connected)
    if (!wasThunderboardConnected && isThunderboardConnected) {
      // Check if any cameras are currently recording
      const isRecording = uniqueCameras.some(
        (cam) =>
          cam.id !== "thunderboard" &&
          cam.recording &&
          cam.recording_status === "recording",
      );

      // If recording is active, automatically start thunderboard streaming
      if (isRecording) {
        thunderboardAPI
          .startStreaming(true) // Save to CSV
          .then(() => {
            console.log(
              "Thunderboard streaming started automatically (recording was already active)",
            );
            if (onShowToast) {
              onShowToast(
                "Thunderboard connected and streaming started",
                "success",
              );
            }
            onUpdate(); // Update status to reflect streaming state
          })
          .catch((err) => {
            console.error(
              "Error starting Thunderboard streaming after connection:",
              err,
            );
            // Don't show error toast - connection succeeded, streaming can be started manually
          });
      }
    }

    // Update ref for next render
    prevThunderboardConnected.current = isThunderboardConnected;
  }, [uniqueCameras, onUpdate, onShowToast]);

  // Global connect all - sequential order: depth camera first, then RGB, then Thunderboard
  const handleConnectAll = async () => {
    setLoading(true);
    const connectionResults = [];
    try {
      // Find cameras that need to be connected
      const camerasToConnect = cameras.filter((cam) => !cam.connected);

      // Separate cameras by type
      const depthCamera = camerasToConnect.find(
        (cam) => cam.id === "realsense" || cam.id === "femtomega",
      );
      const rgbCamera = camerasToConnect.find((cam) => cam.id === "amcrest");
      const thunderboard = camerasToConnect.find(
        (cam) => cam.id === "thunderboard",
      );
      const otherCameras = camerasToConnect.filter(
        (cam) =>
          cam.id !== "realsense" &&
          cam.id !== "femtomega" &&
          cam.id !== "amcrest" &&
          cam.id !== "thunderboard",
      );

      // Connect in order: depth first, then RGB, then Thunderboard, then others
      if (depthCamera) {
        try {
          const result = await cameraAPI.connect(depthCamera.id);
          connectionResults.push({
            name: depthCamera.name,
            success: result?.success !== false,
            message: result?.message,
          });
          onUpdate(); // Update status after each connection
        } catch (err) {
          connectionResults.push({
            name: depthCamera.name,
            success: false,
            message:
              err.response?.data?.detail ||
              err.response?.data?.message ||
              err.message,
          });
        }
      }

      if (rgbCamera) {
        try {
          const result = await cameraAPI.connect(rgbCamera.id);
          connectionResults.push({
            name: rgbCamera.name,
            success: result?.success !== false,
            message: result?.message,
          });
          onUpdate(); // Update status after each connection
        } catch (err) {
          connectionResults.push({
            name: rgbCamera.name,
            success: false,
            message:
              err.response?.data?.detail ||
              err.response?.data?.message ||
              err.message,
          });
        }
      }

      // Connect Thunderboard
      if (thunderboard) {
        try {
          const result = await thunderboardAPI.connect();
          const connectionSuccess = result?.success !== false;
          connectionResults.push({
            name: thunderboard.name,
            success: connectionSuccess,
            message: result?.message,
          });
          onUpdate(); // Update status after connection

          // If connection successful and recording is active, automatically start streaming
          if (connectionSuccess) {
            // Check if any cameras are currently recording
            const isRecording = uniqueCameras.some(
              (cam) => cam.recording && cam.recording_status === "recording",
            );

            if (isRecording) {
              try {
                await thunderboardAPI.startStreaming(true); // Save to CSV
                console.log(
                  "Thunderboard streaming started automatically (recording was already active)",
                );
                if (onShowToast) {
                  onShowToast(
                    "Thunderboard connected and streaming started",
                    "success",
                  );
                }
              } catch (streamErr) {
                console.error(
                  "Error starting Thunderboard streaming after connection:",
                  streamErr,
                );
                // Don't show error toast - connection succeeded, streaming can be started manually
              }
            }
          }
        } catch (thunderboardErr) {
          console.error("Error connecting Thunderboard:", thunderboardErr);
          connectionResults.push({
            name: thunderboard.name,
            success: false,
            message:
              thunderboardErr.response?.data?.detail ||
              thunderboardErr.response?.data?.message ||
              thunderboardErr.message,
          });
          // Continue with other cameras even if Thunderboard fails
        }
      }

      // Connect any other cameras
      if (otherCameras.length > 0) {
        const otherResults = await Promise.allSettled(
          otherCameras.map((cam) => cameraAPI.connect(cam.id)),
        );
        otherResults.forEach((result, index) => {
          const cam = otherCameras[index];
          if (result.status === "fulfilled") {
            connectionResults.push({
              name: cam.name,
              success: result.value?.success !== false,
              message: result.value?.message,
            });
          } else {
            connectionResults.push({
              name: cam.name,
              success: false,
              message:
                result.reason?.response?.data?.detail ||
                result.reason?.response?.data?.message ||
                result.reason?.message,
            });
          }
        });
        onUpdate();
      }

      onUpdate(); // Final update

      // Check if all connections succeeded
      const allSucceeded = connectionResults.every((r) => r.success);
      const failedConnections = connectionResults.filter((r) => !r.success);

      if (connectionResults.length === 0) {
        if (cameras.length === 0) {
          if (onShowToast) onShowToast("No device detected", "warning");
        } else if (camerasToConnect.length === 0) {
          if (onShowToast)
            onShowToast("All devices are already connected", "info");
        } else if (onShowToast) {
          onShowToast("No cameras to connect", "info");
        }
      } else if (allSucceeded) {
        if (onShowToast)
          onShowToast("All cameras and devices connected", "success");
      } else {
        const failedNames = failedConnections.map((r) => r.name).join(", ");
        const errorMessages = failedConnections
          .map((r) => `${r.name}: ${r.message || "Connection failed"}`)
          .join("; ");
        if (onShowToast)
          onShowToast(
            `Failed to connect: ${failedNames}. ${errorMessages}`,
            "error",
          );
      }
    } catch (err) {
      console.error("Error connecting devices:", err);
      if (onShowToast)
        onShowToast("Failed to connect cameras and devices", "error");
    } finally {
      setLoading(false);
    }
  };

  // Global disconnect all
  const handleDisconnectAll = async () => {
    setLoading(true);
    try {
      // First, stop all previews before disconnecting
      const camerasToStopPreview = cameras.filter((cam) => cam.isPreviewing);
      if (camerasToStopPreview.length > 0) {
        try {
          await Promise.all(
            camerasToStopPreview.map((cam) => cameraAPI.stopPreview(cam.id)),
          );
          // Update preview state for all cameras that stopped
          camerasToStopPreview.forEach((cam) => onPreviewChange(cam.id, false));
        } catch (previewErr) {
          console.error("Error stopping previews:", previewErr);
          // Continue with disconnect even if preview stop fails
        }
      }

      // Disconnect Thunderboard separately (it has its own API)
      const thunderboard = cameras.find(
        (cam) => cam.id === "thunderboard" && cam.connected,
      );
      if (thunderboard) {
        try {
          await thunderboardAPI.disconnect();
        } catch (thunderboardErr) {
          console.error("Error disconnecting Thunderboard:", thunderboardErr);
          // Continue with other cameras even if Thunderboard fails
        }
      }

      // Then disconnect all cameras (excluding Thunderboard)
      await Promise.all(
        cameras
          .filter((cam) => cam.connected && cam.id !== "thunderboard")
          .map((cam) => cameraAPI.disconnect(cam.id)),
      );
      onUpdate();
      if (onShowToast)
        onShowToast("All cameras and devices disconnected", "success");
    } catch (err) {
      console.error("Error disconnecting devices:", err);
      if (onShowToast)
        onShowToast("Failed to disconnect cameras and devices", "error");
    } finally {
      setLoading(false);
    }
  };

  // Global start preview
  const handleStartPreview = async () => {
    setLoading(true);
    try {
      // Filter to only actual cameras (exclude Thunderboard and other non-camera devices)
      const actualCameras = uniqueCameras.filter(
        (cam) =>
          cam.id === "realsense" ||
          cam.id === "femtomega" ||
          cam.id === "amcrest",
      );

      const camerasToStart = actualCameras.filter(
        (cam) => cam.connected && !cam.isPreviewing,
      );

      // Use Promise.allSettled to handle each camera individually
      // This way, if one camera fails, others can still start successfully
      const results = await Promise.allSettled(
        camerasToStart.map((cam) => cameraAPI.startPreview(cam.id)),
      );

      // Process results and update preview state for successful cameras
      const successful = [];
      const failed = [];

      results.forEach((result, index) => {
        const camera = camerasToStart[index];
        if (result.status === "fulfilled") {
          // Check if the response indicates success
          const response = result.value;
          if (response && response.success === true) {
            successful.push(camera);
            onPreviewChange(camera.id, true);
          } else {
            // API call succeeded but preview start failed
            failed.push(camera);
            console.warn(
              `Preview start failed for ${camera.id}:`,
              response?.message || response,
            );
          }
        } else {
          // Promise was rejected
          failed.push(camera);
          console.error(
            `Error starting preview for ${camera.id}:`,
            result.reason,
          );
        }
      });

      // Debug logging
      console.log("Preview start results:", {
        total: camerasToStart.length,
        successful: successful.length,
        failed: failed.length,
        successfulIds: successful.map((c) => c.id),
        failedIds: failed.map((c) => c.id),
      });

      // Show appropriate toast message
      if (successful.length > 0 && failed.length === 0) {
        if (onShowToast)
          onShowToast("Preview started for all cameras", "success");
      } else if (successful.length > 0 && failed.length > 0) {
        if (onShowToast)
          onShowToast(
            `Preview started for ${successful.length} camera(s), failed for ${failed.length}`,
            "warning",
          );
      } else {
        if (onShowToast)
          onShowToast("Failed to start preview for all cameras", "error");
      }
    } catch (err) {
      console.error("Error starting preview:", err);
      if (onShowToast) onShowToast("Failed to start preview", "error");
    } finally {
      setLoading(false);
    }
  };

  // Global stop preview
  const handleStopPreview = async () => {
    setLoading(true);
    try {
      // Filter to only actual cameras (exclude Thunderboard and other non-camera devices)
      const actualCameras = uniqueCameras.filter(
        (cam) =>
          cam.id === "realsense" ||
          cam.id === "femtomega" ||
          cam.id === "amcrest",
      );

      const camerasToStop = actualCameras.filter((cam) => cam.isPreviewing);
      await Promise.all(
        camerasToStop.map((cam) => cameraAPI.stopPreview(cam.id)),
      );
      // Update preview state for all cameras that stopped
      camerasToStop.forEach((cam) => onPreviewChange(cam.id, false));
      if (onShowToast)
        onShowToast("Preview stopped for all cameras", "success");
    } catch (err) {
      console.error("Error stopping preview:", err);
      if (onShowToast) onShowToast("Failed to stop preview", "error");
    } finally {
      setLoading(false);
    }
  };

  // Actual recording start function (called after confirmation)
  const startRecordingConfirmed = async () => {
    setLoading(true);
    try {
      // Start recording on all cameras
      await cameraAPI.startAll();

      // Also start Thunderboard streaming if connected
      const thunderboard = cameras.find(
        (cam) => cam.id === "thunderboard" && cam.connected,
      );
      if (thunderboard) {
        try {
          await thunderboardAPI.startStreaming(true); // Save to CSV
          console.log("Thunderboard streaming started");
        } catch (thunderboardErr) {
          console.error(
            "Error starting Thunderboard streaming:",
            thunderboardErr,
          );
          // Continue even if Thunderboard streaming fails
        }
      }

      onUpdate();
      const thunderboardConnected = cameras.find(
        (cam) => cam.id === "thunderboard" && cam.connected,
      );
      if (onShowToast) {
        if (thunderboardConnected) {
          onShowToast(
            "Recording started on all cameras and Thunderboard",
            "success",
          );
        } else {
          onShowToast(
            "Recording started on all cameras (Thunderboard not connected)",
            "success",
          );
        }
      }
    } catch (err) {
      console.error("Error starting recording:", err);
      if (onShowToast) onShowToast("Failed to start recording", "error");
    } finally {
      setLoading(false);
    }
  };

  // Global start recording - check for thunderboard first
  const handleStartRecording = () => {
    // Check if thunderboard is connected
    const thunderboard = cameras.find(
      (cam) => cam.id === "thunderboard" && cam.connected,
    );

    // If thunderboard is not connected, show warning modal
    if (!thunderboard) {
      setShowThunderboardWarning(true);
    } else {
      // Thunderboard is connected, start recording directly
      startRecordingConfirmed();
    }
  };

  // Global pause recording
  const handlePauseRecording = async () => {
    setLoading(true);
    try {
      await Promise.all(
        cameras
          .filter((cam) => cam.recording && cam.recording_status !== "paused")
          .map((cam) => cameraAPI.pauseRecording(cam.id)),
      );
      onUpdate();
      if (onShowToast) onShowToast("Recording paused", "info");
    } catch (err) {
      console.error("Error pausing recording:", err);
      if (onShowToast) onShowToast("Failed to pause recording", "error");
    } finally {
      setLoading(false);
    }
  };

  // Global resume recording
  const handleResumeRecording = async () => {
    setLoading(true);
    try {
      await Promise.all(
        cameras
          .filter((cam) => cam.recording && cam.recording_status === "paused")
          .map((cam) => cameraAPI.resumeRecording(cam.id)),
      );
      onUpdate();
      if (onShowToast) onShowToast("Recording resumed", "success");
    } catch (err) {
      console.error("Error resuming recording:", err);
      if (onShowToast) onShowToast("Failed to resume recording", "error");
    } finally {
      setLoading(false);
    }
  };

  // Global stop recording
  const handleStopRecording = async () => {
    setLoading(true);
    try {
      // Stop recording on all cameras
      await cameraAPI.stopAll();

      // Also stop Thunderboard streaming if it's streaming
      const thunderboard = cameras.find(
        (cam) => cam.id === "thunderboard" && cam.recording,
      );
      if (thunderboard) {
        try {
          await thunderboardAPI.stopStreaming();
          console.log("Thunderboard streaming stopped");
        } catch (thunderboardErr) {
          console.error(
            "Error stopping Thunderboard streaming:",
            thunderboardErr,
          );
          // Continue even if Thunderboard streaming stop fails
        }
      }

      onUpdate();
      if (onShowToast)
        onShowToast(
          "Recording stopped on all cameras and Thunderboard",
          "success",
        );
    } catch (err) {
      console.error("Error stopping recording:", err);
      // Check if it's a timeout error
      if (err.code === "ECONNABORTED" || err.message?.includes("timeout")) {
        if (onShowToast)
          onShowToast(
            "Stop request timed out, but recording may have stopped. Please check camera status.",
            "warning",
          );
      } else {
        if (onShowToast) onShowToast("Failed to stop recording", "error");
      }
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="global-controls">
      <div className="controls-header">
        <h3>Global Controls</h3>
      </div>

      <div className="controls-grid">
        {/* Connection Controls */}
        <div className="control-group">
          {allConnected ? (
            <button
              className="btn-global disconnect"
              onClick={handleDisconnectAll}
              disabled={loading}
            >
              <FiPower />
              Disconnect All
            </button>
          ) : (
            <button
              className="btn-global connect"
              onClick={handleConnectAll}
              disabled={loading}
            >
              <FiPower />
              Connect All
            </button>
          )}
        </div>

        {/* Preview Controls */}
        <div className="control-group">
          {anyPreviewing ? (
            <button
              className="btn-global preview-stop"
              onClick={handleStopPreview}
              disabled={loading}
            >
              <FiEyeOff />
              Stop Preview
            </button>
          ) : (
            <button
              className="btn-global preview-start"
              onClick={handleStartPreview}
              disabled={loading || !anyConnected}
            >
              <FiEye />
              Start Preview
            </button>
          )}
        </div>

        {/* Recording Controls */}
        <div className="control-group recording-group">
          <div className="recording-buttons">
            {anyRecording ? (
              <>
                {anyPaused && (
                  <button
                    className="btn-global resume"
                    onClick={handleResumeRecording}
                    disabled={loading}
                  >
                    <FiPlay />
                    Resume
                  </button>
                )}
                {anyActiveRecording && (
                  <button
                    className="btn-global pause"
                    onClick={handlePauseRecording}
                    disabled={loading}
                  >
                    <FiPause />
                    Pause
                  </button>
                )}
                <button
                  className="btn-global stop"
                  onClick={handleStopRecording}
                  disabled={loading}
                >
                  <FiSquare />
                  Stop Recording
                </button>
              </>
            ) : (
              <button
                className="btn-global start"
                onClick={handleStartRecording}
                disabled={loading || !requiredCamerasConnected}
              >
                <FiPlay />
                Start Recording All
              </button>
            )}
          </div>
        </div>
      </div>

      {/* Toast Notification */}
      {loading && (
        <Toast
          message="Operation in progress..."
          type="info"
          duration={5000}
          onClose={() => {}}
        />
      )}

      {/* Thunderboard Warning Modal */}
      <ConfirmationModal
        isOpen={showThunderboardWarning}
        onClose={() => setShowThunderboardWarning(false)}
        onConfirm={startRecordingConfirmed}
        title="Environment Sensor Not Connected"
        message="The Environment Sensor (Thunderboard) is not connected. You can try clicking 'Connect All' to attempt connecting the sensor several times. Do you want to proceed with recording without the environment sensor?"
        confirmText="Start Recording Anyway"
        cancelText="Cancel"
      />
    </div>
  );
};

export default GlobalControls;
