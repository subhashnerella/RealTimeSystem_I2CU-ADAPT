const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("electronAPI", {
  getAppVersion: () => ipcRenderer.invoke("get-app-version"),
  openFolderDialog: () => ipcRenderer.invoke("open-folder-dialog"),
  openFolder: (folderPath) => ipcRenderer.invoke("open-folder", folderPath),
  // getAllowedUsers removed - now fetched from MongoDB via backend API (/users/allowed)
  launchApp: (appName) => ipcRenderer.invoke("launch-app", appName),
});
