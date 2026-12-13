# -*- coding: utf-8 -*-
"""
Modelo de datos para representar un proceso.
Equivalente a ProcessItem.cs
"""

from dataclasses import dataclass


@dataclass(slots=True)
class ProcessItem:
    """
    Clase de datos para representar un proceso de forma legible en la UI
    y trazable frente a reutilización de PIDs en Windows.
    """
    pid: int
    name: str
    display_name: str
    create_time: float = 0.0

    def __str__(self) -> str:
        return self.display_name

    def __repr__(self) -> str:
        return f"ProcessItem(pid={self.pid}, name='{self.name}')"
