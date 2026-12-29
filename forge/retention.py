"""Pure retention preview; never performs repository operations."""
from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass(frozen=True)
class Snapshot:
    id: str
    group: str
    time: datetime


@dataclass(frozen=True)
class Preview:
    retained: tuple[Snapshot, ...]
    outside_limit: tuple[Snapshot, ...]


def preview_latest(snapshots, keep):
    """Rank each group by instant and ID, returning a preview only.

    IDs must be globally unique. Equal instants are ordered by ascending ID.
    An item outside the limit is not authorization to delete it.
    Groups are supplied by the caller; this is not a Restic policy simulation.
    """
    if isinstance(keep, bool) or not isinstance(keep, int) or keep < 0:
        raise ValueError("keep must be a non-negative integer")
    groups = {}
    ids = set()
    for snapshot in snapshots:
        if not isinstance(snapshot, Snapshot):
            raise ValueError("invalid snapshot")
        if not isinstance(snapshot.id, str) or not snapshot.id:
            raise ValueError("snapshot ID must be a non-empty string")
        if snapshot.id in ids:
            raise ValueError("duplicate snapshot ID")
        if not isinstance(snapshot.group, str) or not snapshot.group:
            raise ValueError("snapshot group must be a non-empty string")
        if not isinstance(snapshot.time, datetime) or snapshot.time.utcoffset() is None:
            raise ValueError("snapshot time must be timezone-aware")
        ids.add(snapshot.id)
        groups.setdefault(snapshot.group, []).append(snapshot)

    retained, outside = [], []
    for group in sorted(groups):
        entries = sorted(groups[group], key=lambda item: item.id)
        entries.sort(key=lambda item: item.time.astimezone(timezone.utc), reverse=True)
        retained.extend(entries[:keep])
        outside.extend(entries[keep:])
    return Preview(tuple(retained), tuple(outside))
