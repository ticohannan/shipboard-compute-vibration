# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Board and part definitions, loaded from JSON files.

A library folder holds ``boards/*.json`` (one board per file) and ``parts/*.json``
(each file maps part ids to definitions). The folder shipped with rigkit is always
loaded; a project adds or overrides entries by passing its own folders.
"""

from __future__ import annotations

import json
from pathlib import Path

BUILTIN = Path(__file__).parent / "library"


class Library:
    def __init__(self, extra_dirs=()):
        self.boards: dict[str, dict] = {}
        self.parts: dict[str, dict] = {}
        for folder in [BUILTIN, *map(Path, extra_dirs)]:
            self.add_folder(folder)

    def add_folder(self, folder: Path) -> None:
        for f in sorted((folder / "boards").glob("*.json")):
            board = json.loads(f.read_text(encoding="utf-8"))
            self.boards[board["id"]] = board
        for f in sorted((folder / "parts").glob("*.json")):
            self.parts.update(json.loads(f.read_text(encoding="utf-8")))

    def board(self, board_id: str) -> dict:
        try:
            return self.boards[board_id]
        except KeyError:
            raise KeyError(f"unknown board '{board_id}'; known: {sorted(self.boards)}") from None

    def part(self, part_id: str) -> dict:
        try:
            return self.parts[part_id]
        except KeyError:
            raise KeyError(f"unknown part '{part_id}'; known: {sorted(self.parts)}") from None

    def ports_of_type(self, board_id: str, bus_type: str) -> list[str]:
        return [name for name, p in self.board(board_id)["ports"].items() if p["type"] == bus_type]

    def header_pins(self, board_id: str) -> list[str]:
        return [p for col in self.board(board_id)["header"]["columns"] for p in col]

    def physical_pin(self, board_id: str, column: int, row: int) -> str:
        """Label printed next to a header position (physical pin number where it differs from the name)."""
        header = self.board(board_id)["header"]
        if header.get("physical_numbering") == "odd_even":
            return str(2 * row + 1 + column)
        return ""
