from __future__ import annotations

import logging
from datetime import datetime
from integrations.brokers.kite_connection import KiteConnectionManager
from integrations.brokers.models import utc_now
from integrations.data.interfaces import MarketDataProvider
from integrations.data.models import (
    AssetClass,
    Exchange,
    Instrument,
    MarketQuote,
    Candle,
    CandleInterval,
    HistoricalDataRequest,
    HistoricalDataResult,
    ProviderHealth,
)

logger = logging.getLogger("Hokage.MarketDataWatchdog")


class KiteMarketDataProvider(MarketDataProvider):
    """Kite Connect market data provider implementation.

    Conforms to the MarketDataProvider protocol.
    """

    #: Universe symbols that trade as derivatives: mapped to the nearest-expiry
    #: FUTURES contract on the real venue (Hokage trades futures/options, never
    #: spot). Key = internal symbol; value = (kite exchange, underlying name).
    _FUTURES_UNDERLYINGS: dict[str, tuple[str, str]] = {
        "NIFTY": ("NFO", "NIFTY"),
        "BANKNIFTY": ("NFO", "BANKNIFTY"),
        "CRUDE_OIL": ("MCX", "CRUDEOIL"),
        "CRUDEOIL": ("MCX", "CRUDEOIL"),
        "GOLD": ("MCX", "GOLD"),
        "SILVER": ("MCX", "SILVER"),
        "NATURALGAS": ("MCX", "NATURALGAS"),
        # Mini contracts (commander-approved 2026-07-18, MCX Arena): the BIG
        # GOLD/SILVER contracts cost 1.5-2.5 LAKH premium per lot — too large
        # for a 1L commodity war chest. GOLDM/SILVERM are real, separately
        # listed MCX products (not a synthetic downsizing), same price series,
        # 1/10th and 1/6th the physical lot.
        "GOLDM": ("MCX", "GOLDM"),
        "SILVERM": ("MCX", "SILVERM"),
    }

    #: Index quote symbols (benchmarks like the circuit-breaker feed, and BSE
    #: index spots). Quoted directly — these have no futures chain to read a
    #: spot from, unlike the NFO/MCX underlyings above.
    _INDEX_QUOTE_SYMBOLS: dict[str, tuple[str, str]] = {
        "NIFTY 50": ("NSE", "NIFTY 50"),
        "INDIA VIX": ("NSE", "INDIA VIX"),
        "SENSEX": ("BSE", "SENSEX"),
    }

    #: Index underlyings whose spot is quoted on BSE and whose options list on
    #: BFO. Kept separate from _FUTURES_UNDERLYINGS so that price and strike
    #: selection read the INDEX, which is what BSE index options settle on.
    #:
    #: (An earlier version of this comment claimed "there is no BSE index
    #: futures contract". There is: SENSEX26AUGFUT and later months list on BFO
    #: with real volume and open interest. The reason to keep SENSEX out of
    #: _FUTURES_UNDERLYINGS is the settlement reference, not the absence of a
    #: contract. See _VOLUME_SERIES_EXCHANGES, which does use those futures.)
    _BSE_INDEX_UNDERLYINGS: dict[str, str] = {
        "SENSEX": "SENSEX",
    }

    #: Exchange carrying the FUTURES series whose VOLUME represents activity in
    #: each underlying.
    #:
    #: An NSE/BSE index has no traded volume of its own — Kite reports volume 0
    #: on NIFTY 50 and None on BSE:SENSEX. NIFTY and BANKNIFTY got a real volume
    #: series by accident: they live in _FUTURES_UNDERLYINGS, so
    #: _kite_quote_symbol resolves them to NFO front-month futures. SENSEX is
    #: matched earlier by _INDEX_QUOTE_SYMBOLS and resolves to BSE:SENSEX, the
    #: index, so _get_volume_context found volume 0, returned None, and the
    #: caller SKIPPED the volume gate entirely.
    #:
    #: The result (found 2026-08-18): across 200 volume rejections, every single
    #: one was NIFTY or BANKNIFTY and not one was SENSEX. The arena's premise is
    #: that strategies face the same test on every asset; on SENSEX one of the
    #: two largest gates silently did not exist.
    #:
    #: This map is used ONLY to source volume. Price, ATR, bias and strike
    #: selection are untouched and still read the index, because a futures price
    #: carries a basis (~45 points on NIFTY against a 50-point strike interval)
    #: and index options settle on the index.
    _VOLUME_SERIES_EXCHANGES: dict[str, str] = {
        "NIFTY": "NFO",
        "BANKNIFTY": "NFO",
        "SENSEX": "BFO",
        "BANKEX": "BFO",
        "CRUDEOIL": "MCX",
        "CRUDE_OIL": "MCX",
        "NATURALGAS": "MCX",
        "GOLD": "MCX",
        "GOLDM": "MCX",
        "SILVER": "MCX",
        "SILVERM": "MCX",
    }

    #: Spot quote for each index whose options are CASH-SETTLED ON THE INDEX.
    #: Used to pick the ATM strike. This is deliberately NOT the same source as
    #: _FUTURES_UNDERLYINGS: `get_price("NIFTY")` returns the NFO FUTURES price,
    #: which carries a basis over spot (~45 points on 2026-07-30, against a
    #: 50-point strike interval), so choosing a strike off it skewed ATM by
    #: nearly a full step — calls further OTM, puts further ITM, on every single
    #: index trade. NSE/BSE index options settle on the index, so the index is
    #: the only correct strike reference.
    #:
    #: MCX is absent ON PURPOSE. Commodity options there are options ON THE
    #: FUTURES contract and exercise into a futures position, so the futures
    #: price already passed in IS their correct reference. Adding MCX here would
    #: introduce the very error this table removes.
    _OPTION_STRIKE_SPOT_SYMBOLS: dict[str, tuple[str, str]] = {
        "NIFTY": ("NSE", "NIFTY 50"),
        "BANKNIFTY": ("NSE", "NIFTY BANK"),
        "SENSEX": ("BSE", "SENSEX"),
        "BANKEX": ("BSE", "BANKEX"),
    }

    #: Largest credible gap between an index spot quote and the futures-based
    #: reference price. The real basis runs ~0.2%; anything past this is a data
    #: fault, not a basis.
    _MAX_SPOT_BASIS_PCT = 0.05

    def _index_spot_for_strike(self, underlying: str) -> float | None:
        """Live spot for an index whose options are cash-settled on that index.

        Returns None when the quote is unavailable so the caller can fall back
        to the reference it already has: the basis is ~0.2%, so a missing spot
        quote is a reason to pick a slightly worse strike, not to stop trading.
        """
        mapped = self._OPTION_STRIKE_SPOT_SYMBOLS.get(underlying)
        if not mapped:
            return None
        exchange, symbol = mapped
        kite_symbol = f"{exchange}:{symbol}"
        try:
            quotes = self._connection_manager.get_kite_client().quote([kite_symbol])
            price = float(quotes.get(kite_symbol, {}).get("last_price", 0.0))
        except Exception as exc:
            logger.warning(f"Spot quote for {kite_symbol} unavailable: {exc}")
            return None
        return price if price > 0 else None

    def _mcx_future_for_expiry(self, chain_name: str, option_expiry,
                               contracts: list) -> float | None:
        """Price of the MCX future the given option expiry settles against.

        An MCX option is an option ON A FUTURE, and which future is decided by
        the option's own expiry, not by whichever contract happens to be front
        month today. Returns None when no matching future can be priced, so the
        caller keeps the reference it already has rather than refusing to
        trade.

        2026-10-22: without this, gas strikes were chosen 42 points - 16% -
        away from the money, every candidate came back with no open interest,
        and the asset went untradeable for a whole session behind a message
        that blamed the market.
        """
        from datetime import date as _date

        later = []
        for inst in contracts:
            if (inst.get("name") != chain_name
                    or inst.get("instrument_type") != "FUT"):
                continue
            expiry = inst.get("expiry")
            expiry_date = (expiry.date()
                           if hasattr(expiry, "date") and not isinstance(expiry, _date)
                           else expiry)
            # A future settling BEFORE the option cannot be its underlying.
            if expiry_date and expiry_date >= option_expiry:
                later.append((expiry_date, inst["tradingsymbol"]))
        if not later:
            return None
        _, tradingsymbol = min(later)
        kite_symbol = f"MCX:{tradingsymbol}"
        try:
            quotes = self._connection_manager.get_kite_client().quote([kite_symbol])
            price = float(quotes.get(kite_symbol, {}).get("last_price", 0.0))
        except Exception as exc:
            logger.warning(
                f"Could not price {kite_symbol} to anchor the strike ({exc}); "
                f"using the front-month reference, which may be the wrong month."
            )
            return None
        return price if price > 0 else None

    def __init__(self, connection_manager: KiteConnectionManager) -> None:
        """Initialize KiteMarketDataProvider.

        Args:
            connection_manager: The active session connection manager.
        """
        self._connection_manager = connection_manager
        self._watchlist: list[str] = []
        #: (exchange, underlying) -> (resolved_on_date, tradingsymbol)
        self._futures_symbol_cache: dict[tuple[str, str], tuple[object, str]] = {}

    @property
    def provider_name(self) -> str:
        return "kite"

    def _nearest_futures_symbol(self, kite_exchange: str, underlying: str) -> str:
        """Resolve the nearest-expiry (front-month) futures tradingsymbol.

        Cached per calendar day so expired contracts roll automatically at the
        next trading day's first quote.
        """
        from datetime import date
        today = date.today()
        cached = self._futures_symbol_cache.get((kite_exchange, underlying))
        if cached and cached[0] == today:
            return cached[1]

        client = self._connection_manager.get_kite_client()
        contracts = client.instruments(kite_exchange)
        futures = []
        for inst in contracts:
            if inst.get("name") != underlying or inst.get("instrument_type") != "FUT":
                continue
            expiry = inst.get("expiry")
            expiry_date = expiry.date() if hasattr(expiry, "date") and not isinstance(expiry, date) else expiry
            if expiry_date and expiry_date >= today:
                futures.append((expiry_date, inst["tradingsymbol"]))
        if not futures:
            raise ValueError(
                f"No live futures contract found for {underlying} on {kite_exchange}."
            )
        futures.sort()
        tradingsymbol = futures[0][1]
        self._futures_symbol_cache[(kite_exchange, underlying)] = (today, tradingsymbol)
        return tradingsymbol

    #: Option tradingsymbol prefixes and the exchange their contracts live on.
    #: Prefix -> exchange for quoting an option tradingsymbol. BSE index options
    #: (SENSEX/BANKEX) live on BFO, a different segment from NFO; without these
    #: a resolved SENSEX contract could not be quoted and every entry died at the
    #: premium fetch. Longer prefixes MUST precede shorter ones they contain
    #: ("BANKNIFTY" before "NIFTY"), or the wrong exchange wins the match.
    _OPTION_EXCHANGE_PREFIXES: tuple[tuple[str, str], ...] = (
        ("BANKNIFTY", "NFO"),
        ("NIFTY", "NFO"),
        ("SENSEX", "BFO"),
        ("BANKEX", "BFO"),
        ("CRUDEOIL", "MCX"),
        ("GOLD", "MCX"),
        ("SILVER", "MCX"),
        ("NATURALGAS", "MCX"),
    )

    def _kite_quote_symbol(self, market: str) -> str:
        """Map an internal market symbol to the real Kite quote symbol.

        Derivative universe symbols resolve to their front-month futures
        contract; known indices resolve to the exchange index symbol; option
        tradingsymbols (…CE/…PE) resolve to their derivatives exchange;
        anything else falls back to NSE equity naming.
        """
        market_upper = market.upper().strip()
        if market_upper in self._INDEX_QUOTE_SYMBOLS:
            exch, sym = self._INDEX_QUOTE_SYMBOLS[market_upper]
            return f"{exch}:{sym}"
        if market_upper in self._FUTURES_UNDERLYINGS:
            exch, underlying = self._FUTURES_UNDERLYINGS[market_upper]
            return f"{exch}:{self._nearest_futures_symbol(exch, underlying)}"
        if market_upper.endswith(("CE", "PE")):
            for prefix, exch in self._OPTION_EXCHANGE_PREFIXES:
                if market_upper.startswith(prefix):
                    return f"{exch}:{market_upper}"
        inst = self.resolve_instrument(market)
        exchange_str = inst.exchange.value if inst.exchange.value in ("NSE", "BSE", "MCX") else "NSE"
        return f"{exchange_str}:{inst.symbol}"

    #: MCX publishes commodity option lot sizes as 1 (per-contract) in the
    #: Kite instruments dump for both options AND their underlying futures —
    #: there is no way to read the real economic lot size from the API. This
    #: is MCX's own published contract specification (unit of trading per
    #: exchange circulars), not a Hokage assumption. Value = physical lot size
    #: expressed IN THE QUOTATION UNIT (premium is quoted per quotation-unit,
    #: so premium_per_lot = premium * this value):
    #:   CRUDEOIL: 100 barrels/lot, quoted per barrel        -> 100
    #:   NATURALGAS: 1250 mmBtu/lot, quoted per mmBtu         -> 1250
    #:   GOLDM (mini): 100g/lot, quoted per 10g (same as GOLD) -> 10
    #:   SILVERM (mini): 5kg/lot, quoted per kg               -> 5
    #: Verified 2026-07-18 against MCX's own published contract specs (not
    #: guessed) before being frozen here. Only commodities Hokage is
    #: authorised to trade need an entry here.
    _MCX_CONTRACT_MULTIPLIER: dict[str, float] = {
        "CRUDEOIL": 100.0,
        "NATURALGAS": 1250.0,
        "GOLDM": 10.0,
        "SILVERM": 5.0,
    }

    #: Refuse to buy an option with less life than this. The resolver picks the
    #: NEAREST expiry, and MCX/BFO list contracts expiring the SAME DAY: on
    #: 2026-07-15 Hokage bought CRUDEOIL26JUL7750CE (expiry 2026-07-16) — an OTM
    #: option with one day left, at ~Rs 63 premium against a 7660 spot. Cheap
    #: because it was nearly dead, not because it was good. Buying options means
    #: theta is already the enemy; a 0-1 DTE contract is a lottery ticket whose
    #: premium decays to zero within hours, and it exits at breakeven or -100%.
    #: 2 days is the floor that removes expiry-day roulette while still allowing
    #: the weekly index cycles (NIFTY/SENSEX) the strategies actually trade.
    _MIN_DAYS_TO_EXPIRY = 2

    #: An option contract with no open interest has no market. Buying one is
    #: not a trade — it is a position nobody will take off you.
    #:
    #: FOUND 2026-08-24. SILVERM26AUG expired that day, so the 2-DTE floor
    #: correctly pushed selection to the September chain, and ATM-only strike
    #: picking landed on SILVERM26SEP251000CE: volume 0, open interest 1 — and
    #: that 1 was Hokage's own paper position. He put 63,805 into it, 29.6% of
    #: the chest. The underlying then moved 934 points against him and the
    #: premium did not tick once, so every premium-based rung (target, trail,
    #: hard backstop) was blind and only the UNDERLYING thesis stop could exit.
    #: It closed at exactly 0.00.
    #:
    #: A LIQUID STRIKE WAS ONE STEP AWAY: SILVERM26SEP250000CE, volume 5,122,
    #: open interest 1,794, 0.4% further from ATM.
    #:
    #: Measured across every asset Hokage trades, ATM open interest was:
    #:     NIFTY 2,674,100   SENSEX 306,520   BANKNIFTY 80,460
    #:     GOLDM 1,432       CRUDEOIL 1,335   NATURALGAS 945
    #:     SILVERM 1  <- the only one that fails
    #: so this floor separates the dead contract from the live ones with three
    #: orders of magnitude to spare and changes nothing on the other six.
    _MIN_OPTION_OPEN_INTEREST = 100

    #: How many strikes either side of ATM to consider when the nearest one is
    #: illiquid. Bounded because each candidate costs a quote.
    _LIQUIDITY_STRIKE_WINDOW = 9

    def resolve_option_contract(
        self,
        underlying: str,
        option_type: str,
        spot_price: float,
    ) -> dict | None:
        """Resolve the real nearest-expiry option contract closest to ATM.

        Reads the venue's actual instruments dump — no synthetic symbol
        construction, no guessed expiries. Returns a dict with tradingsymbol,
        exchange, strike, expiry, and lot_size, or None when no live contract
        matches (callers must fail closed: no trade, never a fabricated
        contract).

        `spot_price` is the caller's REFERENCE price, which for NIFTY/BANKNIFTY
        is the NFO futures price rather than the index. Index options settle on
        the index, so for NFO/BFO chains this method re-anchors to true spot
        itself; parameter name kept for callers. MCX options are options on
        futures and correctly keep the reference passed in.
        """
        from datetime import date

        underlying_upper = underlying.upper().strip().replace("_", "")
        mapping = {
            "NIFTY": ("NFO", "NIFTY"),
            "BANKNIFTY": ("NFO", "BANKNIFTY"),
            "SENSEX": ("BFO", "SENSEX"),
            "BANKEX": ("BFO", "BANKEX"),
            "CRUDEOIL": ("MCX", "CRUDEOIL"),
            "GOLD": ("MCX", "GOLD"),
            "SILVER": ("MCX", "SILVER"),
            "NATURALGAS": ("MCX", "NATURALGAS"),
            "GOLDM": ("MCX", "GOLDM"),
            "SILVERM": ("MCX", "SILVERM"),
        }
        if underlying_upper not in mapping or option_type not in ("CE", "PE") or spot_price <= 0:
            return None
        kite_exchange, chain_name = mapping[underlying_upper]

        # Index options are cash-settled on the INDEX, but callers hand us
        # get_price(underlying), which for NIFTY/BANKNIFTY is the NFO FUTURES
        # price. Re-anchor to true spot before measuring distance to strike.
        # MCX options are options on futures, so they keep the price passed in.
        strike_reference = spot_price
        if kite_exchange in ("NFO", "BFO"):
            index_spot = self._index_spot_for_strike(underlying_upper)
            # The futures-to-spot basis is a fraction of a percent. A spot quote
            # further than _MAX_SPOT_BASIS_PCT from the reference is not a basis,
            # it is bad data — and anchoring a strike to bad data buys a wildly
            # wrong contract. Keep the reference we already trust instead.
            if index_spot is not None:
                divergence = abs(index_spot - spot_price) / spot_price
                if divergence > self._MAX_SPOT_BASIS_PCT:
                    logger.error(
                        f"Rejecting spot {index_spot:.2f} for {underlying_upper}: "
                        f"{divergence * 100:.1f}% from reference {spot_price:.2f}, far beyond any "
                        f"real basis. Selecting strike off the reference price."
                    )
                else:
                    if abs(index_spot - spot_price) > 0.0:
                        logger.info(
                            f"{underlying_upper} strike anchored to spot {index_spot:.2f} "
                            f"(reference price was {spot_price:.2f}, basis "
                            f"{index_spot - spot_price:+.2f})."
                        )
                    strike_reference = index_spot
            else:
                logger.warning(
                    f"No spot quote for {underlying_upper}; selecting strike off the "
                    f"futures-based reference {spot_price:.2f} (ATM may be one step out)."
                )

        client = self._connection_manager.get_kite_client()
        contracts = client.instruments(kite_exchange)
        today = date.today()

        candidates = []
        for inst in contracts:
            if inst.get("name") != chain_name or inst.get("instrument_type") != option_type:
                continue
            expiry = inst.get("expiry")
            expiry_date = expiry.date() if hasattr(expiry, "date") and not isinstance(expiry, date) else expiry
            strike = float(inst.get("strike") or 0.0)
            if not expiry_date or strike <= 0:
                continue
            if (expiry_date - today).days < self._MIN_DAYS_TO_EXPIRY:
                continue
            candidates.append((expiry_date, strike, inst))
        if not candidates:
            return None

        nearest_expiry = min(c[0] for c in candidates)

        # RE-ANCHOR TO THE MONTH WE ARE ACTUALLY BUYING FROM. This has to come
        # AFTER the expiry is chosen, because which future these options settle
        # on is decided by that expiry. The 2-DTE floor regularly pushes
        # selection into the next month, and the front-month reference then
        # describes a different contract: on 2026-10-22, 262.1 against a chain
        # whose money was at 304.2.
        if kite_exchange == "MCX":
            future_price = self._mcx_future_for_expiry(
                chain_name, nearest_expiry, contracts
            )
            if future_price is None:
                logger.warning(
                    f"No future priced for the {chain_name} {nearest_expiry} "
                    f"chain; anchoring strikes to the reference "
                    f"{strike_reference:.2f}, which may be another month."
                )
            elif abs(future_price - strike_reference) > 0.0:
                logger.info(
                    f"{underlying_upper} strike anchored to the {nearest_expiry} "
                    f"future at {future_price:.2f} (reference was "
                    f"{strike_reference:.2f}, calendar spread "
                    f"{future_price - strike_reference:+.2f})."
                )
                strike_reference = future_price

        at_expiry = sorted(
            (c for c in candidates if c[0] == nearest_expiry),
            key=lambda c: abs(c[1] - strike_reference),
        )

        # CLOSEST TO ATM *THAT HAS A MARKET*, not closest outright. See
        # _MIN_OPTION_OPEN_INTEREST for what buying a dead strike cost.
        atm = self._closest_liquid(at_expiry, kite_exchange)
        if atm is None:
            logger.error(
                f"No {chain_name} {option_type} strike at {nearest_expiry} carries "
                f"open interest >= {self._MIN_OPTION_OPEN_INTEREST}. Standing aside "
                f"rather than buying a contract with no market."
            )
            return None
        contract = atm[-1]
        option_lot = float(contract.get("lot_size") or 0.0)

        # Kite reports MCX commodity option lot_size as 1 (per-contract) —
        # confirmed against the live instruments dump for both options AND
        # their underlying futures, so there is no larger lot to borrow from
        # within the dump itself. Apply MCX's own published contract-size
        # multiplier instead (e.g. 100 barrels/lot for CRUDEOIL).
        if option_lot <= 1.0 and kite_exchange == "MCX":
            multiplier = self._MCX_CONTRACT_MULTIPLIER.get(chain_name)
            if multiplier:
                option_lot = multiplier

        return {
            "tradingsymbol": contract["tradingsymbol"],
            "exchange": kite_exchange,
            "strike": atm[1],
            "expiry": nearest_expiry,
            "lot_size": option_lot,
        }

    def _closest_liquid(self, at_expiry: list, kite_exchange: str):
        """Nearest-to-ATM candidate carrying real open interest.

        `at_expiry` is already sorted by distance from the strike reference, so
        the first one that clears the floor is the closest liquid strike.

        FAILS OPEN, DELIBERATELY AND LOUDLY. If the quote call fails there is
        no liquidity evidence either way, and refusing every trade on a
        transient API hiccup would starve the arena — the same reasoning the
        volume gate uses when its context is unavailable. It falls back to the
        plain ATM strike and says so at WARNING, because a check that silently
        stops checking is worse than one that was never added.
        """
        window = at_expiry[: self._LIQUIDITY_STRIKE_WINDOW]
        if not window:
            return None
        symbols = [f"{kite_exchange}:{c[-1]['tradingsymbol']}" for c in window]
        try:
            quotes = self._connection_manager.get_kite_client().quote(symbols)
        except Exception as exc:
            logger.warning(
                f"Could not price the option chain to check liquidity ({exc}); "
                f"falling back to the ATM strike {window[0][-1]['tradingsymbol']} "
                f"UNCHECKED."
            )
            return window[0]

        # A symbol ABSENT from the response is unknown, not dead. Only an
        # explicit open-interest reading is evidence either way, and if the
        # response carries none at all there is nothing to judge.
        priced = [(c, quotes.get(sym)) for c, sym in zip(window, symbols)
                  if isinstance(quotes.get(sym), dict)]
        if not priced:
            logger.warning(
                f"Option chain returned no open-interest data; falling back to "
                f"the ATM strike {window[0][-1]['tradingsymbol']} UNCHECKED."
            )
            return window[0]

        for candidate, data in priced:
            try:
                oi = float(data.get("oi") or 0.0)
            except (TypeError, ValueError):
                oi = 0.0
            if oi >= self._MIN_OPTION_OPEN_INTEREST:
                if candidate is not window[0]:
                    logger.info(
                        f"ATM strike {window[0][-1]['tradingsymbol']} has no market; "
                        f"taking {candidate[-1]['tradingsymbol']} instead (open "
                        f"interest {oi:,.0f})."
                    )
                return candidate
        return None

    def resolve_instrument(self, market: str) -> Instrument:
        """Resolve a market string (e.g. INFY, NSE:INFY) into an Instrument.

        The Instrument keeps the INTERNAL symbol (e.g. CRUDE_OIL) so tracking,
        risk, and exit bookkeeping stay keyed consistently; only outbound Kite
        API calls use the mapped tradingsymbol.
        """
        parts = market.split(":")
        if len(parts) == 2:
            exchange_str = parts[0].upper()
            symbol = parts[1]
        else:
            exchange_str = ""
            symbol = market

        symbol_upper = symbol.upper().strip()
        if symbol_upper in self._FUTURES_UNDERLYINGS:
            fut_exchange, _ = self._FUTURES_UNDERLYINGS[symbol_upper]
            if fut_exchange == "MCX":
                return Instrument(
                    symbol=symbol,
                    asset_class=AssetClass.COMMODITY,
                    exchange=Exchange.MCX,
                    currency="INR",
                )
            return Instrument(
                symbol=symbol,
                asset_class=AssetClass.INDEX,
                exchange=Exchange.NSE,
                currency="INR",
            )

        # BSE indices are quoted on BSE and traded on BFO. Without this they fell
        # through to the equity default below and were labelled NSE/INDIAN_EQUITY
        # — the wrong exchange for every downstream venue and gate decision.
        if symbol_upper in self._BSE_INDEX_UNDERLYINGS:
            return Instrument(
                symbol=symbol,
                asset_class=AssetClass.INDEX,
                exchange=Exchange.BSE,
                currency="INR",
            )

        exchange = Exchange.BSE if exchange_str == "BSE" else Exchange.NSE
        return Instrument(
            symbol=symbol,
            asset_class=AssetClass.INDIAN_EQUITY,
            exchange=exchange,
            currency="INR"
        )

    def volume_series_symbol(self, market: str) -> str | None:
        """Kite quote symbol of the series whose VOLUME represents `market`.

        Returns None when no volume-bearing series is known, and the caller must
        then skip its volume gate rather than measure zero. Never used for
        price: see _VOLUME_SERIES_EXCHANGES.
        """
        underlying = market.upper().strip()
        exchange = self._VOLUME_SERIES_EXCHANGES.get(underlying)
        if not exchange:
            return None
        mapped = self._FUTURES_UNDERLYINGS.get(underlying)
        name = mapped[1] if mapped else underlying
        try:
            return f"{exchange}:{self._nearest_futures_symbol(exchange, name)}"
        except Exception:
            return None

    def get_volume_candles(
        self, market: str, start: datetime, end: datetime, interval: Any
    ) -> tuple:
        """Candles of the VOLUME series for `market`, or () when there is none.

        Deliberately separate from get_historical_candles. That method must keep
        returning the INDEX series for an index, because ATR, the bias engine
        and strike selection all read it and a futures basis would skew every
        one of them. Only the volume gate wants the futures tape.
        """
        kite_symbol = self.volume_series_symbol(market)
        if not kite_symbol:
            return ()

        client = self._connection_manager.get_kite_client()
        try:
            token = client.quote([kite_symbol])[kite_symbol]["instrument_token"]
        except Exception:
            return ()

        interval_map = {
            CandleInterval.ONE_MINUTE: "minute",
            CandleInterval.FIVE_MINUTES: "5minute",
            CandleInterval.FIFTEEN_MINUTES: "15minute",
            CandleInterval.ONE_HOUR: "60minute",
            CandleInterval.ONE_DAY: "day",
        }
        from integrations.brokers.session_manager import KolkataTime
        _ist = KolkataTime()
        from_date = start.astimezone(_ist) if start.tzinfo else start
        to_date = end.astimezone(_ist) if end.tzinfo else end

        try:
            rows = client.historical_data(
                instrument_token=token,
                from_date=from_date,
                to_date=to_date,
                interval=interval_map.get(interval, "15minute"),
            )
        except Exception:
            return ()

        inst = self.resolve_instrument(market)
        out = []
        for c in rows:
            ts = c.get("date")
            if isinstance(ts, str):
                ts = datetime.fromisoformat(ts)
            out.append(
                Candle(
                    instrument=inst,
                    timestamp=ts,
                    interval=interval,
                    open=float(c.get("open")),
                    high=float(c.get("high")),
                    low=float(c.get("low")),
                    close=float(c.get("close")),
                    volume=float(c.get("volume", 0.0)),
                    provider=self.provider_name,
                )
            )
        return tuple(out)

    def get_price(self, market: str) -> float:
        """Retrieve latest price for compatibility with PriceSource."""
        quote = self.get_quote(market)
        return quote.price

    def get_quote(self, market: str) -> MarketQuote:
        """Retrieve latest market quote from Kite Connect API."""
        if not hasattr(self, "_last_ws_tick"):
            self._last_ws_tick = datetime.now()

        from integrations.brokers.session_manager import KolkataTime
        import logging
        logger = logging.getLogger("Hokage.MarketDataWatchdog")
        
        tz = KolkataTime()
        now_ist = datetime.now(tz)
        is_market_hours = (9 <= now_ist.hour < 16)
        if now_ist.hour == 9 and now_ist.minute < 15:
            is_market_hours = False
        if now_ist.hour == 15 and now_ist.minute > 30:
            is_market_hours = False

        time_since_last_ws = (datetime.now() - self._last_ws_tick).total_seconds()
        if is_market_hours and time_since_last_ws > 4.0:
            logger.debug(
                f"Feed Freshness Watchdog: WebSocket ticks stalled for {time_since_last_ws:.2f}s during market hours. "
                f"Operating on standard REST polling instantly for {market}."
            )
            self._last_ws_tick = datetime.now() # Reset watchdog tick on fallback trigger

        import time
        import urllib3
        import requests

        from integrations.brokers import kite_connection

        client = self._connection_manager.get_kite_client()
        inst = self.resolve_instrument(market)
        kite_symbol = self._kite_quote_symbol(market)

        max_retries = 3
        quotes = {}
        for attempt in range(max_retries):
            try:
                quotes = client.quote([kite_symbol])
                break
            except (requests.exceptions.RequestException, urllib3.exceptions.HTTPError, Exception) as e:
                # A REFUSED SESSION IS NOT A NETWORK ERROR, and retrying it
                # three times with backoff cannot help. On 2026-11-14 the
                # token expired at its usual hour and this branch logged
                # "Kite API Network Error ... (Incorrect `api_key` or
                # `access_token`.)" once a minute for an hour. Nothing else
                # noticed, because the connection manager only re-runs
                # connect() when it already believes it is disconnected - and
                # it believed it was connected, on a flag cached from the day
                # before. So the login demand was never raised at all.
                #
                # Tell the manager, which owns the state and the one copy of
                # the instruction, and stop retrying: no amount of backoff
                # refreshes a token.
                if kite_connection.is_auth_failure(e):
                    logger.error(
                        "Zerodha REFUSED THE SESSION while fetching %s: %s. "
                        "This is the token, not the line - not retrying.",
                        kite_symbol, e)
                    noted = getattr(self._connection_manager,
                                    "note_session_refused", None)
                    if callable(noted):
                        noted(e)
                    raise
                if attempt == max_retries - 1:
                    logger.error(f"Kite API Network Error on {kite_symbol} after {max_retries} attempts: {e}")
                    raise
                wait_time = 2 ** attempt
                logger.warning(f"Kite API Network Error fetching {kite_symbol}. Retrying in {wait_time}s... ({e})")
                time.sleep(wait_time)

        data = quotes.get(kite_symbol, {})
        last_price = float(data.get("last_price", 0.0))
        if last_price <= 0:
            raise ValueError(f"Could not retrieve price for {kite_symbol}")

        # Kite full-quote depth lives under data["depth"]["buy"/"sell"] (five
        # levels of {price, quantity, orders}); there are no top-level
        # "buy"/"sell" keys. The old code read those nonexistent keys and fell
        # back to bid = ask = last_price, so the spread was always 0.0 and the
        # liquidity gate could never see a real spread. Missing depth is now
        # reported as None, never as a fake zero-spread book.
        depth = data.get("depth") or {}
        buy_levels = depth.get("buy") or []
        sell_levels = depth.get("sell") or []

        bid = None
        ask = None
        if buy_levels and float(buy_levels[0].get("price", 0.0)) > 0:
            bid = float(buy_levels[0]["price"])
        if sell_levels and float(sell_levels[0].get("price", 0.0)) > 0:
            ask = float(sell_levels[0]["price"])

        # Order-book pressure: total pending buy/sell quantities. Fall back to
        # summing the five visible depth levels when totals are absent.
        bid_qty = float(data.get("buy_quantity", 0.0)) or sum(
            float(lv.get("quantity", 0.0)) for lv in buy_levels
        )
        ask_qty = float(data.get("sell_quantity", 0.0)) or sum(
            float(lv.get("quantity", 0.0)) for lv in sell_levels
        )

        previous_close = data.get("ohlc", {}).get("close")

        return MarketQuote(
            instrument=inst,
            price=last_price,
            provider=self.provider_name,
            quoted_at=utc_now(),
            bid=bid,
            ask=ask,
            volume=float(data.get("volume", 0.0)),
            previous_close=previous_close,
            bid_qty=bid_qty if bid_qty > 0 else None,
            ask_qty=ask_qty if ask_qty > 0 else None
        )

    def get_historical_candles(
        self,
        request: HistoricalDataRequest,
    ) -> HistoricalDataResult:
        """Retrieve historical data candles."""
        import time
        import urllib3
        import requests
        import logging
        logger = logging.getLogger("Hokage.MarketDataWatchdog")
        
        client = self._connection_manager.get_kite_client()
        inst = request.instrument
        kite_symbol = self._kite_quote_symbol(inst.symbol)

        max_retries = 3
        quotes = {}
        for attempt in range(max_retries):
            try:
                quotes = client.quote([kite_symbol])
                break
            except (requests.exceptions.RequestException, urllib3.exceptions.HTTPError, Exception):
                if attempt == max_retries - 1:
                    raise
                time.sleep(2 ** attempt)

        token = quotes.get(kite_symbol, {}).get("instrument_token")
        if not token:
            raise ValueError(f"Could not retrieve instrument token for {kite_symbol}")

        # Map CandleInterval to Zerodha interval strings
        interval_map = {
            CandleInterval.ONE_MINUTE: "minute",
            CandleInterval.FIVE_MINUTES: "5minute",
            CandleInterval.FIFTEEN_MINUTES: "15minute",
            CandleInterval.ONE_HOUR: "60minute",
            CandleInterval.ONE_DAY: "day"
        }
        kite_interval = interval_map.get(request.interval, "day")

        # Kite reads historical_data timestamps as EXCHANGE-LOCAL (IST) and
        # drops any tzinfo. Callers pass UTC (datetime.now(timezone.utc)), so a
        # 05:01 UTC "to_date" was read as 05:01 IST — before the 09:15 open —
        # and silently truncated the ENTIRE current session. Every intraday
        # consumer (bias engine, ATR) then ran on yesterday's tape. Convert to
        # IST so "now" means now on the exchange's clock.
        from integrations.brokers.session_manager import KolkataTime
        _ist = KolkataTime()
        from_date = request.start.astimezone(_ist) if request.start.tzinfo else request.start
        to_date = request.end.astimezone(_ist) if request.end.tzinfo else request.end

        candles_data = client.historical_data(
            instrument_token=token,
            from_date=from_date,
            to_date=to_date,
            interval=kite_interval
        )

        candles = []
        for c in candles_data:
            ts = c.get("date")
            if isinstance(ts, str):
                ts = datetime.fromisoformat(ts)
            candles.append(
                Candle(
                    instrument=inst,
                    timestamp=ts,
                    interval=request.interval,
                    open=float(c.get("open")),
                    high=float(c.get("high")),
                    low=float(c.get("low")),
                    close=float(c.get("close")),
                    volume=float(c.get("volume", 0.0)),
                    provider=self.provider_name
                )
            )

        return HistoricalDataResult(
            request=request,
            candles=tuple(candles),
            provider=self.provider_name,
            generated_at=utc_now()
        )

    def health_check(self) -> ProviderHealth:
        """Validate if Zerodha connection is operational."""
        try:
            client = self._connection_manager.get_kite_client()
            client.profile()
            return ProviderHealth(
                provider=self.provider_name,
                is_available=True,
                checked_at=utc_now(),
                message="OK"
            )
        except Exception as e:
            return ProviderHealth(
                provider=self.provider_name,
                is_available=False,
                checked_at=utc_now(),
                message=str(e)
            )

    # ------------------------------------------------------------------
    # Watchlist Support
    # ------------------------------------------------------------------

    def add_to_watchlist(self, market: str) -> None:
        """Add instrument market string to local watchlist."""
        if market not in self._watchlist:
            self._watchlist.append(market)

    def remove_from_watchlist(self, market: str) -> None:
        """Remove instrument market string from local watchlist."""
        if market in self._watchlist:
            self._watchlist.remove(market)

    def get_watchlist(self) -> list[str]:
        """Get the current watchlist of instrument symbols."""
        return list(self._watchlist)
