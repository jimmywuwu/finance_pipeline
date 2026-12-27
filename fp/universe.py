"""What batch 1 ingests. Every symbol / series is here so a change of scope is one reviewed diff."""

FOCUS = {"ticker": "MRVL"}

# Earlier SEC registrants of the same business, oldest first. The ticker map only knows the current one, so a holding
# company change or redomicile silently cuts the history unless it is listed here.
PREDECESSORS = {
    "MRVL": {1058057: "Marvell Technology Group Ltd"},  # Bermuda parent until the 2021 redomicile
    "AVGO": {1441634: "Avago Technologies", 1649338: "Broadcom Ltd"},  # until 2016; until the 2018 redomicile
    "GOOGL": {1288776: "Google Inc"},  # until the 2015 Alphabet holding company
}

# Who fights Marvell for the same sockets: custom silicon and switching (AVGO), networking (NVDA), active electrical cables
# and DSPs (CRDO), connectivity for AI servers (ALAB), optical and data-centre analog (MTSI).
COMPETITORS = ["AVGO", "NVDA", "CRDO", "ALAB", "MTSI"]
# Optical modules and lasers: buy Marvell's DSPs, or sell next to them.
OPTICAL = ["COHR", "LITE"]
# Switch and router makers: customers for switching silicon, and a reading of network demand.
NETWORK = ["ANET", "CSCO"]
# The rest of the industry: cycle, valuation range, inventories. Little direct competition.
PEERS = ["AMD", "QCOM", "INTC", "TXN", "ADI", "MCHP", "NXPI", "MU"]
# Hyperscalers: their capex is the leading indicator for Marvell's data-centre / custom-silicon story (Lynch, Fisher).
CUSTOMERS = ["AMZN", "MSFT", "GOOGL", "META"]

ROLES = {FOCUS["ticker"]: "focus", **{t: r for r, ts in {"competitor": COMPETITORS, "optical": OPTICAL, "network": NETWORK, "peer": PEERS,
                                                         "customer": CUSTOMERS}.items() for t in ts}}
ISSUER_TICKERS = list(ROLES)

# Companies whose filings are read one by one for revenue by segment, product and region (the companyfacts API has totals only)
SEGMENT_TICKERS = ["MRVL", "AVGO", "NVDA"]
# Companies whose 8-Ks are read (hundreds each); annual reports are read for every issuer
EVENT_TICKERS = ["MRVL"]

# Market context: O'Neil "M", Dalio cross-asset, Simons clean bars.
BENCHMARKS = ["^GSPC", "SPY", "QQQ", "^SOX", "SOXX", "SMH"]
CROSS_ASSET = ["TLT", "IEF", "GLD", "UUP", "HYG", "LQD"]
PRICE_SYMBOLS = [*ISSUER_TICKERS, *BENCHMARKS, *CROSS_ASSET]

# Minimal macro / credit set for batch 1 (the full Marks / Dalio set comes in batch 3).
FRED_SERIES = {
    "DGS10": "10y Treasury yield (Greenblatt/Graham hurdle, Dalio)",
    "DGS2": "2y Treasury yield (curve)",
    "DGS3MO": "3m T-bill (risk-free)",
    "T10Y2Y": "10y-2y spread (cycle)",
    "AAA": "Moody's Aaa corporate yield (Graham intrinsic value formula)",
    "BAA": "Moody's Baa corporate yield",
    "BAA10Y": "Baa - 10y spread, long history (Marks credit)",
    "BAMLH0A0HYM2": "ICE BofA high-yield OAS (Marks credit; FRED serves a limited history)",
    "VIXCLS": "VIX close (sentiment)",
    "CPIAUCSL": "CPI (Dalio inflation)",
    "INDPRO": "Industrial production (Dalio growth)",
    "PAYEMS": "Nonfarm payrolls (Dalio growth)",
    "IPG3344S": "Industrial production: semiconductors & electronic components (semi cycle)",
    "UMCSENT": "UMich consumer sentiment",
}
