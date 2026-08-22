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
#: player_uid of the reserved sentinel row that carries the high-water mark
#: inside the registry CSV itself. _next_uid computes max(...) + 1, so the
#: real sequence always starts at p00001 -- p00000 can never be assigned to
#: an actual player or DST, which is what makes it safe to reserve.
SENTINEL_UID = "p00000"
#: kind value for the sentinel row. Deliberately outside VALID_KINDS so it
#: can never be confused with, or pass validation as, a real entry.
SENTINEL_KIND = "_HIGH_WATER_MARK"
#: Legacy sidecar filename. No longer written by save() -- the high-water
#: mark now lives in the sentinel row inside the CSV so the two-file problem
#: (CSV and dotfile having to travel together) goes away. Still consulted by
#: load() for one release as a migration path: if an old checkout has this
#: file and no sentinel row yet (or a lower value than the sentinel), its
#: value is honored on load, and save() deletes it once written back out
#: via the sentinel.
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

        sidecar_hwm = 0
        if hwm_path.exists():
            text = hwm_path.read_text(encoding="utf-8").strip()
            if text:
                try:
                    sidecar_hwm = int(text)
                except ValueError:
                    warnings.warn(
                        f"Ignoring corrupt {NEXT_UID_FILENAME} sidecar (not an integer: "
                        f"{text!r}); falling back to the CSV-derived max uid.",
                        stacklevel=2,
                    )
                    sidecar_hwm = 0
            else:
                # File exists but is blank -- degrade the same way a
                # non-numeric value does. Safe either way (the __init__
                # backstop of max(hwm, _max_entry_seq()) still applies); this
                # is purely so the blank case is as observable as corruption.
                warnings.warn(
                    f"Ignoring blank {NEXT_UID_FILENAME} sidecar; falling back to the"
                    " CSV-derived max uid.",
                    stacklevel=2,
                )

        if not path.exists():
            return cls([], high_water_mark=sidecar_hwm)

        entries: list[RegistryEntry] = []
        sentinel_hwm = 0
        with path.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                if row["player_uid"] == SENTINEL_UID:
                    text = (row["display_name"] or "").strip()
                    if text:
                        try:
                            sentinel_hwm = int(text)
                        except ValueError:
                            warnings.warn(
                                f"Ignoring corrupt {SENTINEL_UID} sentinel row (high-water "
                                f"mark not an integer: {text!r}); falling back to the "
                                "CSV-derived max uid.",
                                stacklevel=2,
                            )
                            sentinel_hwm = 0
                    else:
                        # Row is present but its high-water-mark column is
                        # blank -- degrade the same way a non-numeric value
                        # does. Safe either way (the __init__ backstop still
                        # applies); this is purely for observability.
                        warnings.warn(
                            f"Ignoring blank {SENTINEL_UID} sentinel row (high-water mark"
                            " column is empty); falling back to the CSV-derived max uid.",
                            stacklevel=2,
                        )
                    continue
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
        high_water_mark = max(sidecar_hwm, sentinel_hwm)
        return cls(entries, high_water_mark=high_water_mark)

    def save(self, cfg: Config) -> None:
        """Write sorted by uid so the diff is stable and reviewable.

        The high-water mark travels as a reserved sentinel row (player_uid
        p00000) inside this same file rather than a separate sidecar, so a
        `git add player_registry.csv` can never leave the invariant behind.
        """
        path = cfg.registry_dir / REGISTRY_FILENAME
        cols = [f.name for f in fields(RegistryEntry)]
        rows = sorted(self.entries, key=lambda e: e.player_uid)
        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=cols, lineterminator="\n")
            writer.writeheader()
            sentinel = {
                "player_uid": SENTINEL_UID,
                "kind": SENTINEL_KIND,
                "display_name": str(self._high_water_mark),
                "merge_name": "",
                "position": "",
                "birthdate": "",
                "gsis_id": "",
                "mfl_id": "",
                "team_abbr": "",
                "first_seen_at": "",
            }
            writer.writerow(sentinel)
            for e in rows:
                d = asdict(e)
                d["birthdate"] = e.birthdate.isoformat() if e.birthdate else ""
                d["first_seen_at"] = e.first_seen_at.isoformat() if e.first_seen_at else ""
                writer.writerow({k: ("" if v is None else v) for k, v in d.items()})

        # Migration cleanup: the sentinel row above is now the sole source of
        # truth, so the legacy sidecar (if any) is removed rather than kept
        # in sync -- otherwise the two-file problem this change fixes would
        # simply persist for anyone who already has one on disk.
        hwm_path = cfg.registry_dir / NEXT_UID_FILENAME
        hwm_path.unlink(missing_ok=True)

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
