# Camera Recording Tool - React UI

A modern Electron + React frontend for the Camera Recording Tool, providing a beautiful and intuitive user interface for controlling RealSense and Seek Thermal cameras.

## Features

- 🎨 **Modern UI**: Beautiful, responsive interface built with React
- 👥 **Dual Camera View**: Monitor both RealSense and Amcrest cameras simultaneously on one screen
- 📹 **Live Preview**: Real-time camera preview for both depth and RGB streams
- 🎬 **Independent Controls**: Control each camera separately or together
- ⏸️ **Pause/Resume**: Pause and resume recording on either camera
- 🎯 **Status Indicators**: Real-time connection and recording status for each camera
- ⚙️ **Settings Management**: Configure recording paths, formats, and preferences
- 🔌 **API Integration**: Seamless communication with Python backend
- 🔐 **User Authorization**: File-based access control with allowed users list

## Prerequisites

- Node.js (v16 or higher)
- npm or yarn
- Python backend running (camera_api.py from the main project)

## User Authorization

The application includes user authentication to restrict access to authorized users only.

### Allowed Users Configuration

Authorized users are managed through a text file located at:

```
C:\Users\Public\IhealApplications\allowed_users.txt
```

**File Format:**

- One username per line
- Usernames are case-insensitive (automatically converted to lowercase)
- Empty lines are ignored
- UTF-8 encoding

**Example:**

```
labadmin
newuser
anotheruser
```

### How It Works

1. **On Startup**: The application reads the `allowed_users.txt` file
2. **User Check**: Fetches the current Windows username via the backend API
3. **Authorization**: Compares the username against the allowed users list
4. **Access Control**:
   - ✅ **Authorized**: User can access the application
   - ❌ **Not Authorized**: Shows "Access Denied" screen

### Adding/Removing Users

1. Navigate to: `C:\Users\Public\IhealApplications\`
2. Open `allowed_users.txt` in any text editor
3. Add or remove usernames (one per line)
4. Save the file
5. Restart the application to reload the user list

### Fallback Behavior

If the `allowed_users.txt` file cannot be read (missing, permission error, etc.), the application will use default users:

- `labadmin`

**Note**: The file location is hardcoded for security. To change it, modify `electron/main.js`:

```javascript
const allowedUsersPath =
  "C:\\Users\\Public\\IhealApplications\\allowed_users.txt";
```

## Installation

1. Install dependencies:

```bash
npm install
```

2. Ensure the Python backend is available at:

```
../New Video Recording Tool/Video Recording Tool/camera_api.py
```

## Development

Run the application in development mode:

```bash
npm run dev
```

This will:

- Start Vite dev server on port 5173
- Automatically launch the Python backend
- Open the Electron window

## Building

Build the application for production. To set the Settings page password, put
`VITE_ADMIN_PASSWORD=...` in `frontend/.env.local` first. Without it the Settings page stays locked.

```bash
npm run build
```

Create an executable:

```bash
npm run build:electron
```

The built application will be in the `dist/` directory.

## Project Structure

```
electron-react-camera-ui/
├── electron/              # Electron main process
│   ├── main.js           # Main process entry
│   └── preload.js        # Preload script
├── src/
│   ├── components/       # React components
│   │   ├── Header.jsx           # Top navigation bar
│   │   ├── DualCameraView.jsx   # Main view with both cameras
│   │   ├── CameraPanel.jsx      # Individual camera panel
│   │   └── Settings.jsx         # Settings page
│   ├── context/          # React context
│   │   └── CameraContext.jsx    # Camera state management
│   ├── services/         # API services
│   │   └── api.js        # API endpoint definitions
│   ├── App.jsx           # Main app component
│   └── main.jsx          # React entry point
├── package.json
├── vite.config.js
└── DUAL-CAMERA-LAYOUT.md  # Layout documentation
```

## API Endpoints

The application connects to the Python backend at `http://localhost:8000` with the following endpoints:

- `GET /` - API root/health check
- `GET /status` - Get all cameras status
- `GET /status/{camera_id}` - Get specific camera status
- `POST /connect/{camera_id}` - Connect to camera
- `POST /disconnect/{camera_id}` - Disconnect from camera
- `POST /preview/start/{camera_id}` - Start preview
- `POST /preview/stop/{camera_id}` - Stop preview
- `GET /preview/{camera_id}` - Get preview stream (multipart/x-mixed-replace)
- `POST /start/{camera_id}` - Start recording
- `POST /pause/{camera_id}` - Pause recording
- `POST /resume/{camera_id}` - Resume recording
- `POST /stop/{camera_id}` - Stop recording
- `POST /start-all` - Start all cameras
- `POST /stop-all` - Stop all cameras
- `GET /amcrest/mode` - Get Amcrest camera mode

Camera IDs: `realsense` (Intel RealSense Depth), `amcrest` (Amcrest RGB)

## UI Layout

The application displays **both cameras side-by-side** with **global controls**:

### Camera Panels (Side-by-Side)

- **Left Panel**: RealSense depth camera (depth map visualization)
- **Right Panel**: Amcrest RGB camera (color video feed)
- Each panel includes:
  - Connection status indicator
  - Live preview window
  - Recording status banner (when recording)
  - **Collapsible individual controls** (Show/Hide toggle)

### Global Controls (Bottom Bar)

- **Connect/Disconnect All**: Control both cameras simultaneously
- **Preview**: Start/stop preview on all connected cameras
- **Recording**: Start/pause/resume/stop recording on all cameras
- **Smart Logic**: Buttons only enabled when cameras are ready
  - Recording disabled if cameras not connected
  - Preview disabled if cameras disconnected

See `FEATURES.md` for complete feature documentation.

## Customization

### Styling

All styles are in CSS files alongside components. Main color variables are defined in `src/index.css`:

```css
--primary: #2563eb;
--secondary: #10b981;
--danger: #ef4444;
--warning: #f59e0b;
```

### Adding Features

1. Create new components in `src/components/`
2. Add API calls to `src/services/api.js`
3. Update routes in `src/App.jsx`

## Troubleshooting

**Access Denied / Authorization Failed:**

- Check if `allowed_users.txt` exists at `C:\Users\Public\IhealApplications\`
- Verify your Windows username is listed in the file (case-insensitive)
- Make sure each username is on a separate line
- Check console logs for "Loaded allowed users from file:" to see what was loaded
- If file is missing, create it with your username
- Click "Retry Authorization" button to reload the user list
- Restart the application after modifying the file

**API Connection Failed:**

- Ensure Python backend is running on port 8000
- Start the backend: `python camera_api.py` from the `New Video Recording Tool/Video Recording Tool/` directory
- Check that camera_api.py is in the correct path

**Preview Not Working:**

- Verify camera is connected
- Check that preview endpoints return valid images

**Build Issues:**

- Clear `node_modules` and reinstall: `rm -rf node_modules && npm install`
- Clear build cache: `npm run build -- --force`

## License

MIT
