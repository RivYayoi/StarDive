"""Bound observation waits for a single visual navigation request."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from ..commands import element_name, element_role
from ..elements import ElementTable


def navigation_target(task: str) -> str | None:
    # Opt in only for simple requests. A delay, condition or second step is
    # part of the user's instructions, never an optional observation wait.
    m = re.fullmatch(r"(?:请|帮我)?(?:打开|双击|进入|open\s+|double[- ]click\s+)(.+?)。?", task.strip(), re.I)
    if not m:
        m = re.fullmatch(
            r"(?:选中|选择|select\s+)(.+?)(?:[，, ]*然后按|,? then press)\s*(?:command|cmd|⌘)\s*\+?\s*o[。.]?",
            task.strip(),
            re.I,
        )
    if not m:
        return None
    name = m[1].strip()
    if re.search(
        r"等|秒|分钟|延迟|再|然后|接着|之后|并|后|直到|[，,;；。！？?!\n]|"
        r"\b(?:wait|after|then|and|until|for|seconds?|minutes?)\b",
        name,
        re.I,
    ):
        return None
    return name or None


def _listing(table: ElementTable) -> list[dict]:
    elements = list(table.elements.values())
    # macOS reports the permanent window-sharing titlebar control in
    # a dialog layer even when the list is unobstructed.
    if table.truncated or any(
        el.get("layer")
        and not (
            el["layer"] == "dialog"
            and element_role(el) == "button"
            and element_name(el) == "WindowSharingSessionButton"
        )
        for el in elements
    ):
        return []
    # A directory list has an item-count status bar. Avoid treating text
    # in a document, browser tab, menu or confirmation sheet as a title.
    if sum(element_name(el) == "statusBarText" for el in elements) != 1:
        return []
    return elements


def _row(elements: list[dict], name: str) -> list[dict]:
    return [el for el in elements if element_role(el) == "textfield" and el.get("value") == name]


def _spoken_name(name: str) -> str:
    # Preserve word boundaries and extensions. Speech transcripts can insert a
    # space at the boundary between Han characters and a Latin product name.
    name = unicodedata.normalize("NFC", name).lower()
    return re.sub(r"(?<=[一-鿿]) +(?=[a-z])|(?<=[a-z]) +(?=[一-鿿])", "", name)


def _header(elements: list[dict]) -> dict | None:
    labels = [el for el in elements if element_role(el) == "statictext" and el.get("value")]
    if not labels:
        return None
    first = min(labels, key=lambda el: el["y"])
    # Require a single header above the column names.
    if sum(el["y"] < first["y"] + first["h"] for el in labels) != 1:
        return None
    return first


@dataclass(frozen=True)
class FolderGoal:
    name: str
    title_y: int
    width: int
    height: int
    parent: str

    @classmethod
    def from_table(cls, task: str, table: ElementTable) -> FolderGoal | None:
        raw = navigation_target(task)
        if not raw:
            return None
        name = raw
        if name.endswith("文件夹"):
            name = name.removesuffix("文件夹").removesuffix("的").strip()
        name = name.removeprefix("名为")
        name = re.sub(r"^folder\s+(?:named\s+)?", "", name, flags=re.I)
        quoted = False
        for left, right in (("「", "」"), ("“", "”"), ('"', '"')):
            if name.startswith(left) and name.endswith(right):
                quoted = True
                name = name[1:-1]
                break
        elements = _listing(table)
        header = _header(elements)
        if not header or not name or header["value"] == name or (raw != name and _row(elements, raw)):
            return None
        rows = _row(elements, name)
        if not rows and not quoted:
            key = _spoken_name(name)
            rows = [
                el
                for el in elements
                if element_role(el) == "textfield"
                and isinstance(el.get("value"), str)
                and _spoken_name(el["value"]) == key
            ]
        if len(rows) != 1:
            return None
        row = rows[0]
        # All later checks use the exact spelling from the current list.
        name = row["value"]
        if name == header["value"] or row.get("enabled") is False:
            return None
        if not any(
            element_role(el) == "statictext"
            and el.get("value") in ("文件夹", "Folder", "檔案夾")
            and el["x"] > row["x"]
            and abs(el["y"] - row["y"]) < row["h"] / 2
            for el in elements
        ):
            return None
        return cls(name, header["y"], table.width, table.height, header["value"])

    def row_id(self, table: ElementTable) -> int:
        # Call only after from_table has established uniqueness.
        return next(
            n for n, el in table.elements.items() if element_role(el) == "textfield" and el.get("value") == self.name
        )

    def changed_reason(self, table: ElementTable) -> str:
        """Fixed log labels only. Never return a title or element value."""
        if table.truncated:
            return "table_truncated"
        elements = _listing(table)
        if not elements:
            return (
                "overlay"
                if any(
                    e.get("layer") and element_name(e) != "WindowSharingSessionButton" for e in table.elements.values()
                )
                else "list_missing"
            )
        header = _header(elements)
        if not header:
            return "header_ambiguous"
        if header["value"] != self.parent:
            return "parent_changed"
        rows = _row(elements, self.name)
        if not rows:
            return "target_missing"
        if len(rows) > 1:
            return "target_ambiguous"
        return "folder_evidence_changed"

    def same_row(self, source: ElementTable, latest: ElementTable) -> bool:
        # The list's status text and element numbers can refresh while a
        # decision is pending. Match the unique directory in each snapshot.
        original = source.elements[self.row_id(source)]
        current = latest.elements[self.row_id(latest)]
        return all(original.get(k) == current.get(k) for k in ("x", "y", "w", "h", "role", "id", "enabled"))

    def contains(self, table: ElementTable, args: dict) -> bool:
        n = self.row_id(table)
        if "el" in args:
            return args["el"] == n and args["table"] == table.table
        row = table.elements[n]
        return row["x"] <= args["x"] < row["x"] + row["w"] and row["y"] <= args["y"] < row["y"] + row["h"]

    def matches(self, table: ElementTable) -> bool:
        elements = _listing(table)
        header = _header(elements)
        return bool(
            table.fits(self.width, self.height)
            and header
            and header["value"] == self.name
            and abs(header["y"] - self.title_y) <= 2
            and not _row(elements, self.name)
        )
