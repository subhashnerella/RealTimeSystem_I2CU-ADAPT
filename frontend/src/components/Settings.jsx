import React, { useState, useEffect } from "react";
import {
  FiArrowLeft,
  FiFolder,
  FiSettings as FiSettingsIcon,
  FiFolderPlus,
  FiCheck,
  FiX,
  FiUser,
  FiLock,
  FiCpu,
  FiRefreshCw,
  FiDatabase,
  FiHardDrive,
  FiCloud,
} from "react-icons/fi";
import { settingsAPI } from "../services/api";
import ConfirmationModal from "./ConfirmationModal";
import "./Settings.css";

// Storage modes (issue #4). The backend refuses a change while anything is recording.
const STORAGE_MODES = [
  {
    value: "inference_only",
    title: "Inference only",
    badge: "Default",
    icon: FiCloud,
    description:
      "Every recording on this computer is deleted once its AI results are confirmed in MongoDB, including recordings made before switching. Nothing is copied to the shared drive.",
    confirm:
      "All recordings on this computer, including ones made before this switch, will be deleted as soon as their AI results are confirmed in MongoDB. Recordings without AI results are processed first. Nothing more will be copied to the shared drive.",
  },
  {
    value: "local_transfer",
    title: "Store and transfer",
    icon: FiHardDrive,
    description:
      "Recordings are kept on this computer (RGB video encrypted) and copied to the shared drive when the cart is on Ethernet. AI results are also saved to MongoDB.",
    confirm:
      "From now on, recordings will be kept on this computer and copied to the shared drive when the cart is on Ethernet.",
  },
];

