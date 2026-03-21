from pydantic import BaseModel


class OutputPayload(BaseModel):
    text: str


class PromptPayload(BaseModel):
    text: str


class ReplyPayload(BaseModel):
    text: str


class InputPayload(BaseModel):
    text: str


class StatusResponse(BaseModel):
    status: str        # IDLE | WAITING
    claude_alive: bool


class AutoApprovePayload(BaseModel):
    enabled: bool
