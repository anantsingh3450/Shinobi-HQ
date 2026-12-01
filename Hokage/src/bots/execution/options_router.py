"""Options Router: converts directional underlying signals into option orders.

Hokage executes DERIVATIVES, never spot. For option-routed underlyings the
directional signal computed on the underlying (futures/index data) becomes a
BOUGHT option — never sold — so maximum loss is capped at the premium paid:

  BUY  (bullish)  -> BUY nearest-expiry ATM CE
  SELL (bearish)  -> BUY nearest-expiry ATM PE

Contract resolution reads the venue's REAL instruments dump via the market
data provider (`resolve_option_contract`): real tradingsymbol, real expiry,
real strike, real lot size. Nothing is string-guessed. When no live contract
or premium quote is available the router raises OptionsRoutingError and the
caller must NOT trade (fail closed) — a directional signal must never fall
back to an instrument class the commander has not approved.
"""

import logging
from typing import Any

from bots.execution import exposure
from integrations.brokers.models import OrderRequest, OrderSide
from integrations.data.models import Instrument, Exchange, AssetClass

logger = logging.getLogger("Hokage.OptionsRouter")

#: Underlyings that route to options, keyed by INTERNAL symbol.
#: Underlyings whose directional signal is executed as an ATM option BUY.
#: BSE indices (SENSEX/BANKEX) route to BFO; their lot sizes come straight from
#: Kite's dump (SENSEX=20, BANKEX=30), unlike MCX where every chain reports 1.
_OPTION_ROUTED_UNDERLYINGS = {
    "NIFTY": Exchange.NSE,
    "BANKNIFTY": Exchange.NSE,
    "SENSEX": Exchange.BSE,
    "BANKEX": Exchange.BSE,
    "CRUDE_OIL": Exchange.MCX,
    "CRUDEOIL": Exchange.MCX,
    # MCX Arena (commander-approved 2026-07-18): NATURALGAS standard contract
    # (good liquidity, ~15-22k premium/lot); GOLDM/SILVERM MINI contracts
    # (big GOLD/SILVER cost 1.5-2.5 LAKH premium/lot, too large for the chest).
    "NATURALGAS": Exchange.MCX,
    "GOLDM": Exchange.MCX,
    "SILVERM": Exchange.MCX,
}

#: An option position's premium notional (premium x lot size) may consume at
#: most this fraction of account cash. Conservative single-position cap.
MAX_PREMIUM_CASH_FRACTION = 0.5

#: ...and at most this fraction of the STRATEGY'S OWN WAR CHEST (commander-
#: approved 2026-07-30). Without it the chest ceiling was the chest ITSELF, so a
#: single position could consume 100% of a strategy's capital and only
#: MAX_LOTS_PER_ORDER stood in the way. Measured from live fills that day, one
#: lot cost: CRUDEOIL 50.2% of its chest, BANKNIFTY 50.0%, SILVERM 41.8%,
#: GOLDM 34.8%, SENSEX 18.9%, NATURALGAS 16.7%, NIFTY 11.9% — so this was never
#: an MCX quirk, both leagues were running the same concentration.
#:
#: A third of the chest means a strategy can be wrong three times before it is
#: out of capital, and can hold more than one idea at once. The cap is on
#: PREMIUM, so it self-adjusts as premiums move and needs no per-instrument
#: banned list: an option that grows too rich for its chest simply stops being
#: affordable and comes back when it cheapens — the same way CRUDE_OIL once
#: self-excluded from the index arena on economics alone.
MAX_PREMIUM_CHEST_FRACTION = 0.33

#: Hard ceiling on lots per order. The lots formula below can only size DOWN
#: to zero (skip), never above this. Kelly/VaR upstream speak in underlying
#: units, and one option lot controls far more underlying notional than the
#: approved unit budget (one NIFTY lot = ~Rs 15L underlying vs a ~Rs 10k unit
#: budget), so "how many lots" cannot be derived from those numbers — the
#: sizing currency for BOUGHT options is premium-at-risk. Raising this cap is
#: a risk decision reserved for the commander.
MAX_LOTS_PER_ORDER = 1


class OptionsRoutingError(RuntimeError):
    """No tradable option contract could be resolved — caller must not trade."""


def chest_ceiling(chest: float) -> float:
    """The most premium one strategy may commit, given its war chest.

    A named function rather than a multiplication repeated at each call site,
    so the chest audit and the router cannot drift apart on the one number
    that decides whether a winner becomes a position.
    """
    return float(chest) * MAX_PREMIUM_CHEST_FRACTION


