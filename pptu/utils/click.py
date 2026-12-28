from __future__ import annotations

import re
from typing import Any

import click
import cloup
from ordered_set import OrderedSet


def comma_separated_param(_: Any, __: Any, value: Any) -> list[str]:
    if isinstance(value, list):
        return value
    if not value:
        return []
    return [x for x in re.split(r"\s*,\s*", value) if x]


class CaseInsensitiveSection(cloup.Section):
    def list_commands(self) -> list[tuple[str, click.Command]]:
        return sorted(super().list_commands(), key=lambda x: x[0].casefold())


class CaseInsensitiveDict(dict[str, Any]):
    def __init__(self, data: Any = None, **kwargs: Any) -> None:
        super().__init__()
        if data:
            self.update(data)
        if kwargs:
            self.update(kwargs)

    def __contains__(self, key: object) -> bool:
        if isinstance(key, str):
            return super().__contains__(key.lower())
        return super().__contains__(key)

    def __getitem__(self, key: str) -> Any:
        return super().__getitem__(key.lower())

    def __setitem__(self, key: str, value: Any) -> None:
        super().__setitem__(key.lower(), value)

    def update(self, *args: Any, **kwargs: Any) -> None:
        for arg in args:
            items = arg.items() if hasattr(arg, "items") else arg
            for k, v in items:
                self[k] = v
        for k, v in kwargs.items():
            self[k] = v

    def get(self, key: str, default: Any | None = None) -> Any:
        return super().get(key.lower(), default)


class AliasedGroup(cloup.Group):
    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)

        self.alias2name = CaseInsensitiveDict()

    def add_command(self, cmd: click.Command, name: str, **kwargs: Any):
        super().add_command(cmd, name, **kwargs)

        # Allow the main command name to be used case-insensitively
        name = name or cmd.name
        self.alias2name[name] = name

    def handle_bad_command_name(self, valid_names: list[str], **kwargs: Any):
        # Filter out aliases from the error message
        # TODO: Figure out why commands are duplicated
        return super().handle_bad_command_name(
            valid_names=OrderedSet(x for x in valid_names if x in self.commands),
            **kwargs,
        )

    def resolve_command(
        self, ctx: click.Context, args: Any
    ) -> tuple[str | None, click.Command | None, list[str]]:
        # Always return the full command name
        _, cmd, args = super().resolve_command(ctx, args)
        if cmd is None:
            return None, None, args
        return cmd.name, cmd, args
