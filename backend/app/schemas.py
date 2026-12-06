"""Pydantic request/response models shared by the API routes and MCP tools.

These define what is allowed to leave the backend: never password hashes or database ids,
and an email only in the user's own profile.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.db.models import OrderStatus, RequestType, Role
from app.services.rules import Decision


class HealthResponse(BaseModel):
    status: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class GuestLoginRequest(BaseModel):
    order_number: str = Field(min_length=1, max_length=20, examples=["ORD1004"])
    email: str = Field(min_length=3, max_length=255, examples=["sneha@example.com"])


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    email: str
    role: Role


class OrderItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    product_name: str
    quantity: int
    unit_price: int


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    order_number: str
    status: OrderStatus
    total: int
    city: str
    tracking_number: str | None
    ordered_at: datetime
    delivered_at: datetime | None
    items: list[OrderItemOut]


class EligibilityOut(BaseModel):
    order_number: str
    action: RequestType
    decision: Decision  # approve = can be done now, review = needs an admin, refuse = not possible
    reason: str


class ActionOut(BaseModel):
    order_number: str
    action: RequestType
    decision: Decision  # approve = done, review = sent to an admin, refuse = nothing was changed
    message: str
