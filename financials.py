"""Period financials from Curve ledger calculations.

Curve stores each economic amount once on ``calculations``. The entry ``amount``
is double-entry and is not used. Credit applications and adjustments are signed
reductions (negative). Collections are new money only: payments, deposits, and
overpayments, net of refunds. Applying an older prepay is not a new collection.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

BANK = "Deposited to bank"
PENDING = "Cash to deposit"
UNCLASSIFIED = "Unclassified"


def money(value) -> Decimal:
    if value is None or value == "":
        return Decimal(0)
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("invalid ledger amount") from None
    if not number.is_finite():
        raise ValueError("invalid ledger amount")
    return number


def _calc(entry: dict, key: str) -> Decimal:
    calculations = entry.get("calculations") or {}
    if not isinstance(calculations, dict):
        return Decimal(0)
    return money(calculations.get(key))


def _movement(entry: dict) -> str:
    text = " ".join(str(entry.get("transactionType") or "").split())
    return text or "Entry"


def _posted_on(entry: dict) -> str:
    raw = str(entry.get("postedOn") or "")
    return raw[:10]


def _patient_id(entry: dict) -> str:
    return str(entry.get("patientId") or "")


def payment_method_name(entry: dict) -> str:
    raw = entry.get("paymentType")
    if isinstance(raw, dict):
        raw = raw.get("name")
    text = " ".join(str(raw or "").split())
    return text or "No type"


def adjustment_name(entry: dict) -> str:
    raw = entry.get("adjustmentType")
    if isinstance(raw, dict):
        raw = raw.get("name")
    text = " ".join(str(raw or "").split())
    return text or "No type"


def method_destination(name: str) -> str:
    """Where money with this Curve payment type is expected to land.

    Card processing, Cherry, and CareCredit are treated as already at the bank.
    Cash and checks still have to be deposited. Zelle is a bank transfer.
    Account credit is not new money. Anything else stays Sin clasificar.
    """
    folded = " ".join(name.casefold().replace("&", " ").split())
    compact = folded.replace(" ", "")
    if "accountcredit" in compact or folded in {"credit", "crédito", "credito"}:
        return "credit"
    if any(token in compact for token in (
        "visa", "mastercard", "amex", "americanexpress", "discover", "debit",
        "creditcard", "cherry", "carecredit", "synchrony", "zelle", "bluefin",
        "curvepay", "card",
    )):
        return BANK
    if any(token in compact for token in ("cash", "efectivo", "check", "cheque")):
        return PENDING
    return UNCLASSIFIED


def _received(entry: dict) -> Decimal:
    return (
        _calc(entry, "payments")
        + _calc(entry, "deposits")
        + _calc(entry, "overpayments")
        - _calc(entry, "paymentRefunds")
        - _calc(entry, "creditRefunds")
    )


@dataclass(frozen=True)
class Detail:
    date: str
    patient_id: str
    movement: str
    detail: str
    amount: Decimal

    def as_row(self) -> dict[str, str]:
        return {
            "Date": self.date,
            "Patient ID": self.patient_id,
            "Type": self.movement,
            "Detail": self.detail,
            "Amount": _text(self.amount),
        }


@dataclass(frozen=True)
class AdjustmentLine:
    name: str
    amount: Decimal
    patients: int
    details: tuple[Detail, ...]


@dataclass(frozen=True)
class MethodLine:
    name: str
    amount: Decimal
    destination: str
    details: tuple[Detail, ...]


@dataclass(frozen=True)
class PatientBalance:
    patient_id: str
    production: Decimal
    payments: Decimal
    credit_applied: Decimal
    adjustments: Decimal
    balance: Decimal


@dataclass(frozen=True)
class LedgerSummary:
    production: Decimal
    credit_applied: Decimal
    adjustments: tuple[AdjustmentLine, ...]
    payments_applied: Decimal
    saldo: Decimal
    positive_outstanding: Decimal
    prior_payments: Decimal
    collections: Decimal
    bank: Decimal
    pending_deposit: Decimal
    unclassified: Decimal
    methods: tuple[MethodLine, ...]
    deposits: Decimal
    overpayments: Decimal
    payment_refunds: Decimal
    credit_refunds: Decimal
    accounts_receivable: Decimal
    ar_gap: Decimal
    credit_balance: Decimal
    credit_gap: Decimal
    excluded_credit_receipts: Decimal
    production_details: tuple[Detail, ...]
    credit_details: tuple[Detail, ...]
    payment_details: tuple[Detail, ...]
    patients: tuple[PatientBalance, ...]

    @property
    def adjustments_total(self) -> Decimal:
        return sum((line.amount for line in self.adjustments), Decimal(0))

    @property
    def payments_on_this_production(self) -> Decimal:
        """Payments posted in the period that cover this period's production."""
        return self.payments_applied - self.prior_payments

    def identities_hold(self) -> bool:
        adjustment_details = sum(
            (detail.amount for line in self.adjustments for detail in line.details),
            Decimal(0),
        )
        method_total = sum((line.amount for line in self.methods), Decimal(0))
        patient_net = sum((row.balance for row in self.patients), Decimal(0))
        receipts = self.payments_applied + self.deposits + self.overpayments - self.payment_refunds - self.credit_refunds
        return (
            self.production - self.credit_applied - self.adjustments_total - self.payments_applied == self.saldo
            and self.production - self.credit_applied - self.adjustments_total - self.payments_on_this_production == self.positive_outstanding
            and self.positive_outstanding - self.prior_payments == self.saldo
            and adjustment_details == self.adjustments_total
            and _details_total(self.production_details) == self.production
            and _details_total(self.credit_details) == self.credit_applied
            and _details_total(self.payment_details) == self.payments_applied
            and self.bank + self.pending_deposit + self.unclassified == self.collections
            and method_total == self.collections
            and self.collections + self.excluded_credit_receipts == receipts
            and patient_net == self.saldo
            and self.ar_gap == 0
            and self.credit_gap == 0
        )


