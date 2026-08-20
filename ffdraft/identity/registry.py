"""player_uid assignment. Assigned once, never reassigned, git-tracked as a reviewable diff."""
from __future__ import annotations

import csv
import warnings
from dataclasses import asdict, dataclass, fields
from datetime import date, datetime, timezone

from ffdraft.config import Config
from ffdraft.identity.dst import DST_TEAMS
from ffdraft.identity.normalize import merge_name as _merge_name

REGISTRY_FILENAME = "player_registry.csv"
#: The only valid values for RegistryEntry.kind / get_or_assign(kind=...).
#: Enforced exactly (no case-normalization) -- see get_or_assign.
VALID_KINDS = frozenset({"PLAYER", "DST"})
#: Tracks the highest uid sequence ever assigned, independent of which rows
#: currently exist in the CSV. Without this, deleting a row (e.g. a manual
#: data-cleanup edit) would make a stale sequence number available again and
#: violate the "never reused" invariant -- entries are meant to be append-only,
#: but this file defends the invariant even if that discipline is ever broken.
NEXT_UID_FILENAME = ".player_registry_next_uid"

NaturalKey = tuple[str, ...]


@dataclass
class RegistryEntry:
    player_uid: str
    kind: str  # 'PLAYER' | 'DST'
    display_name: str
    merge_name: str | None = None
    position: str | None = None
    birthdate: date | None = None
    gsis_id: str | None = None
    mfl_id: str | None = None
    team_abbr: str | None = None
    first_seen_at: datetime | None = None


def _natural_keys(
    kind: str,
    merge_name: str | None,
    position: str | None,
    birthdate: date | None,
    gsis_id: str | None,
    mfl_id: str | None,
    team_abbr: str | None,
) -> list[NaturalKey]:
    """Candidate identity keys, most authoritative first."""
    if kind == "DST":
        abbr = (team_abbr or "").strip().upper()
        if not abbr:
            raise ValueError(
                "DST requires a non-blank team_abbr -- without one, distinct "
                "teams' defenses would silently merge into one identity"
            )
        return [("dst", abbr)]
    keys: list[NaturalKey] = []
    if gsis_id:
        keys.append(("gsis", gsis_id))
    if mfl_id:
        keys.append(("mfl", str(mfl_id)))
    if merge_name and position:
        keys.append(("nmp", merge_name, position, birthdate.isoformat() if birthdate else ""))
    return keys


