# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""What was going on around the rig, on the same UTC clock as the data.

Three kinds of record, all optional and all addable after the fact:

operations   single moments typed in by the operator: a generator switched on, anchoring, a
             heading change, a test start. Each can be marked as ending a steady stretch.
conditions   intervals with values that hold for them: heading, wave direction, wave height,
             wind, speed, anything else. Each carries its source (operator, pilot's log, ...).
             A later entry for the same time and quantity overrides an earlier one.
series       files from other instruments or logs (a position logger, a weather record, a
             transcribed log), registered with their time column, a clock offset and a column
             map, and resampled onto the data's time axis when needed.

Everything is kept in one JSON-lines file per session or trial, so nothing has to be known
when the data is taken.

Wave direction relative to the vessel is measured from the stern: 0 degrees is following seas,
90 beam seas, 180 head seas.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path


def _utc(value) -> str:
    """ISO text in UTC from a datetime, a pandas Timestamp, ISO text, or 'now'."""
    import pandas as pd

    if value is None or (isinstance(value, str) and value == "now"):
        return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    stamp = pd.Timestamp(value)
    stamp = stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")
    return stamp.isoformat(timespec="milliseconds")


def relative_wave_direction(heading_deg: float, waves_from_deg: float) -> float:
    """Wave direction relative to the vessel (0 following, 90 beam, 180 head) from compass heading
    and the compass direction the waves come from. Folded to 0..180: port and starboard alike."""
    off_bow = (waves_from_deg - heading_deg + 180.0) % 360.0 - 180.0     # -180..180, 0 = from dead ahead
    return 180.0 - abs(off_bow)


class ConditionLog:
    def __init__(self, path):
        self.path = Path(path)

    def _append(self, entry: dict) -> dict:
        entry["entered_utc"] = _utc("now")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
        return entry

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]

    # ---- entering ---------------------------------------------------------------------
    def operation(self, text: str, at="now", ends_steady: bool = True, source: str = "operator") -> dict:
        return self._append({"kind": "operation", "utc": _utc(at), "text": text, "ends_steady": ends_steady,
                             "source": source})

    def condition(self, start, end=None, source: str = "operator", note: str = "", **values) -> dict:
        """Values that hold from ``start`` to ``end`` (open-ended when None), for example
        ``heading_deg=135, wave_rel_deg=90, wave_height_m=0.4, state="drifting"``."""
        return self._append({"kind": "condition", "start_utc": _utc(start), "end_utc": _utc(end) if end else None,
                             "source": source, "note": note, "values": values})

    def register_series(self, name: str, file, time_column: str, columns: dict, source: str,
                        clock_offset_s: float = 0.0, time_format: str | None = None, timezone_name: str = "UTC",
                        copy: bool = True) -> dict:
        """Register a CSV file from another instrument or log.

        ``columns`` maps the file's column names to quantity names (``{"COG": "course_deg"}``).
        ``clock_offset_s`` is added to the file's times to put them on UTC, when its clock was off.
        """
        file = Path(file)
        stored = file
        if copy:
            folder = self.path.parent / "external"
            folder.mkdir(parents=True, exist_ok=True)
            stored = folder / file.name
            if stored.resolve() != file.resolve():
                shutil.copy(file, stored)
        return self._append({"kind": "series", "name": name, "file": str(stored.relative_to(self.path.parent)) if copy else str(file),
                             "time_column": time_column, "columns": columns, "source": source,
                             "clock_offset_s": clock_offset_s, "time_format": time_format, "timezone": timezone_name})

    # ---- reading ------------------------------------------------------------------------
    def operations(self):
        import pandas as pd

        rows = [e for e in self.entries() if e["kind"] == "operation"]
        frame = pd.DataFrame(rows, columns=["utc", "text", "ends_steady", "source"])
        frame["utc"] = pd.to_datetime(frame["utc"], utc=True)
        return frame.sort_values("utc").reset_index(drop=True)

    def conditions(self):
        import pandas as pd

        rows = []
        for order, e in enumerate(self.entries()):
            if e["kind"] == "condition":
                rows.append({"start_utc": e["start_utc"], "end_utc": e["end_utc"], "source": e["source"],
                             "note": e.get("note", ""), "order": order, **e["values"]})
        frame = pd.DataFrame(rows)
        if len(frame):
            frame["start_utc"] = pd.to_datetime(frame["start_utc"], utc=True)
            frame["end_utc"] = pd.to_datetime(frame["end_utc"], utc=True)
        return frame

    def series(self, name: str):
        """A registered file as a DataFrame indexed by UTC, with its columns renamed to quantity names."""
        import pandas as pd

        entry = next((e for e in reversed(self.entries()) if e["kind"] == "series" and e["name"] == name), None)
        if entry is None:
            raise KeyError(f"no series named '{name}'")
        path = Path(entry["file"])
        path = path if path.is_absolute() else self.path.parent / path
        raw = pd.read_csv(path)
        times = pd.to_datetime(raw[entry["time_column"]], format=entry.get("time_format"))
        times = times.dt.tz_localize(entry.get("timezone", "UTC")) if times.dt.tz is None else times
        times = times.dt.tz_convert("UTC") + pd.to_timedelta(entry.get("clock_offset_s", 0.0), unit="s")
        frame = raw[list(entry["columns"])].rename(columns=entry["columns"])
        frame.index = pd.DatetimeIndex(times, name="utc")
        return frame.sort_index()

    def series_names(self) -> list[str]:
        return sorted({e["name"] for e in self.entries() if e["kind"] == "series"})

    def at(self, times):
        """Condition values at each time: one row per time, one column per quantity.

        Interval entries are applied in the order they were entered, so a later correction wins.
        Registered series then fill quantities the intervals leave empty, by nearest sample in time
        within 10 s.
        """
        import pandas as pd

        times = pd.DatetimeIndex(pd.to_datetime(times, utc=True))
        out = pd.DataFrame(index=times)
        cond = self.conditions()
        if len(cond):
            quantities = [c for c in cond.columns if c not in ("start_utc", "end_utc", "source", "note", "order")]
            for q in quantities:
                out[q] = None
                out[q + "_source"] = None
            for _, row in cond.sort_values("order").iterrows():
                inside = (times >= row.start_utc) & ((times < row.end_utc) if pd.notna(row.end_utc) else True)
                for q in quantities:
                    if pd.notna(row[q]):
                        out.loc[inside, q] = row[q]
                        out.loc[inside, q + "_source"] = row.source
        for name in self.series_names():
            s = self.series(name)
            s = s[~s.index.duplicated()]
            near = s.reindex(times, method="nearest", tolerance=pd.Timedelta(seconds=10))
            for q in s.columns:
                if q not in out:
                    out[q], out[q + "_source"] = None, None
                empty = out[q].isna() & near[q].notna().values
                out.loc[empty, q] = near[q].values[empty]
                out.loc[empty, q + "_source"] = name
        return out

    def steady_segments(self, start, end, min_s: float = 60.0):
        """Split start..end at every operation marked as ending a steady stretch and at every change
        of condition; return the pieces of ``min_s`` or longer with the conditions that held in them."""
        import pandas as pd

        start, end = pd.Timestamp(_utc(start)), pd.Timestamp(_utc(end))
        cuts = {start, end}
        ops = self.operations()
        for t in ops[ops.ends_steady].utc:
            cuts.add(t)
        cond = self.conditions()
        if len(cond):
            cuts |= set(cond.start_utc.dropna()) | set(cond.end_utc.dropna())
        edges = sorted(t for t in cuts if start <= t <= end)
        rows = []
        for a, b in zip(edges, edges[1:]):
            if (b - a).total_seconds() < min_s:
                continue
            mid = a + (b - a) / 2
            values = self.at([mid]).iloc[0].to_dict()
            rows.append({"start_utc": a, "end_utc": b, "seconds": (b - a).total_seconds(), **values})
        return pd.DataFrame(rows)
