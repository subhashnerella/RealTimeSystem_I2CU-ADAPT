import React, { useState } from "react";
import {
  FiChevronUp,
  FiChevronDown,
  FiChevronLeft,
  FiChevronRight,
  FiZoomIn,
  FiZoomOut,
  FiBookmark,
  FiMapPin,
} from "react-icons/fi";
import { cameraAPI } from "../services/api";
import "./PTZControl.css";

const PTZControl = ({ cameraId }) => {
  const [speed, setSpeed] = useState(4);
  const [duration, setDuration] = useState(0.1);
  const [presetNumber, setPresetNumber] = useState(1);
  const [message, setMessage] = useState("");
  const [loading, setLoading] = useState(false);

  const showMessage = (msg, isError = false) => {
    setMessage(msg);
    setTimeout(() => setMessage(""), 3000);
  };

  const handleMove = async (direction) => {
    setLoading(true);
    try {
      const result = await cameraAPI.ptzMove(direction, speed, duration);
      if (!result.success) {
        showMessage(result.message, true);
      }
    } catch (error) {
      showMessage(error.response?.data?.message || "Movement failed", true);
    } finally {
      setLoading(false);
    }
  };

  const handleZoom = async (direction) => {
    setLoading(true);
    try {
      const result = await cameraAPI.ptzZoom(direction, speed, duration);
      if (!result.success) {
        showMessage(result.message, true);
      }
    } catch (error) {
      showMessage(error.response?.data?.message || "Zoom failed", true);
    } finally {
      setLoading(false);
    }
  };

  const handleSetPreset = async () => {
    setLoading(true);
    try {
      const result = await cameraAPI.ptzSetPreset(presetNumber);
      if (result.success) {
        showMessage(`Preset ${presetNumber} saved!`);
      } else {
        showMessage(result.message, true);
      }
    } catch (error) {
      showMessage(
        error.response?.data?.message || "Failed to save preset",
        true,
      );
    } finally {
      setLoading(false);
    }
  };

  const handleGotoPreset = async () => {
    setLoading(true);
    try {
      const result = await cameraAPI.ptzGotoPreset(presetNumber);
      if (result.success) {
        showMessage(`Moving to preset ${presetNumber}`);
      } else {
        showMessage(result.message, true);
      }
    } catch (error) {
      showMessage(
        error.response?.data?.message || "Failed to go to preset",
        true,
      );
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="ptz-control-panel">
      <div className="ptz-header">
        <h3>PTZ Controls</h3>
        {message && (
          <div
            className={`ptz-message ${message.includes("fail") || message.includes("error") ? "error" : "success"}`}
          >
            {message}
          </div>
        )}
      </div>

      <div className="ptz-content">
        {/* Joystick Control */}
        <div className="joystick-section">
          <h4>Movement</h4>
          <div className="joystick-container">
            <div className="joystick-grid">
              {/* Top row */}
              <button
                className="ptz-btn diagonal"
                onClick={() => handleMove("upleft")}
                disabled={loading}
                title="Move Up-Left"
              >
                <div className="diagonal-arrow up-left"></div>
              </button>
              <button
                className="ptz-btn direction up"
                onClick={() => handleMove("up")}
                disabled={loading}
                title="Move Up"
              >
                <FiChevronUp />
              </button>
              <button
                className="ptz-btn diagonal"
                onClick={() => handleMove("upright")}
                disabled={loading}
                title="Move Up-Right"
              >
                <div className="diagonal-arrow up-right"></div>
              </button>

              {/* Middle row */}
              <button
                className="ptz-btn direction left"
                onClick={() => handleMove("left")}
                disabled={loading}
                title="Move Left"
              >
                <FiChevronLeft />
              </button>
              <div className="ptz-center"></div>
              <button
                className="ptz-btn direction right"
                onClick={() => handleMove("right")}
                disabled={loading}
                title="Move Right"
              >
                <FiChevronRight />
              </button>

              {/* Bottom row */}
              <button
                className="ptz-btn diagonal"
                onClick={() => handleMove("downleft")}
                disabled={loading}
                title="Move Down-Left"
              >
                <div className="diagonal-arrow down-left"></div>
              </button>
              <button
                className="ptz-btn direction down"
                onClick={() => handleMove("down")}
                disabled={loading}
                title="Move Down"
              >
                <FiChevronDown />
              </button>
              <button
                className="ptz-btn diagonal"
                onClick={() => handleMove("downright")}
                disabled={loading}
                title="Move Down-Right"
              >
                <div className="diagonal-arrow down-right"></div>
              </button>
            </div>
          </div>
        </div>

        {/* Zoom Controls */}
        <div className="zoom-section">
          <h4>Zoom</h4>
          <div className="zoom-buttons">
            <button
              className="ptz-btn zoom-btn zoom-in"
              onClick={() => handleZoom("in")}
              disabled={loading}
              title="Zoom In"
            >
              <FiZoomIn />
              <span>In</span>
            </button>
            <button
              className="ptz-btn zoom-btn zoom-out"
              onClick={() => handleZoom("out")}
              disabled={loading}
              title="Zoom Out"
            >
              <FiZoomOut />
              <span>Out</span>
            </button>
          </div>
        </div>

        {/* Control Parameters */}
        <div className="parameters-section">
          <h4>Movement Settings</h4>
          <div className="parameter-controls">
            <div className="parameter-item">
              <label>
                Movement Speed <span className="param-value">{speed}</span>
              </label>
              <input
                type="range"
                min="1"
                max="8"
                value={speed}
                onChange={(e) => setSpeed(parseInt(e.target.value))}
                className="slider"
                title="How fast the camera moves"
              />
              <div className="slider-labels">
                <span>Slower</span>
                <span>Faster</span>
              </div>
            </div>

            <div className="parameter-item">
              <label>
                Movement Distance{" "}
                <span className="param-value">{duration.toFixed(1)}s</span>
              </label>
              <input
                type="range"
                min="0.1"
                max="2.0"
                step="0.1"
                value={duration}
                onChange={(e) => setDuration(parseFloat(e.target.value))}
                className="slider"
                title="How far the camera moves with each button press"
              />
              <div className="slider-labels">
                <span>Shorter</span>
                <span>Longer</span>
              </div>
            </div>
          </div>
        </div>

        {/* Saved Positions Controls */}
        <div className="preset-section">
          <h4>Saved Positions</h4>
          <div className="preset-controls">
            <div className="preset-input-group">
              <label>Position #</label>
              <input
                type="number"
                min="1"
                max="255"
                value={presetNumber}
                onChange={(e) => setPresetNumber(parseInt(e.target.value) || 1)}
                className="preset-input"
                title="Enter a number from 1-255 to identify this position"
              />
            </div>
            <div className="preset-buttons">
              <button
                className="ptz-btn preset-btn save"
                onClick={handleSetPreset}
                disabled={loading}
                title="Save camera's current position to this number"
              >
                <FiBookmark />
                <span>Save</span>
              </button>
              <button
                className="ptz-btn preset-btn goto"
                onClick={handleGotoPreset}
                disabled={loading}
                title="Move camera to this saved position"
              >
                <FiMapPin />
                <span>Go To</span>
              </button>
            </div>
          </div>
        </div>

        {/* Quick Tips */}
        <div className="ptz-tips">
          <small>
            💡 <strong>Tip:</strong> Use slower speed + shorter distance for
            precise adjustments
          </small>
        </div>
      </div>
    </div>
  );
};

export default PTZControl;
