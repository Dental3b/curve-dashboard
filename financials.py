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

BANK = "En banco"
PENDING = "Por depositar"
UNCLASSIFIED = "Sin clasificar"

_TX = {
    "Invoice": "Factura",
    "Payment": "Pago",
    "Adjustment": "Ajuste",
    "Deposit": "Depósito",
    "Overpayment": "Sobrepago",
    "PaymentRefund": "Reembolso",
    "CreditTransfer": "Transferencia de crédito",
}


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
    raw = entry.get("transactionType")
    text = " ".join(str(raw or "").split())
    return _TX.get(text, text or "Movimiento")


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
    return text or "Sin tipo"


def adjustment_name(entry: dict) -> str:
    raw = entry.get("adjustmentType")
    if isinstance(raw, dict):
        raw = raw.get("name")
    text = " ".join(str(raw or "").split())
    return text or "Sin tipo"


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
            "Fecha": self.date,
            "ID paciente": self.patient_id,
            "Movimiento": self.movement,
            "Detalle": self.detail,
            "Importe": _text(self.amount),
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
            production_details.append(Detail(posted, patient_id, movement, code or "Producción", produced))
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


def reconciliation_rows(summary: LedgerSummary) -> list[dict[str, str]]:
    """Signed rows. The main lines add up to the saldo; adjustment types add up to Ajustes."""
    rows = [
        {"Concepto": "Producción", "Importe": _text(summary.production), "Suma": "si"},
        {"Concepto": "Crédito aplicado", "Importe": _text(-summary.credit_applied), "Suma": "si"},
        {"Concepto": "Ajustes", "Importe": _text(-summary.adjustments_total), "Suma": "si"},
    ]
    for line in summary.adjustments:
        rows.append({
            "Concepto": f"· {line.name}",
            "Importe": _text(-line.amount),
            "Suma": "tipo",
        })
    rows.extend([
        {"Concepto": "Pagos aplicados", "Importe": _text(-summary.payments_on_this_production), "Suma": "si"},
        {"Concepto": "Saldo pendiente real", "Importe": _text(summary.positive_outstanding), "Suma": "resultado"},
        {"Concepto": "Pagos a saldo anterior", "Importe": _text(-summary.prior_payments), "Suma": "puente"},
        {"Concepto": "Pagos del periodo", "Importe": _text(-summary.payments_applied), "Suma": "puente"},
    ])
    return rows


def bank_rows(summary: LedgerSummary) -> list[dict[str, str]]:
    rows = [
        {"Método": line.name, "Importe": _text(line.amount), "Destino": line.destination, "Suma": "metodo"}
        for line in summary.methods
    ]
    rows.extend([
        {"Método": "En banco", "Importe": _text(summary.bank), "Destino": BANK, "Suma": "destino"},
        {"Método": "Efectivo y cheques por depositar", "Importe": _text(summary.pending_deposit), "Destino": PENDING, "Suma": "destino"},
        {"Método": "Sin clasificar", "Importe": _text(summary.unclassified), "Destino": UNCLASSIFIED, "Suma": "destino"},
        {"Método": "Cobros", "Importe": _text(summary.collections), "Destino": "", "Suma": "total"},
    ])
    return rows


