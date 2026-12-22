import unittest
from decimal import Decimal

from financials import (
    BANK,
    PENDING,
    UNCLASSIFIED,
    advanced_collections,
    month_projection_rows,
    production_by_provider_rows,
    summarize_ledger,
    summary_rows,
)
from month_projection import projected_collections, projected_total


def entry(**calculations):
    payment_type = calculations.pop("payment_type", None)
    adjustment_type = calculations.pop("adjustment_type", None)
    transaction_type = calculations.pop("transaction_type", "Payment")
    patient_id = calculations.pop("patient_id", "1")
    posted = calculations.pop("posted", "2026-12-01")
    code = calculations.pop("code", None)
    amount = calculations.pop("amount", "999999.99")
    return {
        "amount": amount,
        "patientId": patient_id,
        "postedOn": posted,
        "transactionType": transaction_type,
        "paymentType": None if payment_type is None else {"id": "1", "name": payment_type},
        "adjustmentType": adjustment_type,
        "insuranceCode": code,
        "calculations": calculations,
    }


class LedgerMathTests(unittest.TestCase):
    def test_december_window_reconciles_to_the_cent(self):
        # Totals observed on the Curve ledger for 1–8 Dec 2026.
        # The entry amount is the double-entry figure and must not move the totals.
        ledger = [
            entry(transaction_type="Invoice", patient_id="10", production="19122.99",
                  adjustedProduction="18460.74", code="D0120", amount="38245.98"),
            entry(transaction_type="Adjustment", patient_id="10", adjustment_type="Cash Discount",
                  adjustments="-412.25", amount="-824.50"),
            entry(transaction_type="Adjustment", patient_id="10", adjustment_type="Write-off",
                  adjustments="-99.00"),
            entry(transaction_type="Adjustment", patient_id="10", adjustment_type="Family & Friends",
                  adjustments="-53.00"),
            entry(transaction_type="Adjustment", patient_id="10", adjustment_type="Professional Courtesy",
                  adjustments="-49.00"),
            entry(transaction_type="Adjustment", patient_id="10", adjustment_type="NP 2x1",
                  adjustments="-49.00"),
            entry(transaction_type="Payment", patient_id="10", payment_type="Visa",
                  payments="13762.74", totalPayments="13762.74"),
            entry(transaction_type="Payment", patient_id="11", payment_type="Cash",
                  payments="424.00"),
            entry(transaction_type="Payment", patient_id="10", payment_type="Account Credit",
                  paymentsFromAccountCredit="-4227.00", totalPayments="4227.00"),
            entry(transaction_type="Deposit", patient_id="12", payment_type="Cash",
                  deposits="2494.00"),
            entry(transaction_type="Overpayment", patient_id="13", payment_type="Visa",
                  overpayments="148.00"),
            entry(changeInAccountsReceivable="195.00", changeInCreditBalance="-1585.00",
                  transaction_type="Invoice", patient_id="10"),
        ]
        summary = summarize_ledger(ledger)
        self.assertEqual(summary.production, Decimal("19122.99"))
        self.assertEqual(summary.credit_applied, Decimal("4227.00"))
        self.assertEqual(summary.adjustments_total, Decimal("662.25"))
        self.assertEqual(
            [ (line.name, line.amount) for line in summary.adjustments ],
            [
                ("Cash Discount", Decimal("412.25")),
                ("Write-off", Decimal("99.00")),
                ("Family & Friends", Decimal("53.00")),
                ("Professional Courtesy", Decimal("49.00")),
                ("NP 2x1", Decimal("49.00")),
            ],
        )
        self.assertEqual(summary.payments_applied, Decimal("14186.74"))
        self.assertEqual(summary.saldo, Decimal("47.00"))
        self.assertEqual(summary.positive_outstanding, Decimal("471.00"))
        self.assertEqual(summary.prior_payments, Decimal("424.00"))
        self.assertEqual(summary.positive_outstanding - summary.prior_payments, summary.saldo)
        self.assertEqual(
            summary.production - summary.credit_applied - summary.adjustments_total - summary.payments_on_this_production,
            summary.positive_outstanding,
        )
        self.assertEqual(summary.deposits, Decimal("2494.00"))
        self.assertEqual(summary.overpayments, Decimal("148.00"))
        self.assertEqual(summary.collections, Decimal("16828.74"))
        self.assertEqual(summary.pending_deposit, Decimal("2918.00"))
        self.assertEqual(summary.bank, Decimal("13910.74"))
        self.assertEqual(summary.unclassified, Decimal("0.00"))
        self.assertNotIn("Unclassified", [row["Item"] for row in summary_rows(summary)])
        self.assertEqual(
            summary.bank + summary.pending_deposit + summary.unclassified,
            summary.collections,
        )
        self.assertTrue(summary.identities_hold())
        self.assertEqual(summary.production_details[0].detail, "D0120")
        self.assertEqual(summary.production_details[0].amount, Decimal("19122.99"))

    def test_unknown_method_stays_visible_and_cash_or_card_are_split(self):
        ledger = [
            entry(payment_type="Visa", payments="10.00"),
            entry(payment_type="Mastercard", payments="3.00"),
            entry(payment_type="Debit", payments="1.50"),
            entry(payment_type="CHERRY", payments="4.00"),
            entry(payment_type="CareCredit", payments="6.00"),
            entry(payment_type="ZELLE", payments="2.00"),
            entry(payment_type="Cash", payments="8.00"),
            entry(payment_type="Check", deposits="1.25"),
            entry(payment_type="Cheque", payments="0.75"),
            entry(payment_type="Bitcoin", payments="0.40"),
            entry(payment_type=None, payments="0.10"),
        ]
        summary = summarize_ledger(ledger)
        by_name = {line.name: line for line in summary.methods}
        self.assertEqual(by_name["Visa"].destination, BANK)
        self.assertEqual(by_name["CHERRY"].destination, BANK)
        self.assertEqual(by_name["CareCredit"].destination, BANK)
        self.assertEqual(by_name["ZELLE"].destination, BANK)
        self.assertEqual(by_name["Cash"].destination, PENDING)
        self.assertEqual(by_name["Check"].destination, PENDING)
        self.assertEqual(by_name["Cheque"].destination, PENDING)
        self.assertEqual(by_name["Bitcoin"].destination, UNCLASSIFIED)
        self.assertEqual(by_name["No type"].destination, UNCLASSIFIED)
        self.assertEqual(summary.unclassified, Decimal("0.50"))
        self.assertEqual(summary.collections, Decimal("37.00"))
        self.assertEqual(summary.bank + summary.pending_deposit + summary.unclassified, summary.collections)
        self.assertNotIn("Account Credit", by_name)

    def test_account_credit_is_not_a_collection(self):
        summary = summarize_ledger([
            entry(payment_type="Account Credit", paymentsFromAccountCredit="-300", totalPayments="300",
                  changeInAccountsReceivable="-300", changeInCreditBalance="-300"),
            entry(payment_type="Cash", deposits="125.10", changeInCreditBalance="125.10"),
        ])
        self.assertEqual(summary.collections, Decimal("125.10"))
        self.assertEqual(summary.credit_applied, Decimal("300"))
        self.assertEqual(summary.excluded_credit_receipts, Decimal(0))
        self.assertTrue(summary.identities_hold())

    def test_account_credit_overpayment_stays_visible(self):
        summary = summarize_ledger([
            entry(transaction_type="Overpayment", payment_type="Account Credit",
                  overpayments="148.00", changeInAccountsReceivable="148.00",
                  changeInCreditBalance="148.00"),
        ])
        self.assertEqual(summary.collections, Decimal("148.00"))
        self.assertEqual(summary.unclassified, Decimal("148.00"))
        self.assertEqual(summary.methods[0].name, "Account Credit")
        self.assertEqual(summary.methods[0].destination, UNCLASSIFIED)
        self.assertTrue(summary.identities_hold())

    def test_december_owner_totals_and_english_summary(self):
        ledger = [
            entry(patient_id="10", transaction_type="Invoice", production="19122.99", code="D0120"),
            entry(patient_id="10", transaction_type="Adjustment", adjustment_type="Cash Discount", adjustments="-412.25"),
            entry(patient_id="10", transaction_type="Adjustment", adjustment_type="Write-off", adjustments="-99.00"),
            entry(patient_id="10", transaction_type="Adjustment", adjustment_type="Family & Friends", adjustments="-53.00"),
            entry(patient_id="10", transaction_type="Adjustment", adjustment_type="Professional Courtesy", adjustments="-49.00"),
            entry(patient_id="10", transaction_type="Adjustment", adjustment_type="NP 2x1", adjustments="-49.00"),
            entry(patient_id="10", transaction_type="Payment", payment_type="Account Credit", paymentsFromAccountCredit="-4227.00"),
            entry(patient_id="10", transaction_type="Payment", payment_type="Visa", payments="4310.99"),
            entry(patient_id="11", transaction_type="Payment", payment_type="Visa", payments="473.00"),
            entry(patient_id="10", transaction_type="Payment", payment_type="CHERRY", payments="4016.00"),
            entry(patient_id="10", transaction_type="Payment", payment_type="Mastercard", payments="3612.00"),
            entry(patient_id="10", transaction_type="Payment", payment_type="Debit", payments="745.00"),
            entry(patient_id="10", transaction_type="Payment", payment_type="CareCredit", payments="600.00"),
            entry(patient_id="10", transaction_type="Payment", payment_type="ZELLE", payments="24.90"),
            entry(patient_id="10", transaction_type="Payment", payment_type="Cash", payments="404.85"),
            entry(patient_id="12", transaction_type="Deposit", payment_type="Cash", deposits="2494.00"),
            entry(patient_id="13", transaction_type="Overpayment", payment_type="Account Credit", overpayments="148.00",
                  changeInAccountsReceivable="195.00", changeInCreditBalance="-1585.00"),
        ]
        summary = summarize_ledger(ledger)
        self.assertEqual(
            summary.production - summary.credit_applied - summary.adjustments_total - summary.payments_on_this_production,
            Decimal("520.00"),
        )
        self.assertEqual(summary.positive_outstanding, Decimal("520.00"))
        self.assertEqual(summary.collections, Decimal("16828.74"))
        self.assertEqual(summary.bank, Decimal("13781.89"))
        self.assertEqual(summary.pending_deposit, Decimal("2898.85"))
        self.assertEqual(summary.unclassified, Decimal("148.00"))
        self.assertEqual(
            summary.bank + summary.pending_deposit + summary.unclassified,
            summary.collections,
        )
        self.assertEqual(
            Decimal("13781.89") + Decimal("2898.85") + Decimal("148.00"),
            Decimal("16828.74"),
        )
        self.assertTrue(summary.identities_hold())
        labels = [row["Item"].replace("\u00a0", "").strip() for row in summary_rows(summary)]
        self.assertEqual(labels, [
            "Production",
            "Collected",
            "↳ Deposited to bank (cards, Cherry, CareCredit, Zelle)",
            "↳ Cash to deposit",
            "↳ Unclassified",
            "Outstanding balance",
        ])
        self.assertTrue(all(row["Item"].startswith("\u00a0") for row in summary_rows(summary)[2:5]))

    def test_december_projection_adds_booked_treatment(self):
        # December 2026 so far, plus treatment still on the book.
        production = Decimal("19122.99")
        collected = Decimal("16828.74")
        scheduled = Decimal("8000.00")
        projected_production = projected_total(production, scheduled)
        projected_collected = projected_collections(collected, production, scheduled)
        self.assertEqual(projected_production, production + scheduled)
        self.assertGreater(projected_collected, collected)
        self.assertLessEqual(projected_collected, collected + scheduled)
        rows = month_projection_rows(
            production, collected, scheduled, projected_production, projected_collected,
        )
        self.assertEqual([row["Month projection"] for row in rows], ["Production", "Collected"])
        self.assertEqual(rows[0]["Projected month"], "$27,122.99")
        so_far = Decimal(rows[1]["So far"].replace("$", "").replace(",", ""))
        from_booked = Decimal(rows[1]["Booked rest of month"].replace("$", "").replace(",", "").replace("−", "-"))
        projected = Decimal(rows[1]["Projected month"].replace("$", "").replace(",", ""))
        self.assertEqual(so_far + from_booked, projected)

    def test_blank_ledger_is_balanced(self):
        summary = summarize_ledger([])
        self.assertEqual(summary.saldo, Decimal(0))
        self.assertEqual(summary.collections, Decimal(0))
        self.assertTrue(summary.identities_hold())


