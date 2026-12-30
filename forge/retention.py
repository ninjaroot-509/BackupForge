"""Pure retention preview; never performs repository operations."""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re


@dataclass(frozen=True)
class Snapshot:
    id: str
    group: str
    time: datetime
    submicrosecond: int = 0


@dataclass(frozen=True)
class Preview:
    retained: tuple[Snapshot, ...]
    outside_limit: tuple[Snapshot, ...]


def preview_restic_inventory(raw_json, keep):
    """Preview a supplied Restic snapshots JSON array grouped by hostname.

    This performs no repository I/O and is not equivalent to Restic grouping
    or an authorization to delete snapshots.
    """
    try:
        entries = json.loads(raw_json)
    except (TypeError, ValueError) as error:
        raise ValueError("invalid snapshot inventory JSON") from error
    if not isinstance(entries, list):
        raise ValueError("snapshot inventory must be an array")
    snapshots = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("invalid snapshot entry")
        snapshot_id, hostname, timestamp = (entry.get("id"), entry.get("hostname"), entry.get("time"))
        if not isinstance(snapshot_id, str) or not re.fullmatch(r"[0-9a-f]{64}", snapshot_id):
            raise ValueError("invalid snapshot ID")
        if not isinstance(hostname, str) or not hostname or not isinstance(timestamp, str):
            raise ValueError("invalid snapshot metadata")
        match = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)", timestamp)
        if not match:
            raise ValueError("invalid snapshot time")
        offset = match.group(3)
        if offset != "Z" and (int(offset[1:3]) > 23 or int(offset[4:6]) > 59):
            raise ValueError("invalid snapshot time")
        fraction = (match.group(2) or "").ljust(9, "0")
        try:
            instant = datetime.fromisoformat(match.group(1) + "." + fraction[:6] + match.group(3).replace("Z", "+00:00"))
        except ValueError as error:
            raise ValueError("invalid snapshot time") from error
        snapshots.append(Snapshot(snapshot_id, hostname, instant, int(fraction[6:])))
    return preview_latest(snapshots, keep)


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
        if isinstance(snapshot.submicrosecond, bool) or not isinstance(snapshot.submicrosecond, int) or not 0 <= snapshot.submicrosecond <= 999:
            raise ValueError("invalid submicrosecond precision")
        ids.add(snapshot.id)
        groups.setdefault(snapshot.group, []).append(snapshot)

    retained, outside = [], []
    for group in sorted(groups):
        entries = sorted(groups[group], key=lambda item: item.id)
        entries.sort(key=lambda item: (item.time.astimezone(timezone.utc), item.submicrosecond), reverse=True)
        retained.extend(entries[:keep])
        outside.extend(entries[keep:])
    return Preview(tuple(retained), tuple(outside))