def render_period_financials(st, summary: LedgerSummary) -> None:
    st.markdown("#### Conciliación")
    st.caption(
        "Producción − crédito aplicado − ajustes − pagos aplicados = saldo pendiente real. "
        "Los renglones con punto suman Ajustes; no se restan otra vez."
    )
    recon = reconciliation_rows(summary)
    shown = [row for row in recon if row["Suma"] != "puente"]
    st.dataframe(
        shown,
        use_container_width=True,
        hide_index=True,
        column_order=["Concepto", "Importe"],
        height=min(560, 48 + 36 * len(shown)),
    )
    st.caption(
        "Pagos aplicados cubren la producción de este periodo. "
        f"Pagos del periodo {_text(summary.payments_applied)} − pagos a saldo anterior "
        f"{_text(summary.prior_payments)} = pagos aplicados {_text(summary.payments_on_this_production)}. "
        f"Saldo pendiente real {_text(summary.positive_outstanding)} − pagos a saldo anterior "
        f"{_text(summary.prior_payments)} = neto del periodo {_text(summary.saldo)}."
    )
    _details(st, "Producción", summary.production_details)
    _details(st, "Crédito aplicado", summary.credit_details)
    for line in summary.adjustments:
        _details(st, f"Ajuste · {line.name}", line.details)
    if not summary.adjustments:
        _details(st, "Ajustes", ())
    _applied_details(st, summary)
    _details(st, "Pagos del periodo", summary.payment_details)
    owing = [row for row in summary.patients if row.balance > 0]
    prior = [row for row in summary.patients if row.balance < 0]
    _patient_details(st, "Aún debido de esta producción", owing)
    _patient_details(st, "Pagos a saldo anterior", prior)

    st.markdown("#### Entradas al banco")
    st.caption(
        "Cobros = entradas ya en el banco + efectivo y cheques por depositar + sin clasificar. "
        "Estimación según el tipo de pago en Curve. No hay estado de cuenta del banco."
    )
    bank = bank_rows(summary)
    st.dataframe(
        bank,
        use_container_width=True,
        hide_index=True,
        column_order=["Método", "Importe", "Destino"],
        height=min(560, 48 + 36 * len(bank)),
    )
    _details(st, "Entradas al banco", tuple(detail for line in summary.methods for detail in line.details))
    if summary.excluded_credit_receipts != 0:
        st.caption(
            "Un movimiento marcado como crédito de cuenta quedó fuera de los cobros "
            f"({_text(summary.excluded_credit_receipts)}). No es dinero nuevo."
        )
    if summary.ar_gap != 0 or summary.credit_gap != 0:
        st.error(
            "Diferencia no explicada contra el ledger: "
            f"cuentas por cobrar {_text(summary.ar_gap)}, crédito {_text(summary.credit_gap)}."
        )
    else:
        st.caption("Cuadra al centavo con los movimientos del ledger.")
    st.caption(
        "La producción es el trabajo facturado en el periodo. Los cobros son el dinero recibido. "
        "No son iguales: parte de la producción se cubre con crédito de un prepago anterior, "
        "parte se descuenta con ajustes, y el resto es el saldo pendiente. "
        "Un prepago recibido en el periodo entra en cobros y baja la producción solo cuando se aplica. "
        "Tarjeta, Cherry, CareCredit y Zelle se cuentan en banco. Efectivo y cheques siguen por depositar."
    )
    if summary.overpayments != 0 or summary.deposits != 0 or summary.payment_refunds != 0:
        st.caption(
            "Los cobros incluyen pagos del periodo "
            f"({_text(summary.payments_applied)}), depósitos ({_text(summary.deposits)}) "
            f"y sobrepagos ({_text(summary.overpayments)}), menos reembolsos "
            f"({_text(summary.payment_refunds + summary.credit_refunds)}). "
            "El movimiento de cuentas por cobrar de Curve "
            f"({_text(summary.accounts_receivable)}) es el neto del periodo "
            f"({_text(summary.saldo)}) más los sobrepagos y reembolsos de pago."
        )


def _details(st, title: str, rows: tuple[Detail, ...]) -> None:
    total = _details_total(rows)
    with st.expander(f"Detalle · {title} · {_text(total)}"):
        if not rows:
            st.caption("Sin movimientos en el periodo.")
            return
        st.dataframe(
            [row.as_row() for row in rows],
            use_container_width=True,
            hide_index=True,
            column_config={
                "ID paciente": st.column_config.TextColumn("ID paciente"),
            },
        )
        st.caption(f"Suma del detalle: {_text(total)}")


def _applied_details(st, summary: LedgerSummary) -> None:
    rows = []
    for row in summary.patients:
        applied = row.payments + min(row.balance, Decimal(0))
        if applied == 0:
            continue
        rows.append(row)
    with st.expander(f"Detalle · Pagos aplicados · {_text(summary.payments_on_this_production)}"):
        if not rows:
            st.caption("Sin pagos aplicados a la producción de este periodo.")
            return
        st.dataframe(
            [{
                "ID paciente": row.patient_id,
                "Pagos del periodo": _text(row.payments),
                "Aplicado a esta producción": _text(row.payments + min(row.balance, Decimal(0))),
                "Saldo": _text(row.balance),
            } for row in rows],
            use_container_width=True,
            hide_index=True,
            column_config={"ID paciente": st.column_config.TextColumn("ID paciente")},
        )
        st.caption(
            "Cada renglón sale de los movimientos de ese paciente en el periodo. "
            f"Suma aplicada: {_text(summary.payments_on_this_production)}."
        )


def _patient_details(st, title: str, rows: list[PatientBalance]) -> None:
    total = sum((row.balance for row in rows), Decimal(0))
    with st.expander(f"Detalle · {title} · {_text(total)}"):
        if not rows:
            st.caption("Sin pacientes en este grupo.")
            return
        st.dataframe(
            [{
                "ID paciente": row.patient_id,
                "Producción": _text(row.production),
                "Pagos": _text(row.payments),
                "Crédito": _text(row.credit_applied),
                "Ajustes": _text(row.adjustments),
                "Saldo": _text(row.balance),
            } for row in rows],
            use_container_width=True,
            hide_index=True,
            column_config={"ID paciente": st.column_config.TextColumn("ID paciente")},
        )
