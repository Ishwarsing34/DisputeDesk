"""Synthetic customers and payments. Same seed and date in, same data out.

Each `plant_*` function creates one known situation. The expected answer for a situation is
written down here by hand, next to the payments, and not by calling the app's own rules.
"""

import random
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from api.db.core import Conn

MERCHANTS = [
    "Chai Point", "Metro Mart", "Book Barn", "Zippy Cabs", "Fresh Basket", "Pixel Phones",
    "Tiffin Trail", "Cine Star", "Fit Factory", "Garden Gate", "Kite Fashion", "Laundry Lane",
    "Medi Quick", "Nest Decor", "Pet Pantry", "Rail Snacks", "Spice Route", "Toy Town",
    "Urban Grocer", "Yoga Yard",
]  # fmt: skip
FIRST = [
    "Aarav", "Aditi", "Bhavna", "Chetan", "Deepa", "Farhan", "Gauri", "Harsh", "Isha", "Jatin",
    "Kavya", "Lakshmi", "Manoj", "Neha", "Omkar", "Pooja", "Rahul", "Sana", "Tarun", "Vidya",
]  # fmt: skip
LAST = [
    "Bose",
    "Das",
    "Gupta",
    "Iyer",
    "Joshi",
    "Khan",
    "Mehta",
    "Nair",
    "Patel",
    "Rao",
    "Shah",
    "Verma",
]


@dataclass
class PaymentRow:
    id: str
    customer_id: str
    order_id: str
    merchant: str
    amount_paise: int
    status: str
    created_at: datetime
    retry_of_order_id: str | None = None
    chargeback_open: bool = False
    hidden_fields: list[str] = field(default_factory=list)


@dataclass
class ProviderRefund:
    id: str
    payment_id: str
    amount_paise: int


@dataclass
class Customer:
    id: str
    name: str
    phone_masked: str


