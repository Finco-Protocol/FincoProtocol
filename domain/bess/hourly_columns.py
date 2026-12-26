"""HOURLY_COLUMNS_V1: a battery plan with its own values for every hour, written by column.

A plan of one row per hour takes about 240 bytes an hour, so one year does not fit in one document. Here each quantity is one
column. Its values are whole numbers of a decimal step, written with a fixed number of characters. No digit is lost, no hour is
filled in or repeated, and there is one way to write a plan, so equal plans have equal fingerprints. The first hour and the number
of hours are stated and checked against the plan's start and end. The calculation reads the same hours as from rows.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from functools import lru_cache

from domain.bess.contracts import MAX_HOURS, BessInputError, DispatchPoint, exact, number, stamp, text

FORMAT = "HOURLY_COLUMNS_V1"
ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
NUMBERS = ("charge_mw", "discharge_mw", "auxiliary_grid_mw", "buy_price_eur_mwh", "sell_price_eur_mwh",
           "import_charge_eur_mwh", "export_charge_eur_mwh")
COLUMNS = (*NUMBERS, "available", "source")
MAX_PLACES, MAX_WIDTH, MAX_SOURCES = 17, 9, 64
_DIGIT = {letter: index for index, letter in enumerate(ALPHABET)}
_HOUR = timedelta(hours=1)


@lru_cache(maxsize=32_768)
def _whole(chunk: str) -> int:
    out = 0
    for letter in chunk:
        out = out * 64 + _DIGIT[letter]
    return out


@lru_cache(maxsize=32_768)
def _value(chunk: str, places: int) -> Decimal:
    return Decimal(_whole(chunk)).scaleb(-places)


@dataclass(frozen=True)
class _Column:
    places: int
    width: int                 # 0: ``text`` is one value that holds for every hour
    text: str

    def chunk(self, index: int) -> str:
        return self.text if self.width == 0 else self.text[index * self.width:(index + 1) * self.width]


@dataclass(frozen=True)
class HourlyPoints(Sequence):
    """The hours of the plan. A point is made when it is asked for, so a long plan stays small in memory."""
    first: datetime
    hours: int
    columns: tuple[_Column, ...]
    sources: tuple[str, ...]

    def __len__(self) -> int:
        return self.hours

    def __getitem__(self, index):
        if isinstance(index, slice):
            return tuple(self[i] for i in range(*index.indices(self.hours)))
        if index < 0:
            index += self.hours
        if not 0 <= index < self.hours:
            raise IndexError(index)
        *values, available, source = self.columns
        return DispatchPoint(self.first + index * _HOUR, **{name: _value(c.chunk(index), c.places) for name, c in zip(NUMBERS, values)},
                             available=_whole(available.chunk(index)) == 1, source_ref=self.sources[_whole(source.chunk(index))])


def is_columns(dispatch) -> bool:
    return isinstance(dispatch, dict)


def _digest(document: dict) -> str:
    lines = [FORMAT, document["first_hour"], str(document["hours"]), *document["sources"]]
    lines += [f"{name}:{c['places']}:{c['width']}:{c['text']}" for name, c in ((n, document["columns"][n]) for n in COLUMNS)]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def _refuse(code: str, words: str):
    raise BessInputError(f"{code}: {words}")


def _column(name: str, value, hours: int, top: int | None) -> _Column:
    exact(value, {"places", "width", "text"}, f"hourly column {name}")
    places, width, body = value["places"], value["width"], value["text"]
    if type(places) is not int or type(width) is not int or not isinstance(body, str) or not 0 <= places <= (0 if top is not None else MAX_PLACES) \
            or not 0 <= width <= MAX_WIDTH or not re.fullmatch(r"[A-Za-z0-9_-]+", body):
        _refuse("BESS_HOURLY_COLUMN", f"the column {name} cannot be read.")
    if len(body) > MAX_WIDTH if width == 0 else len(body) != hours * width:
        _refuse("BESS_HOURLY_COUNT", f"the column {name} does not have a value for each of the {hours:,} hours.")
    size = width or len(body)
    chunks = {body} if width == 0 else set(re.findall("." * width, body))
    whole = [_whole(c) for c in chunks]
    largest = max(whole)
    shortest = 64 ** (size - 1) if size > 1 else 0
    if (width and len(chunks) == 1) or largest < shortest or (places and all(v % 10 == 0 for v in whole)):
        _refuse("BESS_HOURLY_FORM", f"the column {name} is not written in its one form.")
    if top is not None and largest > top:
        _refuse("BESS_HOURLY_COLUMN", f"the column {name} cannot be read.")
    if Decimal(largest).scaleb(-places) > Decimal("1e15"):
        _refuse("BESS_NUMBER", f"{name} exceeds candidate numerical domain")
    return _Column(places, width, body)


def read(document: dict, start: datetime, hours: int) -> HourlyPoints:
    """The hours of a plan written by column, or a typed refusal. Nothing is repaired."""
    exact(document, {"format", "first_hour", "hours", "sources", "columns", "sha256"}, "hourly plan")
    if document["format"] != FORMAT:
        _refuse("BESS_HOURLY_FORMAT", "this form of the hourly plan is not known.")
    if type(document["hours"]) is not int or not 1 <= document["hours"] <= MAX_HOURS:
        _refuse("BESS_HOURLY_COUNT", "the number of hours is not valid.")
    if stamp(document["first_hour"]) != start or document["hours"] != hours:
        _refuse("BESS_HOURLY_HOURS", f"the plan has {document['hours']:,} hours from {document['first_hour']}, and {hours:,} hours are needed "
                f"from {start:%Y-%m-%dT%H:%M:%SZ}. No hour is added, repeated or left out.")
    sources = document["sources"]
    if not isinstance(sources, list) or not 1 <= len(sources) <= MAX_SOURCES or len(set(map(str, sources))) != len(sources):
        _refuse("BESS_HOURLY_SOURCES", f"1 to {MAX_SOURCES} different sources are needed.")
    for source in sources:
        if not text(source, "dispatch source").isprintable():
            _refuse("BESS_HOURLY_SOURCES", "a source has characters that cannot be shown.")
    exact(document["columns"], set(COLUMNS), "hourly columns")
    columns = tuple(_column(name, document["columns"][name], hours, {"available": 1, "source": len(sources) - 1}.get(name)) for name in COLUMNS)
    if document["sha256"] != _digest(document):
        _refuse("BESS_HOURLY_DIGEST", "the hours do not match their check value. Take the plan from its file again.")
    used = columns[-1]
    order = list(dict.fromkeys([used.text] if used.width == 0 else re.findall(".", used.text)))
    if [_whole(c) for c in order] != list(range(len(sources))):
        _refuse("BESS_HOURLY_SOURCES", "each source is used, in the order of its first hour.")
    return HourlyPoints(start, hours, columns, tuple(sources))


def _write(values: list[Decimal]) -> dict:
    places = max(max(0, -v.normalize().as_tuple().exponent) for v in set(values))
    whole = [int(v.scaleb(places)) for v in values]
    if places > MAX_PLACES or max(whole) >= 64 ** MAX_WIDTH:
        _refuse("BESS_HOURLY_PRECISION", "a value has more digits than this form keeps. Nothing is rounded.")
    size = 1
    while max(whole) >= 64 ** size:
        size += 1
    letters = {v: "".join(ALPHABET[v // 64 ** p % 64] for p in range(size - 1, -1, -1)) for v in set(whole)}
    if len(letters) == 1:
        return {"places": places, "width": 0, "text": letters[whole[0]]}
    return {"places": places, "width": size, "text": "".join(letters[v] for v in whole)}


def columns_of(rows: list[dict]) -> dict:
    """Rows of an ``EXPLICIT_HOURLY`` plan written by column. Every hour is there once, in order; otherwise it is refused."""
    if not rows:
        _refuse("BESS_HOURLY_COUNT", "the plan has no hours.")
    first = stamp(rows[0].get("timestamp"))
    values: dict[str, list] = {name: [] for name in COLUMNS}
    sources: dict[str, int] = {}
    for index, row in enumerate(rows):
        exact(row, {*NUMBERS, "available", "source_ref", "timestamp"}, "dispatch row")
        if stamp(row["timestamp"]) != first + index * _HOUR:
            _refuse("BESS_CONTINUITY", "duplicate, missing or reordered dispatch hour")
        if type(row["available"]) is not bool:
            _refuse("BESS_AVAILABILITY", "explicit Boolean required")
        for name in NUMBERS:
            values[name].append(number(row[name], name))
        values["available"].append(Decimal(row["available"]))
        values["source"].append(Decimal(sources.setdefault(text(row["source_ref"], "dispatch source"), len(sources))))
    document = {"format": FORMAT, "first_hour": rows[0]["timestamp"], "hours": len(rows), "sources": list(sources),
                "columns": {name: _write(values[name]) for name in COLUMNS}}
    return {**document, "sha256": _digest(document)}
