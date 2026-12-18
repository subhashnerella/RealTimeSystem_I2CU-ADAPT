import React, { useState, useEffect, useCallback, useRef } from "react";
import { FiPower, FiThermometer, FiDroplet } from "react-icons/fi";
import { thunderboardAPI } from "../services/api";
import "./EnvironmentControls.css";
import Toast from "./Toast";

const formatValue = (value, suffix, decimals = 1) => {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return "—";
  }
  const n = Number(value);
  const str = decimals === 0 ? String(Math.round(n)) : n.toFixed(decimals);
  return suffix ? `${str} ${suffix}` : str;
};

const EnvironmentControls = ({ cameras, onUpdate, onShowToast }) => {
  const [loading, setLoading] = useState(false);
  const [sensorData, setSensorData] = useState(null);
  const pollRef = useRef(null);

  const thunderboard = cameras?.find((c) => c.id === "thunderboard");
  const connected = thunderboard?.connected === true;

  const stopPolling = useCallback(() => {
    if (pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }
  }, []);

  const fetchSensorRead = useCallback(async () => {
    try {
      const res = await thunderboardAPI.read();
      if (res?.success && res.data) {
        setSensorData(res.data);
      }
    } catch {
      /* silent — polling */
    }
  }, []);

  useEffect(() => {
    if (!connected) {
      stopPolling();
      setSensorData(null);
      return;
    }

    fetchSensorRead();
    stopPolling();
    pollRef.current = setInterval(fetchSensorRead, 3000);

    return () => stopPolling();
  }, [connected, fetchSensorRead, stopPolling]);

  const handleConnect = async () => {
    setLoading(true);
    try {
      const result = await thunderboardAPI.connect();
      if (result?.success !== false) {
        if (onShowToast) {
          onShowToast("Environment sensor connected", "success");
        }
        await fetchSensorRead();
      } else {
        if (onShowToast) {
          onShowToast(
            result?.message || "Failed to connect environment sensor",
            "error",
          );
        }
      }
    } catch (err) {
      if (onShowToast) {
        onShowToast(
          err.response?.data?.detail ||
            err.response?.data?.message ||
            err.message ||
            "Failed to connect environment sensor",
          "error",
        );
      }
    } finally {
      if (onUpdate) await onUpdate();
      setLoading(false);
    }
  };

  const handleDisconnect = async () => {
    setLoading(true);
    try {
      await thunderboardAPI.disconnect();
      setSensorData(null);
      if (onShowToast) {
        onShowToast("Environment sensor disconnected", "success");
      }
    } catch (err) {
      if (onShowToast) {
        onShowToast(
          err.response?.data?.detail ||
            err.response?.data?.message ||
            err.message ||
            "Failed to disconnect environment sensor",
          "error",
        );
      }
    } finally {
      if (onUpdate) await onUpdate();
      setLoading(false);
    }
  };

  return (
    <div className="environment-controls">
      <div className="environment-controls-header">
        <h3>Environment Controls</h3>
      </div>

      <div className="environment-controls-body">
        <div className="environment-connect-row">
          {connected ? (
            <>
              <button
                type="button"
                className="btn-env disconnect"
                onClick={handleDisconnect}
                disabled={loading}
              >
                <FiPower />
                Disconnect
              </button>
              <div className="environment-hint-column">
                <span className="environment-hint-line">
                  Scroll down to view environment readings.
                </span>
              </div>
            </>
          ) : (
            <>
              <button
                type="button"
                className="btn-env connect"
                onClick={handleConnect}
                disabled={loading}
              >
                <FiPower />
                Connect
              </button>
              <div className="environment-hint-column">
                <span className="environment-hint-line">
                  Connect the environment sensor to view temperature, humidity,
                  and other readings.
                </span>
              </div>
            </>
          )}
        </div>

        {connected && (
          <div className="environment-sensor-grid" aria-live="polite">
            <div className="env-metric">
              <span className="env-metric-label">
                <FiThermometer aria-hidden />
                Temperature
              </span>
              <span className="env-metric-value">
                {formatValue(sensorData?.temperature, "°C", 1)}
              </span>
            </div>
            <div className="env-metric">
              <span className="env-metric-label">
                <FiDroplet aria-hidden />
                Humidity
              </span>
              <span className="env-metric-value">
                {formatValue(sensorData?.humidity, "%", 1)}
              </span>
            </div>
            <div className="env-metric">
              <span className="env-metric-label">Pressure</span>
              <span className="env-metric-value">
                {formatValue(sensorData?.pressure, "hPa", 2)}
              </span>
            </div>
            <div className="env-metric">
              <span className="env-metric-label">UV index</span>
              <span className="env-metric-value">
                {formatValue(sensorData?.uv_index, "", 0)}
              </span>
            </div>
            <div className="env-metric">
              <span className="env-metric-label">Ambient light</span>
              <span className="env-metric-value">
                {formatValue(sensorData?.light, "lux", 1)}
              </span>
            </div>
            <div className="env-metric">
              <span className="env-metric-label">Sound level</span>
              <span className="env-metric-value">
                {formatValue(sensorData?.noise, "", 1)}
              </span>
            </div>
            <div className="env-metric">
              <span className="env-metric-label">eCO₂</span>
              <span className="env-metric-value">
                {formatValue(sensorData?.co2, "ppm", 0)}
              </span>
            </div>
            <div className="env-metric">
              <span className="env-metric-label">TVOC</span>
              <span className="env-metric-value">
                {formatValue(sensorData?.tvoc, "ppb", 0)}
              </span>
            </div>
            <div className="env-metric env-metric-wide">
              <span className="env-metric-label">Magnetic field</span>
              <span className="env-metric-value">
                {formatValue(sensorData?.magnetic_field, "µT", 0)}
              </span>
            </div>
            {sensorData?.timestamp && (
              <div className="env-timestamp env-metric-wide">
                Last read: {new Date(sensorData.timestamp).toLocaleString()}
              </div>
            )}
          </div>
        )}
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
    </div>
  );
};

export default EnvironmentControls;
