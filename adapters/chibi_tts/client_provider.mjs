// Local Chibi PCM provider for the existing E4 renderer link.
// No renderer changes, API key, remote endpoint, retry or fallback.
const ENDPOINT = "/relay-tts/synthesize";
const CANCEL = "/relay-tts/cancel";
const SAMPLE_RATE = 24000;
const MAX_BYTES = SAMPLE_RATE * 2 * 60;
const EXPRESSIONS = new Set(["neutral", "happy", "angry", "sad", "relaxed", "surprised"]);
const EVENT_FIELDS = new Set(["epoch", "sequence", "text", "expression"]);

function validEvent(event) {
  return event !== null && typeof event === "object" && !Array.isArray(event) &&
    Object.keys(event).length === 4 && Object.keys(event).every(k => EVENT_FIELDS.has(k)) &&
    typeof event.epoch === "string" && /^[0-9a-f]{32}$/.test(event.epoch) &&
    Number.isSafeInteger(event.sequence) && event.sequence > 0 &&
    typeof event.text === "string" && event.text.trim().length > 0 &&
    !event.text.includes("\0") && [...event.text].length <= 400 &&
    (event.expression === null || EXPRESSIONS.has(event.expression));
}

function rejectAborted() {
  return new DOMException("Local speech cancelled", "AbortError");
}
function check(signal) {
  if (signal.aborted) throw rejectAborted();
}

const defaultAudioBuffer = (frames, channels, rate) =>
  new AudioBuffer({length: frames, numberOfChannels: channels, sampleRate: rate});

function stopBody(body) {
  try { Promise.resolve(body?.cancel()).catch(() => {}); } catch { /* local failure only */ }
}

async function pcmBytes(response, event, signal) {
  const h = response.headers;
  const lengthValue = h?.get("content-length");
  const count = lengthValue === null ? null :
    (/^[1-9][0-9]*$/.test(lengthValue ?? "") ? Number(lengthValue) : NaN);
  const type = h?.get("content-type")?.trim().toLowerCase();
  const encoding = h?.get("content-encoding");
  if (response.status !== 200 || response.redirected ||
      type !== "application/octet-stream" || h.get("x-sample-rate") !== String(SAMPLE_RATE) ||
      h.get("x-relay-epoch") !== event.epoch || h.get("x-relay-sequence") !== String(event.sequence) ||
      (encoding !== null && encoding.toLowerCase() !== "identity") ||
      (count !== null && (!Number.isInteger(count) || count > MAX_BYTES || count % 2 !== 0)) ||
      !response.body) {
    stopBody(response.body);
    throw Error("Local PCM response rejected");
  }
  // The body is incrementally bounded. Abort during a blocked read must
  // release its reader and return without waiting forever on the peer.
  const reader = response.body.getReader();
  const abortRead = () => stopBody(reader);
  signal.addEventListener("abort", abortRead, {once: true});
  const bytes = new Uint8Array(count ?? MAX_BYTES);
  let used = 0;
  try {
    check(signal);
    for (;;) {
      const {done, value} = await reader.read();
      check(signal);
      if (done) break;
      if (!(value instanceof Uint8Array) || used + value.byteLength > bytes.length ||
          used + value.byteLength > MAX_BYTES) throw Error("Local PCM body size");
      bytes.set(value, used);
      used += value.byteLength;
    }
    if (!used || used % 2 || (count !== null && used !== count)) throw Error("Local PCM body incomplete");
    return bytes.subarray(0, used);
  } finally {
    signal.removeEventListener("abort", abortRead);
    stopBody(reader);
    try { reader.releaseLock(); } catch { /* pending read handled by abort */ }
  }
}

function decodePCM(bytes, createAudioBuffer) {
  const frames = bytes.byteLength / 2;
  const audio = createAudioBuffer(frames, 1, SAMPLE_RATE);
  if (!audio || audio.length !== frames || audio.numberOfChannels !== 1 ||
      audio.sampleRate !== SAMPLE_RATE || typeof audio.getChannelData !== "function") {
    throw Error("Local PCM buffer contract");
  }
  const channel = audio.getChannelData(0);
  if (!(channel instanceof Float32Array) || channel.length !== frames) {
    throw Error("Local PCM buffer contract");
  }
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  for (let i = 0; i < frames; i++) channel[i] = view.getInt16(i * 2, true) / 32768;
  return audio;
}

// Injected fetch/audio buffer only for deterministic CPU tests. The endpoint is
// intentionally fixed, relative, and restricted to same-origin by fetch.
export function createChibiProvider({
  fetchImpl = globalThis.fetch,
  createAudioBuffer = defaultAudioBuffer,
  deadlineMs = 65000,
} = {}) {
  if (typeof fetchImpl !== "function" || typeof createAudioBuffer !== "function" ||
      !Number.isSafeInteger(deadlineMs) || deadlineMs <= 0 || deadlineMs > 65000) {
    throw Error("Invalid local PCM provider configuration");
  }
  return async (event, signal) => {
    if (!validEvent(event) || !signal || typeof signal.aborted !== "boolean" ||
        typeof signal.addEventListener !== "function" || typeof signal.removeEventListener !== "function") {
      throw Error("Invalid local speech event");
    }
    check(signal);
    const request = Object.freeze({epoch: event.epoch, sequence: event.sequence, text: event.text});
    const local = new AbortController();
    let submitted = false, cancelled = false;
    const cancel = () => {
      local.abort();
      // A distinct exact-event tombstone closes a delayed admission race.
      // It is not synthesis/retry and cannot cancel another sequence.
      if(!submitted || cancelled)return;
      cancelled=true;
      const stop=new AbortController();
      const timer=setTimeout(()=>stop.abort(),2000);timer.unref?.();
      try {
        Promise.resolve(fetchImpl(CANCEL,{method:"POST",mode:"same-origin",cache:"no-store",
          credentials:"omit",redirect:"error",referrerPolicy:"no-referrer",
          headers:{"Content-Type":"application/json","Accept":"application/json"},
          body:JSON.stringify({epoch:request.epoch,sequence:request.sequence}),signal:stop.signal}))
          .then(r=>stopBody(r?.body),()=>{}).finally(()=>clearTimeout(timer));
      } catch {clearTimeout(timer);}
    };
    signal.addEventListener("abort", cancel, {once: true});
    if (signal.aborted) cancel();
    let timer;
    let abortReject;
    const aborted = new Promise((_, reject) => {
      abortReject = () => reject(rejectAborted());
      local.signal.addEventListener("abort", abortReject, {once: true});
      if (local.signal.aborted) abortReject();
    });
    timer = setTimeout(cancel, deadlineMs);
    const operation = (async () => {
      check(local.signal);
      submitted=true;
      const response = await fetchImpl(ENDPOINT, {
        method: "POST", mode: "same-origin", cache: "no-store",
        credentials: "omit", redirect: "error", referrerPolicy: "no-referrer",
        headers: {"Content-Type": "application/json", "Accept": "application/octet-stream"},
        body: JSON.stringify({...request, language: "ja"}),
        signal: local.signal,
      });
      if (local.signal.aborted) {
        stopBody(response.body);
        throw rejectAborted();
      }
      const bytes = await pcmBytes(response, request, local.signal);
      check(local.signal);
      const audio = decodePCM(bytes, createAudioBuffer);
      check(local.signal);
      return audio;
    })();
    try {
      return await Promise.race([operation, aborted]);
    } finally {
      clearTimeout(timer);
      signal.removeEventListener("abort", cancel);
      local.signal.removeEventListener("abort", abortReject);
    }
  };
}
