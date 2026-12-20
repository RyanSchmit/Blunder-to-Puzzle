// Board sounds, generated with the Web Audio API. There are no audio files to
// load, and no one else's recordings to license.

const MUTED = "blunder-trainer-muted"; // localStorage key

let context; // made on the first sound, because browsers block audio before a click
let noise;

// A piece landing on a wooden board: a short click of filtered noise over a low thump.
function knock(ctx, out, at, { volume = 1, pitch = 1 } = {}) {
  const click = ctx.createBufferSource();
  click.buffer = noise ??= makeNoise(ctx);
  const filter = new BiquadFilterNode(ctx, { type: "bandpass", frequency: 1700 * pitch, Q: 1.2 });
  click.connect(filter).connect(fade(ctx, out, at, 0.9 * volume, 0.035));
  click.start(at);
  click.stop(at + 0.05);

  const thump = new OscillatorNode(ctx, { frequency: 240 * pitch });
  thump.frequency.exponentialRampToValueAtTime(110 * pitch, at + 0.07);
  thump.connect(fade(ctx, out, at, 0.5 * volume, 0.08));
  thump.start(at);
  thump.stop(at + 0.1);
}

// One note of a chime.
function tone(ctx, out, at, frequency, { volume = 0.2, length = 0.25, type = "sine" } = {}) {
  const note = new OscillatorNode(ctx, { type, frequency });
  note.connect(fade(ctx, out, at, volume, length));
  note.start(at);
  note.stop(at + length + 0.02);
}

// A volume control that starts at `volume` and dies away over `length` seconds.
function fade(ctx, out, at, volume, length) {
  const gain = new GainNode(ctx, { gain: 0 });
  gain.gain.setValueAtTime(0.0001, at);
  gain.gain.exponentialRampToValueAtTime(volume, at + 0.003);
  gain.gain.exponentialRampToValueAtTime(0.0001, at + length);
  gain.connect(out);
  return gain;
}

function makeNoise(ctx) {
  const buffer = ctx.createBuffer(1, ctx.sampleRate * 0.05, ctx.sampleRate);
  const samples = buffer.getChannelData(0);
  for (let i = 0; i < samples.length; i += 1) samples[i] = Math.random() * 2 - 1;
  return buffer;
}

// Each sound is drawn onto `ctx`, starting at time `at`.
export const SOUNDS = {
  move: (ctx, out, at) => knock(ctx, out, at),
  capture: (ctx, out, at) => {
    knock(ctx, out, at, { volume: 1.1, pitch: 1.5 });
    knock(ctx, out, at + 0.045, { volume: 0.8, pitch: 0.9 });
  },
  castle: (ctx, out, at) => {
    knock(ctx, out, at);
    knock(ctx, out, at + 0.12, { pitch: 0.9 });
  },
  check: (ctx, out, at) => {
    knock(ctx, out, at, { pitch: 1.2 });
    tone(ctx, out, at + 0.03, 988, { length: 0.18, type: "triangle" });
  },
  promote: (ctx, out, at) => {
    knock(ctx, out, at);
    [523, 659, 784].forEach((hz, i) => tone(ctx, out, at + 0.04 + i * 0.06, hz));
  },
  correct: (ctx, out, at) => {
    tone(ctx, out, at, 659, { length: 0.2, volume: 0.3 });
    tone(ctx, out, at + 0.11, 988, { length: 0.4, volume: 0.3 });
  },
  wrong: (ctx, out, at) => {
    tone(ctx, out, at, 233, { length: 0.18, type: "triangle", volume: 0.35 });
    tone(ctx, out, at + 0.13, 175, { length: 0.3, type: "triangle", volume: 0.35 });
  },
};

// The sound for a chess.js move. Check matters most, then captures.
export function soundFor(move) {
  if (/[+#]$/.test(move.san)) return "check";
  if (move.captured) return "capture";
  if (move.san.startsWith("O-O")) return "castle";
  if (move.promotion) return "promote";
  return "move";
}

export const isMuted = () => localStorage.getItem(MUTED) === "1";
export const setMuted = (muted) => localStorage.setItem(MUTED, muted ? "1" : "0");

// Play a sound now, or `delay` seconds from now.
export async function playSound(name, delay = 0) {
  if (isMuted()) return;
  context ??= new AudioContext();
  const asked = performance.now();
  await context.resume(); // waits for my first click if the browser is blocking audio
  if (performance.now() - asked > 300) return; // too late to match what's on the board
  SOUNDS[name](context, context.destination, context.currentTime + delay);
}
