const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('overlay', {
  getTracks: () => ipcRenderer.invoke('get-tracks'),
  getLayout: () => ipcRenderer.invoke('get-layout'),
  getConfig: () => ipcRenderer.invoke('get-config'),
  saveLayout: (layout) => ipcRenderer.send('save-layout', layout),
  exitEdit: () => ipcRenderer.send('exit-edit'),
  onTelemetry: (cb) => ipcRenderer.on('telemetry', (_e, s) => cb(s)),
  onEditMode: (cb) => ipcRenderer.on('edit-mode', (_e, on) => cb(on)),
});
