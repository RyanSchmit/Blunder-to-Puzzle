// The puzzle page. chess.js knows the rules, chessground draws the board, and
// the server decides whether a move is right.

import { Chessground } from "https://cdn.jsdelivr.net/npm/chessground@9.2.1/dist/chessground.min.js";
import { Chess } from "https://cdn.jsdelivr.net/npm/chess.js@1.4.0/dist/esm/chess.js";
import { isMuted, playSound, setMuted, soundFor } from "./sounds.js";

const $ = (id) => document.getElementById(id);
const page = $("puzzle");
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

let puzzle;
let board;
let position; // { fen, lastMove }: where I am in the puzzle, with me to move
let step = 0; // how many of my moves I have already found
let earlier = []; // those moves and the replies to them, in order
let round = 0; // goes up with each retry; 0 is the attempt that counts

// Every legal move as { e2: ["e3", "e4"], ... }, the format chessground wants.
function legalMoves(chess) {
  const moves = new Map();
  for (const { from, to } of chess.moves({ verbose: true })) {
    moves.set(from, [...(moves.get(from) ?? []), to]);
  }
  return moves;
}

const squares = (uci) => [uci.slice(0, 2), uci.slice(2, 4)];

// The position after `uci` is played from `fen`, with the move's name ("Nf3") and sound.
function play(fen, uci) {
  const chess = new Chess(fen);
  const move = chess.move(uci);
  return { fen: chess.fen(), lastMove: squares(uci), san: move.san, sound: soundFor(move) };
}

// "Nc7+ Kd8 Nxa8"
function lineName(line) {
  const chess = new Chess(puzzle.fen);
  return line.map((uci) => chess.move(uci).san).join(" ");
}

function say(title, text = "") {
  $("prompt").textContent = title;
  $("message").textContent = text;
}

// Draw a position. Chessground animates the change.
function show({ fen, lastMove }) {
  const chess = new Chess(fen);
  // `check: true` marks the king of whichever side is `turnColor`, so set both together.
  const turnColor = chess.turn() === "w" ? "white" : "black";
  board.set({ fen, lastMove, turnColor, check: chess.inCheck() });
}

// Show the current position and let me move.
function myTurn() {
  show(position);
  const color = puzzle.my_color;
  const dests = legalMoves(new Chess(position.fen));
  board.set({ movable: { free: false, color, dests, events: { after: onMove } } });
}

function choosePromotion() {
  say("Promote to?");
  $("promotion").hidden = false;
  return new Promise((resolve) => {
    for (const button of $("promotion").children) {
      button.onclick = () => {
        $("promotion").hidden = true;
        resolve(button.dataset.piece);
      };
    }
  });
}

// Set up the puzzle: play the opponent's last move, then let me answer it.
async function begin(message) {
  step = 0;
  earlier = [];
  position = { fen: puzzle.fen, lastMove: undefined };
  say(`Find the best move for ${puzzle.my_color === "white" ? "White" : "Black"}`, message);
  if (puzzle.previous) {
    const { fen, move } = puzzle.previous;
    show({ fen, lastMove: undefined });
    await pause(500);
    const theirs = play(fen, move);
    position.lastMove = theirs.lastMove;
    playSound(theirs.sound);
  }
  myTurn();
}

// Start the same puzzle over. The server doesn't record retries.
function retry() {
  if ($("review").hidden) return; // not finished yet
  round += 1;
  $("review").hidden = true;
  $("board").classList.remove("right", "wrong");
  board.setAutoShapes([]);
  begin("Retries don't count toward your stats.");
}

async function onMove(from, to) {
  board.set({ movable: { color: undefined } }); // one answer per move
  const options = new Chess(position.fen).moves({ verbose: true });
  const promotes = options.some((m) => m.from === from && m.to === to && m.promotion);
  const move = from + to + (promotes ? await choosePromotion() : "");
  const mine = play(position.fen, move);
  show(mine); // also draws the new piece, and clears pawns taken en passant
  playSound(mine.sound);

  let result;
  try {
    const response = await fetch(`${page.dataset.api}/attempt`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ move, step, earlier, retry: round > 0 }),
    });
    if (!response.ok) throw new Error(response.status);
    result = await response.json();
  } catch {
    myTurn();
    say("Could not save that move", "Check that the server is still running, then try again.");
    return;
  }

  if (result.done) {
    await finish(move, mine, result);
  } else {
    say("Good move", `${mine.san} is right. There is more to find.`);
    await pause(600);
    position = play(mine.fen, result.reply);
    step += 1;
    earlier.push(move, result.reply);
    myTurn();
    playSound(position.sound);
    say("Keep going", `They replied ${position.san}. What now?`);
  }
}