def _details_total(rows: tuple[Detail, ...]) -> Decimal:
    return sum((row.amount for row in rows), Decimal(0))


def _text(amount: Decimal) -> str:
    sign = "−" if amount < 0 else ""
    return f"{sign}${abs(amount):,.2f}"


def summarize_ledger(entries: list[dict] | None) -> LedgerSummary:
    production = credit_signed = adjustments_signed = payments = Decimal(0)
    deposits = overpayments = payment_refunds = credit_refunds = Decimal(0)
    accounts_receivable = credit_balance = Decimal(0)
    production_details: list[Detail] = []
    credit_details: list[Detail] = []
    payment_details: list[Detail] = []
    adjustment_groups: dict[str, list[Detail]] = defaultdict(list)
    adjustment_patients: dict[str, set[str]] = defaultdict(set)
    method_groups: dict[str, list[Detail]] = defaultdict(list)
    patients: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    excluded_credit_receipts = Decimal(0)

    for entry in entries or []:
        produced = _calc(entry, "production")
        credit = _calc(entry, "paymentsFromAccountCredit")
        adjusted = _calc(entry, "adjustments")
        paid = _calc(entry, "payments")
        deposit = _calc(entry, "deposits")
        overpaid = _calc(entry, "overpayments")
        refund = _calc(entry, "paymentRefunds")
        credit_refund = _calc(entry, "creditRefunds")
        production += produced
        credit_signed += credit
        adjustments_signed += adjusted
        payments += paid
        deposits += deposit
        overpayments += overpaid
        payment_refunds += refund
        credit_refunds += credit_refund
        accounts_receivable += _calc(entry, "changeInAccountsReceivable")
        credit_balance += _calc(entry, "changeInCreditBalance")

        patient_id = _patient_id(entry)
        bucket = patients[patient_id]
        bucket["production"] += produced
        bucket["payments"] += paid
        bucket["credit"] += -credit
        bucket["adjustments"] += -adjusted

        movement = _movement(entry)
        posted = _posted_on(entry)
        if produced != 0:
            code = str(entry.get("insuranceCode") or "").strip()
            production_details.append(Detail(posted, patient_id, movement, code or "Production", produced))
        if credit != 0:
            credit_details.append(Detail(
                posted, patient_id, movement, payment_method_name(entry), -credit,
            ))
        if adjusted != 0:
            name = adjustment_name(entry)
            adjustment_groups[name].append(Detail(posted, patient_id, movement, name, -adjusted))
            if patient_id:
                adjustment_patients[name].add(patient_id)
        if paid != 0:
            payment_details.append(Detail(
                posted, patient_id, movement, payment_method_name(entry), paid,
            ))

        received = _received(entry)
        if received == 0:
            continue
        # Account Credit is not a bank rail. New money tagged that way stays
        # visible as Sin clasificar instead of being dropped.
        method_groups[payment_method_name(entry)].append(Detail(
            posted, patient_id, movement, payment_method_name(entry), received,
        ))

    credit_applied = -credit_signed
    adjustment_lines = tuple(
        AdjustmentLine(
            name,
            _details_total(tuple(rows)),
            len(adjustment_patients[name]),
            tuple(sorted(rows, key=_detail_key)),
        )
        for name, rows in sorted(adjustment_groups.items(), key=lambda item: -_details_total(tuple(item[1])))
    )
    method_lines = []
    bank = pending = unclassified = Decimal(0)
    for name, rows in sorted(method_groups.items(), key=lambda item: -_details_total(tuple(item[1]))):
        amount = _details_total(tuple(rows))
        destination = method_destination(name)
        if destination == BANK:
            bank += amount
        elif destination == PENDING:
            pending += amount
        else:
            unclassified += amount
            destination = UNCLASSIFIED
        method_lines.append(MethodLine(name, amount, destination, tuple(sorted(rows, key=_detail_key))))

    patient_rows = []
    positive = prior = Decimal(0)
    for patient_id, bucket in patients.items():
        balance = bucket["production"] - bucket["payments"] - bucket["credit"] - bucket["adjustments"]
        if balance > 0:
            positive += balance
        elif balance < 0:
            prior += -balance
        if any(bucket[key] != 0 for key in bucket):
            patient_rows.append(PatientBalance(
                patient_id, bucket["production"], bucket["payments"],
                bucket["credit"], bucket["adjustments"], balance,
            ))
    patient_rows.sort(key=lambda row: (-row.balance, row.patient_id))

    saldo = production - credit_applied - sum((line.amount for line in adjustment_lines), Decimal(0)) - payments
    collections = bank + pending + unclassified
    ar_expected = saldo + overpayments + payment_refunds
    credit_expected = deposits + overpayments - credit_applied - credit_refunds
    return LedgerSummary(
        production=production,
        credit_applied=credit_applied,
        adjustments=adjustment_lines,
        payments_applied=payments,
        saldo=saldo,
        positive_outstanding=positive,
        prior_payments=prior,
        collections=collections,
        bank=bank,
        pending_deposit=pending,
        unclassified=unclassified,
        methods=tuple(method_lines),
        deposits=deposits,
        overpayments=overpayments,
        payment_refunds=payment_refunds,
        credit_refunds=credit_refunds,
        accounts_receivable=accounts_receivable,
        ar_gap=accounts_receivable - ar_expected,
        credit_balance=credit_balance,
        credit_gap=credit_balance - credit_expected,
        excluded_credit_receipts=excluded_credit_receipts,
        production_details=tuple(sorted(production_details, key=_detail_key)),
        credit_details=tuple(sorted(credit_details, key=_detail_key)),
        payment_details=tuple(sorted(payment_details, key=_detail_key)),
        patients=tuple(patient_rows),
    )


