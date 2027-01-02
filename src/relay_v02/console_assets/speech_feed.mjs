// Private projection consumer. No browser or speech provider dependencies.
const LIMIT = 32;
const EXPRESSIONS = new Set(["neutral","happy","angry","sad","relaxed","surprised"]);
function valid(snapshot) {
  if (!snapshot || typeof snapshot.active !== "boolean" || !Array.isArray(snapshot.events)
      || !Number.isSafeInteger(snapshot.head) || snapshot.head < 0) return false;
  if (!snapshot.active) return snapshot.epoch === null && snapshot.head === 0 && !snapshot.events.length;
  if (typeof snapshot.epoch !== "string" || !/^[0-9a-f]{32}$/.test(snapshot.epoch)
      || snapshot.events.length !== Math.min(snapshot.head,LIMIT)) return false;
  return snapshot.events.every((e,i) => e && e.sequence === snapshot.head-snapshot.events.length+i+1
    && typeof e.text === "string" && e.text.length > 0 && [...e.text].length <= 512
    && (e.expression === null || EXPRESSIONS.has(e.expression)));
}

export class SpeechFeed {
  constructor(sink) {
    if (typeof sink !== "function") throw new TypeError("speech sink required");
    this.sink = sink;
    this.epoch = null;
    this.head = 0;
    this.queue = [];
    this.inflight = null;
    this.previousEpoch = null;
    this.retired = new Set();
    this.running = false;
  }
  reset() {
    this.inflight?.abort();
    this.epoch = null;
    this.head = 0;
    this.queue = [];
  }
  update(snapshot) {
    if (!valid(snapshot) || !snapshot.active) {
      this.reset();
      return;
    }
    if (this.retired.has(snapshot.epoch)) return;
    if (this.previousEpoch && snapshot.epoch !== this.previousEpoch) {
      this.retired.add(this.previousEpoch);
      if (this.retired.size > LIMIT) this.retired.delete(this.retired.values().next().value);
    }
    this.previousEpoch = snapshot.epoch;
    if (snapshot.epoch === this.epoch && snapshot.head < this.head) return;
    if (snapshot.epoch !== this.epoch
        || (snapshot.events.length && snapshot.events[0].sequence > this.head + 1)) {
      this.reset();
      this.epoch = snapshot.epoch;
      this.head = snapshot.head;
      return;
    }
    const fresh = snapshot.events.filter(e => e.sequence > this.head);
    this.head = snapshot.head;
    if (this.queue.length + fresh.length > LIMIT) {
      // A slow/overrun sink must not play an unbounded historical backlog.
      this.inflight?.abort();
      this.queue = [];
      return;
    }
    this.queue.push(...fresh.map(e => Object.freeze({epoch:snapshot.epoch,sequence:e.sequence,text:e.text,expression:e.expression})));
    void this.pump();
  }
  async pump() {
    if (this.running) return;
    this.running = true;
    try {
      while (this.queue.length) {
        const event = this.queue.shift();
        const controller = new AbortController();
        this.inflight = controller;
        try { await this.sink(event,controller.signal); }
        catch {
          // Do not retry spoken or partially spoken output.
          if (!controller.signal.aborted) this.reset();
        } finally {
          if (this.inflight === controller) this.inflight = null;
        }
      }
    } finally { this.running = false; }
  }
}