class Registry:
    def __init__(
        self, entries: list[RegistryEntry] | None = None, high_water_mark: int = 0
    ) -> None:
        self.entries: list[RegistryEntry] = entries or []
        self.by_uid: dict[str, RegistryEntry] = {e.player_uid: e for e in self.entries}
        self._index: dict[NaturalKey, str] = {}
        for e in self.entries:
            for k in _natural_keys(
                e.kind, e.merge_name, e.position, e.birthdate, e.gsis_id, e.mfl_id, e.team_abbr
            ):
                self._index.setdefault(k, e.player_uid)
        # The highest uid sequence ever assigned, whether or not that entry
        # still exists in `entries`. Combined with the max over current
        # entries, this is what makes uid assignment resistant to a row
        # being removed out from under the sequence.
        self._high_water_mark = max(high_water_mark, self._max_entry_seq())

    def _max_entry_seq(self) -> int:
        max_seq = 0
        for e in self.entries:
            if e.player_uid.startswith("p"):
                try:
                    max_seq = max(max_seq, int(e.player_uid[1:]))
                except ValueError:
                    continue
        return max_seq

    @classmethod
    def load(cls, cfg: Config) -> "Registry":
        path = cfg.registry_dir / REGISTRY_FILENAME
        hwm_path = cfg.registry_dir / NEXT_UID_FILENAME
        high_water_mark = 0
        if hwm_path.exists():
            text = hwm_path.read_text(encoding="utf-8").strip()
            if text:
                try:
                    high_water_mark = int(text)
                except ValueError:
                    warnings.warn(
                        f"Ignoring corrupt {NEXT_UID_FILENAME} sidecar (not an integer: "
                        f"{text!r}); falling back to the CSV-derived max uid.",
                        stacklevel=2,
                    )
                    high_water_mark = 0
        if not path.exists():
            return cls([], high_water_mark=high_water_mark)
        entries: list[RegistryEntry] = []
        with path.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                entries.append(
                    RegistryEntry(
                        player_uid=row["player_uid"],
                        kind=row["kind"],
                        display_name=row["display_name"],
                        merge_name=row["merge_name"] or None,
                        position=row["position"] or None,
                        birthdate=date.fromisoformat(row["birthdate"]) if row["birthdate"] else None,
                        gsis_id=row["gsis_id"] or None,
                        mfl_id=row["mfl_id"] or None,
                        team_abbr=row["team_abbr"] or None,
                        first_seen_at=(
                            datetime.fromisoformat(row["first_seen_at"])
                            if row["first_seen_at"] else None
                        ),
                    )
                )
        return cls(entries, high_water_mark=high_water_mark)

    def save(self, cfg: Config) -> None:
        """Write sorted by uid so the diff is stable and reviewable."""
        path = cfg.registry_dir / REGISTRY_FILENAME
        cols = [f.name for f in fields(RegistryEntry)]
        rows = sorted(self.entries, key=lambda e: e.player_uid)
        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=cols, lineterminator="\n")
            writer.writeheader()
            for e in rows:
                d = asdict(e)
                d["birthdate"] = e.birthdate.isoformat() if e.birthdate else ""
                d["first_seen_at"] = e.first_seen_at.isoformat() if e.first_seen_at else ""
                writer.writerow({k: ("" if v is None else v) for k, v in d.items()})

        hwm_path = cfg.registry_dir / NEXT_UID_FILENAME
        hwm_path.write_text(f"{self._high_water_mark}\n", encoding="utf-8")

    def _next_uid(self) -> str:
        self._high_water_mark = max(self._high_water_mark, self._max_entry_seq()) + 1
        return f"p{self._high_water_mark:05d}"

    def get_or_assign(
        self,
        *,
        kind: str,
        display_name: str,
        merge_name: str | None = None,
        position: str | None = None,
        birthdate: date | None = None,
        gsis_id: str | None = None,
        mfl_id: str | None = None,
        team_abbr: str | None = None,
        now: datetime | None = None,
    ) -> str:
        if kind not in VALID_KINDS:
            raise ValueError(
                f"kind must be one of {sorted(VALID_KINDS)!r} (exact case), got {kind!r}. "
                "Mis-cased or unknown kinds are rejected rather than normalized, since "
                "silently accepting them would mask the same caller bug and previously "
                "produced duplicate uids for the same identity."
            )
        if merge_name is None and kind == "PLAYER":
            merge_name = _merge_name(display_name)

        keys = _natural_keys(kind, merge_name, position, birthdate, gsis_id, mfl_id, team_abbr)
        for k in keys:
            if k in self._index:
                uid = self._index[k]
                # Backfill newly-learned keys onto the existing identity.
                for k2 in keys:
                    self._index.setdefault(k2, uid)
                entry = self.by_uid[uid]
                entry.gsis_id = entry.gsis_id or gsis_id
                entry.mfl_id = entry.mfl_id or mfl_id
                return uid

        uid = self._next_uid()
        entry = RegistryEntry(
            player_uid=uid,
            kind=kind,
            display_name=display_name,
            merge_name=merge_name,
            position=position,
            birthdate=birthdate,
            gsis_id=gsis_id,
            mfl_id=mfl_id,
            team_abbr=team_abbr,
            first_seen_at=now or datetime.now(timezone.utc),
        )
        self.entries.append(entry)
        self.by_uid[uid] = entry
        for k in keys:
            self._index.setdefault(k, uid)
        return uid


def seed_dst_entries(reg: Registry, now: datetime | None = None) -> None:
    """Ensure all 32 defenses exist. Idempotent."""
    for team in DST_TEAMS:
        reg.get_or_assign(
            kind="DST",
            display_name=team.display_name,
            merge_name=_merge_name(team.display_name),
            position="DST",
            team_abbr=team.team_abbr,
            now=now,
        )
