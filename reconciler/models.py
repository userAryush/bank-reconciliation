from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field, field_validator


class Transaction(BaseModel):
    row_number: int = Field(ge=1)
    booking_date: date
    payer_name: str
    reference_text: str
    amount: Decimal

    @field_validator("payer_name", "reference_text", mode="before")
    @classmethod
    def strip_strings(cls, value: str) -> str:
        return value.strip() if isinstance(value, str) else value

    @field_validator("payer_name")
    @classmethod
    def payer_name_must_not_be_empty(cls, value: str) -> str:
        if not value:
            raise ValueError("payer_name must not be empty")
        return value

    @field_validator("amount")
    @classmethod
    def amount_must_not_be_zero(cls, value: Decimal) -> Decimal:
        if value == 0:
            raise ValueError("amount must not be zero")
        return value
