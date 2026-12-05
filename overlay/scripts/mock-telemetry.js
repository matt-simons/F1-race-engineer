// Sends fake F1 23 UDP packets so the overlay can be tested without the game.
//   node scripts/mock-telemetry.js [trackId=11] [lapSeconds=80] [host=127.0.0.1] [port=20777]
const dgram = require('node:dgram');
const { HEADER_SIZE, LAP_DATA_SIZE } = require('../src/main/telemetry');
const tracks = require('../data/tracks.json').tracks;

const trackId = +(process.argv[2] ?? 11);
const lapSeconds = +(process.argv[3] ?? 80);
const host = process.argv[4] ?? '127.0.0.1';
const port = +(process.argv[5] ?? 20777);
const trackLength = tracks[trackId]?.length ?? 5000;
const playerCarIndex = 0;

const sock = dgram.createSocket('udp4');
let frame = 0;
const t0 = Date.now();

function header(packetId, size) {
  const b = Buffer.alloc(size);
  b.writeUInt16LE(2023, 0);
  b.writeUInt8(23, 2);
  b.writeUInt8(1, 3);
  b.writeUInt8(0, 4);
  b.writeUInt8(1, 5);
  b.writeUInt8(packetId, 6);
  b.writeBigUInt64LE(123456789n, 7);
  b.writeFloatLE((Date.now() - t0) / 1000, 15);
  b.writeUInt32LE(frame, 19);
  b.writeUInt32LE(frame, 23);
  b.writeUInt8(playerCarIndex, 27);
  b.writeUInt8(255, 28);
  return b;
}

function sessionPacket() {
  const b = header(1, 644);
  b.writeUInt16LE(trackLength, HEADER_SIZE + 4);
  b.writeUInt8(10, HEADER_SIZE + 6); // race
  b.writeInt8(trackId, HEADER_SIZE + 7);
  return b;
}

function lapPacket() {
  const b = header(2, HEADER_SIZE + 22 * LAP_DATA_SIZE + 2);
  const t = (Date.now() - t0) / 1000;
  const o = HEADER_SIZE + playerCarIndex * LAP_DATA_SIZE;
  b.writeFloatLE(((t % lapSeconds) / lapSeconds) * trackLength, o + 18);
  b.writeUInt8(1 + Math.floor(t / lapSeconds), o + 35);
  return b;
}

const send = (b) => sock.send(b, port, host);
setInterval(() => { frame++; send(lapPacket()); }, 1000 / 30);
setInterval(() => send(sessionPacket()), 500);
console.log(`Sending mock F1 23 telemetry for track ${trackId} (${tracks[trackId]?.name ?? '?'}) to ${host}:${port}`);
