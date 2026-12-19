# I2CU-ADAPT Real-Time Bedside Recording System

[![build](https://github.com/subhashnerella/RealTimeSystem_I2CU-ADAPT/actions/workflows/build.yml/badge.svg)](https://github.com/subhashnerella/RealTimeSystem_I2CU-ADAPT/actions/workflows/build.yml)

Bedside data capture and edge AI for the **I2CU-ADAPT** intelligent ICU study. It runs on Windows cart PCs in the ICU. It records RGB video, depth video, environmental sensor and accelerometer data, runs AI models on each 5-minute segment, and sends the results to MongoDB.

## My role

The recording system was started by the lab's software team. From v1.0 (September 2026) I led its releases to production carts in the ICU:

- **Self-updating fleet.** Nightly updates driven by release tags, forced releases, and `/version` and `/busy` endpoints, so an update never interrupts a recording.
- **Hospital data policy.**
  - An inference-only storage mode deletes each recording once its AI results are confirmed in MongoDB, as UF Health IT requires. Only admins can switch modes.
  - GPG encryption of every stored file.
- **Patient data protection.**
  - Patient records are encrypted with DPAPI on the cart and AES-256-GCM in transit.
  - Recordings are tagged by patient with a keyed hash.
  - RabbitMQ previews are hardened.
- **Reliability.**
  - A depth storage redesign: 8-bit PNG at 1 fps.
  - Transfers to the shared drive start when Ethernet is plugged in.
  - Bluetooth runs on its own thread.
  - The signed-in user is detected over Remote Desktop.
- **Operations documentation.** I wrote the cart setup, troubleshooting and release documentation used by the team.

## Part of the I2CU system

| Repository | Role |
| --- | --- |
| **RealTimeSystem_I2CU-ADAPT** (this repo) | Bedside carts: recording and on-device AI |
| [RealTimeSystemMonitoring_I2CU-ADAPT](https://github.com/subhashnerella/RealTimeSystemMonitoring_I2CU-ADAPT) | Fleet dashboard: cart health, previews, remote commands |
| [i2cu-prediction-pipeline](https://github.com/subhashnerella/i2cu-prediction-pipeline) | EHR → acuity and delirium predictions |
| [i2cu-data-service](https://github.com/subhashnerella/i2cu-data-service) | API that serves sensor and model data |
| [i2cu-clinician-ui](https://github.com/subhashnerella/i2cu-clinician-ui) | Clinician-facing dashboards |

## Features

- **Multi-device capture.** An Amcrest RGB IP camera, a depth camera (Orbbec Femto Mega or Intel RealSense L515), a Thunderboard Sense 2 (sound and light, read over BLE) and an ActiGraph accelerometer.
- **On-device AI**, run per segment with ONNX Runtime (GPU or CPU): face detection, facial action units (used for pain scoring), patient position and accelerometer features.
- **Privacy by design.**
  - By default the cart keeps nothing once the AI results are confirmed in MongoDB ("inference only" mode).
  - In "store and transfer" mode, every stored file is GPG-encrypted.
  - Patient records are protected with Windows DPAPI on the cart and AES-256-GCM in transit.
- **Fleet operations.** RabbitMQ carries remote commands and live previews. Admin-only settings are checked against MongoDB. Nightly self-updates come from tagged releases.

## Architecture

```text
 Cart PC (Windows)
 ┌────────────────────────────────────────────────────────┐
 │ Electron + React UI ──HTTP──▶ FastAPI service (NSSM)   │
 │                               recording · AI · crypto  │
 └────────────────────────────────────────────────────────┘
      │ Ethernet      │ USB 3.0       │ BLE          │ hospital network
   RGB camera     Depth camera    Thunderboard    MongoDB · RabbitMQ · shared drive
```

## Tech stack

Python · FastAPI · ONNX Runtime (CUDA) · OpenCV · Orbbec / RealSense SDKs · Bleak (BLE) · MongoDB · RabbitMQ · GPG · Electron · React · PowerShell

## Repository layout

```text
backend/     FastAPI service: device controllers, AI pipelines, routes, transfers, RabbitMQ
frontend/    Electron + React desktop app ("Camera Recording Tool")
deploy/      Nightly/forced update scripts for the carts
images/      Screenshots
USER_TUTORIAL.md   Guide for clinical coordinators
```

## Quick start (development)

```powershell
# Backend
cd backend
python -m venv venv; .\venv\Scripts\activate
pip install -r requirements.txt
copy settings.template.json settings.json   # then edit
python camera_api.py                        # http://localhost:8000

# UI (in a second terminal)
cd frontend
npm install
npm run dev
```

The AI model files are not in Git, and production installs run the backend as a Windows service. Both are covered in `backend/README.md` and `frontend/README.md`.

## Cite this

There is no paper about this software itself. To refer to it, please cite: iHeal Lab, University of Florida, *I2CU-ADAPT: RealTimeSystem_I2CU-ADAPT*, https://github.com/subhashnerella/RealTimeSystem_I2CU-ADAPT.

---

Developed at the iHeal Lab, University of Florida, for the I2CU-ADAPT study.

© 2025–2026 iHeal Lab, University of Florida. All rights reserved. Published as a portfolio of my work; no license is granted for reuse.
