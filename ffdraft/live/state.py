"""Draft state, driven by manual pick entry.

MANUAL ENTRY IS A FIRST-CLASS FEATURE (parent spec 5.3), not a fallback for
when the API lags. For a 12-team draft, typing each pick is entirely
tractable, and it is the only path that works with Yahoo blocked.

NAME RESOLUTION MUST BE FORGIVING BUT NEVER SILENT. You are typing under a
60-second clock, so 'gibbs' has to work. But an ambiguous prefix must RAISE
and name the candidates rather than guessing: marking the wrong player
corrupts every subsequent recommendation -- survival, roster need, VONA --
and the mistake is not visible until several picks later, by which point it
cannot be reconstructed. Refusing costs three seconds; guessing wrong can
cost the draft.

`undo` exists because a mis-entry under time pressure is not a possibility,
it is a certainty. It must un-track a pick that was MINE as well as removing
it from the board, or a corrected mis-entry leaves a phantom player on my
roster for the rest of the draft.

THE SNAKE RULE HAS EXACTLY ONE SPELLING. `_is_my_pick` asks
`types.DraftState.pick_number` (frozen in Task 4) rather than recomputing
seat-from-round here. A second copy of that arithmetic is precisely how this
project's key/logic seams have drifted apart before, and the failure mode is
severe but quiet: round 1 puts seat 3 at overall pick 3 under BOTH the snake
and straight order, so a broken alternation looks correct until round 2,
where the true pick is 22 and the broken one is 15. Survival is computed
against that number.
"""
from __future__ import annotations

from ffdraft.engine import types

#: How many candidate names an ambiguity error lists before truncating. The
#: message exists to be read under a clock, not to be exhaustive.
_MAX_LISTED_CANDIDATES = 8


class UnknownPlayer(ValueError):
    """No candidate matched."""


class AmbiguousPlayer(ValueError):
    """More than one candidate matched; the caller must disambiguate."""


class AlreadyDrafted(ValueError):
    """That player is already off the board."""


class DraftSession:
    """Mutable draft state. One instance per draft."""

    def __init__(
        self,
        *,
        teams: int,
        rounds: int,
        draft_slot: int,
        players: dict[str, tuple[str, str]],
    ) -> None:
        """`players` maps player_uid -> (display_name, position)."""
        self.teams = teams
        self.rounds = rounds
        self.draft_slot = draft_slot
        self.players = players
        self._picked: list[str] = []
        self._mine: list[str] = []

    # ---- resolution ----------------------------------------------------
    def resolve(self, query: str) -> str:
        """uid for `query`. Raises rather than guessing -- see module docs."""
        q = query.strip().lower()
        if not q:
            raise UnknownPlayer("empty query")
        if q in self.players:
            return q

        # An exact name match settles it before the substring pass, so a name
        # that is a prefix of a longer one ("Player 1" vs "Player 10") stays
        # typeable instead of being refused as ambiguous.
        exact = [uid for uid, (name, _) in self.players.items() if name.lower() == q]
        if len(exact) == 1:
            return exact[0]

        matches = [
            (uid, name)
            for uid, (name, _) in self.players.items()
            if q in name.lower()
        ]
        if not matches:
            raise UnknownPlayer(f"no player matches {query!r}")
        if len(matches) > 1:
            listed = ", ".join(
                sorted(name for _, name in matches[:_MAX_LISTED_CANDIDATES])
            )
            raise AmbiguousPlayer(
                f"{query!r} matches {len(matches)} players: {listed}."
                " Type more of the name."
            )
        return matches[0][0]

    # ---- mutation ------------------------------------------------------
    def mark_pick(self, query: str) -> str:
        """Record the next pick. Returns the uid.

        Resolution happens BEFORE any mutation, so a refused entry leaves the
        board exactly as it was and the operator can simply retype.
        """
        uid = self.resolve(query)
        if uid in self._picked:
            name = self.players[uid][0]
            raise AlreadyDrafted(f"{name} was already drafted")

        overall = len(self._picked) + 1
        self._picked.append(uid)
        if self._is_my_pick(overall):
            self._mine.append(uid)
        return uid

    def undo(self) -> str:
        """Reverse the last pick. Returns the uid removed."""
        if not self._picked:
            raise ValueError("nothing to undo")
        uid = self._picked.pop()
        if self._mine and self._mine[-1] == uid:
            self._mine.pop()
        return uid

    # ---- queries -------------------------------------------------------
    def _is_my_pick(self, overall: int) -> bool:
        """Is 1-indexed overall pick `overall` mine?

        Derived from `types.DraftState.pick_number` rather than recomputed --
        see the module docstring on why a second spelling of the snake is a
        defect waiting to happen.
        """
        if overall < 1:
            return False
        rnd = (overall - 1) // self.teams + 1
        if rnd > self.rounds:
            return False
        return overall == self._contract(picked=(), my_uids=()).pick_number(rnd)

    def _contract(
        self, *, picked: tuple[str, ...], my_uids: tuple[str, ...]
    ) -> types.DraftState:
        """Build the frozen Task 4 contract from this session's league shape."""
        return types.DraftState(
            teams=self.teams,
            rounds=self.rounds,
            draft_slot=self.draft_slot,
            picked=picked,
            my_uids=my_uids,
        )

    def state(self) -> types.DraftState:
        return self._contract(
            picked=tuple(self._picked), my_uids=tuple(self._mine)
        )
