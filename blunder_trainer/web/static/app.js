// The puzzle page. chess.js knows the rules, chessground draws the board, and
// the server decides whether a move is right.

import { Chessground } from "https://cdn.jsdelivr.net/npm/chessground@9.2.1/dist/chessground.min.js";
import { Chess } from "https://cdn.jsdelivr.net/npm/chess.js@1.4.0/dist/esm/chess.js";

const $ = (id) => document.getElementById(id);
const page = $("puzzle");
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

let puzzle;
let board;
let round = 0; // goes up with each retry; 0 is the attempt that counts

// Every legal move as { e2: ["e3", "e4"], ... }, the format chessground wants.
function legalMoves(chess) {
  const moves = new Map();
  for (const { from, to } of chess.moves({ verbose: true })) {
    moves.set(from, [...(moves.get(from) ?? []), to]);
  }
  return moves;
}

// "g1f3" -> "Nf3"
function moveName(uci) {
  return new Chess(puzzle.fen).move(uci).san;
}

function say(title, text = "") {
  $("prompt").textContent = title;
  $("message").textContent = text;
}

// Put the position after `uci` on the board. Chessground animates the change.
function showMove(uci) {
  const chess = new Chess(puzzle.fen);
  chess.move(uci);
  board.set({
    fen: chess.fen(),
    lastMove: [uci.slice(0, 2), uci.slice(2, 4)],
    check: chess.inCheck(),
  });
}

function resetBoard() {
  const chess = new Chess(puzzle.fen);
  const color = puzzle.my_color;
  board.set({
    fen: puzzle.fen,
    orientation: color,
    turnColor: color,
    lastMove: undefined,
    check: chess.inCheck(),
    movable: { free: false, color, dests: legalMoves(chess), events: { after: onMove } },
  });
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

function ask() {
  say(`Find the best move for ${puzzle.my_color === "white" ? "White" : "Black"}`);
}

// Start the same puzzle over. The server doesn't record retries.
function retry() {
  if ($("review").hidden) return; // not answered yet
  round += 1;
  $("review").hidden = true;
  $("board").classList.remove("right", "wrong");
  board.setAutoShapes([]);
  resetBoard();
  ask();
  $("message").textContent = "Retries don't count toward your stats.";
}

async function onMove(from, to) {
  board.set({ movable: { color: undefined } }); // one answer per puzzle
  const options = new Chess(puzzle.fen).moves({ verbose: true });
  const promotes = options.some((m) => m.from === from && m.to === to && m.promotion);
  const move = from + to + (promotes ? await choosePromotion() : "");
  showMove(move); // also draws the new piece, and clears pawns taken en passant

  let result;
  try {
    const response = await fetch(`${page.dataset.api}/attempt`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ move, retry: round > 0 }),
    });
    if (!response.ok) throw new Error(response.status);
    result = await response.json();
  } catch {
    resetBoard();
    say("Could not save that move", "Check that the server is still running, then try again.");
    return;
  }
  await showResult(move, result);
}

async function showResult(move, { correct, best_move: best, played_move: played }) {
  $("board").classList.add(correct ? "right" : "wrong");
  if (correct) {
    say("Correct!", `${moveName(move)} is the move.`);
  } else {
    const repeated = move === played ? " That is what you played in the game, too." : "";
    say("Not quite", `You tried ${moveName(move)}.${repeated}`);
  }
  showReview(best, played);

  if (!correct) {
    const shown = round;
    await pause(700);
    if (round !== shown) return; // I already pressed Retry
    board.set({ fen: puzzle.fen, lastMove: undefined, check: false });
    await pause(400);
    if (round !== shown) return;
    showMove(best);
    board.setAutoShapes([
      { orig: played.slice(0, 2), dest: played.slice(2, 4), brush: "red" },
      { orig: best.slice(0, 2), dest: best.slice(2, 4), brush: "green" },
    ]);
  }
}

function showReview(best, played) {
  $("moves").replaceChildren(); // clear the rows from before a retry
  const rows = [["Best move", best, "best"], ["In the game", played, "played"]];
  for (const [label, uci, name] of rows) {
    const term = document.createElement("dt");
    const value = document.createElement("dd");
    term.textContent = label;
    value.textContent = moveName(uci);
    value.className = name;
    $("moves").append(term, value);
  }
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

async function start() {
  const response = await fetch(page.dataset.api);
  if (!response.ok) throw new Error(response.status);
  puzzle = await response.json();
  board = Chessground($("board"), {
    fen: puzzle.fen, // set now, so pieces don't slide in from the starting position
    orientation: puzzle.my_color,
    premovable: { enabled: false },
  });
  resetBoard();
  ask();
}

start().catch(() => say("Could not load this puzzle", "Reload the page to try again."));
