"""
Patient API Routes
Handles the current patient and the patient history.

The records are stored encrypted on this PC (utils/patient_store.py) and uploaded to MongoDB after
every change (encrypted when mongodb.patient_data_key is set, see utils/patient_crypto.py).
"""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from datetime import datetime
from typing import Any, Dict, Optional

from utils import patient_store
from utils.status_manager import update_status

router = APIRouter()


class PatientNameRequest(BaseModel):
    """Patient name request model"""
    patient_name: str


class PatientInfoRequest(BaseModel):
    """Patient information request model"""
    patient_id: str = ""
    enrolled_time: str = ""
    discharge_time: str = ""
    # POST /add only: when the cart still has an admitted patient, the time that patient left.
    # Required then, so the history never records a made-up discharge time.
    previous_discharge_time: str = ""


class PatientNameResponse(BaseModel):
    """Patient name response model"""
    patient_name: str
    timestamp: str


class PatientInfoResponse(BaseModel):
    """Patient information response model"""
    patient_id: str
    enrolled_time: str
    discharge_time: str
    timestamp: str


class PatientHistoryItem(BaseModel):
    """Patient history item model"""
    patient_id: str
    enrolled_time: str
    discharge_time: str
    timestamp: str


class PatientHistoryResponse(BaseModel):
    """Patient history response model"""
    current_patient: PatientInfoResponse
    patient_history: list


def get_default_patient_name():
    """Generate default patient name with timestamp"""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"patient_{timestamp}"


def _load() -> Dict[str, Any]:
    try:
        return patient_store.load()
    except Exception as e:
        # Never answer with (or overwrite by) empty records when the stored ones cannot be read
        print(f"[Patient] Error reading patient records: {e}")
        raise HTTPException(status_code=500, detail=f"Could not read the patient records: {e}")


def _save(data: Dict[str, Any]) -> None:
    try:
        patient_store.save(data)
    except Exception as e:
        print(f"[Patient] Error saving patient records: {e}")
        raise HTTPException(status_code=500, detail=f"Could not save the patient records: {e}")


def _after_change(refresh_status: bool = True) -> None:
    """Refresh the status and upload the patient records to MongoDB. A failed upload is retried
    by the status manager's periodic upload."""
    if refresh_status:
        try:
            update_status()
        except Exception as status_error:
            print(f"[Patient] Warning: Could not update status after patient change: {status_error}")
    try:
        from utils.mongodb import upload_current_patient_to_mongodb
        upload_current_patient_to_mongodb()
    except Exception as mongodb_error:
        print(f"[Patient] Warning: Could not upload current_patient to MongoDB: {mongodb_error}")


def _check_time(value: str, label: str) -> Optional[datetime]:
    """The parsed time, None if empty; 400 if it is not a date."""
    if not value:
        return None
    parsed = patient_store.parse_time(value)
    if parsed is None:
        raise HTTPException(status_code=400, detail=f"{label} is not a valid date and time: {value}")
    return parsed


def _check_stay(enrolled_time: str, discharge_time: str) -> None:
    """400 unless both times are valid and discharge is not before enrollment."""
    enrolled = _check_time(enrolled_time, "Enrolled time")
    discharged = _check_time(discharge_time, "Discharge time")
    if enrolled and discharged and discharged < enrolled:
        raise HTTPException(status_code=400, detail="Discharge time cannot be before the enrolled time")


def _patient_response(patient: Dict[str, Any], timestamp: Optional[str] = None) -> PatientInfoResponse:
    return PatientInfoResponse(
        patient_id=patient.get("patient_id", ""),
        enrolled_time=patient.get("enrolled_time", ""),
        discharge_time=patient.get("discharge_time", ""),
        timestamp=timestamp or patient.get("timestamp") or datetime.now().isoformat(),
    )


@router.get("/name", response_model=PatientNameResponse)
async def get_patient_name():
    """Get current patient name (kept for older clients; the UI uses /info)."""
    data = _load()
    patient_name = data.get("patient_name")
    if not patient_name:
        patient_name = get_default_patient_name()
        data["patient_name"] = patient_name
        _save(data)
    return PatientNameResponse(patient_name=patient_name, timestamp=datetime.now().isoformat())


@router.put("/name", response_model=PatientNameResponse)
async def update_patient_name(request: PatientNameRequest):
    """Update current patient name. Only the name changes; the patient records are kept."""
    patient_name = request.patient_name.strip()
    if not patient_name:
        raise HTTPException(status_code=400, detail="Patient name cannot be empty")
    data = _load()
    data["patient_name"] = patient_name
    _save(data)
    _after_change()
    return PatientNameResponse(patient_name=patient_name, timestamp=datetime.now().isoformat())


