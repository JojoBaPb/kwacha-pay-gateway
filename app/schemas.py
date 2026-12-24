"""Shapes of the data going in and out of the API."""

from datetime import datetime

from pydantic import BaseModel, EmailStr, Field

# -------------------------------
# Merchants
# -------------------------------


class MerchantCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=200, examples=["Chanda's Hardware"])
    email: EmailStr
    fee_basis_points: int | None = Field(
        None, ge=0, le=1000, description="Fee per payment in basis points (250 = 2.5%)"
    )


class MerchantOut(BaseModel):
    id: str = Field(..., description="Public merchant ID, e.g. mer_...")
    name: str
    email: str
    status: str
    fee_basis_points: int
    created_at: datetime


class MerchantCreated(MerchantOut):
    api_key: str = Field(..., description="Shown once. Store it safely: we can't show it again.")


class ApiKeyCreated(BaseModel):
    id: str
    api_key: str = Field(..., description="Shown once.")


class Balance(BaseModel):
    ngwee: int = Field(..., description="Amount in ngwee (K1.00 = 100)")
    display: str = Field(..., examples=["K1,234.50"])
