const { app, BrowserWindow, globalShortcut, ipcMain, screen, Tray, Menu, nativeImage } = require('electron');
const path = require('node:path');
const fs = require('node:fs');
const { HubClient } = require('./hub');

const DEFAULT_CONFIG = {
  toggleHotkey: 'Shift+F12',   // show / hide the overlay (MangoHud-style)
  editHotkey: 'Shift+F11',     // unlock widgets to drag / resize / pick track
  hubUrl: 'http://127.0.0.1:20780', // the engineer's hub (python -m f1engineer live)
  startVisible: true,
  display: 'primary',          // or a display index (0, 1, ...)
};

const userDir = () => app.getPath('userData');
const configPath = () => path.join(userDir(), 'config.json');
const layoutPath = () => path.join(userDir(), 'layout.json');

function readJson(file, fallback) {
  try { return JSON.parse(fs.readFileSync(file, 'utf8')); } catch { return fallback; }
}

function loadConfig() {
  const cfg = { ...DEFAULT_CONFIG, ...readJson(configPath(), {}) };
  delete cfg.udpPort; // from before the overlay read the engineer's hub
  delete cfg.udpHost;
  // write the file back so users can find and edit it
  try {
    fs.mkdirSync(userDir(), { recursive: true });
    fs.writeFileSync(configPath(), JSON.stringify(cfg, null, 2));
  } catch {}
  return cfg;
}

let win = null;
let tray = null;
let config = DEFAULT_CONFIG;
let editMode = false;
let hub = null;
let hubUrl = DEFAULT_CONFIG.hubUrl;
let hubConnected = false;
let lastState = { connected: false };

function pickDisplay() {
  const all = screen.getAllDisplays();
  if (typeof config.display === 'number' && all[config.display]) return all[config.display];
  return screen.getPrimaryDisplay();
}

function createWindow() {
  const { bounds } = pickDisplay();
  win = new BrowserWindow({
    x: bounds.x,
    y: bounds.y,
    width: bounds.width,
    height: bounds.height,
    transparent: true,
    frame: false,
    resizable: false,
    movable: false,
    hasShadow: false,
    skipTaskbar: true,
    focusable: false,           // never steal focus from the game while passive
    show: false,
    backgroundColor: '#00000000',
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      backgroundThrottling: false,
    },
  });
  win.setAlwaysOnTop(true, 'screen-saver');
  win.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  win.setIgnoreMouseEvents(true, { forward: true });
  win.loadFile(path.join(__dirname, '..', 'renderer', 'index.html'));
  win.webContents.on('did-finish-load', () => {
    if (hub && hub.tracks) win.webContents.send('tracks', hub.tracks);
    win.webContents.send('hub', hubConnected);
    win.webContents.send('telemetry', lastState);
    if (config.startVisible) win.showInactive();
  });
}

function setVisible(visible) {
  if (!win) return;
  if (visible) {
    win.showInactive();
    win.setAlwaysOnTop(true, 'screen-saver'); // re-assert above the game
  } else {
    if (editMode) setEditMode(false);
    win.hide();
  }
  refreshTray();
}

function toggleVisible() {
  setVisible(!(win && win.isVisible()));
}

function setEditMode(on) {
  if (!win) return;
  editMode = on;
  if (on) {
    if (!win.isVisible()) win.showInactive();
    win.setIgnoreMouseEvents(false);
    win.setFocusable(true);
    win.focus();
  } else {
    win.setIgnoreMouseEvents(true, { forward: true });
    win.setFocusable(false);
    win.blur();
  }
  win.webContents.send('edit-mode', on);
  refreshTray();
}

function registerHotkeys() {
  globalShortcut.unregisterAll();
  const ok1 = globalShortcut.register(config.toggleHotkey, toggleVisible);
  const ok2 = globalShortcut.register(config.editHotkey, () => setEditMode(!editMode));
  if (!ok1) console.warn(`Could not register toggle hotkey "${config.toggleHotkey}" (in use?)`);
  if (!ok2) console.warn(`Could not register edit hotkey "${config.editHotkey}" (in use?)`);
}

function refreshTray() {
  if (!tray) return;
  const visible = !!(win && win.isVisible());
  const status = !hubConnected ? 'waiting for the engineer'
    : lastState.connected ? 'live' : 'waiting for the game';
  tray.setToolTip(`F1 Overlay — ${status}`);
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: `${visible ? 'Hide' : 'Show'} overlay\t${config.toggleHotkey}`, click: toggleVisible },
    { label: `${editMode ? 'Lock' : 'Edit'} layout\t${config.editHotkey}`, click: () => setEditMode(!editMode) },
    { type: 'separator' },
    { label: `Engineer: ${hubConnected ? 'connected' : 'not running'}`, enabled: false },
    { label: 'Open settings folder', click: () => require('electron').shell.openPath(userDir()) },
    { type: 'separator' },
    { label: 'Quit', click: () => app.quit() },
  ]));
}

function createTray() {
  const icon = nativeImage.createFromPath(path.join(__dirname, '..', '..', 'assets', 'icon.png'));
  tray = new Tray(icon);
  tray.on('click', toggleVisible);
  refreshTray();
}

function send(channel, payload) {
  if (win && !win.isDestroyed()) win.webContents.send(channel, payload);
}

function startHub() {
  hub = new HubClient(hubUrl);
  hub.on('tracks', (t) => send('tracks', t));
  hub.on('connection', (on) => {
    hubConnected = on;
    if (!on) lastState = { connected: false };
    send('hub', on);
    send('telemetry', lastState);
    refreshTray();
  });
  hub.on('state', (s) => {
    const changed = s.connected !== lastState.connected;
    lastState = s;
    send('telemetry', s);
    if (changed) refreshTray();
  });
  hub.on('call', (c) => send('call', c));
  hub.start();
}

ipcMain.handle('get-layout', () => readJson(layoutPath(), null));
ipcMain.handle('get-config', () => config);
ipcMain.on('save-layout', (_e, layout) => {
  try { fs.writeFileSync(layoutPath(), JSON.stringify(layout, null, 2)); } catch (e) { console.error(e); }
});
ipcMain.on('exit-edit', () => setEditMode(false));

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => setVisible(true));
  app.whenReady().then(() => {
    config = loadConfig();
    hubUrl = process.env.F1_HUB_URL || config.hubUrl;
    createWindow();
    createTray();
    registerHotkeys();
    startHub();
  });
  app.on('will-quit', () => {
    globalShortcut.unregisterAll();
    if (hub) hub.stop();
  });
  app.on('window-all-closed', () => app.quit());
}
