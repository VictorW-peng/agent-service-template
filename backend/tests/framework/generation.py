from pydantic import BaseModel


class Thinking(BaseModel):
    enabled: bool
    budget: int = 100