def _detail_key(row: Detail):
    return (row.date, row.patient_id, row.movement, row.detail, row.amount)


def _table_money(amount: Decimal) -> str:
    if amount < 0:
        return f"-${abs(amount):,.2f}"
    return f"${amount:,.2f}"


def _staff_names(staff: list[dict] | None) -> dict[str, str]:
    names = {}
    for person in staff or []:
        staff_id = str(person.get("id"))
        names[staff_id] = (
            f"{person.get('firstName', '')} {person.get('lastName', '')}".strip()
            or person.get("shortName")
            or staff_id
        )
    return names


def _provider_name(entry: dict, staff_by_id: dict[str, str]) -> str:
    provider = entry.get("provider2") or {}
    provider_id = str(provider.get("id") or "")
    return staff_by_id.get(provider_id) or provider.get("kind") or "Unknown"


def advanced_collections(entries: list[dict] | None) -> Decimal:
    """New money that is not a provider payment: deposits, overpayments, net of refunds.

    Account-credit applications are excluded. Curve records the deposit when the
    money arrives and later applies that credit to production; counting both
    would collect the same dollars twice.
    """
    total = Decimal(0)
    for entry in entries or []:
        total += (
            _calc(entry, "deposits")
            + _calc(entry, "overpayments")
            - _calc(entry, "paymentRefunds")
            - _calc(entry, "creditRefunds")
        )
    return total


