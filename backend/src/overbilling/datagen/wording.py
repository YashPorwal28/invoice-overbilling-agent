"""What a set of clause wordings provides. Text between [[ and ]] is the rule's quote."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True)
class Item:
    sku: str
    name: str
    unit: str


def long_date(value: date) -> str:
    return f"{value.day} {value:%B %Y}"


# (heading, body)
Wording = tuple[str, str]


class PriceWording(Protocol):
    def __call__(self, item: Item, price: Decimal) -> Wording: ...


class TierWording(Protocol):
    def __call__(self, item: Item, tiers: list[tuple[Decimal, Decimal]]) -> Wording: ...


class DiscountWording(Protocol):
    def __call__(self, percent: Decimal, minimum: Decimal) -> Wording: ...


class CapWording(Protocol):
    def __call__(self, item: Item, amount: Decimal) -> Wording: ...


class SurchargeWording(Protocol):
    def __call__(self, name: str, percent: Decimal | None, amount: Decimal | None) -> Wording: ...


class FreightWording(Protocol):
    def __call__(self, amount: Decimal, free_from: Decimal | None) -> Wording: ...


class VagueItemWording(Protocol):
    def __call__(self, item: Item) -> Wording: ...


class VagueNameWording(Protocol):
    def __call__(self, name: str) -> Wording: ...


@dataclass(frozen=True)
class Wordings:
    fixed: list[PriceWording]
    tiers: list[TierWording]
    discount: list[DiscountWording]
    cap: list[CapWording]
    surcharge: list[SurchargeWording]
    freight: list[FreightWording]  # amount 0 means delivery is included
    fee_exclusion: list[Wording]
    vague_price: list[VagueItemWording]
    vague_cap: list[VagueItemWording]
    vague_surcharge: list[VagueNameWording]
    vague_freight: list[Wording]
    rates_in_force: list[Wording]
    amendment_lead: list[str]  # {section} {agreement} {start}
    temporary_lead: list[str]  # {section} {agreement} {start} {end}
    unchanged: list[Wording]
