"""Pydantic request/response models shared by the API routes and MCP tools.

These define what is allowed to leave the backend: never password hashes or database ids,
and an email only in the user's own profile.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.db.models import OrderStatus, Role


class HealthResponse(BaseModel):
    status: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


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
