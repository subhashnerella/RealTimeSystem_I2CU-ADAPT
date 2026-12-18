import React, { useState, useEffect } from "react";
import {
  FiCircle,
  FiCheckCircle,
  FiXCircle,
  FiChevronDown,
  FiChevronUp,
  FiEye,
  FiEyeOff,
  FiPlay,
  FiSquare,
  FiPower,
  FiPause,
} from "react-icons/fi";
import { cameraAPI } from "../services/api";
import PTZControl from "./PTZControl";
import "./CameraPanel.css";

const CameraPanel = ({
  camera,
  showControls,
  onToggleControls,
  onPreviewChange,
  onShowToast,
}) => {
  const [loading, setLoading] = useState(false);

  // Use camera.isPreviewing from parent state
  const isPreviewing = camera.isPreviewing;

  // Get preview URL if camera is previewing
  const previewUrl = isPreviewing ? cameraAPI.getPreviewUrl(camera.id) : null;

  // Individual camera control handlers (only used when showControls is true)
  const handleConnect = async () => {
    setLoading(true);
    try {
      const result = await cameraAPI.connect(camera.id);
      // Check if the backend returned success: false
      if (result && result.success === false) {
        const message = result.message || "Failed to connect";
        if (onShowToast) onShowToast(`${camera.name}: ${message}`, "error");
      } else if (result && result.success === true) {
        if (onShowToast) onShowToast(`${camera.name} connected`, "success");
      } else {
        // Fallback: if response format is unexpected, show success (backward compatibility)
        if (onShowToast) onShowToast(`${camera.name} connected`, "success");
      }
    } catch (err) {
      const message =
        err.response?.data?.detail ||
        err.response?.data?.message ||
        err.message ||
        "Failed to connect";
      if (onShowToast) onShowToast(`${camera.name}: ${message}`, "error");
    } finally {
      setLoading(false);
    }
  };

  const handleDisconnect = async () => {
    setLoading(true);
    try {
      await cameraAPI.disconnect(camera.id);
      if (onShowToast) onShowToast(`${camera.name} disconnected`, "success");
    } catch (err) {
      const message =
        err.response?.data?.message || err.message || "Failed to disconnect";
      if (onShowToast) onShowToast(`${camera.name}: ${message}`, "error");
    } finally {
      setLoading(false);
    }
  };

  const handleStartPreview = async () => {
    setLoading(true);
    try {
      await cameraAPI.startPreview(camera.id);
      onPreviewChange(camera.id, true);
      if (onShowToast) onShowToast(`${camera.name} preview started`, "success");
    } catch (err) {
      const message = err.response?.data?.message || "Failed to start preview";
      if (onShowToast) onShowToast(`${camera.name}: ${message}`, "error");
    } finally {
      setLoading(false);
    }
  };

  const handleStopPreview = async () => {
    setLoading(true);
    try {
      await cameraAPI.stopPreview(camera.id);
      onPreviewChange(camera.id, false);
      if (onShowToast) onShowToast(`${camera.name} preview stopped`, "success");
    } catch (err) {
      const message = err.response?.data?.message || "Failed to stop preview";
      if (onShowToast) onShowToast(`${camera.name}: ${message}`, "error");
    } finally {
      setLoading(false);
    }
  };

  const handleStartRecording = async () => {
    setLoading(true);
    try {
      await cameraAPI.startRecording(camera.id);
      if (onShowToast)
        onShowToast(`${camera.name} recording started`, "success");
    } catch (err) {
      const message =
        err.response?.data?.message ||
        err.message ||
        "Failed to start recording";
      if (onShowToast) onShowToast(`${camera.name}: ${message}`, "error");
    } finally {
      setLoading(false);
    }
  };

  const handlePauseRecording = async () => {
    setLoading(true);
    try {
      await cameraAPI.pauseRecording(camera.id);
      if (onShowToast) onShowToast(`${camera.name} recording paused`, "info");
    } catch (err) {
      const message =
        err.response?.data?.message || "Failed to pause recording";
      if (onShowToast) onShowToast(`${camera.name}: ${message}`, "error");
    } finally {
      setLoading(false);
    }
  };

  const handleResumeRecording = async () => {
    setLoading(true);
    try {
      await cameraAPI.resumeRecording(camera.id);
      if (onShowToast)
        onShowToast(`${camera.name} recording resumed`, "success");
    } catch (err) {
      const message =
        err.response?.data?.message || "Failed to resume recording";
      if (onShowToast) onShowToast(`${camera.name}: ${message}`, "error");
    } finally {
      setLoading(false);
    }
  };

  const handleStopRecording = async () => {
    setLoading(true);
    try {
      await cameraAPI.stopRecording(camera.id);
      if (onShowToast)
        onShowToast(`${camera.name} recording stopped`, "success");
    } catch (err) {
      console.log("stop recording error", err);
      // Check if it's a timeout error
      if (err.code === "ECONNABORTED" || err.message?.includes("timeout")) {
        if (onShowToast)
          onShowToast(
            `${camera.name}: Stop request timed out, but recording may have stopped. Please check status.`,
            "warning"
          );
      } else {
        const message =
          err.response?.data?.message || "Failed to stop recording";
        if (onShowToast) onShowToast(`${camera.name}: ${message}`, "error");
      }
    } finally {
      setLoading(false);
    }
  };

  const formatDuration = (seconds) => {
    const hrs = Math.floor(seconds / 3600);
    const mins = Math.floor((seconds % 3600) / 60);
    const secs = seconds % 60;
    return `${hrs.toString().padStart(2, "0")}:${mins.toString().padStart(2, "0")}:${secs.toString().padStart(2, "0")}`;
  };

  return (
    <div className="camera-panel">
      {/* Header with toggle */}
      <div className="panel-header">
        <div className="camera-title">
          <h2>{camera.name}</h2>
          {/* <span className="camera-type">{camera.type}</span> */}
        </div>
        <div className="header-right">
          <div className="connection-status">
            {camera.connected ? (
              <>
                <FiCheckCircle className="status-icon connected" />
                <span className="status-text">Connected</span>
              </>
            ) : (
              <>
                <FiXCircle className="status-icon disconnected" />
                <span className="status-text">Disconnected</span>
              </>
            )}
          </div>
          <button className="btn-toggle" onClick={onToggleControls}>
            {showControls ? <FiChevronUp /> : <FiChevronDown />}
            {showControls ? "Hide" : "Show"} Controls
          </button>
        </div>
      </div>

      {/* Recording status banner (always visible) */}
      {camera.recording && (
        <div className="recording-banner">
          <FiCircle
            className={`rec-icon ${camera.recording_status === "paused" ? "paused" : ""}`}
          />
          <span className="rec-text">
            {camera.recording_status === "paused" ? "PAUSED" : "RECORDING"}
          </span>
          <span className="rec-duration">
            {formatDuration(camera.recordingDuration || 0)}
          </span>
        </div>
      )}

      {/* Preview Window - Same layout for all cameras */}
      <div className="preview-container">
        {/* Amcrest with controls: Split preview window internally */}
        {camera.id === "amcrest" && showControls ? (
          <div className="preview-window preview-split">
            {/* Left: Preview */}
            <div className="split-preview-half">
              {isPreviewing && previewUrl ? (
                <>
                  <img
                    src={previewUrl}
                    alt={`${camera.name} Preview`}
                    key={previewUrl}
                  />
                  <div className="preview-hint open">
                    💡 Close preview for better performance
                  </div>
                </>
              ) : (
                <div className="preview-placeholder">
                  <FiEye className="placeholder-icon" />
                  <p>{camera.connected ? "Start Preview" : "Disconnected"}</p>
                </div>
              )}
            </div>

            {/* Right: PTZ Controls */}
            <div className="split-ptz-half">
              <PTZControl cameraId={camera.id} />
            </div>
          </div>
        ) : (
          /* Normal preview window for all other cases */
          <div className="preview-window">
            {isPreviewing && previewUrl ? (
              <>
                <img
                  src={previewUrl}
                  alt={`${camera.name} Preview`}
                  key={previewUrl}
                />
                <div className="preview-hint open">
                  💡 Tip: Close preview for better recording performance !
                  <br />
                  If preview is not working, try stopping and starting preview
                  again.
                </div>
              </>
            ) : (
              <div className="preview-placeholder">
                <FiEye className="placeholder-icon" />
                <p>
                  {camera.connected
                    ? 'Click "Start Preview" to see live feed'
                    : "Camera disconnected"}
                </p>
                {camera.connected && (
                  <div className="preview-hint closed">
                    Preview closed for optimal performance
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Individual Controls (same for all cameras when controls shown) */}
      {showControls && (
        <div className="individual-controls slide-in">
          <h4>Individual Controls</h4>

          <div className="control-section">
            {camera.connected ? (
              <button
                className="btn-control disconnect"
                onClick={handleDisconnect}
                disabled={loading}
              >
                <FiPower />
                Disconnect
              </button>
            ) : (
              <button
                className="btn-control connect"
                onClick={handleConnect}
                disabled={loading}
              >
                <FiPower />
                Connect
              </button>
            )}
          </div>

          <div className="control-section">
            {isPreviewing ? (
              <button
                className="btn-control preview-stop"
                onClick={handleStopPreview}
                disabled={loading}
              >
                <FiEyeOff />
                Stop Preview
              </button>
            ) : (
              <button
                className="btn-control preview-start"
                onClick={handleStartPreview}
                disabled={loading || !camera.connected}
              >
                <FiEye />
                Start Preview
              </button>
            )}
          </div>

          <div className="control-section">
            <div className="button-group">
              {camera.recording ? (
                <>
                  {camera.recording_status === "paused" ? (
                    <button
                      className="btn-control resume"
                      onClick={handleResumeRecording}
                      disabled={loading}
                    >
                      <FiPlay />
                      Resume
                    </button>
                  ) : (
                    <button
                      className="btn-control pause"
                      onClick={handlePauseRecording}
                      disabled={loading}
                    >
                      <FiPause />
                      Pause
                    </button>
                  )}
                  <button
                    className="btn-control stop"
                    onClick={handleStopRecording}
                    disabled={loading}
                  >
                    <FiSquare />
                    Stop
                  </button>
                </>
              ) : (
                <button
                  className="btn-control start"
                  onClick={handleStartRecording}
                  disabled={loading || !camera.connected}
                >
                  <FiPlay />
                  Start Recording
                </button>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

export default CameraPanel;