def production_by_provider_rows(
    entries: list[dict] | None,
    staff: list[dict] | None = None,
) -> list[dict[str, str]]:
    """Provider production and collections, with Advanced above TOTAL.

    Provider Collections stay the payments applied to that provider. Advances
    sit on their own row so TOTAL Collections equals Financials Collected.
    Diff is Production minus Collections, including on Advanced and TOTAL.
    """
    staff_by_id = _staff_names(staff)
    by_provider: dict[str, dict[str, Decimal]] = {}
    for entry in entries or []:
        produced = _calc(entry, "production")
        paid = _calc(entry, "payments")
        if produced == 0 and paid == 0:
            continue
        name = _provider_name(entry, staff_by_id)
        bucket = by_provider.setdefault(
            name, {"Production": Decimal(0), "Collections": Decimal(0)}
        )
        bucket["Production"] += produced
        bucket["Collections"] += paid

    advanced = advanced_collections(entries)
    if not by_provider and advanced == 0:
        return []

    total_production = sum((row["Production"] for row in by_provider.values()), Decimal(0))
    provider_collections = sum((row["Collections"] for row in by_provider.values()), Decimal(0))
    rows = []
    for name, values in sorted(by_provider.items(), key=lambda item: -item[1]["Production"]):
        share = (float(values["Production"]) / float(total_production) * 100) if total_production else 0
        rows.append({
            "Provider": name,
            "Production": _table_money(values["Production"]),
            "Collections": _table_money(values["Collections"]),
            "Diff": _table_money(values["Production"] - values["Collections"]),
            "% of Prod": f"{share:.1f}%",
        })
    rows.append({
        "Provider": "Advanced",
        "Production": "$0.00",
        "Collections": _table_money(advanced),
        "Diff": _table_money(Decimal(0) - advanced),
        "% of Prod": "0.0%",
    })
    total_collections = provider_collections + advanced
    rows.append({
        "Provider": "TOTAL",
        "Production": _table_money(total_production),
        "Collections": _table_money(total_collections),
        "Diff": _table_money(total_production - total_collections),
        "% of Prod": "100%",
    })
    return rows


# Non-breaking spaces keep the indent in Streamlit tables; a normal space is collapsed.
_CHILD = "\u00a0\u00a0\u00a0\u00a0↳ "


def summary_rows(summary: LedgerSummary) -> list[dict[str, str]]:
    rows = [
        {"Item": "Production", "Amount": _text(summary.production)},
        {"Item": "Collected", "Amount": _text(summary.collections)},
        {"Item": f"{_CHILD}Deposited to bank (cards, Cherry, CareCredit, Zelle)", "Amount": _text(summary.bank)},
        {"Item": f"{_CHILD}Cash to deposit", "Amount": _text(summary.pending_deposit)},
    ]
    if summary.unclassified != 0:
        rows.append({"Item": f"{_CHILD}Unclassified", "Amount": _text(summary.unclassified)})
    rows.append({"Item": "Outstanding balance", "Amount": _text(summary.positive_outstanding)})
    return rows


