"""Typed inputs and outputs for every tool.

Field descriptions are part of the prompt: the model reads them to decide
what to pass, so they say *how* to fill a field, not just what it is.
Outputs never include customer names, phone numbers or emails.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

#: Rentque's own limit on a single rental (MAX_RENTAL_DAYS in availability.ts).
MAX_RENTAL_DAYS = 365

_BRANCH = (
    "Branch name, code or number exactly as the user said it (e.g. 'Branch 2', 'BR2', "
    "'Edappally'). Leave empty for all branches the user can see."
)
_QUERY = (
    "What to look for, in English: product name words, category, colour or SKU "
    "(e.g. 'bridal jewellery set', 'maroon lehenga', 'sherwani'). Translate from "
    "Malayalam/Arabic first."
)


class ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# --- search_inventory ---------------------------------------------------------


class SearchInventoryInput(ToolInput):
    query: str = Field(default="", description=_QUERY + " Empty lists everything.")
    branch: str | None = Field(default=None, description=_BRANCH)
    limit: int = Field(default=25, ge=1, le=100, description="Max items to return.")


class InventoryItem(BaseModel):
    sku: str
    product: str
    category: str
    color: str | None
    size: str | None
    branch: str | None
    rent_price: Decimal
    units: int = Field(description="Identical physical units this SKU represents.")
    status: str = Field(description="Lifecycle: available, rented, maintenance, retired, ...")
    listed_for_rent: bool = Field(description="False when the owner withdrew it from rental.")


class SearchInventoryOutput(BaseModel):
    query: str
    branch: str
    total_matched: int
    items: list[InventoryItem]
    truncated: bool
    category_suggestions: list[str] = Field(
        default_factory=list,
        description="When nothing matched: this business's categories, to retry with.",
    )


# --- check_availability -----------------------------------------------------


class CheckAvailabilityInput(ToolInput):
    item_or_category: str = Field(description=_QUERY)
    date_from: date = Field(description="First day needed (pickup day), YYYY-MM-DD.")
    date_to: date = Field(
        description="Last day needed (return day), YYYY-MM-DD. Same as date_from for one day."
    )
    branch: str | None = Field(default=None, description=_BRANCH)
    quantity: int = Field(default=1, ge=1, le=50, description="Units needed of each item.")

    @model_validator(mode="after")
    def _valid_range(self) -> Self:
        if self.date_to < self.date_from:
            raise ValueError("Return date cannot be before pickup date")
        if (self.date_to - self.date_from).days + 1 > MAX_RENTAL_DAYS:
            raise ValueError(f"A rental cannot exceed {MAX_RENTAL_DAYS} days")
        return self


class AvailabilityItem(BaseModel):
    sku: str
    product: str
    category: str
    color: str | None
    size: str | None
    branch: str | None
    rent_price: Decimal
    available: bool = Field(description="True if `quantity` units are free on every day.")
    free_units: int = Field(description="Units free on the busiest day of the window.")
    total_units: int
    units_in_repair: int = Field(description="Units tied up in open maintenance/cleaning.")
    reason: str | None = Field(description="Why it is not available, in Rentque's own words.")
    conflicting_bookings: list[str] = Field(
        description="Booking numbers competing on the busiest day (only when unavailable)."
    )


class CheckAvailabilityOutput(BaseModel):
    item_or_category: str
    date_from: date
    date_to: date
    branch: str
    quantity: int
    matched_items: int
    evaluated_items: int = Field(
        description="Items actually checked. Lower than matched_items when the query is too "
        "broad: available_items then covers only these, so suggest a narrower query."
    )
    available_items: int
    items: list[AvailabilityItem] = Field(description="Available items first.")
    truncated: bool
    category_suggestions: list[str] = Field(default_factory=list)


# --- get_dead_stock -------------------------------------------------------------


class GetDeadStockInput(ToolInput):
    days: int = Field(
        default=60, ge=1, le=730, description="Not rented in at least this many days."
    )
    branch: str | None = Field(default=None, description=_BRANCH)
    category: str | None = Field(
        default=None, description="Optional category/product words to narrow down, in English."
    )
    limit: int = Field(default=50, ge=1, le=200)


class DeadStockItem(BaseModel):
    sku: str
    product: str
    category: str
    branch: str | None
    rent_price: Decimal
    status: str
    last_rented_on: date | None = Field(
        description="Last day it was out with a customer; null if never rented."
    )
    days_idle: int = Field(description="Days since last rented (or since added, if never).")
    has_upcoming_booking: bool = Field(description="A future booking already exists.")


class GetDeadStockOutput(BaseModel):
    days: int
    as_of: date
    branch: str
    total_dead_items: int
    items: list[DeadStockItem] = Field(description="Longest idle first.")
    truncated: bool
