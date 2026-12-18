import React, { useState, useEffect } from "react";
import { FiVideo, FiSettings, FiInfo, FiExternalLink } from "react-icons/fi";
import { settingsAPI, systemAPI } from "../services/api";
import { version as UI_VERSION } from "../../package.json";
import "./Sidebar.css";

const Sidebar = ({
  currentView,
  setCurrentView,
  onOpenPatientPanel,
  currentPatient,
}) => {
  const [currentFPS, setCurrentFPS] = useState(null);
  const [storageMode, setStorageMode] = useState(null);
  const [backendVersion, setBackendVersion] = useState(null);

  // Storage mode (issue #4), so staff can see whether recordings are kept on this computer.
  // Re-read on every view change and every 10 seconds, so a switch on the Settings page shows up.
  useEffect(() => {
    const loadStorageMode = async () => {
      try {
        const data = await settingsAPI.getStorageMode();
        setStorageMode(data.mode || null);
      } catch (err) {
        setStorageMode(null);
      }
    };

    loadStorageMode();
    const interval = setInterval(loadStorageMode, 10000);
    return () => clearInterval(interval);
  }, [currentView]);

  // Backend version is the git tag it runs; re-check so an update or restart shows up
  useEffect(() => {
    const loadBackendVersion = async () => {
      try {
        const data = await systemAPI.getVersion();
        setBackendVersion(data.describe || null);
      } catch (err) {
        setBackendVersion(null);
      }
    };

    loadBackendVersion();
    const interval = setInterval(loadBackendVersion, 60000);
    return () => clearInterval(interval);
  }, []);

  useEffect(() => {
    const loadFPS = async () => {
      try {
        const aiSettings = await settingsAPI.getAIProcessingSettings();
        // Use recording_fps as the current FPS (unified FPS for both cameras)
        setCurrentFPS(aiSettings.recording_fps || null);
      } catch (err) {
        console.error("Failed to load FPS settings:", err);
        // Don't set error state, just leave it as null
      }
    };

    loadFPS();
    // Refresh FPS every 30 seconds to catch updates
    const interval = setInterval(loadFPS, 30000);
    return () => clearInterval(interval);
  }, []);

  // Refresh FPS when returning from settings view
  useEffect(() => {
    if (currentView !== "settings") {
      const loadFPS = async () => {
        try {
          const aiSettings = await settingsAPI.getAIProcessingSettings();
          setCurrentFPS(aiSettings.recording_fps || null);
        } catch (err) {
          // Silently fail
        }
      };
      loadFPS();
    }
  }, [currentView]);
  const handleLaunchActiLife = () => {
    if (window.electronAPI && window.electronAPI.launchApp) {
      window.electronAPI.launchApp("actilife").catch((err) => {
        console.error("Failed to launch ActiLife:", err);
        alert(
          "Failed to launch ActiLife. Please make sure the application is installed."
        );
      });
    } else {
      alert("External app launch is not available in this environment.");
    }
  };

  return (
    <div className="sidebar">
      <div className="sidebar-header">
        <h3>Navigation</h3>
      </div>

      <div className="sidebar-content">
        <ul className="sidebar-menu">
          <li
            className={`sidebar-menu-item ${currentView === "cameras" ? "active" : ""}`}
            onClick={() => setCurrentView("cameras")}
          >
            <FiVideo className="sidebar-icon" />
            <span>Cameras</span>
          </li>
          <li className="sidebar-menu-item" onClick={onOpenPatientPanel}>
            <div className="menu-item-content">
              <div className="menu-item-main">
                <FiInfo className="sidebar-icon" />
                <span>Patient Info</span>
              </div>
              {currentPatient ? (
                <span className="menu-item-subtext">{currentPatient}</span>
              ) : (
                <span className="menu-item-subtext no-patient">
                  No active patient
                </span>
              )}
            </div>
          </li>
          <li
            className={`sidebar-menu-item ${currentView === "settings" ? "active" : ""}`}
            onClick={() => setCurrentView("settings")}
          >
            <div className="menu-item-content">
              <div className="menu-item-main">
                <FiSettings className="sidebar-icon" />
                <span>Settings</span>
              </div>
              {currentFPS !== null ? (
                <span className="menu-item-subtext">
                  Current: {currentFPS} FPS
                </span>
              ) : (
                <span className="menu-item-subtext no-patient">Loading...</span>
              )}
              {storageMode && (
                <span className="menu-item-subtext">
                  Storage:{" "}
                  {storageMode === "inference_only"
                    ? "Inference only"
                    : "Store and transfer"}
                </span>
              )}
            </div>
          </li>
          <li
            className="sidebar-menu-item sidebar-menu-item-external"
            onClick={handleLaunchActiLife}
          >
            <FiExternalLink className="sidebar-icon" />
            <span>ActiLife</span>
          </li>
        </ul>
      </div>

      <div className="sidebar-footer">
        <span className="version-text">UI v{UI_VERSION}</span>
        <span className="version-text">
          Backend {backendVersion || "unavailable"}
        </span>
      </div>
    </div>
  );
};

export default Sidebar;