async function finish(move, mine, { correct, best_move: best, played_move: played, line, mate_in: mateIn }) {
  $("board").classList.add(correct ? "right" : "wrong");
  playSound(correct ? "correct" : "wrong", 0.2); // let the move's own sound finish
  const repeated = step === 0 && move === played;
  if (correct) {
    const mated = new Chess(mine.fen).isCheckmate();
    say(mated ? "Checkmate!" : "Correct!", step ? "You found the whole line." : `${mine.san} is the move.`);
  } else {
    say("Not quite", `You tried ${mine.san}.${repeated ? " That is what you played in the game, too." : ""}`);
  }
  showReview(line, played, mateIn, correct);

  if (!correct) {
    const shown = round;
    await pause(700);
    if (round !== shown) return; // I already pressed Retry
    show(position);
    await pause(400);
    if (round !== shown) return;
    const answer = play(position.fen, best);
    show(answer);
    playSound(answer.sound);
    const arrow = (uci, brush) => ({ orig: squares(uci)[0], dest: squares(uci)[1], brush });
    const arrows = [arrow(best, "green")];
    // My game move belongs to the first position, so don't draw it on a later one.
    if (step === 0) arrows.unshift(arrow(played, "red"));
    board.setAutoShapes(arrows);
    if (mateIn) await playOut(answer.fen, line.slice(2 * step + 1), shown);
  }
}

// Show the rest of a forced mate, up to checkmate.
async function playOut(fen, moves, shown) {
  for (const uci of moves) {
    await pause(1100);
    if (round !== shown) return;
    board.setAutoShapes([]);
    const next = play(fen, uci);
    show(next);
    playSound(next.sound);
    fen = next.fen;
  }
}

// A warning when the 50-move rule is close, since it can decide which mates are fast enough.
function fiftyMoveNote(best) {
  const clock = (fen) => Number(fen.split(" ")[4]); // half-moves since a capture or pawn move
  const used = clock(puzzle.fen);
  if (used < 60 || clock(play(puzzle.fen, best).fen) === 0) return "";
  const left = Math.ceil((100 - used) / 2);
  return `The 50-move rule matters here: without a capture or pawn move, you have ${left} moves left to mate.`;
}

function showReview(line, played, mateIn, correct) {
  $("moves").replaceChildren(); // clear the rows from before a retry
  // There can be several ways to mate, so mine isn't always the engine's.
  const lineLabel = line.length === 1 ? "Best move" : mateIn && correct ? "Your line" : "Best line";
  const rows = [
    [lineLabel, lineName(line), "best"],
    ["In the game", play(puzzle.fen, played).san, "played"],
  ];
  if (mateIn) rows.splice(1, 0, ["Forced mate", `in ${mateIn} ${mateIn === 1 ? "move" : "moves"}`, "best"]);
  for (const [label, text, name] of rows) {
    const term = document.createElement("dt");
    const value = document.createElement("dd");
    term.textContent = label;
    value.textContent = text;
    value.className = name;
    $("moves").append(term, value);
  }
  $("fifty").textContent = mateIn ? fiftyMoveNote(line[0]) : "";
  $("fifty").hidden = !$("fifty").textContent;
  $("themes").textContent = puzzle.themes.map((t) => t.replaceAll("_", " ")).join(" · ");
  if (puzzle.game_url) $("game").href = puzzle.game_url;
  else $("game").hidden = true;
  $("review").hidden = false;
}

document.addEventListener("keydown", (event) => {
  if (event.metaKey || event.ctrlKey || event.altKey) return;
  if (event.key === "n") location.href = page.dataset.next;
  if (event.key === "r") retry();
});
$("retry").addEventListener("click", retry);

function labelSoundButton() {
  $("sound").textContent = isMuted() ? "Sound off" : "Sound on";
}
$("sound").addEventListener("click", () => {
  setMuted(!isMuted());
  labelSoundButton();
  playSound("move"); // silent if I just turned sound off
});
labelSoundButton();

async function start() {
  const response = await fetch(page.dataset.api);
  if (!response.ok) throw new Error(response.status);
  puzzle = await response.json();
  board = Chessground($("board"), {
    // Set now, so pieces don't slide in from the starting position.
    fen: puzzle.previous?.fen ?? puzzle.fen,
    orientation: puzzle.my_color,
    movable: { free: false, color: undefined }, // not my turn until `myTurn`
    premovable: { enabled: false },
  });
  await begin();
}

start().catch(() => say("Could not load this puzzle", "Reload the page to try again."));
