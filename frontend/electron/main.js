const { app, BrowserWindow, ipcMain, dialog, shell } = require("electron");
const path = require("path");
const { spawn } = require("child_process");
const fs = require("fs");

let mainWindow;
let pythonProcess;

// Start Python API server
function startPythonAPI() {
  const pythonPath = path.join(
    __dirname,
    "..",
    "..",
    "New Video Recording Tool",
    "Video Recording Tool",
    "camera_api.py",
  );

  pythonProcess = spawn("python", [pythonPath]);

  pythonProcess.stdout.on("data", (data) => {
    console.log(`Python API: ${data}`);
  });

  pythonProcess.stderr.on("data", (data) => {
    console.error(`Python API Error: ${data}`);
  });

  pythonProcess.on("close", (code) => {
    console.log(`Python API process exited with code ${code}`);
  });
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1400,
    height: 900,
    minWidth: 400,
    minHeight: 350,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      nodeIntegration: false,
      contextIsolation: true,
    },
    autoHideMenuBar: true,
    icon: path.join(__dirname, "..", "assets", "icon.png"),
  });

  // Load the app
  if (process.env.NODE_ENV === "development") {
    mainWindow.loadURL("http://localhost:5173");
    mainWindow.webContents.openDevTools();
  } else {
    mainWindow.loadFile(path.join(__dirname, "..", "dist", "index.html"));
  }

  mainWindow.on("closed", () => {
    mainWindow = null;
  });
}

app.whenReady().then(() => {
  // Start Python backend
  startPythonAPI();

  // Give Python a moment to start
  setTimeout(createWindow, 2000);

  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createWindow();
    }
  });
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") {
    app.quit();
  }
});

app.on("before-quit", () => {
  // Kill Python process when app closes
  if (pythonProcess) {
    pythonProcess.kill();
  }
});

// IPC handlers
ipcMain.handle("get-app-version", () => {
  return app.getVersion();
});

// Open folder dialog
ipcMain.handle("open-folder-dialog", async () => {
  const result = await dialog.showOpenDialog(mainWindow, {
    properties: ["openDirectory", "createDirectory"],
  });

  if (!result.canceled && result.filePaths.length > 0) {
    return result.filePaths[0];
  }
  return null;
});

// Open folder in file explorer
ipcMain.handle("open-folder", async (event, folderPath) => {
  if (folderPath) {
    await shell.openPath(folderPath);
    return true;
  }
  return false;
});

// Note: get-allowed-users handler removed - now fetched from MongoDB via backend API
// The frontend now calls the /users/allowed endpoint instead of reading from a local file

// Launch external application
ipcMain.handle("launch-app", async (event, appName) => {
  try {
    if (appName === "actilife") {
      // Common installation paths for ActiLife
      const possiblePaths = [
        "C:\\Program Files (x86)\\ActiGraph\\ActiLife6\\ActiLife.exe",
        "C:\\Program Files\\ActiGraph\\ActiLife6\\ActiLife.exe",
        "C:\\Program Files (x86)\\ActiGraph\\ActiLife\\ActiLife.exe",
        "C:\\Program Files\\ActiGraph\\ActiLife\\ActiLife.exe",
      ];

      // Try each path
      for (const appPath of possiblePaths) {
        if (fs.existsSync(appPath)) {
          console.log(`Launching ActiLife from: ${appPath}`);
          spawn(appPath, [], { detached: true, stdio: "ignore" }).unref();
          return { success: true, message: "ActiLife launched successfully" };
        }
      }

      // If not found in common paths, try opening by name (Windows will search PATH)
      try {
        spawn("ActiLife.exe", [], { detached: true, stdio: "ignore" }).unref();
        return { success: true, message: "ActiLife launched successfully" };
      } catch (err) {
        throw new Error("ActiLife not found. Please ensure it is installed.");
      }
    } else {
      throw new Error(`Unknown application: ${appName}`);
    }
  } catch (error) {
    console.error("Error launching app:", error);
    throw error;
  }
});
