"""Venue Modeler — Agent Skill and Python toolkit for AFMG EASE 5 room models."""

from __future__ import annotations

__version__ = "0.1.0"
__all__ = ["RoomModel", "__version__"]


def __getattr__(name: str):
    if name == "RoomModel":
        from .ease_cad import RoomModel

        return RoomModel
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
