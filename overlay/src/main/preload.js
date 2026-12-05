const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('overlay', {
  getLayout: () => ipcRenderer.invoke('get-layout'),
  getConfig: () => ipcRenderer.invoke('get-config'),
  saveLayout: (layout) => ipcRenderer.send('save-layout', layout),
  exitEdit: () => ipcRenderer.send('exit-edit'),
  onTracks: (cb) => ipcRenderer.on('tracks', (_e, t) => cb(t)),
  onHub: (cb) => ipcRenderer.on('hub', (_e, on) => cb(on)),
  onCall: (cb) => ipcRenderer.on('call', (_e, c) => cb(c)),
  onTelemetry: (cb) => ipcRenderer.on('telemetry', (_e, s) => cb(s)),
  onEditMode: (cb) => ipcRenderer.on('edit-mode', (_e, on) => cb(on)),
});
