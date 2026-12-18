from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict

# Postgres INET columns come back as ipaddress objects.
IPStr = Annotated[str | None, BeforeValidator(lambda v: None if v is None else str(v))]


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Page[T](BaseModel):
    items: list[T]
    total: int
    limit: int
    offset: int
