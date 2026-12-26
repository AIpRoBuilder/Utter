# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""Record: dataclass serialization shared by attribution contracts."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import MISSING, asdict, fields
from types import UnionType
from typing import Any, Union, get_args, get_origin, get_type_hints


def _missing(tp: Any) -> Any:
    if tp is str:
        return ""
    if tp is int:
        return 0
    if tp is float:
        return 0.0
    if tp is bool:
        return False
    origin = get_origin(tp)
    if origin is list:
        return []
    if origin in (dict, Mapping):
        return {}
    return None


def _load(tp: Any, value: Any) -> Any:
    origin = get_origin(tp)
    if origin in (Union, UnionType):
        if value is None:
            return None
        args = [item for item in get_args(tp) if item is not type(None)]
        return _load(args[0] if args else Any, value)
    if origin is list:
        item_tp = get_args(tp)[0] if get_args(tp) else Any
        return [_load(item_tp, item) for item in (value or [])]
    if origin in (dict, Mapping):
        return dict(value or {})
    if isinstance(tp, type) and issubclass(tp, Record):
        return tp.from_dict(value) if isinstance(value, Mapping) else value
    if tp is str:
        return str(value or "")
    if tp is int:
        return int(value or 0)
    if tp is float:
        return float(value or 0.0)
    if tp is bool:
        return bool(value)
    return value


class Record:
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Any:
        values = data or {}
        hints = get_type_hints(cls)
        kwargs: dict[str, Any] = {}
        for field in fields(cls):
            tp = hints.get(field.name, Any)
            if field.name in values:
                kwargs[field.name] = _load(tp, values[field.name])
            elif field.default is MISSING and field.default_factory is MISSING:
                kwargs[field.name] = _missing(tp)
        return cls(**kwargs)


__all__ = ["Record"]