const Settings = ({ onBack }) => {
  const [settings, setSettings] = useState({
    recording_path: "",
    auto_save: true,
    encryption_enabled: false,
  });
  const [aiSettings, setAISettings] = useState({
    default_fps: 1,
    include_mesh_landmarks: true,
    recording_fps: 1,
    ai_processing_fps: 1,
    amcrest_fps: 1,
    realsense_fps: 1,
  });
  const [loading, setLoading] = useState(true);
  const [message, setMessage] = useState(null);
  const [isLoggedIn, setIsLoggedIn] = useState(false);
  const [loginForm, setLoginForm] = useState({ username: "", password: "" });
  const [loginError, setLoginError] = useState("");
  const [savingAI, setSavingAI] = useState(false);
  const [storage, setStorage] = useState(null);
  const [pendingMode, setPendingMode] = useState(null);
  const [savingMode, setSavingMode] = useState(false);

  // Settings login, set at build time in frontend/.env.local (VITE_ADMIN_PASSWORD).
  // With no password set, the settings page stays locked.
  const ADMIN_USERNAME = "admin";
  const ADMIN_PASSWORD = import.meta.env.VITE_ADMIN_PASSWORD || "";

  useEffect(() => {
    if (isLoggedIn) {
      loadSettings();
    }
  }, [isLoggedIn]);

  // Keep the storage mode panel current: whether something is recording decides if it can change
  useEffect(() => {
    if (!isLoggedIn) return;
    loadStorageMode();
    const interval = setInterval(loadStorageMode, 10000);
    return () => clearInterval(interval);
  }, [isLoggedIn]);

  const loadStorageMode = async () => {
    try {
      setStorage(await settingsAPI.getStorageMode());
    } catch (err) {
      console.error("Failed to load storage mode:", err);
    }
  };

  const requestStorageMode = (mode) => {
    if (!storage || mode === storage.mode || savingMode) return;
    setPendingMode(mode);
  };

  const handleConfirmStorageMode = async () => {
    const mode = pendingMode;
    setPendingMode(null);
    setSavingMode(true);
    try {
      const response = await settingsAPI.updateStorageMode(mode);
      setStorage(response);
      setMessage({
        type: "success",
        text: response.message || "Storage mode changed",
      });
      setTimeout(() => setMessage(null), 3000);
    } catch (err) {
      console.error("Failed to change storage mode:", err);
      setMessage({
        type: "error",
        text:
          err.response?.data?.detail || "Failed to change storage mode",
      });
      loadStorageMode();
    } finally {
      setSavingMode(false);
    }
  };

  const loadSettings = async () => {
    setLoading(true);
    try {
      const data = await settingsAPI.getSettings();
      const tempSettings = {
        recording_path: data?.local_storage?.path,
        auto_save: true,
        encryption_enabled: true,
      };
      setSettings(tempSettings);

      // Load AI processing settings
      try {
        const aiData = await settingsAPI.getAIProcessingSettings();
        setAISettings(aiData);
      } catch (aiErr) {
        console.error("Failed to load AI settings:", aiErr);
        setMessage({
          type: "warning",
          text: "Failed to load AI processing settings",
        });
      }
    } catch (err) {
      setMessage({ type: "error", text: "Failed to load settings" });
    } finally {
      setLoading(false);
    }
  };

  const handleOpenRecordingFolder = async () => {
    try {
      if (settings.recording_path) {
        await window.electronAPI.openFolder(settings.recording_path);
      } else {
        setMessage({ type: "error", text: "No recording path set" });
      }
    } catch (err) {
      console.error("Failed to open folder:", err);
      setMessage({ type: "error", text: "Failed to open folder in explorer" });
    }
  };

  const handleLoginSubmit = (e) => {
    e.preventDefault();
    setLoginError("");

    if (
      ADMIN_PASSWORD !== "" &&
      loginForm.username === ADMIN_USERNAME &&
      loginForm.password === ADMIN_PASSWORD
    ) {
      setIsLoggedIn(true);
      setLoginError("");
    } else {
      setLoginError("Invalid username or password");
    }
  };

  const handleLoginChange = (field, value) => {
    setLoginForm((prev) => ({ ...prev, [field]: value }));
    setLoginError("");
  };

  const handleAISettingChange = (field, value) => {
    setAISettings((prev) => ({ ...prev, [field]: value }));
  };

  const handleRecordingFPSChange = (fps) => {
    // Update recording FPS for both cameras
    setAISettings((prev) => ({
      ...prev,
      recording_fps: fps,
      amcrest_fps: fps,
      realsense_fps: fps,
    }));
  };

  const handleAIProcessingFPSChange = (fps) => {
    // Update AI processing FPS
    setAISettings((prev) => ({
      ...prev,
      ai_processing_fps: fps,
    }));
  };

  const handleSaveAISettings = async () => {
    setSavingAI(true);
    try {
      const response = await settingsAPI.updateAIProcessingSettings(aiSettings);
      setMessage({
        type: "success",
        text: response.message || "AI processing settings saved successfully",
      });

      // Clear message after 3 seconds
      setTimeout(() => setMessage(null), 3000);
    } catch (err) {
      console.error("Failed to save AI settings:", err);
      setMessage({
        type: "error",
        text: "Failed to save AI processing settings",
      });
    } finally {
      setSavingAI(false);
    }
  };

  const handleResetAISettings = async () => {
    setSavingAI(true);
    try {
      const response = await settingsAPI.resetAIProcessingSettings();
      setAISettings(response.settings);
      setMessage({
        type: "success",
        text: "AI processing settings reset to defaults",
      });

      // Clear message after 3 seconds
      setTimeout(() => setMessage(null), 3000);
    } catch (err) {
      console.error("Failed to reset AI settings:", err);
      setMessage({
        type: "error",
        text: "Failed to reset AI processing settings",
      });
    } finally {
      setSavingAI(false);
    }
  };

  // Show login form if not logged in
  if (!isLoggedIn) {
    return (
      <div className="settings-container fade-in">
        <div className="settings-header">
          <button className="btn-back" onClick={onBack}>
            <FiArrowLeft />
            Back
          </button>
          <h2>Settings</h2>
        </div>

        <div className="login-container">
          <div className="login-panel">
            <div className="login-header">
              <FiLock className="login-icon" />
              <h3>Authentication Required</h3>
              <p>Please login to access settings</p>
            </div>

            <form onSubmit={handleLoginSubmit} className="login-form">
              <div className="form-group">
                <label htmlFor="username">
                  <FiUser />
                  Username
                </label>
                <input
                  id="username"
                  type="text"
                  value={loginForm.username}
                  onChange={(e) =>
                    handleLoginChange("username", e.target.value)
                  }
                  placeholder="Enter username"
                  autoFocus
                  required
                />
              </div>

              <div className="form-group">
                <label htmlFor="password">
                  <FiLock />
                  Password
                </label>
                <input
                  id="password"
                  type="password"
                  value={loginForm.password}
                  onChange={(e) =>
                    handleLoginChange("password", e.target.value)
                  }
                  placeholder="Enter password"
                  required
                />
              </div>

              {loginError && <div className="login-error">{loginError}</div>}

              <button type="submit" className="btn-login">
                <FiLock />
                Login
              </button>
            </form>
          </div>
        </div>
      </div>
    );
  }

  if (loading) {
    return (
      <div className="settings-container fade-in">
        <div className="loading-state">
          <div className="spinner"></div>
          <p>Loading settings...</p>
        </div>
      </div>
    );
  }

  return (
    <div className="settings-container fade-in">
      <div className="settings-header">
        <button className="btn-back" onClick={onBack}>
          <FiArrowLeft />
          Back
        </button>
        <h2>Settings</h2>
      </div>

      {message && (
        <div className={`message ${message.type}`}>{message.text}</div>
      )}

      <div className="settings-content">
        <div className="settings-section storage-mode-section">
          <div className="section-header">
            <FiDatabase />
            <h3>Data Storage</h3>
          </div>

          {storage ? (
            <>
              <div className="storage-mode-options" role="radiogroup">
                {STORAGE_MODES.map((option) => {
                  const Icon = option.icon;
                  const isCurrent = option.value === storage.mode;
                  const needsMongo =
                    option.value === "inference_only" &&
                    !storage.mongodb_enabled;
                  const disabled =
                    !isCurrent &&
                    (savingMode ||
                      !storage.is_admin ||
                      !storage.can_switch ||
                      needsMongo);
                  return (
                    <button
                      key={option.value}
                      type="button"
                      role="radio"
                      aria-checked={isCurrent}
                      className={`storage-mode-option ${isCurrent ? "selected" : ""}`}
                      disabled={disabled}
                      onClick={() => requestStorageMode(option.value)}
                    >
                      <span className="storage-mode-option-header">
                        <Icon className="storage-mode-icon" />
                        <span className="storage-mode-title">
                          {option.title}
                        </span>
                        {option.badge && (
                          <span className="storage-mode-badge">
                            {option.badge}
                          </span>
                        )}
                        {isCurrent && (
                          <span className="storage-mode-current">
                            <FiCheck /> Current
                          </span>
                        )}
                      </span>
                      <span className="storage-mode-description">
                        {option.description}
                      </span>
                    </button>
                  );
                })}
              </div>

              {!storage.is_admin && (
                <p className="storage-mode-note">
                  Only admins can change the storage mode
                  {storage.admin_reason ? ` (${storage.admin_reason})` : ""}.
                </p>
              )}
              {storage.is_admin && !storage.can_switch && (
                <p className="storage-mode-note warning">
                  Stop recording to change the storage mode (
                  {storage.blocked_reasons.join("; ")}).
                </p>
              )}
              {!storage.mongodb_enabled && (
                <p className="storage-mode-note warning">
                  {storage.configured_mode === "inference_only"
                    ? "Inference only is selected, but MongoDB is turned off in this cart's settings.json, so recordings are being kept and transferred until it is turned on."
                    : "Inference only needs MongoDB, which is turned off in this cart's settings.json."}
                </p>
              )}
              {storage.last_cleanup?.waiting_for_mongodb > 0 && (
                <p className="storage-mode-note warning">
                  {storage.last_cleanup.waiting_for_mongodb} recording
                  {storage.last_cleanup.waiting_for_mongodb === 1
                    ? " is"
                    : "s are"}{" "}
                  waiting for MongoDB. They stay on this computer until MongoDB
                  confirms their AI results.
                </p>
              )}
              {storage.last_cleanup?.without_inference > 0 && (
                <p className="storage-mode-note warning">
                  {storage.last_cleanup.without_inference} older recording
                  {storage.last_cleanup.without_inference === 1
                    ? " has"
                    : "s have"}{" "}
                  no AI results and can no longer be processed (only the
                  encrypted video or depth zip is left). They are kept; see the
                  service log for which files.
                </p>
              )}
            </>
          ) : (
            <p className="storage-mode-note">Loading storage mode...</p>
          )}
        </div>

        <div className="settings-section">
          <div className="section-header">
            <FiFolder />
            <h3>Recording Settings</h3>
          </div>

          <div className="setting-item">
            <label>Recording Path</label>
            <div className="setting-value">
              {settings.recording_path || "Not set"}
            </div>
            <p className="setting-description">
              Directory where recordings will be saved
            </p>
          </div>

          <div className="setting-item">
            <label>Video Format</label>
            <div className="setting-value-group">
              <div className="format-item">
                <span className="format-label">Depth:</span>
                <span className="format-value">.zip.gpg</span>
              </div>
              <div className="format-item">
                <span className="format-label">RGB:</span>
                <span className="format-value">.flv.gpg</span>
              </div>
              <div className="format-item">
                <span className="format-label">Other data:</span>
                <span className="format-value">.gpg</span>
              </div>
            </div>
            <p className="setting-description">
              In Store and transfer mode every file kept on this computer is
              encrypted. In Inference only mode recordings are deleted instead.
            </p>
          </div>
        </div>

        <div className="settings-section">
          <div className="section-header">
            <FiSettingsIcon />
            <h3>General Settings</h3>
          </div>

          <div className="setting-item">
            <label>Auto-save recordings</label>
            <div className="setting-value">
              {settings.auto_save ? (
                <span className="status-enabled">
                  <FiCheck /> Enabled
                </span>
              ) : (
                <span className="status-disabled">
                  <FiX /> Disabled
                </span>
              )}
            </div>
            <p className="setting-description">
              Automatically save recordings without prompting
            </p>
          </div>

          <div className="setting-item">
            <label>Enable encryption</label>
            <div className="setting-value">
              {settings.encryption_enabled ? (
                <span className="status-enabled">
                  <FiCheck /> Enabled
                </span>
              ) : (
                <span className="status-disabled">
                  <FiX /> Disabled
                </span>
              )}
            </div>
            <p className="setting-description">
              Encrypt recorded files for security
            </p>
          </div>
        </div>

        <div className="settings-section ai-processing-section">
          <div className="section-header">
            <FiCpu />
            <h3>Recording & AI Settings</h3>
          </div>

          <div className="ai-settings-row">
            <div className="setting-item setting-item-half">
              <label>Include Mesh Landmarks</label>
              <div className="setting-control switch-button-container">
                <button
                  type="button"
                  className={`switch-button ${aiSettings.include_mesh_landmarks ? "active" : "inactive"}`}
                  onClick={() =>
                    handleAISettingChange(
                      "include_mesh_landmarks",
                      !aiSettings.include_mesh_landmarks
                    )
                  }
                >
                  <span className="switch-button-option left">
                    <FiCheck className="switch-icon" />
                    Enabled
                  </span>
                  <span className="switch-button-option right">
                    <FiX className="switch-icon" />
                    Disabled
                  </span>
                  <span
                    className={`switch-button-slider ${aiSettings.include_mesh_landmarks ? "left" : "right"}`}
                  ></span>
                </button>
              </div>
              <p className="setting-description">
                Include MediaPipe face mesh landmarks in JSON output. Disabling
                reduces file size and processing time.
              </p>
            </div>

            <div className="setting-item setting-item-half">
              <label>Recording FPS (Both Cameras)</label>
              <div className="fps-select-container">
                <select
                  className="fps-select"
                  value={aiSettings.recording_fps}
                  onChange={(e) =>
                    handleRecordingFPSChange(parseInt(e.target.value))
                  }
                >
                  {Array.from({ length: 30 }, (_, i) => i + 1).map((fps) => (
                    <option key={fps} value={fps}>
                      {fps} FPS
                    </option>
                  ))}
                </select>
                <div className="fps-recommendations">
                  <span className="fps-hint low">Low: 1-10 FPS</span>
                  <span className="fps-hint medium">Medium: 11-19 FPS</span>
                  <span className="fps-hint high">High: 20-30 FPS</span>
                </div>
              </div>
              <p className="setting-description">
                Recording frame rate for both RGB and Depth cameras (1-30 FPS).
                Higher FPS provides smoother video but creates larger files.
                This controls how many frames per second are saved to video
                files.
              </p>
            </div>

            <div className="setting-item setting-item-half">
              <label>AI Processing FPS</label>
              <div className="fps-select-container">
                <select
                  className="fps-select"
                  value={aiSettings.ai_processing_fps}
                  onChange={(e) =>
                    handleAIProcessingFPSChange(parseInt(e.target.value))
                  }
                >
                  {Array.from({ length: 30 }, (_, i) => i + 1).map((fps) => (
                    <option key={fps} value={fps}>
                      {fps} FPS
                    </option>
                  ))}
                </select>
                <div className="fps-recommendations">
                  <span className="fps-hint low">Low: 1-10 FPS</span>
                  <span className="fps-hint medium">Medium: 11-19 FPS</span>
                  <span className="fps-hint high">High: 20-30 FPS</span>
                </div>
              </div>
              <p className="setting-description">
                Frame rate for AI model processing (1-30 FPS). Controls how many
                frames per second are processed by AI models. Lower FPS reduces
                processing time and computational load.
              </p>
            </div>
          </div>

          <div className="ai-settings-actions">
            <button
              className="btn-save-ai"
              onClick={handleSaveAISettings}
              disabled={savingAI}
            >
              {savingAI ? (
                <>
                  <FiRefreshCw className="spinning" />
                  Saving...
                </>
              ) : (
                <>
                  <FiCheck />
                  Save AI Settings
                </>
              )}
            </button>
            <button
              className="btn-reset-ai"
              onClick={handleResetAISettings}
              disabled={savingAI}
            >
              <FiRefreshCw />
              Reset to Defaults
            </button>
          </div>
        </div>

        <div className="settings-actions">
          <button
            className="btn-open-folder"
            onClick={handleOpenRecordingFolder}
            disabled={!settings.recording_path}
            title="Open recording folder in file explorer"
          >
            <FiFolderPlus />
            Open Recording Folder
          </button>
        </div>
      </div>

      <ConfirmationModal
        isOpen={pendingMode !== null}
        onClose={() => setPendingMode(null)}
        onConfirm={handleConfirmStorageMode}
        title={`Switch to ${STORAGE_MODES.find((m) => m.value === pendingMode)?.title ?? ""}?`}
        message={STORAGE_MODES.find((m) => m.value === pendingMode)?.confirm}
        confirmText="Switch mode"
      />
    </div>
  );
};

export default Settings;