@router.post("/name/reset", response_model=PatientNameResponse)
async def reset_patient_name():
    """Reset patient name to default (patient_[timestamp]). The patient records are kept."""
    default_name = get_default_patient_name()
    data = _load()
    data["patient_name"] = default_name
    _save(data)
    _after_change()
    return PatientNameResponse(patient_name=default_name, timestamp=datetime.now().isoformat())


@router.get("/info", response_model=PatientInfoResponse)
async def get_patient_info():
    """Get current patient information."""
    return _patient_response(_load()["current_patient"])


@router.put("/info", response_model=PatientInfoResponse)
async def update_patient_info(request: PatientInfoRequest):
    """
    Update current patient information.
    If discharge_time is set, the patient is moved to history and the current patient is cleared.
    """
    patient_info = {
        "patient_id": request.patient_id.strip(),
        "enrolled_time": request.enrolled_time.strip(),
        "discharge_time": request.discharge_time.strip(),
    }
    _check_stay(patient_info["enrolled_time"], patient_info["discharge_time"])
    data = _load()

    if patient_info["discharge_time"]:
        # Discharge: move the patient, with its discharge time, to history and clear the current one
        if patient_info["patient_id"]:
            data["patient_history"].insert(0, {
                **patient_info,
                "timestamp": data["current_patient"].get("timestamp", datetime.now().isoformat()),
            })
        data["current_patient"] = patient_store.empty_patient()
        _save(data)
        _after_change()
        return _patient_response(patient_store.empty_patient())

    data["current_patient"] = {**patient_info, "timestamp": datetime.now().isoformat()}
    _save(data)
    _after_change()
    return _patient_response(data["current_patient"])


@router.get("/history", response_model=PatientHistoryResponse)
async def get_patient_history():
    """Get current patient and patient history."""
    data = _load()
    return PatientHistoryResponse(
        current_patient=_patient_response(data["current_patient"]),
        patient_history=data["patient_history"],
    )


@router.post("/add", response_model=PatientInfoResponse)
async def add_new_patient(request: PatientInfoRequest):
    """
    Add a new patient. A patient still admitted is moved to history with previous_discharge_time,
    which is then required.
    """
    new_id = request.patient_id.strip()
    if not new_id:
        raise HTTPException(status_code=400, detail="Patient ID cannot be empty")
    enrolled_time = request.enrolled_time.strip()
    _check_time(enrolled_time, "Enrolled time")

    data = _load()
    previous = data["current_patient"]
    if previous.get("patient_id"):
        previous_discharge = previous.get("discharge_time") or request.previous_discharge_time.strip()
        if not previous_discharge:
            raise HTTPException(
                status_code=400,
                detail=f"Enter the discharge time of patient {previous['patient_id']} before adding a new patient",
            )
        _check_stay(previous.get("enrolled_time", ""), previous_discharge)
        data["patient_history"].insert(0, {**previous, "discharge_time": previous_discharge})

    data["current_patient"] = {
        "patient_id": new_id,
        "enrolled_time": enrolled_time,
        "discharge_time": "",  # a new patient has no discharge time yet
        "timestamp": datetime.now().isoformat(),
    }
    _save(data)
    _after_change(refresh_status=False)
    return _patient_response(data["current_patient"])


@router.put("/history/{index}", response_model=dict)
async def update_history_item(index: int, request: PatientInfoRequest):
    """Update a patient history item."""
    data = _load()
    history = data["patient_history"]
    if index < 0 or index >= len(history):
        raise HTTPException(status_code=404, detail="History item not found")

    _check_stay(request.enrolled_time.strip(), request.discharge_time.strip())
    history[index] = {
        "patient_id": request.patient_id.strip(),
        "enrolled_time": request.enrolled_time.strip(),
        "discharge_time": request.discharge_time.strip(),
        "timestamp": history[index].get("timestamp", datetime.now().isoformat()),
    }
    _save(data)
    _after_change(refresh_status=False)
    return {"message": "History item updated successfully", "patient_history": history}


@router.delete("/history/{index}", response_model=dict)
async def delete_history_item(index: int):
    """Delete a patient history item."""
    data = _load()
    history = data["patient_history"]
    if index < 0 or index >= len(history):
        raise HTTPException(status_code=404, detail="History item not found")

    deleted_item = history.pop(index)
    _save(data)
    _after_change(refresh_status=False)
    return {
        "message": "History item deleted successfully",
        "deleted_item": deleted_item,
        "patient_history": history,
    }