class World:
    def __init__(self, seed: int, as_of: datetime, prefix: str = "") -> None:
        self.random = random.Random(seed)
        self.as_of = as_of
        self.prefix = prefix
        self.customers: list[Customer] = []
        self.payments: list[PaymentRow] = []
        self.refunds: list[ProviderRefund] = []
        self._used: dict[str, set[tuple[str, int]]] = {}
        self._txn, self._order, self._refund = 10_000_000, 5_000_000, 0

    # ---- building blocks
    def customer(self, name: str | None = None) -> str:
        number = len(self.customers) + 1
        name = name or f"{self.random.choice(FIRST)} {self.random.choice(LAST)}"
        customer_id = f"CUS-{self.prefix}{number:04d}"
        phone = f"+91 ******{self.random.randint(1000, 9999)}"
        self.customers.append(Customer(customer_id, name, phone))
        self._used[customer_id] = set()
        return customer_id

    def order(self) -> str:
        self._order += self.random.randint(1, 9)
        return f"ORD{self.prefix}{self._order}"

    def ago(self, *, days: float = 0, hours: float = 0, seconds: float = 0) -> datetime:
        return self.as_of - timedelta(days=days, hours=hours, seconds=seconds)

    def pay(
        self,
        customer_id: str,
        merchant: str,
        rupees: float,
        at: datetime,
        *,
        order_id: str | None = None,
        status: str = "captured",
        retry_of: str | None = None,
        chargeback: bool = False,
        hidden: list[str] | None = None,
    ) -> PaymentRow:
        self._txn += self.random.randint(1, 99)
        row = PaymentRow(
            id=f"TXN{self.prefix}{self._txn}",
            customer_id=customer_id,
            order_id=order_id or self.order(),
            merchant=merchant,
            amount_paise=round(rupees * 100),
            status=status,
            created_at=at.astimezone(UTC),
            retry_of_order_id=retry_of,
            chargeback_open=chargeback,
            hidden_fields=hidden or [],
        )
        self.payments.append(row)
        self._used[customer_id].add((merchant, row.amount_paise))
        return row

    def refund(self, payment: PaymentRow, rupees: float | None = None) -> str:
        self._refund += 1
        amount = payment.amount_paise if rupees is None else round(rupees * 100)
        ref = f"PKR{self.prefix}9{self._refund:06d}"
        self.refunds.append(ProviderRefund(ref, payment.id, amount))
        return ref

    def noise(self, customer_id: str, count: int, *, max_days: int = 90) -> None:
        """Ordinary spending. Never repeats a merchant and amount, so it creates no look-alikes."""
        for _ in range(count):
            while True:
                merchant = self.random.choice(MERCHANTS)
                paise = self.random.randint(49, 4999) * 100
                if (merchant, paise) not in self._used[customer_id]:
                    break
            at = self.ago(days=self.random.uniform(1, max_days))
            status = self.random.choices(["captured", "failed", "pending"], [96, 3, 1])[0]
            self.pay(customer_id, merchant, paise / 100, at, status=status)

    # ---- situations
    def plant_duplicate(
        self,
        customer_id: str,
        merchant: str,
        rupees: float,
        *,
        days_ago: float = 2,
        gap_s: float = 20,
    ) -> list[PaymentRow]:
        order = self.order()
        at = self.ago(days=days_ago)
        return [
            self.pay(customer_id, merchant, rupees, at, order_id=order),
            self.pay(customer_id, merchant, rupees, at + timedelta(seconds=gap_s), order_id=order),
        ]

    def plant_separate_orders(
        self,
        customer_id: str,
        merchant: str,
        rupees: float,
        *,
        days_ago: float = 2,
        gap_s: float = 90,
    ) -> list[PaymentRow]:
        at = self.ago(days=days_ago)
        return [
            self.pay(customer_id, merchant, rupees, at),
            self.pay(customer_id, merchant, rupees, at + timedelta(seconds=gap_s)),
        ]

    def plant_uncaptured(
        self, customer_id: str, merchant: str, rupees: float, status: str, *, days_ago: float = 1
    ) -> list[PaymentRow]:
        order = self.order()
        at = self.ago(days=days_ago)
        return [
            self.pay(customer_id, merchant, rupees, at, order_id=order, status=status),
            self.pay(customer_id, merchant, rupees, at + timedelta(seconds=45), order_id=order),
        ]

    def plant_app_retry(
        self, customer_id: str, merchant: str, rupees: float, *, days_ago: float = 3
    ) -> list[PaymentRow]:
        order, again = self.order(), self.order()
        at = self.ago(days=days_ago)
        return [
            self.pay(customer_id, merchant, rupees, at, order_id=order),
            self.pay(
                customer_id,
                merchant,
                rupees,
                at + timedelta(seconds=8),
                order_id=again,
                retry_of=order,
            ),
        ]

    def plant_three(
        self, customer_id: str, merchant: str, rupees: float, *, days_ago: float = 2
    ) -> list[PaymentRow]:
        order = self.order()
        at = self.ago(days=days_ago)
        return [
            self.pay(customer_id, merchant, rupees, at + timedelta(seconds=15 * i), order_id=order)
            for i in range(3)
        ]


async def store(world: World, provider: Conn, app: Conn | None = None) -> None:
    """Payments go to the mock provider only. DisputeDesk learns about them through its API."""
    async with provider.cursor() as cur:
        await cur.executemany(
            "INSERT INTO paykart.payments (id, customer_id, order_id, retry_of_order_id, merchant, "
            "amount_paise, status, chargeback_open, hidden_fields, created_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [
                (p.id, p.customer_id, p.order_id, p.retry_of_order_id, p.merchant, p.amount_paise,
                 p.status, p.chargeback_open, p.hidden_fields, p.created_at)
                for p in world.payments
            ],
        )  # fmt: skip
        await cur.executemany(
            "INSERT INTO paykart.refunds (id, payment_id, amount_paise, idempotency_key) "
            "VALUES (%s, %s, %s, %s)",
            [(r.id, r.payment_id, r.amount_paise, f"legacy-{r.id}") for r in world.refunds],
        )
    if app is not None:
        async with app.cursor() as cur:
            await cur.executemany(
                "INSERT INTO app.customers (id, name, phone_masked) VALUES (%s, %s, %s)",
                [(c.id, c.name, c.phone_masked) for c in world.customers],
            )
