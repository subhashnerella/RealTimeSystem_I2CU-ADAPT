# Camera Recording Tool - User Guide

Welcome to the Camera Recording Tool! This guide will help you learn how to use the application to record patient sessions. This tutorial is designed for physicians and clinical staff who will be using the system during patient visits.

---

## Table of Contents

1. [Getting Started](#getting-started)
2. [Understanding the Interface](#understanding-the-interface)
3. [Setting Up Patient Information](#setting-up-patient-information)
4. [Connecting Cameras](#connecting-cameras)
5. [Starting a Recording Session](#starting-a-recording-session)
6. [During Recording](#during-recording)
7. [Stopping and Completing a Session](#stopping-and-completing-a-session)
8. [Settings Overview](#settings-overview)
9. [Troubleshooting](#troubleshooting)
10. [Quick Reference Guide](#quick-reference-guide)

---

## Getting Started

When you first open the Camera Recording Tool, you'll see the main screen with several key areas:

- **Header Bar**: Shows connection status for all devices
- **Sidebar**: Navigation menu on the left
- **Camera Panels**: Two main camera views (Depth and RGB)
- **Global Controls**: Buttons to control all cameras at once

![Main Application Interface](./images/Main_Interface.png "Main Application Interface")

The application will automatically verify whether you have permission to access it.
If you see an “Access Denied” message, please contact the Study Team to request access.
To log in, please use your GatorLink username on the computer.

---

## Understanding the Interface

### Header Bar

At the top of the screen, you'll see:

- **API Status**: Shows whether the system is connected (green) or disconnected (red) to the backend service
- **Device Status Indicators**:
  - **Depth**: Connection status of the depth camera
  - **RGB**: Connection status of the RGB camera  
  - **Environment Sensor**: Connection status of the environment sensor

### Sidebar Navigation

The left sidebar provides quick access to:

- **Cameras**: Main recording view (default)
- **Patient Info**: View and manage patient information
- **Settings**: Configure recording options (requires login)
- **ActiLife**: Launch the ActiLife application

The sidebar also shows:
- Current active patient (if one is set)
- Current recording frame rate (FPS) setting

### Camera Panels

You'll see two main camera panels:

1. **Depth Camera**
2. **RGB Camera**

Each panel shows:
- Camera name and connection status
- Live preview window (when preview is active)
- Recording status banner (when recording)
- Individual camera controls (when expanded)

---

## Setting Up Patient Information

Set up the patient information at anytime, and make sure the Enrollment Date and Discharge Date are correct.

### Opening Patient Information

1. Click on **"Patient Info"** in the left sidebar
2. A panel will open showing patient management options

### Adding a New Patient

1. In the Patient Information panel, click **"Add New Patient"**
2. Enter the **Patient ID** (required)
3. Optionally set the **Enrolled Time** (defaults to current time if not set)
4. If another patient is still active, set **their Discharge Time** (required): when that patient left
5. Click **"Add Patient"**

**Important**: When you add a new patient, the previously active patient is moved to the history with the discharge time you entered. Recordings are linked to whichever patient was admitted when they were recorded, so enter the real times.

### Viewing Current Patient

The right side of the Patient Information panel shows:
- **Patient ID**: The current patient's identifier
- **Enrolled Time**: When the patient was enrolled
- **Discharge Time**: Shows "Active" if the patient is still active, or the discharge time if completed

![Patient Information Interface](./images/Patient_Info.png "Patient Information Interface")

### Discharging a Patient

When a patient session is complete:

1. In the Patient Information panel, find the **Discharge Time** section
2. Click the **"Discharge"** button
3. Select the discharge date and time
4. Click the checkmark to confirm

The patient will automatically be moved to the history section.

### Viewing Patient History

The left side of the Patient Information panel shows all previous patients. You can:
- **View** patient details (ID, enrolled time, discharge time)
- **Edit** patient information (click the edit icon)
- **Delete** patient records (click the delete icon)

---

## Connecting Cameras

Before you can record, all cameras and devices need to be connected.

### Quick Connect (Recommended)

The easiest way to connect everything:

1. Look at the **Global Controls** section at the bottom of the screen
2. Click **"Connect All"** button
3. Wait for all devices to connect (you'll see status updates)

The system will connect devices in the correct order:
- Depth camera first
- RGB camera second
- Environment sensor last

### Individual Camera Connection

If you need to connect cameras individually:

1. Find the camera panel you want to connect
2. Click **"Show Controls"** to expand the camera controls
3. Click **"Connect"** button for that specific camera

![Screenshot: Individual camera connect button]
*[Insert screenshot showing individual camera controls with Connect button]*

### Verifying Connection

After connecting, check the header bar:
- **Green indicators** = Connected
- **Red indicators** = Disconnected

Also check each camera panel - it should show "Connected" status.

### Troubleshooting Connections

If a device fails to connect:
- Make sure the device is physically connected (USB cable, network cable, etc.)
- Try clicking **"Connect All"** again
- Check that the device is powered on
- For the Environment Sensor, you may need to try connecting multiple times

---

## Starting a Recording Session

Once all cameras are connected and patient information is set, you're ready to start recording.

### Prerequisites Checklist

Before starting recording, make sure:
- ✅ Depth camera is connected (green indicator)
- ✅ RGB camera is connected (green indicator)
- ✅ Environment sensor is connected (recommended, but optional)

### Starting Preview (Optional)

You can preview the camera feeds before recording:

1. In **Global Controls**, click **"Start Preview"**
2. You'll see live video feeds in both camera panels
3. **Tip**: Closing preview during recording improves performance

### Starting Recording

1. In the **Global Controls** section, click **"Start Recording All"**
2. If the Environment Sensor is not connected, you'll see a warning message
   - Click **"Start Recording Anyway"** to proceed without the sensor
   - Or click **"Cancel"** to connect the sensor first
3. Once recording starts, you'll see:
   - A red **"RECORDING"** banner on each camera panel
   - A recording timer showing elapsed time
   - Success notification at the top of the screen

![Recording In Progress](./images/Recording.png "Recording In Progress")

### What Gets Recorded

When you start recording:
- **Depth Camera**: Records depth data
- **RGB Camera**: Records standard video
- **Environment Sensor**: Records environmental data (if connected)
- All data is automatically saved

---

## During Recording

### Monitoring the Recording

While recording, you can monitor:

- **Recording Status**: Red "RECORDING" banner on each camera
- **Elapsed Time**: Timer showing how long you've been recording
- **Connection Status**: Header bar shows if devices stay connected

### Pausing Recording

If you need to pause the recording temporarily:

1. In **Global Controls**, click **"Pause"**
2. The recording banner will change to **"PAUSED"**
3. The timer will stop counting
4. Click **"Resume"** when ready to continue

**Note**: Pausing is useful for brief interruptions, but the recording session remains active.

### Adjusting Camera Position (RGB Camera Only)

If you need to adjust the RGB camera position during recording:

1. Click **"Show Controls"** on the RGB camera panel
2. The preview window will split to show camera controls on the right
3. Use the **PTZ Controls** to:
   - **Move** the camera (up, down, left, right, diagonal)
   - **Zoom** in or out
   - **Save positions** for quick recall later

![PTZ Controls](./images/Single_Camera_Control.png "PTZ Controls Interface")

#### Using Movement Controls

- Click the directional arrows to move the camera
- Adjust **Movement Speed** slider (1-8) for faster or slower movement
- Adjust **Movement Distance** slider for shorter or longer movements
- **Tip**: Use slower speed + shorter distance for precise adjustments

#### Using Zoom Controls

- Click **"In"** to zoom in
- Click **"Out"** to zoom out
- Zoom works independently of camera movement

#### Saving Camera Positions

You can save frequently used camera positions:

1. Move the camera to your desired position
2. Enter a position number (1-255) in the **"Position #"** field
3. Click **"Save"** to store the position
4. Later, enter the same number and click **"Go To"** to return to that position

This is helpful if you need to quickly switch between different views during a session.

### Closing Preview During Recording

For best performance during recording:
- Click **"Stop Preview"** in Global Controls
- The preview windows will close, but recording continues
- This reduces system load and improves recording quality

---

## Stopping and Completing a Session

### Stopping Recording

When the session is complete:

1. In **Global Controls**, click **"Stop Recording"**
2. Wait for the system to finish saving (this may take a moment)
3. You'll see a success notification when recording stops
4. The recording banners will disappear from camera panels

**Hint**: Recordings are saved automatically in real time, so you do not need to stop the session to save the videos.
**Important**: Don't close the application immediately after stopping - wait for the success message to ensure files are saved properly.

### Disconnecting Cameras

After stopping recording:

1. Click **"Disconnect All"** in Global Controls
2. All devices will disconnect
3. You can now safely unplug devices if needed

### Discharging the Patient

Complete the session by discharging the patient:

1. Click **"Patient Info"** in the sidebar
2. Click **"Discharge"** next to the Discharge Time
3. Select the discharge date and time
4. Confirm the discharge

The patient will be moved to history, and you can add a new patient for the next session.

---

## Settings Overview

The Settings section allows you to configure recording options. Access requires administrator login.

### Accessing Settings

1. Click **"Settings"** in the sidebar
2. Ask for administrator credentials
3. Click **"Login"**

### Recording Settings

View current recording configuration:
- **Recording Path**: Where video files are saved
- **Video Format**: File formats used (Depth: .gz, RGB: .flv.gpg)
- **Auto-save**: Whether recordings save automatically
- **Encryption**: Whether files are encrypted

![Recording Settings 1](./images/Settings1.png "Recording Settings")

### Recording & AI Settings

Configure frame rates and AI processing options:

#### Include Mesh Landmarks
- **Enabled**: Includes detailed face mesh data (larger files, more processing)
- **Disabled**: Excludes mesh data (smaller files, faster processing)
- **Recommendation**: Enable for detailed analysis, disable for basic recording

#### Recording FPS (Both Cameras)
- Controls how many frames per second are saved to video files
- Range: 1-30 FPS
- **Low (1-10 FPS)**: Smaller files, lower quality
- **Medium (11-19 FPS)**: Balanced quality and file size
- **High (20-30 FPS)**: Best quality, larger files ⭐
- **Note**: This setting applies to both Depth and RGB cameras

#### AI Processing FPS
- Controls how many frames per second are processed by AI models
- Range: 1-30 FPS
- Lower FPS = faster processing, less computational load
- Higher FPS = more detailed AI analysis, slower processing

#### Saving Settings

1. Adjust settings as needed
2. Click **"Save AI Settings"**
3. Wait for confirmation message
4. Settings take effect immediately

#### Resetting Settings

To restore default settings:
1. Click **"Reset to Defaults"**
2. Confirm the reset
3. Settings return to original values

#### Opening Recording Folder

To view saved recordings:
1. In Settings, click **"Open Recording Folder"**
2. File Explorer will open showing the recording directory
3. Files are organized by patient and date

![Recording Settings 2](./images/Settings2.png "Recording Settings")

---

## Troubleshooting

### Cameras Won't Connect

**Problem**: Devices show as "Disconnected" after clicking "Connect All"

**Solutions**:
1. Check physical connections (USB cables, network cables)
2. Ensure devices are powered on
3. Try clicking "Connect All" multiple times
4. For Environment Sensor, it may require several connection attempts
5. Check that no other applications are using the cameras

### Recording Won't Start

**Problem**: "Start Recording All" button is disabled or doesn't work

**Solutions**:
1. Verify both Depth and RGB cameras are connected (green indicators)
2. Make sure patient information is set (Patient ID entered)
3. Check that no cameras are already recording
4. Try disconnecting and reconnecting cameras

### Preview Not Working

**Problem**: Camera preview shows "Disconnected" or is blank

**Solutions**:
1. Make sure camera is connected first
2. Try stopping and starting preview again
3. Close preview during recording for better performance
4. Preview is optional - recording works without it

### Environment Sensor Warning

**Problem**: Warning appears when starting recording without Environment Sensor

**Solutions**:
1. Click "Connect All" multiple times to try connecting the sensor
2. If sensor won't connect, you can proceed by clicking "Start Recording Anyway"
3. Recording will work without the sensor, but environmental data won't be captured

### Application Freezes or Becomes Slow

**Problem**: Application becomes unresponsive

**Solutions**:
1. Close camera previews (use "Stop Preview")
2. Reduce Recording FPS in Settings (lower FPS = less processing)
3. Reduce AI Processing FPS in Settings
4. Close other applications to free up system resources
5. Restart the computer if needed

### Getting Help

If you encounter issues not covered here:
1. Check the header bar for connection status
2. Look for error messages in notifications
3. Note the specific error message and when it occurred
4. Contact the Study Team with details about the problem

---

## Quick Reference Guide

### Typical Workflow

1. **Start Application** → Check access permission
2. **Set Patient Info** → Add new patient with Patient ID
3. **Connect Devices** → Click "Connect All" in Global Controls
4. **Verify Connections** → Check green indicators in header
5. **Start Recording** → Click "Start Recording All"
6. **Monitor Session** → Watch recording timers and status
7. **Stop Recording** → Click "Stop Recording" when done
8. **Discharge Patient** → Set discharge time in Patient Info
9. **Disconnect Devices** → Click "Disconnect All"

### Important Reminders

- ✅ Verify all cameras are connected (green indicators) before starting
- ✅ Close preview during recording for best performance
- ✅ Wait for success message after stopping recording
- ✅ Recordings are saved in real time, so you do not need to stop recording to save the videos
- ✅ Logging out and letting another user log in will not stop the application or recording
- ✅ You can close the application and recording will continue as long as the computer is not shut down

## Additional Notes

### Recording Performance Tips

- **Close previews** during recording for better performance
- **Lower FPS settings** reduce file size and processing load
- **Disable mesh landmarks** if you don't need detailed face data
- **Ensure adequate storage space** before long recording sessions

### Best Practices

- **Test connections** before patient arrives
- **Set patient information** at the start of each session
- **Monitor recording status** throughout the session
- **Save camera positions** for consistent framing
- **Review settings** periodically to ensure optimal configuration

### Data Security

- All recordings are automatically saved with patient ID
- Files may be encrypted depending on settings
- Patient information is stored securely
- Only authorized users can access the application

---

## Contact Information

For technical support or questions about using the Camera Recording Tool, please contact the Study Team.

---

*Last Updated: [01-22-2026]*
*Application Version: 1.4.5*
