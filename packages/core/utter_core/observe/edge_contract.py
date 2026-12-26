# SPDX-FileCopyrightText: 2026 Utter contributors
# SPDX-License-Identifier: Apache-2.0
"""EdgeContract: the derived-key interface between a parent and a child node."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from utter_core.observe.node_contract import NodeContract


@dataclass
class EdgeContract:
    parent: str
    child: str
    provided_keys: list[str] = field(default_factory=list)
    required_keys: list[str] = field(default_factory=list)
    missing_keys: list[str] = field(default_factory=list)

    @classmethod
    def between(cls, parent: NodeContract, child: NodeContract) -> "EdgeContract":
        required = sorted(set(child.dependency_reads.get(parent.step_id, [])))
        provided = list(parent.derived_keys)
        return cls(
            parent=parent.step_id,
            child=child.step_id,
            provided_keys=provided,
            required_keys=required,
            missing_keys=sorted(set(required) - set(provided)),
        )

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        return {"from": data.pop("parent"), "to": data.pop("child"), **data}


__all__ = ["EdgeContract"]
