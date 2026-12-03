// The 1 thing a page may ask the shell to do: start the service. Only the offline page uses it.
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("shell", { startService: () => ipcRenderer.invoke("start-service") });
