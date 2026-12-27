"""Unified metrics: which us-gaap concepts mean the same thing. Order = preference inside one filing.

kind: flow (adds up over time), avg (per-share or average share data: does not add up), stock (a balance on a date).
Every change here changes history, so it is one reviewed diff; `fp dwd` rebuilds everything from ODS.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Metric:
    kind: str
    unit: str
    concepts: tuple[str, ...]
    core: bool = False  # a missing year is worth a warning for every company
    weak: tuple[str, ...] = ()  # a near equivalent: used only for periods where no filing has a better concept
    positive: bool = False  # an amount paid or used, never below zero when reported (a minus is a filing mistake)


def _m(kind, unit, *concepts, weak=(), **kw):
    return Metric(kind, unit, concepts + weak, weak=weak, **kw)


METRICS: dict[str, Metric] = {
    # income statement
    "revenue": _m("flow", "USD", "Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet", "SalesRevenueGoodsNet",
                  "RevenueFromContractWithCustomerIncludingAssessedTax", core=True),
    "cost_of_revenue": _m("flow", "USD", "CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold"),
    "gross_profit": _m("flow", "USD", "GrossProfit", core=True),
    "rd_expense": _m("flow", "USD", "ResearchAndDevelopmentExpense", "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost",
                     "TechnologyAndContentExpense"),
    "sga_expense": _m("flow", "USD", "SellingGeneralAndAdministrativeExpense"),
    "sales_marketing_expense": _m("flow", "USD", "SellingAndMarketingExpense", "MarketingExpense"),
    "general_admin_expense": _m("flow", "USD", "GeneralAndAdministrativeExpense"),
    "operating_income": _m("flow", "USD", "OperatingIncomeLoss", core=True),
    "interest_expense": _m("flow", "USD", "InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt", positive=True),
    "pretax_income": _m("flow", "USD", "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
                        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"),
    "income_tax": _m("flow", "USD", "IncomeTaxExpenseBenefit"),
    "net_income": _m("flow", "USD", "NetIncomeLoss", weak=("ProfitLoss",), core=True),
    # cash flow statement
    "operating_cash_flow": _m("flow", "USD", "NetCashProvidedByUsedInOperatingActivities",
                              weak=("NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",), core=True),
    "capex": _m("flow", "USD", "PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets", positive=True, core=True),
    "share_based_comp": _m("flow", "USD", "ShareBasedCompensation", weak=("AllocatedShareBasedCompensationExpense",), positive=True),
    "depreciation_amortization": _m("flow", "USD", "DepreciationDepletionAndAmortization", "DepreciationAndAmortization", positive=True),
    "depreciation": _m("flow", "USD", "Depreciation", positive=True),
    "amortization_intangibles": _m("flow", "USD", "AmortizationOfIntangibleAssets", positive=True),
    "buybacks": _m("flow", "USD", "PaymentsForRepurchaseOfCommonStock", positive=True),
    "dividends_paid": _m("flow", "USD", "PaymentsOfDividends", "PaymentsOfDividendsCommonStock", positive=True),
    # per share and share counts (split-adjusted)
    "eps_basic": _m("avg", "USD/shares", "EarningsPerShareBasic", "EarningsPerShareBasicAndDiluted"),
    "eps_diluted": _m("avg", "USD/shares", "EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted", core=True),
    "shares_basic": _m("avg", "shares", "WeightedAverageNumberOfSharesOutstandingBasic"),
    "shares_diluted": _m("avg", "shares", "WeightedAverageNumberOfDilutedSharesOutstanding", core=True),
    "shares_outstanding": _m("stock", "shares", "EntityCommonStockSharesOutstanding", weak=("CommonStockSharesOutstanding",)),
    # balance sheet
    "cash": _m("stock", "USD", "CashAndCashEquivalentsAtCarryingValue", weak=("CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",), core=True),
    "short_term_investments": _m("stock", "USD", "ShortTermInvestments", "MarketableSecuritiesCurrent",
                                 "AvailableForSaleSecuritiesDebtSecuritiesCurrent", "AvailableForSaleSecuritiesCurrent"),
    "receivables": _m("stock", "USD", "AccountsReceivableNetCurrent", "ReceivablesNetCurrent", "AccountsAndOtherReceivablesNetCurrent"),
    "inventory": _m("stock", "USD", "InventoryNet"),
    "current_assets": _m("stock", "USD", "AssetsCurrent"),
    "ppe_net": _m("stock", "USD", "PropertyPlantAndEquipmentNet",
                  "PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization"),
    "goodwill": _m("stock", "USD", "Goodwill"),
    "intangibles": _m("stock", "USD", "IntangibleAssetsNetExcludingGoodwill", "FiniteLivedIntangibleAssetsNet"),
    "total_assets": _m("stock", "USD", "Assets", core=True),
    "accounts_payable": _m("stock", "USD", "AccountsPayableCurrent"),
    "current_liabilities": _m("stock", "USD", "LiabilitiesCurrent"),
    "debt_current": _m("stock", "USD", "DebtCurrent", "LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent",
                       "UnsecuredDebtCurrent", "ShortTermBorrowings"),
    "debt_long_term": _m("stock", "USD", "LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations", "UnsecuredLongTermDebt"),
    "total_liabilities": _m("stock", "USD", "Liabilities"),
    "equity": _m("stock", "USD", "StockholdersEquity", weak=("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",), core=True),
    "liabilities_and_equity": _m("stock", "USD", "LiabilitiesAndStockholdersEquity"),
}

# Printed on the cover, counted some weeks after the period it belongs to
COVER = "EntityCommonStockSharesOutstanding"

# metric -> alternatives; each is a list of (sign, metric). Used only where a company does not report the metric itself.
FORMULAS: dict[str, list[list[tuple[int, str]]]] = {
    "gross_profit": [[(1, "revenue"), (-1, "cost_of_revenue")]],
    "cost_of_revenue": [[(1, "revenue"), (-1, "gross_profit")]],
    "sga_expense": [[(1, "sales_marketing_expense"), (1, "general_admin_expense")]],
    "depreciation_amortization": [[(1, "depreciation"), (1, "amortization_intangibles")]],
    "total_liabilities": [[(1, "liabilities_and_equity"), (-1, "equity")]],  # includes noncontrolling interests, if any
}

# (symbol, date) -> ratio, where the price vendor's split ratio is not the one the company used for its share data
SPLIT_OVERRIDES = {("GOOGL", "2014-04-03"): 2.0}  # one class C share per share; Yahoo has the price ratio 1.998