def reconciliation_rows(summary: LedgerSummary) -> list[dict[str, str]]:
    """Signed rows. Main lines add to the outstanding balance; adjustment types add to Adjustments."""
    rows = [
        {"Item": "Production", "Amount": _text(summary.production)},
        {"Item": "Credit applied", "Amount": _text(-summary.credit_applied)},
        {"Item": "Adjustments", "Amount": _text(-summary.adjustments_total)},
    ]
    for line in summary.adjustments:
        rows.append({"Item": f"· {line.name}", "Amount": _text(-line.amount)})
    rows.extend([
        {"Item": "Payments applied to this production", "Amount": _text(-summary.payments_on_this_production)},
        {"Item": "Outstanding balance", "Amount": _text(summary.positive_outstanding)},
        {"Item": "Payments on older balances", "Amount": _text(-summary.prior_payments)},
        {"Item": "Payments this period", "Amount": _text(-summary.payments_applied)},
        {"Item": "Unclassified", "Amount": _text(summary.unclassified)},
    ])
    return rows


def bank_rows(summary: LedgerSummary) -> list[dict[str, str]]:
    rows = [
        {"Method": line.name, "Amount": _text(line.amount), "Where": line.destination}
        for line in summary.methods
    ]
    rows.extend([
        {"Method": "Deposited to bank", "Amount": _text(summary.bank), "Where": BANK},
        {"Method": "Cash to deposit", "Amount": _text(summary.pending_deposit), "Where": PENDING},
        {"Method": "Unclassified", "Amount": _text(summary.unclassified), "Where": UNCLASSIFIED},
        {"Method": "Collected", "Amount": _text(summary.collections), "Where": ""},
    ])
    return rows


def month_projection_rows(production, collected, scheduled, production_projection, collections_projection) -> list[dict[str, str]]:
    """Production so far + booked rest of month, and collected so far + that booking at the rate so far."""
    booked = Decimal(scheduled)
    expected = Decimal(collections_projection) - Decimal(collected)
    return [
        {
            "Month projection": "Production",
            "So far": _text(Decimal(production)),
            "Booked rest of month": _text(booked),
            "Projected month": _text(Decimal(production_projection)),
        },
        {
            "Month projection": "Collected",
            "So far": _text(Decimal(collected)),
            "Booked rest of month": _text(expected),
            "Projected month": _text(Decimal(collections_projection)),
        },
    ]


def render_period_financials(
    st,
    summary: LedgerSummary,
    *,
    previous: LedgerSummary | None = None,
    scheduled: Decimal | None = None,
    production_projection: Decimal | None = None,
    collections_projection: Decimal | None = None,
) -> None:
    # No fixed height: a taller dataframe drew a blank row under the last item.
    st.dataframe(summary_rows(summary), use_container_width=True, hide_index=True)
    if scheduled is not None and production_projection is not None and collections_projection is not None:
        st.subheader("Month projection")
        st.dataframe(month_projection_rows(
            summary.production, summary.collections, scheduled,
            production_projection, collections_projection,
        ), use_container_width=True, hide_index=True)
        st.caption("Booked rest of month is treatment still scheduled. Collected from it uses the rate so far, capped at 100%.")
    with st.expander("Details"):
        st.dataframe(reconciliation_rows(summary), use_container_width=True, hide_index=True)
        st.dataframe(bank_rows(summary), use_container_width=True, hide_index=True)
        if previous is not None:
            st.dataframe([
                {"Item": "Previous period production", "Amount": _text(previous.production)},
                {"Item": "Previous period collected", "Amount": _text(previous.collections)},
                {"Item": "Previous period outstanding", "Amount": _text(previous.positive_outstanding)},
            ], use_container_width=True, hide_index=True)
        if summary.ar_gap != 0 or summary.credit_gap != 0:
            st.error(f"Unexplained ledger difference: {_text(summary.ar_gap)}.")
