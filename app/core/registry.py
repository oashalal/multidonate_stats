from __future__ import annotations

from typing import Iterable

from .module import BaseModule


class ModuleRegistry:
    def __init__(self) -> None:
        self._modules: dict[str, BaseModule] = {}

    def register(self, module: BaseModule) -> None:
        if module.module_id in self._modules:
            raise ValueError(f"Модуль {module.module_id!r} уже зарегистрирован")
        self._modules[module.module_id] = module

    def get(self, module_id: str) -> BaseModule | None:
        return self._modules.get(module_id)

    def all(self) -> Iterable[BaseModule]:
        return self._modules.values()

    def ids(self) -> list[str]:
        return sorted(self._modules)
