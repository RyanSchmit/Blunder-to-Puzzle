"""Turns my bad moves into puzzles: quality filters, then theme tags."""

import chess

from .analyze import BadMove, Engine, Eval, Line, evaluate_finished, win_percent
from .config import Config

MAX_MY_MOVES = 3  # longest puzzle, counting only my moves

PIECE_VALUES = {
    chess.PAWN: 1,
    chess.KNIGHT: 3,
    chess.BISHOP: 3,
    chess.ROOK: 5,
    chess.QUEEN: 9,
    chess.KING: 100,  # only used to order attackers; a king is never captured
}


def build_puzzles(
    positions: list[chess.Board],
    evals: list[Eval],
    bad_moves: list[BadMove],
    engine: Engine,
    config: Config,
) -> list[dict]:
    """Return a `puzzles` row (without game_id) for each bad move that makes a good puzzle."""
    puzzles = []
    for bad in bad_moves:
        if not worth_checking(bad, config):
            continue
        before, after = positions[bad.ply], positions[bad.ply + 1]
        played = after.peek()
        lines = engine.top_lines(before, 2)
        if not has_one_clear_answer(lines, played, before.turn, config):
            continue
        puzzles.append(
            {
                "ply": bad.ply,
                "fen": before.fen(),
                "played_move": played.uci(),
                "best_move": lines[0].moves[0].uci(),
                "win_before": bad.win_before,
                "win_after": bad.win_after,
                "severity": bad.severity,
                "themes": ",".join(find_themes(before, played, lines[0], evals[bad.ply + 1].mate)),
            }
        )
    return puzzles


def solution_line(fen: str, best_move: str, engine: Engine, config: Config) -> list[str]:
    """Extend a puzzle's answer into a line: my move, the reply, my next move, and so on.

    The line goes on while my next move is also the only good one, so every move
    I am asked for has one clear answer. It always ends on one of my moves.
    """
    board = chess.Board(fen)
    my_color = board.turn
    line = [chess.Move.from_uci(best_move)]
    board.push(line[0])
    for _ in range(MAX_MY_MOVES - 1):
        if evaluate_finished(board):
            break
        reply = engine.top_lines(board, 1)[0].moves[0]
        board.push(reply)
        if evaluate_finished(board):
            break
        choices = engine.top_lines(board, 2)
        if not has_one_clear_answer(choices, None, my_color, config):
            break
        line += [reply, choices[0].moves[0]]
        board.push(line[-1])
    return [move.uci() for move in line]


# --- Quality filters ---------------------------------------------------------


def worth_checking(bad: BadMove, config: Config) -> bool:
    """Drop opening moves and games that were already decided. Needs no engine."""
    decided = config.skip_if_already_decided
    return bad.ply >= config.skip_first_plies and 100 - decided <= bad.win_before <= decided


def has_one_clear_answer(
    lines: list[Line], played: chess.Move | None, my_color: chess.Color, config: Config
) -> bool:
    """Check that the best move clearly beats the second best.

    With only one legal move there is no second line, and nothing to find. The
    best move can also equal the played one, because this search is separate from
    the one that flagged the move; a puzzle can't call its own answer wrong.
    """
    if len(lines) < 2 or lines[0].moves[0] == played:
        return False
    sign = 1 if my_color == chess.WHITE else -1
    best, second = (win_percent(sign * line.cp) for line in lines[:2])
    return best - second >= config.min_gap_to_second_best


# --- Theme tags --------------------------------------------------------------


def find_themes(
    before: chess.Board, played: chess.Move, best: Line, mate_after: int | None
) -> list[str]:
    """Tag what went wrong, using simple heuristics.

    `best` is the engine's top line from `before`, and `mate_after` is the forced
    mate after the move I played. Mates are positive when White is mating.
    """
    sign = 1 if before.turn == chess.WHITE else -1
    best_move = best.moves[0]
    themes = []
    if leaves_piece_hanging(before, played):
        themes.append("hung_piece")
    if before.is_capture(best_move) and capture_gain(before, best_move) > 0:
        themes.append("missed_capture")
    if best.mate is not None and sign * best.mate > 0:
        themes.append("missed_mate")
    if mate_after is not None and sign * mate_after < 0:
        themes.append("allowed_mate")
    if before.gives_check(best_move) and line_gain(before, best.moves) > 0:
        themes.append("missed_check_tactic")
    return themes or ["other"]


def leaves_piece_hanging(before: chess.Board, played: chess.Move) -> bool:
    """Can the opponent now win one of my pieces (not just a pawn)?

    Whatever my move captured counts in my favor, so an even trade is not a hung piece.
    """
    won = captured_value(before, played)
    after = before.copy(stack=False)
    after.push(played)
    return any(
        after.piece_type_at(reply.to_square) not in (None, chess.PAWN)
        and capture_gain(after, reply) > won
        for reply in after.generate_legal_captures()
    )


def captured_value(board: chess.Board, move: chess.Move) -> int:
    """Value of the piece `move` takes, or 0, plus the gain from any promotion."""
    value = 0
    if board.is_en_passant(move):
        value = PIECE_VALUES[chess.PAWN]
    elif board.is_capture(move):
        value = PIECE_VALUES[board.piece_type_at(move.to_square)]
    if move.promotion:
        value += PIECE_VALUES[move.promotion] - PIECE_VALUES[chess.PAWN]
    return value


def capture_gain(board: chess.Board, move: chess.Move) -> int:
    """Material `move` wins once both sides finish trading on its target square.

    This is "static exchange evaluation": each side recaptures with its cheapest
    piece, and stops when recapturing would lose material.
    """
    after = board.copy(stack=False)
    after.push(move)
    recaptures = list(after.generate_legal_captures(to_mask=chess.BB_SQUARES[move.to_square]))
    reply_gain = 0
    if recaptures:
        cheapest = min(recaptures, key=lambda m: PIECE_VALUES[after.piece_type_at(m.from_square)])
        reply_gain = max(0, capture_gain(after, cheapest))
    return captured_value(board, move) - reply_gain


def line_gain(board: chess.Board, moves: tuple[chess.Move, ...]) -> int:
    """Material I win over my move, the reply, and my next move (a fork, for example)."""
    if len(moves) < 3:
        return capture_gain(board, moves[0])
    mine, reply, follow_up = moves[:3]
    board = board.copy(stack=False)
    gain = captured_value(board, mine)
    board.push(mine)
    gain -= captured_value(board, reply)
    board.push(reply)
    return gain + capture_gain(board, follow_up)
