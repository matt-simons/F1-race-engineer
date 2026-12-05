// Client for the engineer's hub (f1engineer/hub.py): a Server-Sent Events
// stream of live state and spoken calls, plus the shared track maps.
// Reconnects on its own, so the engineer and overlay can start in any order.
const http = require('node:http');
const { EventEmitter } = require('node:events');

class HubClient extends EventEmitter {
  constructor(baseUrl) {
    super();
    this.baseUrl = baseUrl.replace(/\/$/, '');
    this.connected = false;
    this.tracks = null;
    this.req = null;
    this.res = null;
    this.retry = null;
    this.stopped = false;
  }

  start() {
    this.connect();
  }

  stop() {
    this.stopped = true;
    clearTimeout(this.retry);
    if (this.res) this.res.destroy();
    if (this.req) {
      this.req.destroy();
      if (this.req.socket) this.req.socket.destroy();
    }
  }

  getJson(path) {
    return new Promise((resolve, reject) => {
      http.get(this.baseUrl + path, (res) => {
        let body = '';
        res.setEncoding('utf8');
        res.on('data', (c) => { body += c; });
        res.on('end', () => {
          try { resolve(JSON.parse(body)); } catch (e) { reject(e); }
        });
      }).on('error', reject);
    });
  }

  setConnected(on) {
    if (on === this.connected) return;
    this.connected = on;
    this.emit('connection', on);
  }

  scheduleReconnect() {
    this.setConnected(false);
    if (this.stopped) return;
    clearTimeout(this.retry);
    this.retry = setTimeout(() => this.connect(), 2000);
  }

  async connect() {
    if (this.stopped) return;
    try {
      if (!this.tracks) {
        this.tracks = await this.getJson('/tracks.json');
        this.emit('tracks', this.tracks);
      }
    } catch {
      this.scheduleReconnect();
      return;
    }
    const req = http.get(this.baseUrl + '/events', (res) => {
      if (res.statusCode !== 200) { res.resume(); this.scheduleReconnect(); return; }
      this.res = res;
      this.setConnected(true);
      res.setEncoding('utf8');
      let buf = '';
      res.on('data', (chunk) => {
        buf += chunk;
        let i;
        while ((i = buf.indexOf('\n\n')) >= 0) {
          this.handleMessage(buf.slice(0, i));
          buf = buf.slice(i + 2);
        }
      });
      res.on('end', () => this.scheduleReconnect());
      res.on('error', () => this.scheduleReconnect());
    });
    req.on('error', () => this.scheduleReconnect());
    this.req = req;
  }

  handleMessage(block) {
    let event = 'message';
    let data = '';
    for (const line of block.split('\n')) {
      if (line.startsWith('event: ')) event = line.slice(7);
      else if (line.startsWith('data: ')) data += line.slice(6);
    }
    if (!data) return; // keep-alive comment
    try { this.emit(event, JSON.parse(data)); } catch {}
  }
}

module.exports = { HubClient };
