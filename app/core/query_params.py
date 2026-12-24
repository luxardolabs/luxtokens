"""Empty-safe optional query parameters (`luxarch --playbook enum-typing`).

An HTML form submits an empty field as `name=`. An optional non-str parameter (a date, an enum)
would answer 422 on that, so each one passes through `empty_to_none` first: `""` is None, the
same as the parameter being absent.
"""

from datetime import date
from typing import Annotated

from fastapi import Query
from pydantic import BeforeValidator


def empty_to_none(v: object) -> object:
    return None if isinstance(v, str) and v.strip() == "" else v


# The custom range's days, `?from=` and `?to=` (`from` is a Python keyword, so both are aliased).
FromDayFilter = Annotated[
    date | None, BeforeValidator(empty_to_none), Query(alias="from")
]
ToDayFilter = Annotated[date | None, BeforeValidator(empty_to_none), Query(alias="to")]
