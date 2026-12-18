import React from "react";
import { FiVideo, FiUser } from "react-icons/fi";
import { useCameraContext } from "../context/CameraContext";
import "./Header.css";

const Header = ({ username }) => {
  const { apiStatus, cameras } = useCameraContext();

  // Find each device type
  const depthCamera = cameras.find(
    (cam) => cam.id === "realsense" || cam.id === "femtomega"
  );
  const rgbCamera = cameras.find((cam) => cam.id === "amcrest");
  const thunderboard = cameras.find((cam) => cam.id === "thunderboard");

  return (
    <header className="header">
      <div className="header-left">
        <div className="logo">
          <FiVideo className="logo-icon" />
          <h1>Camera Recording Tool</h1>
        </div>

        <div className="status-group">
          <div className="api-status">
            <span className={`status-indicator status-${apiStatus}`}></span>
            <span className="status-text">
              {apiStatus === "connected"
                ? "API Connected"
                : apiStatus === "disconnected"
                  ? "API Disconnected"
                  : "Checking..."}
            </span>
          </div>

          <div className="device-statuses">
            <div className="device-status">
              <span
                className={`status-indicator status-${
                  depthCamera?.connected ? "connected" : "disconnected"
                }`}
              ></span>
              <span className="status-text">
                Depth {depthCamera?.connected ? "Connected" : "Disconnected"}
              </span>
            </div>

            <div className="device-status">
              <span
                className={`status-indicator status-${
                  rgbCamera?.connected ? "connected" : "disconnected"
                }`}
              ></span>
              <span className="status-text">
                RGB {rgbCamera?.connected ? "Connected" : "Disconnected"}
              </span>
            </div>

            <div className="device-status">
              <span
                className={`status-indicator status-${
                  thunderboard?.connected ? "connected" : "disconnected"
                }`}
              ></span>
              <span className="status-text">
                Environment Sensor{" "}
                {thunderboard?.connected ? "Connected" : "Disconnected"}
              </span>
            </div>
          </div>
        </div>
      </div>

      <nav className="header-nav">
        {username && (
          <div className="user-info">
            <FiUser className="user-icon" />
            <span className="username">{username}</span>
          </div>
        )}
      </nav>
    </header>
  );
};

export default Header;
