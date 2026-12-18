import React, { useState, useEffect } from "react";
import ReactDOM from "react-dom";
import {
  FiX,
  FiSave,
  FiUser,
  FiCalendar,
  FiClock,
  FiHash,
  FiPlus,
  FiList,
  FiEdit2,
  FiTrash2,
  FiCheck,
} from "react-icons/fi";
import { patientAPI } from "../services/api";
import { DateTimePicker } from "@mui/x-date-pickers/DateTimePicker";
import { LocalizationProvider } from "@mui/x-date-pickers/LocalizationProvider";
import { AdapterDayjs } from "@mui/x-date-pickers/AdapterDayjs";
import dayjs from "dayjs";
import "./PatientPanel.css";

// previous_discharge_time: when the cart still has an admitted patient, the time that patient left
const EMPTY_NEW_PATIENT = {
  patient_id: "",
  enrolled_time: "",
  previous_discharge_time: "",
};

const PatientPanel = ({ isOpen, onClose }) => {
  const [patientInfo, setPatientInfo] = useState({
    patient_id: "",
    enrolled_time: "",
    discharge_time: "",
  });
  const [patientHistory, setPatientHistory] = useState([]);
  const [isSaving, setIsSaving] = useState(false);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState(false);
  const [successMessage, setSuccessMessage] = useState("");
  const [showAddNew, setShowAddNew] = useState(false);
  const [newPatientInfo, setNewPatientInfo] = useState(EMPTY_NEW_PATIENT);
  const [editingIndex, setEditingIndex] = useState(null);
  const [editingData, setEditingData] = useState({
    patient_id: "",
    enrolled_time: "",
    discharge_time: "",
  });
  const [isEditingDischarge, setIsEditingDischarge] = useState(false);
  const [dischargeTime, setDischargeTime] = useState("");
  // Track calendar month views separately to prevent auto-scroll to selected month
  const [calendarMonths, setCalendarMonths] = useState({});
  // Track which pickers are open to prevent month reset
  const [openPickers, setOpenPickers] = useState({});

  useEffect(() => {
    if (isOpen) {
      loadPatientHistory();
      setSuccess(false);
      setSuccessMessage("");
      setError("");
      setShowAddNew(false);
      setEditingIndex(null);
      setIsEditingDischarge(false);
      setDischargeTime("");
    }
  }, [isOpen]);

  const loadPatientHistory = async () => {
    try {
      const response = await patientAPI.getPatientHistory();
      setPatientInfo({
        patient_id: response.current_patient.patient_id || "",
        enrolled_time: response.current_patient.enrolled_time || "",
        discharge_time: response.current_patient.discharge_time || "",
      });
      setPatientHistory(response.patient_history || []);
    } catch (error) {
      console.error("Failed to load patient history:", error);
      setError("Failed to load patient information");
    }
  };

  const handleInputChange = (field, value) => {
    setPatientInfo((prev) => ({
      ...prev,
      [field]: value,
    }));
    setError("");
    setSuccess(false);
  };

  const handleNewPatientChange = (field, value) => {
    setNewPatientInfo((prev) => ({
      ...prev,
      [field]: value,
    }));
    setError("");
    setSuccess(false);
    setSuccessMessage("");
  };

  const handleSave = async () => {
    setIsSaving(true);
    setError("");
    setSuccess(false);
    setSuccessMessage("");

    try {
      const isDischargingPatient =
        patientInfo.discharge_time && patientInfo.patient_id;

      await patientAPI.updatePatientInfo(patientInfo);

      if (isDischargingPatient) {
        setSuccess(true);
        setSuccessMessage(
          "Patient discharged and moved to history successfully!",
        );
        setTimeout(() => {
          loadPatientHistory();
          setSuccess(false);
          setSuccessMessage("");
        }, 2000);
      } else {
        setSuccess(true);
        setSuccessMessage("Patient information saved successfully!");
        setTimeout(() => {
          loadPatientHistory();
          setSuccess(false);
          setSuccessMessage("");
        }, 1000);
      }
    } catch (error) {
      console.error("Failed to update patient info:", error);
      setError("Failed to save patient information");
    } finally {
      setIsSaving(false);
    }
  };

  const handleAddNewPatient = async () => {
    if (!newPatientInfo.patient_id.trim()) {
      setError("Patient ID is required");
      return;
    }
    if (patientInfo.patient_id && !newPatientInfo.previous_discharge_time) {
      setError(`Enter the discharge time of patient ${patientInfo.patient_id}`);
      return;
    }

    setIsSaving(true);
    setError("");
    setSuccess(false);
    setSuccessMessage("");

    try {
      await patientAPI.addNewPatient(newPatientInfo);
      setSuccess(true);
      setSuccessMessage("New patient added successfully!");
      setTimeout(() => {
        loadPatientHistory();
        setShowAddNew(false);
        setNewPatientInfo(EMPTY_NEW_PATIENT);
        setSuccess(false);
        setSuccessMessage("");
      }, 1000);
    } catch (error) {
      console.error("Failed to add new patient:", error);
      setError(error.response?.data?.detail || "Failed to add new patient");
    } finally {
      setIsSaving(false);
    }
  };

  const handleEditHistory = (index, item) => {
    setEditingIndex(index);
    setEditingData({
      patient_id: item.patient_id,
      enrolled_time: item.enrolled_time,
      discharge_time: item.discharge_time,
    });
    setError("");
    setSuccess(false);
  };

  const handleCancelEdit = () => {
    setEditingIndex(null);
    setEditingData({
      patient_id: "",
      enrolled_time: "",
      discharge_time: "",
    });
  };

  const handleSaveEdit = async () => {
    if (!editingData.patient_id.trim()) {
      setError("Patient ID is required");
      return;
    }

    setIsSaving(true);
    setError("");
    setSuccess(false);

    try {
      await patientAPI.updateHistoryItem(editingIndex, editingData);
      setSuccess(true);
      setTimeout(() => {
        loadPatientHistory();
        setEditingIndex(null);
        setSuccess(false);
      }, 1000);
    } catch (error) {
      console.error("Failed to update history item:", error);
      setError("Failed to update history item");
    } finally {
      setIsSaving(false);
    }
  };

  const handleDeleteHistory = async (index) => {
    if (
      !window.confirm("Are you sure you want to delete this patient record?")
    ) {
      return;
    }

    setIsSaving(true);
    setError("");
    setSuccess(false);

    try {
      await patientAPI.deleteHistoryItem(index);
      setSuccess(true);
      setTimeout(() => {
        loadPatientHistory();
        setSuccess(false);
      }, 1000);
    } catch (error) {
      console.error("Failed to delete history item:", error);
      setError("Failed to delete history item");
    } finally {
      setIsSaving(false);
    }
  };

  const handleEditingDataChange = (field, value) => {
    setEditingData((prev) => ({
      ...prev,
      [field]: value,
    }));
    setError("");
    setSuccess(false);
  };

  const handleStartDischargeEdit = () => {
    setIsEditingDischarge(true);
    setDischargeTime("");
    setError("");
    setSuccess(false);
    setSuccessMessage("");
  };

  const handleCancelDischargeEdit = () => {
    setIsEditingDischarge(false);
    setDischargeTime("");
  };

  const handleSaveDischarge = async () => {
    if (!dischargeTime) {
      setError("Please select a discharge time");
      return;
    }

    setIsSaving(true);
    setError("");
    setSuccess(false);
    setSuccessMessage("");

    try {
      // Update patient info with discharge time
      await patientAPI.updatePatientInfo({
        patient_id: patientInfo.patient_id,
        enrolled_time: patientInfo.enrolled_time,
        discharge_time: dischargeTime,
      });

      setSuccess(true);
      setSuccessMessage(
        "Patient discharged and moved to history successfully!",
      );
      setTimeout(() => {
        loadPatientHistory();
        setIsEditingDischarge(false);
        setDischargeTime("");
        setSuccess(false);
        setSuccessMessage("");
      }, 2000);
    } catch (error) {
      console.error("Failed to discharge patient:", error);
      setError("Failed to discharge patient");
    } finally {
      setIsSaving(false);
    }
  };

  const formatDateTime = (dateTimeStr) => {
    if (!dateTimeStr) return "N/A";
    try {
      const date = new Date(dateTimeStr);
      return date.toLocaleString("en-US", {
        month: "2-digit",
        day: "2-digit",
        year: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      });
    } catch {
      return dateTimeStr;
    }
  };

  const handleKeyPress = (e) => {
    if (e.key === "Escape") {
      if (showAddNew) {
        setShowAddNew(false);
        setNewPatientInfo(EMPTY_NEW_PATIENT);
      } else {
        onClose();
      }
    }
  };

  if (!isOpen) return null;

  // Render the modal using a portal to ensure it's at the root level
  return (
    <div className="patient-panel-overlay" onClick={onClose}>
      <div
        className="patient-panel patient-panel-large"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="patient-panel-header">
          <div className="panel-header-title">
            <FiUser className="panel-header-icon" />
            <h2>Patient Information</h2>
          </div>
          <button className="panel-close-btn" onClick={onClose}>
            <FiX />
          </button>
        </div>

        <div className="patient-panel-content patient-panel-two-column">
          {/* LEFT SIDEBAR: Patient History */}
          <div className="patient-history-sidebar">
            <h3 className="history-title">
              <FiList />
              Patient History
            </h3>
            {patientHistory.length > 0 ? (
              <div className="history-list">
                {patientHistory.map((patient, index) => (
                  <div
                    key={index}
                    className={`history-item ${editingIndex === index ? "editing" : ""}`}
                  >
                    {editingIndex === index ? (
                      /* Edit Mode */
                      <div className="history-edit-form">
                        <div className="form-group-compact">
                          <label htmlFor={`edit_patient_id_${index}`}>
                            <FiHash />
                            Patient ID
                          </label>
                          <input
                            id={`edit_patient_id_${index}`}
                            type="text"
                            value={editingData.patient_id}
                            onChange={(e) =>
                              handleEditingDataChange(
                                "patient_id",
                                e.target.value,
                              )
                            }
                            disabled={isSaving}
                          />
                        </div>
                        <div className="form-group-compact">
                          <label htmlFor={`edit_enrolled_${index}`}>
                            <FiCalendar />
                            Enrolled Time
                          </label>
                          <LocalizationProvider dateAdapter={AdapterDayjs}>
                            <DateTimePicker
                              defaultValue={
                                editingData.enrolled_time
                                  ? dayjs(editingData.enrolled_time)
                                  : null
                              }
                              onChange={(newValue) =>
                                handleEditingDataChange(
                                  "enrolled_time",
                                  newValue
                                    ? newValue.format("YYYY-MM-DDTHH:mm")
                                    : "",
                                )
                              }
                              disabled={isSaving}
                            />
                          </LocalizationProvider>
                        </div>
                        <div className="form-group-compact">
                          <label htmlFor={`edit_discharge_${index}`}>
                            <FiClock />
                            Discharge Time
                          </label>
                          <LocalizationProvider dateAdapter={AdapterDayjs}>
                            <DateTimePicker
                              defaultValue={
                                editingData.discharge_time
                                  ? dayjs(editingData.discharge_time)
                                  : null
                              }
                              onChange={(newValue) => {
                                handleEditingDataChange(
                                  "discharge_time",
                                  newValue
                                    ? newValue.format("YYYY-MM-DDTHH:mm")
                                    : "",
                                );
                              }}
                              disabled={isSaving}
                            />
                          </LocalizationProvider>
                        </div>
                        <div className="history-edit-actions">
                          <button
                            className="btn-history-cancel"
                            onClick={handleCancelEdit}
                            disabled={isSaving}
                          >
                            <FiX />
                            Cancel
                          </button>
                          <button
                            className="btn-history-save"
                            onClick={handleSaveEdit}
                            disabled={isSaving}
                          >
                            <FiCheck />
                            {isSaving ? "Saving..." : "Save"}
                          </button>
                        </div>
                      </div>
                    ) : (
                      /* View Mode */
                      <>
                        <div className="history-item-header">
                          <span className="history-patient-id">
                            {patient.patient_id}
                          </span>
                          <div className="history-actions">
                            <button
                              className="btn-history-edit"
                              onClick={() => handleEditHistory(index, patient)}
                              disabled={isSaving || editingIndex !== null}
                              title="Edit"
                            >
                              <FiEdit2 />
                            </button>
                            <button
                              className="btn-history-delete"
                              onClick={() => handleDeleteHistory(index)}
                              disabled={isSaving || editingIndex !== null}
                              title="Delete"
                            >
                              <FiTrash2 />
                            </button>
                          </div>
                        </div>
                        <div className="history-item-details">
                          <div className="history-detail">
                            <FiCalendar className="history-icon" />
                            <span>
                              Enrolled: {formatDateTime(patient.enrolled_time)}
                            </span>
                          </div>
                          <div className="history-detail">
                            <FiClock className="history-icon" />
                            <span>
                              Discharged:{" "}
                              {formatDateTime(patient.discharge_time)}
                            </span>
                          </div>
                        </div>
                      </>
                    )}
                  </div>
                ))}
              </div>
            ) : (
              <div className="no-history-message">
                <FiList className="no-history-icon" />
                <p>No patient history yet</p>
              </div>
            )}
          </div>

          {/* RIGHT SIDE: Current Patient Section */}
          <div className="current-patient-section">
            {!showAddNew ? (
              <>
                <h3 className="current-patient-title">Current Patient</h3>
                <div className="current-patient-display">
                  {patientInfo.patient_id ? (
                    <>
                      <div className="patient-display-item">
                        <div className="display-label">
                          <FiHash className="display-icon" />
                          <span>Patient ID</span>
                        </div>
                        <div className="display-value">
                          {patientInfo.patient_id}
                        </div>
                      </div>
                      <div className="patient-display-item">
                        <div className="display-label">
                          <FiCalendar className="display-icon" />
                          <span>Enrolled Time</span>
                        </div>
                        <div className="display-value">
                          {patientInfo.enrolled_time
                            ? formatDateTime(patientInfo.enrolled_time)
                            : "Not set"}
                        </div>
                      </div>
                      <div className="patient-display-item">
                        <div className="display-label">
                          <FiClock className="display-icon" />
                          <span>Discharge Time</span>
                        </div>
                        {isEditingDischarge ? (
                          /* Edit Mode */
                          <div className="discharge-edit-inline">
                            <LocalizationProvider dateAdapter={AdapterDayjs}>
                              <DateTimePicker
                                defaultValue={
                                  dischargeTime ? dayjs(dischargeTime) : null
                                }
                                onChange={(newValue) => {
                                  setDischargeTime(
                                    newValue
                                      ? newValue.format("YYYY-MM-DDTHH:mm")
                                      : "",
                                  );
                                }}
                                disabled={isSaving}
                              />
                            </LocalizationProvider>
                            <div className="discharge-inline-actions">
                              <button
                                className="btn-inline-cancel"
                                onClick={handleCancelDischargeEdit}
                                disabled={isSaving}
                                title="Cancel"
                              >
                                <FiX />
                              </button>
                              <button
                                className="btn-inline-save"
                                onClick={handleSaveDischarge}
                                disabled={isSaving || !dischargeTime}
                                title="Discharge Patient"
                              >
                                <FiCheck />
                              </button>
                            </div>
                          </div>
                        ) : (
                          /* Display Mode */
                          <div className="display-value-with-action">
                            <div className="display-value">
                              {patientInfo.discharge_time
                                ? formatDateTime(patientInfo.discharge_time)
                                : "Active"}
                            </div>
                            {!patientInfo.discharge_time && (
                              <button
                                className="btn-set-discharge"
                                onClick={handleStartDischargeEdit}
                                disabled={isSaving || editingIndex !== null}
                                title="Set discharge time"
                              >
                                <FiClock />
                                Discharge
                              </button>
                            )}
                          </div>
                        )}
                      </div>
                    </>
                  ) : (
                    <div className="no-patient-message">
                      <FiUser className="no-patient-icon" />
                      <p>No active patient</p>
                      <p className="no-patient-hint">
                        Click "Add New Patient" to get started
                      </p>
                    </div>
                  )}
                </div>
              </>
            ) : (
              /* Add New Patient Form */
              <>
                <h3 className="current-patient-title">Add New Patient</h3>
                <div className="form-group">
                  <label htmlFor="new_patient_id">
                    <FiHash />
                    Patient ID <span className="required">*</span>
                  </label>
                  <input
                    id="new_patient_id"
                    type="text"
                    value={newPatientInfo.patient_id}
                    onChange={(e) =>
                      handleNewPatientChange("patient_id", e.target.value)
                    }
                    onKeyDown={handleKeyPress}
                    placeholder="Enter patient ID"
                    disabled={isSaving}
                    autoFocus
                  />
                </div>

                <div className="form-group">
                  <label htmlFor="new_enrolled_time">
                    <FiCalendar />
                    Enrolled Time
                  </label>
                  <LocalizationProvider dateAdapter={AdapterDayjs}>
                    <DateTimePicker
                      defaultValue={
                        newPatientInfo.enrolled_time
                          ? dayjs(newPatientInfo.enrolled_time)
                          : null
                      }
                      onChange={(newValue) => {
                        handleNewPatientChange(
                          "enrolled_time",
                          newValue ? newValue.format("YYYY-MM-DDTHH:mm") : "",
                        );
                      }}
                      disabled={isSaving}
                    />
                  </LocalizationProvider>
                </div>
                {patientInfo.patient_id && (
                  <div className="form-group">
                    <label htmlFor="previous_discharge_time">
                      <FiCalendar />
                      Discharge Time of {patientInfo.patient_id}{" "}
                      <span className="required">*</span>
                    </label>
                    <LocalizationProvider dateAdapter={AdapterDayjs}>
                      <DateTimePicker
                        defaultValue={
                          newPatientInfo.previous_discharge_time
                            ? dayjs(newPatientInfo.previous_discharge_time)
                            : null
                        }
                        onChange={(newValue) => {
                          handleNewPatientChange(
                            "previous_discharge_time",
                            newValue ? newValue.format("YYYY-MM-DDTHH:mm") : "",
                          );
                        }}
                        disabled={isSaving}
                      />
                    </LocalizationProvider>
                  </div>
                )}
                {patientInfo.patient_id && (
                  <p className="helper-text">
                    * Patient {patientInfo.patient_id} will be moved to history
                    with the discharge time above.
                  </p>
                )}
              </>
            )}

            {error && <div className="panel-message error">{error}</div>}

            {success && (
              <div className="panel-message success">
                {successMessage || "Patient information saved successfully!"}
              </div>
            )}
          </div>
        </div>

        <div className="patient-panel-footer">
          {!showAddNew && !isEditingDischarge ? (
            <>
              <button
                className="btn-add-new"
                onClick={() => setShowAddNew(true)}
                disabled={isSaving}
              >
                <FiPlus />
                Add New Patient
              </button>
              <button
                className="btn-panel-cancel"
                onClick={onClose}
                disabled={isSaving}
              >
                Close
              </button>
            </>
          ) : isEditingDischarge ? (
            <button
              className="btn-panel-cancel"
              onClick={onClose}
              disabled={isSaving}
            >
              Close
            </button>
          ) : (
            <>
              <button
                className="btn-panel-cancel"
                onClick={() => {
                  setShowAddNew(false);
                  setNewPatientInfo(EMPTY_NEW_PATIENT);
                  setError("");
                  setSuccess(false);
                  setSuccessMessage("");
                }}
                disabled={isSaving}
              >
                Cancel
              </button>
              <button
                className="btn-panel-save"
                onClick={handleAddNewPatient}
                disabled={
                  isSaving ||
                  !newPatientInfo.patient_id.trim() ||
                  (!!patientInfo.patient_id &&
                    !newPatientInfo.previous_discharge_time)
                }
              >
                <FiPlus />
                {isSaving ? "Adding..." : "Add Patient"}
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  );
};

export default PatientPanel;