class OptionsRouter:
    """Translates a directional underlying signal into a real options order."""

    def __init__(self, price_source: Any = None) -> None:
        self.price_source = price_source

    @staticmethod
    def routes(symbol: str) -> bool:
        """True when this underlying executes as options."""
        return symbol.upper().strip() in _OPTION_ROUTED_UNDERLYINGS

    def price_one_lot(self, symbol: str, option_type: str,
                      current_price: float) -> tuple[str, float]:
        """What one lot of the ATM contract costs RIGHT NOW, in rupees.

        Carved out of `route_to_options` so the chest audit can ask the same
        question the router answers, through the same code. `_chest_of` already
        records what it costs when two places define "can afford to trade"
        differently: an asset gets reported as covered by a strategy that
        cannot fill.

        Returns (contract, premium, premium x lot_size). Raises
        OptionsRoutingError when no contract resolves or no premium quote is
        available - the caller decides whether that means "do not trade" (the
        router) or "could not verify" (the audit). It must never mean
        "affordable".
        """
        symbol_upper = symbol.upper().strip()
        resolver = getattr(self.price_source, "resolve_option_contract", None)
        if resolver is None:
            raise OptionsRoutingError(
                f"Market data provider {type(self.price_source).__name__} exposes no real "
                f"option chain; refusing to fabricate a contract for {symbol_upper}."
            )
        contract = resolver(symbol_upper, option_type, current_price)
        if not contract or not contract.get("tradingsymbol") or contract.get("lot_size", 0) <= 0:
            raise OptionsRoutingError(
                f"No live {option_type} contract found for {symbol_upper} near {current_price}."
            )
        option_symbol = contract["tradingsymbol"]
        lot_size = float(contract["lot_size"])
        try:
            premium = float(self.price_source.get_quote(option_symbol).price)
        except Exception as exc:
            raise OptionsRoutingError(
                f"Premium quote unavailable for {option_symbol}: {exc}"
            ) from exc
        if premium <= 0:
            raise OptionsRoutingError(f"Invalid premium {premium} for {option_symbol}.")
        return contract, premium, premium * lot_size

    def route_to_options(
        self,
        req: OrderRequest,
        current_price: float,
        available_cash: float | None = None,
        risk_budget: float | None = None,
        portfolio_open_premium: float | None = None,
    ) -> OrderRequest:
        """Convert a directional underlying OrderRequest into an option BUY.

        Args:
            req: The directional order sized/approved on the underlying.
            current_price: Live underlying price (strike anchor).
            available_cash: Account cash for the premium affordability check;
                None skips the check (paper venue enforces its own balance).
            risk_budget: Rupee premium budget approved by the risk chain (the
                strategy's remaining war chest at the entry path). The lot
                count is sized from this — an exhausted budget SKIPS the trade
                instead of buying a lot the risk framework never approved.
            portfolio_open_premium: Premium already open across the WHOLE
                account, all strategies and both leagues. None skips the
                account-wide check, which is correct for a caller that has no
                view of the portfolio and wrong for the entry path — every
                other ceiling here is per-strategy, so without this one the
                account can carry more premium than it owns.

        Raises:
            OptionsRoutingError: when no live contract resolves, the premium
                quote is unavailable, or the budget affords fewer than 1 lot.
        """
        symbol_upper = req.instrument.symbol.upper().strip()
        if symbol_upper not in _OPTION_ROUTED_UNDERLYINGS:
            return req
        if symbol_upper.endswith(("CE", "PE")):
            return req

        if req.side == OrderSide.BUY:
            option_type, direction_label = "CE", "Bullish"
        elif req.side == OrderSide.SELL:
            option_type, direction_label = "PE", "Bearish"
        else:
            raise OptionsRoutingError(f"Unknown order side {req.side} for {symbol_upper}.")

        # Real contract, real lot, real premium - through the SAME seam the
        # chest audit uses, so "can this strategy afford a lot" has exactly
        # one answer in this process.
        contract, premium, premium_per_lot = self.price_one_lot(
            symbol_upper, option_type, current_price)
        option_symbol = contract["tradingsymbol"]
        lot_size = float(contract["lot_size"])

        # Lot sizing from premium-at-risk. This is the seam that previously
        # discarded the risk-approved quantity and hardcoded one lot: the entry
        # path computed Kelly size, clamped it to the risk ceiling, called
        # itself "the sole enforcement point" — and this method then ignored
        # all of it, so Kelly/VaR/leverage/drawdown had ZERO influence on any
        # order Hokage placed. Lots are now floor(budget / premium-per-lot),
        # capped at MAX_LOTS_PER_ORDER; a budget that affords no lot means NO
        # trade rather than an unapproved one.
        ceilings = []
        if available_cash is not None:
            ceilings.append(available_cash * MAX_PREMIUM_CASH_FRACTION)
        if risk_budget is not None:
            # The chest ceiling used to be the chest ITSELF, which permitted a
            # single position worth 100% of a strategy's capital.
            ceilings.append(chest_ceiling(risk_budget))
        if portfolio_open_premium is not None:
            # THE ACCOUNT-WIDE CEILING. Every other rail here is per-strategy,
            # so four strategies each sized correctly against their own chest
            # could still carry 1,32,000 of premium on a 1,00,000 account.
            # This is the only ceiling that knows what the OTHER strategies
            # are already holding. See bots.execution.exposure for how the
            # number was chosen and why it does not recompute itself.
            ceilings.append(exposure.remaining_budget(portfolio_open_premium))
        if ceilings:
            budget = min(ceilings)
            lots = int(budget // premium_per_lot)
            if lots < 1:
                chest_note = ""
                if risk_budget:
                    chest_note = (
                        f" One lot is {premium_per_lot / risk_budget * 100:.1f}% of the "
                        f"₹{risk_budget:,.0f} chest; the cap is "
                        f"{MAX_PREMIUM_CHEST_FRACTION * 100:.0f}%."
                    )
                # NAME THE CEILING THAT ACTUALLY BOUND. Reporting an
                # account-exposure skip as a chest problem is a wrong
                # diagnosis, and a wrong diagnosis sends the next reader to
                # fix the wrong number - the same way a missing boot record
                # once read as an unreadable repository.
                account_room = (
                    exposure.remaining_budget(portfolio_open_premium)
                    if portfolio_open_premium is not None else None)
                if account_room is not None and account_room <= budget:
                    verdict = exposure.check(portfolio_open_premium,
                                             premium_per_lot)
                    raise OptionsRoutingError(
                        f"Skipping {option_symbol}: {verdict.reason}")
                raise OptionsRoutingError(
                    f"Risk budget ₹{budget:,.0f} affords 0 lots of {option_symbol} "
                    f"(premium ₹{premium:.2f} x lot {lot_size:g} = ₹{premium_per_lot:,.0f}/lot); "
                    f"skipping rather than oversizing.{chest_note}"
                )
        else:
            # No budget information supplied (legacy caller): single lot, the
            # historical behaviour, still bounded by MAX_LOTS_PER_ORDER.
            lots = 1
        lots = min(lots, MAX_LOTS_PER_ORDER)
        premium_notional = premium_per_lot * lots

        logger.info(
            f"OptionsRouter: {direction_label} signal on {symbol_upper} @ {current_price:.2f} "
            f"-> BUY {lots} lot(s) {option_symbol} (strike {contract['strike']}, expiry {contract['expiry']}, "
            f"1 lot = {lot_size:g}, premium ~₹{premium:.2f}, notional ~₹{premium_notional:,.0f})"
        )

        exchange = Exchange.MCX if contract["exchange"] == "MCX" else Exchange.NSE
        asset_class = AssetClass.COMMODITY if exchange == Exchange.MCX else AssetClass.INDEX
        metadata = dict(req.instrument.metadata or {})
        metadata.update(
            {
                "is_option": True,
                "underlying": symbol_upper,
                "underlying_price": current_price,
                "strike": contract["strike"],
                "expiry": str(contract["expiry"]),
                "option_type": option_type,
                "lot_size": lot_size,
                "lots": lots,
                "premium_at_entry": premium,
                "kite_symbol": f"{contract['exchange']}:{option_symbol}",
            }
        )
        new_instrument = Instrument(
            symbol=option_symbol,
            asset_class=asset_class,
            exchange=exchange,
            currency="INR",
            metadata=metadata,
        )
        # Always BUY the option (loss capped at premium).
        return OrderRequest(
            instrument=new_instrument,
            side=OrderSide.BUY,
            quantity=lots * lot_size,
            order_type=req.order_type,
            venue_id=req.venue_id,
            strategy_id=req.strategy_id,
            execution_reason=f"Options routing: {direction_label} {symbol_upper} -> BUY {option_symbol}",
            playbook_id=req.playbook_id,
            volatility_regime=req.volatility_regime,
        )
