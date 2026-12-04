// The 2 things a page may ask the shell for: to start the service, which only the offline page uses, and the full path of a file dropped on the window (issue 113).
const { contextBridge, ipcRenderer, webUtils } = require("electron");

contextBridge.exposeInMainWorld("shell", { startService: () => ipcRenderer.invoke("start-service"), pathOf: file => webUtils.getPathForFile(file) });