def provider_entry(provider_id, provider_kind="Dentist", **calculations):
    row = entry(**calculations)
    row["provider2"] = {"id": provider_id, "kind": provider_kind}
    return row


class ProductionByProviderTests(unittest.TestCase):
    staff = [
        {"id": "1", "firstName": "Abboss", "lastName": "Sharifzadeh"},
        {"id": "2", "firstName": "Jenny", "lastName": "Nunez"},
        {"id": "3", "firstName": "", "lastName": "", "shortName": "Dental 3B"},
    ]

    def test_advanced_row_sits_above_total_and_matches_financials(self):
        ledger = [
            provider_entry("1", transaction_type="Invoice", production="1000.00", code="D0120"),
            provider_entry("1", payment_type="Visa", payments="400.00"),
            provider_entry("2", transaction_type="Invoice", production="100.00"),
            provider_entry("3", transaction_type="Deposit", payment_type="Cash", deposits="250.00"),
            provider_entry("3", transaction_type="Deposit", payment_type="CHERRY", deposits="75.50"),
            entry(transaction_type="Overpayment", payment_type="Visa", overpayments="20.00"),
            entry(payment_type="Cash", paymentRefunds="5.00"),
        ]
        rows = production_by_provider_rows(ledger, self.staff)
        self.assertEqual(
            [row["Provider"] for row in rows],
            ["Abboss Sharifzadeh", "Jenny Nunez", "Advanced", "TOTAL"],
        )
        self.assertEqual(
            list(rows[0].keys()),
            ["Provider", "Production", "Collections", "Diff", "% of Prod"],
        )
        advanced = rows[-2]
        total = rows[-1]
        summary = summarize_ledger(ledger)
        self.assertEqual(advanced["Production"], "$0.00")
        self.assertEqual(advanced["% of Prod"], "0.0%")
        self.assertEqual(advanced["Collections"], "$340.50")
        self.assertEqual(advanced["Diff"], "-$340.50")
        self.assertEqual(advanced_collections(ledger), Decimal("340.50"))
        self.assertEqual(rows[0]["Collections"], "$400.00")
        self.assertEqual(rows[0]["Diff"], "$600.00")
        self.assertEqual(rows[1]["Diff"], "$100.00")
        self.assertEqual(total["Collections"], "$740.50")
        self.assertEqual(total["Collections"], f"${summary.collections:,.2f}")
        self.assertEqual(total["Production"], "$1,100.00")
        self.assertEqual(total["Diff"], "$359.50")
        self.assertEqual(summary.collections, Decimal("740.50"))

    def test_account_credit_application_is_not_counted_again(self):
        ledger = [
            provider_entry("1", transaction_type="Invoice", production="300.00"),
            provider_entry("3", transaction_type="Deposit", payment_type="Cash", deposits="300.00"),
            provider_entry(
                "1",
                payment_type="Account Credit",
                paymentsFromAccountCredit="-300.00",
                totalPayments="300.00",
            ),
        ]
        rows = production_by_provider_rows(ledger, self.staff)
        by_name = {row["Provider"]: row for row in rows}
        self.assertEqual(by_name["Abboss Sharifzadeh"]["Collections"], "$0.00")
        self.assertEqual(by_name["Abboss Sharifzadeh"]["Diff"], "$300.00")
        self.assertEqual(by_name["Advanced"]["Collections"], "$300.00")
        self.assertEqual(by_name["Advanced"]["Diff"], "-$300.00")
        self.assertEqual(by_name["TOTAL"]["Collections"], "$300.00")
        self.assertEqual(by_name["TOTAL"]["Diff"], "$0.00")
        self.assertEqual(
            by_name["TOTAL"]["Collections"],
            f"${summarize_ledger(ledger).collections:,.2f}",
        )

    def test_deposit_only_range_still_shows_advanced(self):
        ledger = [
            provider_entry("3", transaction_type="Deposit", payment_type="Cash", deposits="125.10"),
        ]
        rows = production_by_provider_rows(ledger, self.staff)
        self.assertEqual([row["Provider"] for row in rows], ["Advanced", "TOTAL"])
        self.assertEqual(rows[0]["Collections"], "$125.10")
        self.assertEqual(rows[0]["Diff"], "-$125.10")
        self.assertEqual(rows[1]["Collections"], "$125.10")
        self.assertEqual(rows[1]["Production"], "$0.00")
        self.assertEqual(rows[1]["Diff"], "-$125.10")

    def test_blank_ledger_has_no_provider_rows(self):
        self.assertEqual(production_by_provider_rows([], self.staff), [])
        self.assertEqual(production_by_provider_rows(None, self.staff), [])

    def test_december_owner_collections_match_financials(self):
        ledger = [
            provider_entry("1", patient_id="10", transaction_type="Invoice", production="19122.99", code="D0120"),
            provider_entry("1", patient_id="10", transaction_type="Payment", payment_type="Account Credit",
                           paymentsFromAccountCredit="-4227.00"),
            provider_entry("1", patient_id="10", transaction_type="Payment", payment_type="Visa", payments="4310.99"),
            provider_entry("1", patient_id="11", transaction_type="Payment", payment_type="Visa", payments="473.00"),
            provider_entry("1", patient_id="10", transaction_type="Payment", payment_type="CHERRY", payments="4016.00"),
            provider_entry("1", patient_id="10", transaction_type="Payment", payment_type="Mastercard", payments="3612.00"),
            provider_entry("1", patient_id="10", transaction_type="Payment", payment_type="Debit", payments="745.00"),
            provider_entry("1", patient_id="10", transaction_type="Payment", payment_type="CareCredit", payments="600.00"),
            provider_entry("1", patient_id="10", transaction_type="Payment", payment_type="ZELLE", payments="24.90"),
            provider_entry("1", patient_id="10", transaction_type="Payment", payment_type="Cash", payments="404.85"),
            provider_entry("3", patient_id="12", transaction_type="Deposit", payment_type="Cash", deposits="2494.00"),
            provider_entry("3", patient_id="13", transaction_type="Overpayment", payment_type="Account Credit",
                           overpayments="148.00"),
        ]
        rows = production_by_provider_rows(ledger, self.staff)
        self.assertEqual(rows[-2]["Provider"], "Advanced")
        self.assertEqual(rows[-2]["Collections"], "$2,642.00")
        self.assertEqual(rows[-2]["Diff"], "-$2,642.00")
        self.assertEqual(rows[-1]["Provider"], "TOTAL")
        self.assertEqual(rows[-1]["Collections"], "$16,828.74")
        self.assertEqual(rows[-1]["Production"], "$19,122.99")
        self.assertEqual(rows[-1]["Diff"], "$2,294.25")
        self.assertEqual(summarize_ledger(ledger).collections, Decimal("16828.74"))
        self.assertEqual(
            list(rows[-1].keys()),
            ["Provider", "Production", "Collections", "Diff", "% of Prod"],
        )

    def test_provider_collections_above_production_show_negative_diff(self):
        ledger = [
            provider_entry("2", transaction_type="Invoice", production="100.00"),
            provider_entry("2", payment_type="Visa", payments="250.00"),
        ]
        rows = production_by_provider_rows(ledger, self.staff)
        jenny = rows[0]
        self.assertEqual(jenny["Provider"], "Jenny Nunez")
        self.assertEqual(jenny["Production"], "$100.00")
        self.assertEqual(jenny["Collections"], "$250.00")
        self.assertEqual(jenny["Diff"], "-$150.00")
        self.assertEqual(rows[-1]["Provider"], "TOTAL")
        self.assertEqual(rows[-1]["Diff"], "-$150.00")


if __name__ == "__main__":
    unittest.main()
