// Minimal F1 23 UDP telemetry reader.
// Spec: "F1 23 UDP Specification" (EA/Codemasters). All values little-endian.
// Only the fields the overlay currently needs are decoded; add more here as
// new widgets need them.
const dgram = require('node:dgram');
const { EventEmitter } = require('node:events');

const HEADER_SIZE = 29;
const NUM_CARS = 22;

const PacketId = {
  Motion: 0,
  Session: 1,
  LapData: 2,
  Event: 3,
  Participants: 4,
  CarSetups: 5,
  CarTelemetry: 6,
  CarStatus: 7,
  FinalClassification: 8,
  LobbyInfo: 9,
  CarDamage: 10,
  SessionHistory: 11,
  TyreSets: 12,
  MotionEx: 13,
};

function parseHeader(buf) {
  if (buf.length < HEADER_SIZE) return null;
  return {
    packetFormat: buf.readUInt16LE(0),      // 2023
    gameYear: buf.readUInt8(2),             // 23
    gameMajorVersion: buf.readUInt8(3),
    gameMinorVersion: buf.readUInt8(4),
    packetVersion: buf.readUInt8(5),
    packetId: buf.readUInt8(6),
    sessionUID: buf.readBigUInt64LE(7),
    sessionTime: buf.readFloatLE(15),
    frameIdentifier: buf.readUInt32LE(19),
    overallFrameIdentifier: buf.readUInt32LE(23),
    playerCarIndex: buf.readUInt8(27),
    secondaryPlayerCarIndex: buf.readUInt8(28),
  };
}

// PacketSessionData: only the leading fields.
function parseSession(buf) {
  const o = HEADER_SIZE;
  return {
    weather: buf.readUInt8(o),
    trackTemperature: buf.readInt8(o + 1),
    airTemperature: buf.readInt8(o + 2),
    totalLaps: buf.readUInt8(o + 3),
    trackLength: buf.readUInt16LE(o + 4),   // metres
    sessionType: buf.readUInt8(o + 6),
    trackId: buf.readInt8(o + 7),           // -1 = unknown
  };
}

// LapData is 50 bytes per car in F1 23.
const LAP_DATA_SIZE = 50;
function parseLapData(buf, carIndex) {
  const o = HEADER_SIZE + carIndex * LAP_DATA_SIZE;
  if (buf.length < o + LAP_DATA_SIZE) return null;
  return {
    lastLapTimeInMS: buf.readUInt32LE(o),
    currentLapTimeInMS: buf.readUInt32LE(o + 4),
    lapDistance: buf.readFloatLE(o + 18),   // metres, can be negative before the line
    totalDistance: buf.readFloatLE(o + 22),
    carPosition: buf.readUInt8(o + 34),
    currentLapNum: buf.readUInt8(o + 35),
    pitStatus: buf.readUInt8(o + 36),
  };
}

class TelemetryListener extends EventEmitter {
  constructor({ port = 20777, host = '0.0.0.0' } = {}) {
    super();
    this.port = port;
    this.host = host;
    this.state = { connected: false, trackId: null, trackLength: null, sessionType: null, lapDistance: null };
    this.lastPacketAt = 0;
    this.socket = null;
    this.watchdog = null;
  }

  start() {
    this.socket = dgram.createSocket({ type: 'udp4', reuseAddr: true });
    this.socket.on('message', (msg) => this.onMessage(msg));
    this.socket.on('error', (err) => this.emit('error', err));
    this.socket.bind(this.port, this.host, () => this.emit('listening', this.port));
    // mark disconnected if the game stops sending (paused, menus, quit)
    this.watchdog = setInterval(() => {
      if (this.state.connected && Date.now() - this.lastPacketAt > 2000) {
        this.state.connected = false;
        this.state.lapDistance = null;
        this.emit('update', { ...this.state });
      }
    }, 500);
  }

  stop() {
    clearInterval(this.watchdog);
    if (this.socket) this.socket.close();
    this.socket = null;
  }

  onMessage(buf) {
    const h = parseHeader(buf);
    if (!h || h.packetFormat !== 2023) return; // set Telemetry → UDP Format to 2023 in game
    this.lastPacketAt = Date.now();
    const s = this.state;
    let changed = !s.connected;
    s.connected = true;

    if (h.packetId === PacketId.Session) {
      const sess = parseSession(buf);
      if (sess.trackId !== s.trackId || sess.trackLength !== s.trackLength) changed = true;
      s.trackId = sess.trackId >= 0 ? sess.trackId : null;
      s.trackLength = sess.trackLength;
      s.sessionType = sess.sessionType;
    } else if (h.packetId === PacketId.LapData) {
      const lap = parseLapData(buf, h.playerCarIndex);
      if (lap) {
        s.lapDistance = lap.lapDistance;
        s.lapNum = lap.currentLapNum;
        changed = true;
      }
    }
    if (changed) this.emit('update', { ...s });
  }
}

module.exports = { TelemetryListener, PacketId, parseHeader, parseSession, parseLapData, HEADER_SIZE, LAP_DATA_SIZE };
